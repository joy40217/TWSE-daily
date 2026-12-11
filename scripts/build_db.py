"""把 data/ 底下所有 CSV 匯入 SQLite，並計算還原權息日 K（在本機執行，不進 git）

用法：python scripts/build_db.py  ->  產生 twse.db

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
import sqlite3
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


def load_tables(con):
    """每個資料集一張表。先只讀每個檔案的第一行湊出所有欄位（各年份欄位可能不同），
    再一個檔案一個檔案邊讀邊寫入，記憶體只放得下一個檔案就夠（以前整個資料集先全部讀進來，最多要 4 GB）"""
    for ds in sorted(p for p in DATA_DIR.iterdir() if p.is_dir()):
        files = sorted(ds.rglob("*.csv"))
        if not files:
            continue
        cols = {}
        for f in files:
            cols.update(dict.fromkeys(header(f)))
        cols["_key"] = None
        cols = list(cols)
        if cols == ["_key"]:
            continue
        con.execute(f"CREATE TABLE {q(ds.name)} ({', '.join(q(c) + ' TEXT' for c in cols)})")
        sql = f"INSERT INTO {q(ds.name)} VALUES ({', '.join('?' * len(cols))})"
        total = 0
        for f in files:
            with f.open(encoding="utf-8-sig", newline="") as fh:
                rows = [[r.get(c) for c in cols[:-1]] + [f.stem] for r in csv.DictReader(fh)]
            con.executemany(sql, rows)
            total += len(rows)
        con.execute(f"CREATE INDEX {q('idx_' + ds.name)} ON {q(ds.name)} (_key)")
        print(f"{ds.name}: {len(files)} 個檔案，{total} 筆")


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
    print(f"stock_day_adj: {total} 筆，{len(events)} 檔有除權息紀錄，另從參考價推導 {derived} 次減資、分割")


def main():
    if DB.exists():
        DB.unlink()
    con = sqlite3.connect(DB)
    load_tables(con)
    build_adjusted(con)
    con.commit()
    con.close()
    print(f"完成：{DB}")


if __name__ == "__main__":
    main()
