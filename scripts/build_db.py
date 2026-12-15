"""把 data/ 底下所有 CSV 匯入 SQLite，並計算還原權息日 K（在本機執行，不進 git）

用法：python scripts/build_db.py [--full]  ->  產生或更新 twse.db

twse.db 已經存在時只匯入新增、修改的檔案（記錄在 _build_files：每個檔案的大小、修改時間、sha1、欄位），
stock_day_adj 用到的表有變動才整張重算；沒有資料庫、build_db.py 改過、上次更新沒完成或加 --full 時全部重建。
原始資料表：每個資料集一張，欄位一律存文字（避免 0050 變成 50），多一欄 _key（日期或年月）。
stock_day_adj：整理好的上市（stock_day_all）、上櫃（tpex_stock_day_all）日 K，價格已轉數字，並附還原權息後的開高低收：
    date, code, name, open, high, low, close, volume, value, transactions,
    adj_factor, adj_open, adj_high, adj_low, adj_close, market（上市 / 上櫃）
還原方式：每次除權息的因子 = 除權息參考價 / 除權息前收盤價，
除權息日「之前」的所有價格乘上之後各次因子的連乘積（最新價格維持不變）。
資料沒有減資、面額變更（分割）的事件，另外從每天的參考價（收盤 − 漲跌價差）推導（見 ref_events()），
因子 = 參考價 / 前一天收盤，跟除權息事件一起連乘。
上櫃轉上市的股票代號不變，兩邊的日 K 與除權息合在一起算。
"""
import bisect
import csv
import hashlib
import io
import json
import sqlite3
import time
from collections import defaultdict
from itertools import groupby
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DB = ROOT / "twse.db"


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def num(v):
    """'1,234.5' -> 1234.5；空字串、'--'、'X' 等 -> None"""
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def header(f):
    """CSV 的欄位名稱（只讀第一行）"""
    with f.open(encoding="utf-8-sig", newline="") as fh:
        return next(csv.reader(fh), [])


def datasets():
    """{資料集名稱: 依路徑排序的 CSV 檔案}（沒有 CSV 的資料夾不算）"""
    out = {}
    for ds in sorted(p for p in DATA_DIR.iterdir() if p.is_dir()):
        files = sorted(ds.rglob("*.csv"))
        if files:
            out[ds.name] = files
    return out


def table_columns(headers):
    """依檔案順序的各檔欄位 -> 資料表欄位：所有欄位依第一次出現的順序（各年份欄位可能不同），最後加 _key；
    全部都沒有欄位時回傳 None（不建表）"""
    cols = {}
    for h in headers:
        cols.update(dict.fromkeys(h))
    return list(cols) + ["_key"] if cols else None


def rel(f):
    """檔案在 data/ 底下的路徑（用 / 分隔，記錄在資料庫裡）"""
    return f.relative_to(DATA_DIR).as_posix()


def insert_file(con, table, cols, f):
    """讀一個 CSV 寫進資料表，_key 是檔名（日期或年月）；檔案只讀一次，順便算內容雜湊。回傳 (筆數, sha1)"""
    data = f.read_bytes()
    with io.StringIO(data.decode("utf-8-sig"), newline="") as fh:
        rows = [[r.get(c) for c in cols[:-1]] + [f.stem] for r in csv.DictReader(fh)]
    con.executemany(f"INSERT INTO {q(table)} VALUES ({', '.join('?' * len(cols))})", rows)
    return len(rows), hashlib.sha1(data).hexdigest()


def sha_file(f):
    return hashlib.sha1(f.read_bytes()).hexdigest()


def record(f, ds, sha1, hdr):
    """匯入紀錄的一列：路徑、資料集、大小、修改時間、sha1、欄位（下次只匯入新增、修改的檔案）"""
    st = f.stat()
    return rel(f), ds, st.st_size, st.st_mtime_ns, sha1, json.dumps(hdr, ensure_ascii=False)


def save_records(con, rows):
    """一次寫入一批匯入紀錄（一筆一筆寫的話，紀錄散在整個資料庫裡，之後更新很慢）"""
    con.executemany(f"INSERT OR REPLACE INTO {FILES} VALUES (?, ?, ?, ?, ?, ?)", rows)


def load_tables(con, sets):
    """每個資料集一張表。先只讀每個檔案的第一行湊出所有欄位，
    再一個檔案一個檔案邊讀邊寫入，記憶體只放得下一個檔案就夠（以前整個資料集先全部讀進來，最多要 4 GB）"""
    for ds, files in sets.items():
        headers = [header(f) for f in files]
        cols = table_columns(headers)
        if cols:
            con.execute(f"CREATE TABLE {q(ds)} ({', '.join(q(c) + ' TEXT' for c in cols)})")
        total, recs = 0, []
        for f, h in zip(files, headers):
            n, sha1 = insert_file(con, ds, cols, f) if cols else (0, sha_file(f))
            recs.append(record(f, ds, sha1, h))
            total += n
        save_records(con, recs)
        if cols:
            con.execute(f"CREATE INDEX {q('idx_' + ds)} ON {q(ds)} (_key)")
            print(f"{ds}: {len(files)} 個檔案，{total} 筆")


def columns(con, table):
    return [r[1] for r in con.execute(f"PRAGMA table_info({q(table)})")]


def pick(cols, exact, contains=None, exclude=()):
    if exact in cols:
        return exact
    for c in cols:
        if contains and contains in c and not any(x in c for x in exclude):
            return c
    return None


def load_ex_events(con):
    """回傳 {股票代號: [(除權息日, 因子), ...]}，依日期排序（上市、上櫃合在一起）"""
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    events = defaultdict(list)
    for table in ("ex_rights", "tpex_ex_rights"):
        if table not in tables:
            print(f"沒有 {table}，這個市場的還原價格等於原始價格")
            continue
        cols = columns(con, table)
        c_code, c_before, c_ref = ex_columns(cols)
        if not all((c_code, c_before, c_ref)):
            print(f"{table} 欄位對不上，略過還原計算。實際欄位：{cols}")
            continue
        sql = f"SELECT _key, {q(c_code)}, {q(c_before)}, {q(c_ref)} FROM {q(table)}"
        for day, code, before, ref in con.execute(sql):
            f = ex_factor(before, ref)
            if f is not None:
                events[str(code).strip()].append((day, f))
    for v in events.values():
        v.sort()
    return events


def ex_columns(cols):
    """除權息結果表的（代號、除權息前收盤價、除權息參考價）欄位名稱；上市、上櫃、各年份名稱略有不同"""
    return (pick(cols, "股票代號", "代號"), pick(cols, "除權息前收盤價", "前收盤價"),
            pick(cols, "除權息參考價", "參考價", exclude=("減除", "開盤")))


def ex_factor(before, ref):
    """一次除權息的還原因子 = 除權息參考價 / 除權息前收盤價；資料不全回傳 None"""
    b, r = num(before), num(ref)
    return r / b if b and r and b > 0 else None


def suffix_factors(events):
    """[(除權息日, 因子), ...]（依日期排序）-> (日期列表, 第 i 次（含）之後所有因子的連乘積)"""
    prods, p = [], 1.0
    for _, f in reversed(events):
        p *= f
        prods.append(p)
    return [d for d, _ in events], list(reversed(prods))


def factor_on(suffix, day):
    """某一天的還原因子：嚴格晚於當天的所有除權息因子連乘積（沒有就是 1）"""
    dates, prods = suffix
    i = bisect.bisect_right(dates, day)
    return prods[i] if i < len(dates) else 1.0


REF_GAP = 0.05   # 參考價跟前一天收盤差超過這個比例，才當成減資、分割


def ref_events(days, closes, changes, ex_days=()):
    """從交易所的參考價（收盤 − 漲跌價差）推導資料裡沒有的還原事件：減資、面額變更（分割）。
    days、closes、changes：同一檔依日期排序的每一列（沒成交的列收盤為 None）；ex_days：有除權息事件的日子。
    前後兩列相鄰（前一列有收盤，中間沒有「有列但沒成交」的日子）、漲跌價差不是 0、
    參考價 ÷ 前一列收盤偏離 1 超過 REF_GAP、兩列之間（前一列之後到當天）沒有除權息事件時，加入 (日期, 參考價 ÷ 前一列收盤)。
    除權息日遇到颱風休市時，除權息紀錄的日期是休市那天、不是復市那天，所以看「兩列之間」而不是只看當天。
    冷門股中間有沒成交的列時漲跌價差不是跟前一個收盤比，歷史資料常把漲跌價差記成 0，這兩種都推不出來、略過。
    正常交易日參考價就是前一天收盤（比值 1），所以只有減資、分割會超過門檻"""
    ex_days = sorted(set(ex_days))
    out = []
    for i in range(1, len(days)):
        prev, c, chg = closes[i - 1], closes[i], changes[i]
        if not prev or prev <= 0 or c is None or not chg:
            continue
        ref = c - chg
        if ref > 0 and abs(ref / prev - 1) > REF_GAP                 and bisect.bisect_right(ex_days, days[i]) == bisect.bisect_right(ex_days, days[i - 1]):
            out.append((days[i], ref / prev))
    return out


def with_ref_events(events, days, closes, changes):
    """除權息事件加上 ref_events() 推導的減資、分割事件，依日期排序"""
    extra = ref_events(days, closes, changes, [d for d, _ in events])
    return sorted(events + extra) if extra else events


def adjust_factors(events, days, closes=None, changes=None):
    """events: [(除權息日, 因子), ...]；days: 日期列表 -> 每一天的還原因子（還原價 = 原始價 × 因子）。
    給了 closes、changes（跟 days 對齊的收盤、漲跌價差）時，另外從參考價推導減資、分割事件（見 ref_events()）。
    build_adjusted() 與 signals.py 共用，兩邊的還原價算法一定相同"""
    if closes is not None:
        events = with_ref_events(events, days, closes, changes)
    suffix = suffix_factors(events)
    return [factor_on(suffix, d) for d in days]


MARKETS = (("stock_day_all", "上市"), ("tpex_stock_day_all", "上櫃"))


def build_adjusted(con):
    t0 = time.perf_counter()
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "stock_day_all" not in tables:
        return
    events = load_ex_events(con)

    con.execute("""CREATE TABLE stock_day_adj (
        date TEXT, code TEXT, name TEXT, open REAL, high REAL, low REAL, close REAL,
        volume REAL, value REAL, transactions REAL, adj_factor REAL,
        adj_open REAL, adj_high REAL, adj_low REAL, adj_close REAL, market TEXT)""")
    # 一檔一檔依日期處理（減資、分割要看前後兩列），不必把全部日 K 放進記憶體；上市、上櫃合在一起
    parts = [(f'SELECT TRIM(Code) AS code, _key, Name, OpeningPrice, HighestPrice, LowestPrice, ClosingPrice, '
              f'TradeVolume, TradeValue, "Transaction", Change, ? FROM {q(table)}', market)
             for table, market in MARKETS if table in tables]
    sql = " UNION ALL ".join(p for p, _ in parts) + " ORDER BY code, _key"
    total = derived = 0
    for code, group in groupby(con.execute(sql, [m for _, m in parts]), key=lambda r: r[0]):
        rs = [(day, name, num(o), num(h), num(lo), num(c), num(vol), num(val), num(tx), num(chg), market)
              for _, day, name, o, h, lo, c, vol, val, tx, chg, market in group]
        days = [r[0] for r in rs]
        ev = with_ref_events(events.get(code, []), days, [r[5] for r in rs], [r[9] for r in rs])
        derived += len(ev) - len(events.get(code, []))
        out = []
        for (day, name, o, h, lo, c, vol, val, tx, _, market), factor in zip(rs, adjust_factors(ev, days)):
            adj = lambda x: round(x * factor, 4) if x is not None else None  # noqa: E731
            out.append((day, code, name, o, h, lo, c, vol, val, tx, factor, adj(o), adj(h), adj(lo), adj(c), market))
        con.executemany(f"INSERT INTO stock_day_adj VALUES ({','.join('?' * 16)})", out)
        total += len(out)
    con.execute("CREATE INDEX idx_adj ON stock_day_adj (code, date)")
    print(f"stock_day_adj: {total} 筆，{len(events)} 檔有除權息紀錄，另從參考價推導 {derived} 次減資、分割"
          f"（{time.perf_counter() - t0:.0f} 秒）")


FILES = "_build_files"   # 匯入過的檔案：路徑、資料集、大小、修改時間、sha1、欄位
INFO = "_build_info"     # version：build_db.py 的雜湊；state：ok（完成）/ updating（更新到一半）
ADJ_SOURCES = {"stock_day_all", "tpex_stock_day_all", "ex_rights", "tpex_ex_rights"}   # stock_day_adj 用到的表


def version():
    """build_db.py 內容的雜湊：程式改過（匯入方式可能變了）就全部重建"""
    return hashlib.sha1(Path(__file__).read_bytes()).hexdigest()


def tables(con):
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def set_info(con, **kv):
    con.executemany(f"INSERT OR REPLACE INTO {INFO} VALUES (?, ?)", kv.items())


def why_rebuild(con):
    """資料庫不能增量更新的原因（可以就回傳 None）"""
    try:
        if not {FILES, INFO} <= tables(con):
            return "沒有匯入紀錄"
        meta = dict(con.execute(f"SELECT key, value FROM {INFO}"))
    except sqlite3.DatabaseError as e:
        return f"資料庫讀不了（{e}）"
    if meta.get("version") != version():
        return "build_db.py 改過"
    if meta.get("state") != "ok":
        return "上次更新沒有完成"
    return None


def diff(con, sets):
    """比對資料夾和上次匯入的紀錄 -> (各資料集要做的事, 內容沒變、只有修改時間變了的檔案)。
    大小、修改時間都跟紀錄相同就當作沒變；不同時再比對 sha1（git checkout 會改修改時間）。
    要做的事：("append", 要刪掉的 _key, 要刪掉紀錄的路徑, 要匯入的檔案)：新增、修改的檔案都排在最後面，
    刪掉舊列再接著寫入，列的順序跟全部重建一樣；
    ("rebuild", 原因)：欄位變了、改到前面的檔案、檔名重複，或是新增、刪掉整個資料集，整張表重建"""
    old = defaultdict(dict)
    for p, ds, size, mtime, sha1, h in con.execute(f"SELECT path, ds, size, mtime_ns, sha1, header FROM {FILES}"):
        old[ds][p] = (size, mtime, sha1, h)
    have = tables(con)
    actions, touched = {}, []
    parsed = {}   # 同一個資料集的檔案欄位幾乎都一樣，相同的字串只解析一次

    def load(h):
        if h not in parsed:
            parsed[h] = json.loads(h)
        return parsed[h]

    for ds in sorted(set(sets) | set(old)):
        files, prev = sets.get(ds, []), old.get(ds, {})
        headers, changed, same = [], [], []
        for i, f in enumerate(files):
            o, st = prev.get(rel(f)), f.stat()
            if o and (o[0], o[1]) == (st.st_size, st.st_mtime_ns):
                headers.append(load(o[3]))
                same.append(i)
                continue
            sha1 = sha_file(f) if o else None
            if o and o[2] == sha1:
                headers.append(load(o[3]))
                same.append(i)
                touched.append((f, ds, sha1, headers[-1]))
                continue
            headers.append(header(f))
            changed.append(i)
        paths = {rel(f) for f in files}
        removed = [p for p in prev if p not in paths]
        if not changed and not removed:
            continue
        stems = [f.stem for f in files]
        dels = sorted({Path(p).stem for p in removed} | {files[i].stem for i in changed if rel(files[i]) in prev})
        if table_columns(headers) != (columns(con, ds) if ds in have else None):
            actions[ds] = ("rebuild", "欄位不同")
        elif len(set(stems)) != len(stems) or set(dels) & {stems[i] for i in same}:
            actions[ds] = ("rebuild", "檔名重複")
        elif changed and same and changed[0] < same[-1]:
            actions[ds] = ("rebuild", f"{rel(files[changed[0]])} 不是最後面的檔案")
        else:
            actions[ds] = ("append", dels, removed, [files[i] for i in changed])
    return actions, touched


def update(con, sets):
    """只匯入新增、修改的檔案；stock_day_adj 用到的表有變動才整張重算。回傳是否有變動"""
    actions, touched = diff(con, sets)
    if not actions and not touched:
        print("沒有新的資料")
        return False
    set_info(con, state="updating")   # 更新到一半中斷的話，下次會全部重建
    con.commit()
    have = tables(con)
    for ds, a in actions.items():
        if a[0] == "rebuild":
            print(f"{ds}：{a[1]}，整張表重建")
            con.execute(f"DROP TABLE IF EXISTS {q(ds)}")
            con.execute(f"DELETE FROM {FILES} WHERE ds = ?", (ds,))
            if ds in sets:
                load_tables(con, {ds: sets[ds]})
            continue
        _, dels, removed, adds = a
        cols = columns(con, ds) if ds in have else None
        if cols:
            con.executemany(f"DELETE FROM {q(ds)} WHERE _key = ?", [(k,) for k in dels])
        con.executemany(f"DELETE FROM {FILES} WHERE path = ?", [(p,) for p in removed])
        total, recs = 0, []
        for f in adds:
            n, sha1 = insert_file(con, ds, cols, f) if cols else (0, sha_file(f))
            recs.append(record(f, ds, sha1, header(f)))
            total += n
        save_records(con, recs)
        print(f"{ds}：匯入 {len(adds)} 個檔案 {total} 筆" + (f"，刪掉 {len(removed)} 個檔案的資料" if removed else ""))
    save_records(con, [record(f, ds, sha1, hdr) for f, ds, sha1, hdr in touched])
    if ADJ_SOURCES & set(actions):
        con.execute("DROP TABLE IF EXISTS stock_day_adj")
        build_adjusted(con)
    set_info(con, state="ok")
    con.commit()
    return True


def rebuild(sets):
    """刪掉舊的資料庫（連同上次中斷留下的 journal），全部重新匯入"""
    for p in (DB, DB.with_name(DB.name + "-journal"), DB.with_name(DB.name + "-wal"), DB.with_name(DB.name + "-shm")):
        p.unlink(missing_ok=True)
    con = sqlite3.connect(DB)
    con.execute(f"CREATE TABLE {FILES} (path TEXT PRIMARY KEY, ds TEXT, size INTEGER, mtime_ns INTEGER, sha1 TEXT, header TEXT)")
    con.execute(f"CREATE TABLE {INFO} (key TEXT PRIMARY KEY, value TEXT)")
    load_tables(con, sets)
    build_adjusted(con)
    set_info(con, version=version(), state="ok")
    con.commit()
    con.close()


def main(full=False):
    """資料庫已經存在就只匯入新增、修改的檔案；不存在、build_db.py 改過、上次沒完成或 full=True 時全部重建"""
    t0 = time.perf_counter()
    sets = datasets()
    if DB.exists() and not full:
        con = sqlite3.connect(DB)
        try:
            reason = why_rebuild(con)
            if reason is None:
                update(con, sets)
                print(f"完成（增量更新，{time.perf_counter() - t0:.0f} 秒）：{DB}")
                return
        finally:
            con.close()
        print(f"全部重建：{reason}")
    rebuild(sets)
    print(f"完成（全部重建，{time.perf_counter() - t0:.0f} 秒）：{DB}")


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="把 data/ 底下的 CSV 匯入 twse.db（預設只匯入新增、修改的檔案）")
    ap.add_argument("--full", action="store_true", help="刪掉舊的資料庫，全部重建")
    main(ap.parse_args().full)
