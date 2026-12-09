"""基本面：季報（綜合損益表、資產負債表）算近四季獲利指標，加上每天的本益比／淨值比／殖利率與月營收，做選股篩選

給 portfolio.py 用。只讀 data/ 的 CSV、只用標準函式庫。

- 不偷看未來：季報從法定公布期限的隔天起才拿來用（Q1 5/16、Q2 9/1、Q3 11/15、年報隔年 4/1；
  Q2 用金融業較晚的 8/31 期限，一般公司其實 8/14 就公布了，這樣比較保守）
- 損益表是年初累計，先換成單季（Q2 ＝ 上半年 − Q1，Q4 ＝ 全年 − 前三季），近四季 ＝ 最近四個單季相加；少任何一季就不算
- ROE ＝ 近四季歸屬母公司淨利 ÷ 最新一季歸屬母公司權益；毛利率、營業利益率 ＝ 近四季毛利、營業利益 ÷ 近四季營業收入；
  負債比 ＝ 最新一季負債總計 ÷ 資產總計
- 金融業沒有毛利、營業收入格式不同，負債比也高，品質篩選自然會排除
- 歷史季報是事後補抓的版本，少數公司更正過的數字會跟當時看到的不同
"""
import bisect
import csv

QUARTER_AVAIL = {1: "05-16", 2: "09-01", 3: "11-15"}   # Q4（年報）是隔年 04-01

COLS = {
    "rev": ("營業收入",),
    "gp": ("營業毛利（毛損）淨額", "營業毛利（毛損）"),
    "oi": ("營業利益（損失）", "營業利益"),
    "ni": ("淨利（損）歸屬於母公司業主", "淨利（淨損）歸屬於母公司業主"),
    "eq": ("歸屬於母公司業主之權益合計", "歸屬於母公司業主之權益"),
    "liab": ("負債總計", "負債總額"),
    "assets": ("資產總計", "資產總額"),
}

# 篩選：名稱 -> (位元, 條件)；條件拿 metrics() 的結果，缺資料就不通過
SCREENS = {
    "品質": 1,
    "品質＋成長": 2,
    "品質＋價值": 4,
}
SCREEN_RULE = {
    "品質": "近四季 ROE ≥ 10%、營業利益率 > 0、負債比 < 60%",
    "品質＋成長": "品質，再加上最近 3 個月營收年增率平均 > 0",
    "品質＋價值": "品質，再加上本益比在 0～20 之間",
}


def num(v):
    try:
        x = float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return x


def first(row, names):
    for n in names:
        v = num(row.get(n))
        if v is not None:
            return v
    return None


def avail_day(year, q):
    return f"{year + 1}-04-01" if q == 4 else f"{year}-{QUARTER_AVAIL[q]}"


def read_quarter(store, ds, year, q):
    """{代號: {欄位: 數字}}（上市、上櫃合併）"""
    out = {}
    for prefix in ("", "tpex_"):
        p = store.root / f"{prefix}{ds}" / str(year) / f"{year}-Q{q}.csv"
        if not p.exists():
            continue
        for r in csv.DictReader(p.read_text(encoding="utf-8-sig").splitlines()):
            code = (r.get("公司代號") or "").strip()
            if code:
                out[code] = {k: first(r, names) for k, names in COLS.items()}
    return out


def load(store, first_year, last_year):
    """{代號: ([可以用的第一天, ...], [指標 dict, ...])}，每季一筆：
    {'roe', 'gm'（毛利率）, 'om'（營業利益率）, 'debt'（負債比）, 'ttm_ni', 'ttm_rev', 'eq'（歸屬母公司權益，千元）}；從 first_year 前一年載入，近四季才湊得滿"""
    ytd, bal = {}, {}
    for year in range(first_year - 1, last_year + 1):
        for q in (1, 2, 3, 4):
            inc = read_quarter(store, "income_statement", year, q)
            if inc:
                ytd[(year, q)] = inc
                bal[(year, q)] = read_quarter(store, "balance_sheet", year, q)

    def single(code, year, q, key):
        cur = ytd.get((year, q), {}).get(code, {}).get(key)
        if q == 1 or cur is None:
            return cur
        prev = ytd.get((year, q - 1), {}).get(code, {}).get(key)
        return None if prev is None else cur - prev

    out = {}
    for (year, q) in sorted(ytd):
        quarters = []
        y, qq = year, q
        for _ in range(4):
            quarters.append((y, qq))
            y, qq = (y, qq - 1) if qq > 1 else (y - 1, 4)
        for code in ytd[(year, q)]:
            ttm = {}
            for key in ("rev", "gp", "oi", "ni"):
                vals = [single(code, y, qq, key) for y, qq in quarters]
                ttm[key] = None if None in vals else sum(vals)
            b = bal[(year, q)].get(code, {})
            eq, liab, assets = b.get("eq"), b.get("liab"), b.get("assets")
            rev = ttm["rev"]
            m = {"roe": round(ttm["ni"] / eq * 100, 2) if ttm["ni"] is not None and eq and eq > 0 else None,
                 "gm": round(ttm["gp"] / rev * 100, 2) if ttm["gp"] is not None and rev and rev > 0 else None,
                 "om": round(ttm["oi"] / rev * 100, 2) if ttm["oi"] is not None and rev and rev > 0 else None,
                 "debt": round(liab / assets * 100, 2) if liab is not None and assets else None,
                 "ttm_ni": ttm["ni"], "ttm_rev": rev, "eq": eq}
            days, vals = out.setdefault(code, ([], []))
            days.append(avail_day(year, q))
            vals.append(m)
    for code, (days, vals) in out.items():   # 依可以用的日子排序（年報 4/1 比隔年 Q1 早）
        order = sorted(range(len(days)), key=lambda i: days[i])
        out[code] = ([days[i] for i in order], [vals[i] for i in order])
    return out


def latest(fund, code, day):
    """day 當天已經公布的最新一季指標，沒有為 None"""
    if code not in fund:
        return None
    days, vals = fund[code]
    i = bisect.bisect_right(days, day) - 1
    return vals[i] if i >= 0 else None


def valuation(store, day):
    """{代號: (本益比, 淨值比, 殖利率)}（上市、上櫃；沒有或虧損為 None）"""
    out = {}
    for ds in ("bwibbu_all", "tpex_bwibbu_all"):
        text = store.text(ds, day)
        if not text:
            continue
        for r in csv.DictReader(text.splitlines()):
            code = (r.get("Code") or "").strip()
            if code:
                pe = num(r.get("PEratio"))
                out[code] = (pe if pe and pe > 0 else None, num(r.get("PBratio")), num(r.get("DividendYield")))
    return out


def size_ranks(fund, val, day, keep=lambda c: True):
    """{代號: 市值名次（1＝最大）}：市值 ≈ 當天的股價淨值比 × 已公布最新一季的歸屬母公司權益
    （＝ 股價 × 每股淨值 × 股數，不用管面額）；沒有淨值比（權益為負等）或還沒有季報的不排名"""
    caps = []
    for code, (_, pb, _) in val.items():
        if not pb or pb <= 0 or not keep(code):
            continue
        m = latest(fund, code, day)
        if m and m["eq"] and m["eq"] > 0:
            caps.append((-pb * m["eq"], code))
    caps.sort()
    return {code: i + 1 for i, (_, code) in enumerate(caps)}


def screen_bits(m, yoy3, pe):
    """metrics（latest 的結果）、最近 3 個月營收年增率平均、本益比 -> 通過的篩選位元"""
    if not m or m["roe"] is None or m["om"] is None or m["debt"] is None:
        return 0
    if not (m["roe"] >= 10 and m["om"] > 0 and m["debt"] < 60):
        return 0
    bits = SCREENS["品質"]
    if yoy3 is not None and yoy3 > 0:
        bits |= SCREENS["品質＋成長"]
    if pe is not None and 0 < pe <= 20:
        bits |= SCREENS["品質＋價值"]
    return bits


def yoy_avg3(rev, code, day):
    """day 當天已經公布的最近 3 個月營收年增率平均（reliability.revenue_yoy 的結果）；不滿 3 個月為 None"""
    if code not in rev:
        return None
    days, vals = rev[code]
    i = bisect.bisect_right(days, day)
    w = vals[max(0, i - 3):i]
    return sum(w) / 3 if len(w) == 3 else None


def is_month_start(day, prev_day):
    """day 是當月第一個交易日（prev_day 是前一個交易日，None 也算）"""
    return prev_day is None or prev_day[:7] != day[:7]

