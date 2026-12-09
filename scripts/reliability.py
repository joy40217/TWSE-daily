"""訊號長期可靠度：用 data/ 全部歷史回測 signals.py 的每個訊號，並跟「每天隨便挑一檔」的基準比較

只讀 data/ 的 CSV、不連網、只用標準函式庫。訊號直接呼叫 signals.snapshot／signals.signals，跟每天的訊號矩陣同一套規則。
一年一段分開載入（往前多載 LOOKBACK 個交易日算均線、60 日高低，往後多載 10 天算報酬），可以用好幾個程序同時跑。

用法：
    python scripts/reliability.py --from 2015-01-01 --to auto --workers 2 --out out/

    --from     回測從哪天開始（預設 data/taiex/ 第一天；前 60 個交易日還沒有 60 日高低，訊號較少）
    --to       auto（最新交易日）或 YYYY-MM-DD
    --workers  同時跑幾年（預設 2；每個程序約需 1～2 GB 記憶體）
    --min-n    逐年統計時，筆數少於這個數字的年份不算進「幾年有優勢」（預設 30）
    --fee、--tax  買進角度的手續費（買、賣各一次，%）與證交稅（%），預設 0.1425、0.3
    --out      輸出資料夾（預設 out/）

對象：上市櫃普通股（4 位數、不是 0 開頭的代號；不含 ETF、ETN、受益憑證、TDR）。
命中：偏多訊號 h 個交易日後跑贏所屬大盤（上市比加權指數、上櫃比櫃買指數）算命中，偏空訊號跑輸算命中。
基準：同一段期間、同一批股票「每一天每一檔」的同樣統計；優勢＝命中率 − 基準命中率（百分點）。
盤勢：訊號當天所屬大盤收盤在 60 日均線（季線）之上為 up、之下為 down。
買進角度：訊號出現後的下一個交易日開盤買進、持有 h 個交易日（買進當天算第 1 天）收盤賣出的絕對報酬，
扣掉手續費（買賣各 --fee，預設 0.1425%）與證交稅（--tax，預設 0.3%），用還原權息價（配息算在報酬裡）；
不考慮漲停買不到、成交量不夠等狀況。

輸出 reliability_<結束日>.json／.md 與 reliability_latest.json／.md，stdout 印一行摘要；結束代碼 0 完成、1 錯誤。
"""
import argparse
import bisect
import datetime as dt
import json
import re
import statistics
import sys
import time
import traceback
from array import array
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import signals as S  # noqa: E402
import technical as T  # noqa: E402

LOOKBACK = S.WINDOW   # 每段往前多載的交易日，跟每天跑 signals.py 一樣（很少交易的股票 60 個交易日可能跨很久）
REGIME_MA = 60
COMMON = re.compile(r"[1-9]\d{3}")
HZ = S.HORIZONS
SHZ = (5, 10, 20, 60)    # 策略（條件組合）的持有天數
FEE, TAX = 0.1425, 0.3   # 手續費（買、賣各收一次）、證交稅（賣出時），單位 %
MIN_LOTS = 500           # 策略只看前 20 日平均成交量至少這麼多張的股票（太冷門的回測價格實際上不一定買得到）
SPLIT = "2023"           # 這一年以前是訓練期（找條件用），這一年起是驗證期（沒參與挑選，用來確認）


def lv(sig, key):
    return sig[key][0] if key in sig else 0


def tk(f, key, default=0):
    """技術指標條件（technical.entry_feats；沒有資料時為 default）"""
    v = f["t"].get(key)
    return default if v is None else v


# 策略：(名稱, 收盤前就知道（只用價格、量、已公布的月營收，可以當天收盤買）, 條件)；
# f 是 {'sig': 訊號 {key: (等級, 文字)}, 'first': {key: 是否新出現}, 'down_days': 連跌天數, 'yoy': 最新已公布的月營收年增率,
#        'vol_ratio': 量比（當天量 ÷ 前 20 日均量）, 't': 技術指標條件（technical.entry_feats）}
STRATEGIES = (
    ("新高●", True, lambda f: lv(f["sig"], "high60") == 2),
    ("新高●（第一次）", True, lambda f: lv(f["sig"], "high60") == 2 and f["first"].get("high60", False)),
    ("法人連買●", False, lambda f: lv(f["sig"], "inst_buy") == 2),
    ("法人買價跌●", False, lambda f: lv(f["sig"], "buy_price_down") == 2),
    ("新低●", True, lambda f: lv(f["sig"], "low60") == 2),
    ("爆量跌●", True, lambda f: lv(f["sig"], "vol_down") == 2),
    ("連跌≥5天", True, lambda f: f["down_days"] >= 5),
    ("新高●＋法人連買", False, lambda f: lv(f["sig"], "high60") == 2 and lv(f["sig"], "inst_buy") >= 1),
    ("新高●＋法人連買●", False, lambda f: lv(f["sig"], "high60") == 2 and lv(f["sig"], "inst_buy") == 2),
    ("新高●、沒有爆量漲", True, lambda f: lv(f["sig"], "high60") == 2 and not lv(f["sig"], "vol_up")),
    ("新高●＋營收年增>0", True, lambda f: lv(f["sig"], "high60") == 2 and (f["yoy"] or 0) > 0),
    ("新高●＋營收年增≥20%", True, lambda f: lv(f["sig"], "high60") == 2 and (f["yoy"] or 0) >= 20),
    ("新高●＋法人連買＋營收年增>0", False,
     lambda f: lv(f["sig"], "high60") == 2 and lv(f["sig"], "inst_buy") >= 1 and (f["yoy"] or 0) > 0),
    ("新低●＋爆量跌", True, lambda f: lv(f["sig"], "low60") == 2 and lv(f["sig"], "vol_down") == 2),
    ("新低●＋連跌≥5天＋爆量跌", True,
     lambda f: lv(f["sig"], "low60") == 2 and f["down_days"] >= 5 and lv(f["sig"], "vol_down") == 2),
    # 技術指標（都是收盤前就知道的條件）
    ("連 3 紅K", True, lambda f: tk(f, "red_run") == 3),
    ("連 3 黑K後紅K", True, lambda f: tk(f, "prev_black_run") >= 3 and tk(f, "red_run") == 1),
    ("突破月線", True, lambda f: tk(f, "cross_ma20")),
    ("突破季線", True, lambda f: tk(f, "cross_ma60")),
    ("回測月線（月線向上）", True, lambda f: tk(f, "touch_ma20") and tk(f, "ma20_rising")),
    ("回測月線＋站上季線", True, lambda f: tk(f, "touch_ma20") and tk(f, "ma20_rising") and tk(f, "above_ma60")),
    ("黃金交叉 5/20", True, lambda f: tk(f, "gc_5_20")),
    ("黃金交叉 5/20＋營收年增>0", True, lambda f: tk(f, "gc_5_20") and (f["yoy"] or 0) > 0),
    ("黃金交叉 20/60", True, lambda f: tk(f, "gc_20_60")),
    ("均線多頭排列（第一天）", True, lambda f: tk(f, "align_first")),
    ("KD 低檔黃金交叉", True, lambda f: tk(f, "kd_gc") and tk(f, "k", 100) < 30),
    ("KD 低檔黃金交叉＋站上季線", True, lambda f: tk(f, "kd_gc") and tk(f, "k", 100) < 30 and tk(f, "above_ma60")),
    ("MACD 柱翻正", True, lambda f: tk(f, "macd_up")),
    ("RSI 回升到 30 以上", True, lambda f: tk(f, "rsi_up30")),
    ("突破 20 日高點", True, lambda f: tk(f, "break_hi20")),
    ("突破 20 日高點＋量比≥1.5", True, lambda f: tk(f, "break_hi20") and (f["vol_ratio"] or 0) >= 1.5),
    ("突破布林上軌", True, lambda f: tk(f, "boll_up")),
    ("跌破布林下軌", True, lambda f: tk(f, "boll_dn")),
)
PRICE_ONLY = {name: price for name, price, _ in STRATEGIES}


def is_common(code):
    return bool(COMMON.fullmatch(code))


# ---------------------------------------------------------------- 一段期間的事件

def regimes(days, index):
    """{市場: {日期: 'up'／'down'}}：大盤收盤在 60 日均線之上或之下（不滿 60 天不判斷）"""
    out = {}
    for market in S.INDEX_TABLE:
        closes, out[market] = [], {}
        for d in days:
            c = index.get(d, {}).get(market)
            closes.append(c)
            w = closes[-REGIME_MA:]
            if c and len(w) == REGIME_MA and None not in w:
                out[market][d] = "up" if c > sum(w) / REGIME_MA else "down"
    return out


def add_month(month, n):
    y, m = divmod(int(month[:4]) * 12 + int(month[5:7]) - 1 + n, 12)
    return f"{y:04d}-{m + 1:02d}"


def revenue_yoy(store, first_day, last_day):
    """{代號: ([可以用的第一天, ...], [年增率 %, ...])}：月營收規定次月 10 日前公布，M 月的營收從 M+1 月 11 日起才算知道
    （歷史資料是事後補抓的最終版本，少數公司更正過的數字會跟當時看到的不同）"""
    out = {}
    month = add_month(first_day[:7], -3)   # 往前多抓，第一天就有「最新已公布」的月份
    while month <= last_day[:7]:
        avail = add_month(month, 1) + "-11"
        for ds in ("monthly_revenue", "tpex_monthly_revenue"):
            text = store.text(ds, month)
            for code, rows in (S.parse(text, "公司代號") if text else {}).items():
                v = S.num(rows[0].get("營業收入-去年同月增減(%)"))
                if v is not None:
                    days, vals = out.setdefault(code, ([], []))
                    days.append(avail)
                    vals.append(v)
        month = add_month(month, 1)
    return out


def latest_yoy(rev, code, day):
    """day 當天已經公布的最新一個月營收年增率，沒有為 None"""
    if code not in rev:
        return None
    days, vals = rev[code]
    i = bisect.bisect_right(days, day) - 1
    return vals[i] if i >= 0 else None


def chunk_events(store, cal, i0, i1, end_i, keep=is_common, min_lots=MIN_LOTS, paths=frozenset()):
    """cal[i0]～cal[i1] 每一個交易日、每一檔（keep 篩選代號）產生
    (日期, 代號, 盤勢, (1/5/10 日超額報酬或 None), [(訊號, 等級, 是否新出現), ...], (買進角度 1/5/10 日報酬或 None), 策略)；
    策略：前 20 日均量不到 min_lots 張為 None，否則 {'names': 符合的策略, 'open': 隔天開盤買 5/10/20/60 日報酬,
    'close': 當天收盤買 5/10/20/60 日報酬}（未扣成本）；符合 paths 裡任一個策略時再加上
    'path'（price_path 的結果，投資組合回測用）與 'feat'（{'yoy': 月營收年增率, 'ret20': 20 日漲幅 %}）。
    資料只載入 cal[i0 − LOOKBACK]～cal[min(end_i, i1 + 60)]，報酬超出 end_i 的是 None（pending）"""
    a, b = max(0, i0 - LOOKBACK), min(end_i, i1 + max(SHZ))
    days = cal[a:b + 1]
    di = len(days) - 1
    series = S.load_series(store, days, None, days[-1])
    series = {c: s for c, s in series.items() if keep(c)}
    notice, disp = S.load_events_by_day(store, days, None)
    index = {d: S.index_close(store, d) for d in days}
    reg = regimes(days, index)

    def next_day(t):
        i = bisect.bisect_right(days, t)
        if i < len(days):
            return days[i]
        day = dt.date.fromisoformat(t)
        while True:
            day += dt.timedelta(days=1)
            if day.weekday() < 5:
                return day.isoformat()

    def friday(t):
        day = dt.date.fromisoformat(t)
        return (day + dt.timedelta(days=4 - day.weekday())).isoformat()

    ctx = {"notice": notice, "disposition": disp, "ex_dates": S.ex_schedule(store, days[0], days[-1], set(series)),
           "next_day": next_day, "friday": friday}
    rev = revenue_yoy(store, cal[i0], cal[i1])
    for code in sorted(series):
        s = series[code]
        cache, extra = {}, {}

        def sig_at(k):
            if k not in cache:
                if k is not None and k in s.pos:
                    m = S.snapshot(s, k, ctx)
                    cache[k], extra[k] = S.signals(m, ctx), (m["vol_avg20"], m["down_days"], m["vol_ratio"])
                else:
                    cache[k] = {}
            return cache[k]

        for ti in range(i0 - a, i1 - a + 1):
            t = days[ti]
            k = s.at.get(t)
            if k is None or k not in s.pos:
                continue
            xs = tuple((f or {}).get("x") for f in (S.forward(s, k, ti, h, days, di, index) for h in HZ))
            now, before = sig_at(k), sig_at(s.prev_traded(k))
            evs = [(key, level, key not in before or before[key][0] < level) for key, (level, _) in now.items()
                   if key != "earnings"]
            vol20, down_days, vol_ratio = extra[k]
            st = None
            if vol20 is not None and vol20 >= min_lots:
                f = {"sig": now, "first": {key: first for key, _, first in evs}, "down_days": down_days,
                     "yoy": latest_yoy(rev, code, t), "vol_ratio": vol_ratio, "t": T.entry_feats(s, s.pos[k])}
                st = {"names": [name for name, _, cond in STRATEGIES if cond(f)],
                      "open": buy_returns(s, k, days, di, SHZ), "close": close_returns(s, k, ti, days, di, SHZ)}
                if paths and paths.intersection(st["names"]):
                    p = s.pos[k]
                    st["path"] = price_path(s, ti, days, di)
                    st["feat"] = {"yoy": f["yoy"],
                                  "ret20": round((s.ac[p] / s.ac[p - 20] - 1) * 100, 2) if p >= 20 else None}
            yield t, code, reg[s.market[k]].get(t), xs, evs, buy_returns(s, k, days, di), st


# price_path 的旗標
NOT_TRADED, LIMIT_UP, LIMIT_DOWN, LIMIT_UP_OPEN, BELOW_MA20 = 1, 2, 4, 8, 16


def limit_pct(day):
    """判斷漲跌停用的漲跌幅門檻 %：2015-06-01 起漲跌幅限制 10%、以前 7%；跳動單位會讓實際漲停略低於上限，所以放寬 0.5"""
    return 9.5 if day >= "2015-06-01" else 6.5


def day_ratio(s, q, prev):
    """第 q 列收盤相對前一個有收盤的列（prev）的倍數。
    還原價只能在前後兩列相鄰時從參考價推導減資、面額變更（分割），而且只認偏離超過 5% 的（見 build_db.ref_events），
    所以前後兩列相鄰（中間沒有「有列但沒成交」的日子）、漲跌價差不是 0 時，改用交易所的參考價（收盤 − 漲跌價差）：
    參考價已經算進除權息、減資、分割。其他情況（冷門股中間有沒成交的日子、歷史資料漲跌價差記成 0）用還原價的比值。
    回傳 (倍數, 參考價或 None)"""
    c, chg = s.c[q], s.chg[q]
    if prev == q - 1 and c and chg and c - chg > 0:
        return c / (c - chg), c - chg
    if prev is not None and s.adj[prev]:
        return s.adj[q] / s.adj[prev], None
    return 1.0, None


def price_path(s, ti, days, di, n=None):
    """從 days[ti]（第 0 天）起每個交易日的 (收盤, 開盤, 旗標)，最多到第 n 天（預設 60）或資料最後一天。
    價格從第 0 天的還原收盤起，用參考價逐日串接（配息、分割、減資都不會變成假的漲跌）；
    停牌的日子收盤沿用前一天、開盤為 0、旗標 NOT_TRADED；漲停收盤 LIMIT_UP、跌停收盤 LIMIT_DOWN、
    開盤就漲停 LIMIT_UP_OPEN、收盤低於 20 日均線 BELOW_MA20（均線用還原價）。
    其他出場旗標見 technical.exit_flags。回傳 (array('f') 收盤, array('f') 開盤, array('I') 旗標)"""
    n = max(SHZ) if n is None else n
    m = T.tech(s)["ma20"]
    closes, opens, flags = array("f"), array("f"), array("I")
    last, prev = None, None
    for j in range(n + 1):
        if ti + j > di:
            break
        day = days[ti + j]
        q = s.at.get(day)
        if q is None or s.adj[q] is None:
            closes.append(last or 0.0)
            opens.append(0.0)
            flags.append(NOT_TRADED)
            continue
        f, lim = 0, limit_pct(day)
        if last is None:
            c, ref = s.adj[q], None
        else:
            ratio, ref = day_ratio(s, q, prev)
            c = last * ratio
        pct = s.pct[q]
        if pct is not None and pct >= lim:
            f |= LIMIT_UP
        if pct is not None and pct <= -lim:
            f |= LIMIT_DOWN
        o = 0.0
        if s.o[q] and s.c[q]:
            o = s.o[q] * c / s.c[q]
            ref = ref or (s.c[q] - s.chg[q] if s.chg[q] is not None else None)
            if ref and (s.o[q] / ref - 1) * 100 >= lim:
                f |= LIMIT_UP_OPEN
        p = s.pos[q]
        if m[p] is not None and s.ac[p] < m[p]:
            f |= BELOW_MA20
        f |= T.exit_flags(s, p)
        closes.append(c)
        opens.append(o)
        flags.append(f)
        last, prev = c, q
    return closes, opens, flags


def close_returns(s, k, ti, days, di, hz):
    """第 k 天（days[ti]）收盤買進、h 個交易日後收盤賣出的報酬 %（還原權息、未扣成本）；停牌往後找，超出範圍為 None"""
    out = []
    for h in hz:
        if ti + h > di:
            out.append(None)
            continue
        q = bisect.bisect_left(s.d, days[ti + h])
        while q < len(s.d) and s.adj[q] is None:
            q += 1
        out.append(None if q >= len(s.d) else round((s.adj[q] / s.adj[k] - 1) * 100, 4))
    return tuple(out)


def buy_returns(s, k, days, di, hz=HZ):
    """第 k 天收盤看到訊號，下一個有交易的日子開盤買進、持有 h 個交易日（買進當天算第 1 天）收盤賣出的報酬 %
    （還原權息、未扣成本）；賣出日停牌就往後找下一個有收盤價的日子，超出資料範圍為 None"""
    p = s.pos[k] + 1
    if p >= len(s.traded):
        return (None,) * len(hz)
    e = s.traded[p]
    if not s.o[e] or not s.c[e]:
        return (None,) * len(hz)
    entry = s.o[e] * s.adj[e] / s.c[e]   # 開盤價換算成還原價（同一天的還原因子）
    ei = bisect.bisect_left(days, s.d[e])
    out = []
    for h in hz:
        if ei + h - 1 > di:
            out.append(None)
            continue
        q = bisect.bisect_left(s.d, days[ei + h - 1])
        while q < len(s.d) and s.adj[q] is None:
            q += 1
        out.append(None if q >= len(s.d) else round((s.adj[q] / entry - 1) * 100, 4))
    return tuple(out)


# ---------------------------------------------------------------- 累計

class Bucket:
    """一組事件在三個天期的超額報酬、買進角度的報酬（未扣成本；float32 陣列，省記憶體）與 pending 數"""

    def __init__(self):
        self.x = [array("f") for _ in HZ]
        self.b = [array("f") for _ in HZ]
        self.pending = [0] * len(HZ)

    def add(self, xs, buys):
        for i, x in enumerate(xs):
            if x is None:
                self.pending[i] += 1
            else:
                self.x[i].append(x)
        for i, x in enumerate(buys):
            if x is not None:
                self.b[i].append(x)


class StratBucket:
    """策略：隔天開盤買（o）、當天收盤買（c）在 5/10/20/60 日的報酬（未扣成本）與 pending 數"""

    def __init__(self):
        self.o = [array("f") for _ in SHZ]
        self.c = [array("f") for _ in SHZ]
        self.pending = [0] * len(SHZ)

    def add(self, st):
        for i, (o, c) in enumerate(zip(st["open"], st["close"])):
            if o is not None:
                self.o[i].append(o)
            if c is not None:
                self.c[i].append(c)
            if o is None and c is None:
                self.pending[i] += 1


def aggregate(rows):
    """chunk_events 的結果 -> ({(種類, 鍵, 等級, 是否新出現, 盤勢): Bucket}, 出現過的代號)；
    種類 base＝每天每檔（基準）、sig＝單一訊號、dir＝同一天同一檔同方向合併成一筆（任一個新出現就算新出現）、
    sbase＝成交量夠的每天每檔（策略的基準）、strat＝策略（鍵是策略名稱）"""
    out, codes = {}, set()

    def put(key, xs):
        b = out.get(key)
        if b is None:
            b = out[key] = Bucket()
        b.add(xs, buys)

    def put_st(key):
        b = out.get(key)
        if b is None:
            b = out[key] = StratBucket()
        b.add(st)

    for _, code, reg, xs, evs, buys, st in rows:
        codes.add(code)
        if st is not None:
            put_st(("sbase", None, None, False, reg))
            for name in st["names"]:
                put_st(("strat", name, None, False, reg))
        put(("base", None, None, False, reg), xs)
        dirs = {}
        for key, level, first in evs:
            put(("sig", key, level, first, reg), xs)
            d = S.DIRECTION[key]
            if d in ("bull", "bear"):
                dirs[d] = dirs.get(d, False) or first
        for d, first in dirs.items():
            put(("dir", d, None, first, reg), xs)
    return out, codes


def run_year(job):
    """子程序：一年的事件累計（job＝(資料夾, 交易日曆, 起, 迄, 最後一天, 年, 策略的成交量門檻)）"""
    root, cal, i0, i1, end_i, year, min_lots = job
    t0 = time.perf_counter()
    buckets, codes = aggregate(chunk_events(S.Store(Path(root)), cal, i0, i1, end_i, min_lots=min_lots))
    return year, buckets, codes, time.perf_counter() - t0


# ---------------------------------------------------------------- 統計

def merge(buckets):
    xs, bs = [array("f") for _ in HZ], [array("f") for _ in HZ]
    pending = [0] * len(HZ)
    for b in buckets:
        for i in range(len(HZ)):
            xs[i].extend(b.x[i])
            bs[i].extend(b.b[i])
            pending[i] += b.pending[i]
    return xs, bs, pending


def net(gross, fee=FEE, tax=TAX):
    """未扣成本的報酬 % -> 扣掉買賣手續費、證交稅後的報酬 %"""
    return ((1 + gross / 100) * (1 - (fee + tax) / 100) / (1 + fee / 100) - 1) * 100


def buy_stats(v, cost):
    """買進角度：賺錢機率（扣成本後 > 0）、平均、中位數（%）"""
    if not v:
        return {"n": 0, "win_rate": None, "mean": None, "median": None}
    r = [net(x, *cost) for x in v]
    return {"n": len(r), "win_rate": round(sum(1 for x in r if x > 0) / len(r) * 100, 1),
            "mean": round(statistics.fmean(r), 2), "median": round(statistics.median(r), 2)}


def cell(buckets, direction, base=None, cost=(FEE, TAX)):
    """{天期: {n, pending, hit_rate, base_hit_rate, edge, mean_x, base_mean_x, mean_vs_base, median_x, buy}}；
    base 是同一段範圍的基準（base_cell 的結果），有給才算優勢；buy 是買進角度（扣成本後）"""
    xs, bs, pending = merge(buckets)
    out = {}
    for i, h in enumerate(HZ):
        v = xs[i]
        c = {"n": len(v), "pending": pending[i]}
        if direction in ("bull", "bear") and v:
            sign = 1 if direction == "bull" else -1
            c["hit_rate"] = round(sum(1 for x in v if x * sign > 0) / len(v) * 100, 1)
        c["mean_x"] = round(statistics.fmean(v), 2) if v else None
        c["median_x"] = round(statistics.median(v), 2) if v else None
        if base is not None:
            bc = base[f"{h}d"]
            if "hit_rate" in c:
                c["base_hit_rate"] = bc["up_rate"] if direction == "bull" else bc["down_rate"]
                c["edge"] = round(c["hit_rate"] - c["base_hit_rate"], 1)
            if c["mean_x"] is not None and bc["mean_x"] is not None:
                c["base_mean_x"] = bc["mean_x"]
                c["mean_vs_base"] = round(c["mean_x"] - bc["mean_x"], 2)
        c["buy"] = buy_stats(bs[i], cost)
        if base is not None and c["buy"]["n"] and base[f"{h}d"]["buy"]["n"]:
            bb = base[f"{h}d"]["buy"]
            c["buy"]["base_win_rate"], c["buy"]["base_mean"] = bb["win_rate"], bb["mean"]
            c["buy"]["win_edge"] = round(c["buy"]["win_rate"] - bb["win_rate"], 1)
            c["buy"]["mean_vs_base"] = round(c["buy"]["mean"] - bb["mean"], 2)
        out[f"{h}d"] = c
    return out


def base_cell(buckets, cost=(FEE, TAX)):
    """基準：每天每檔的超額報酬分布（up_rate＝跑贏大盤的比例、down_rate＝跑輸的比例）；buy＝每天每檔都隔天開盤買"""
    xs, bs, pending = merge(buckets)
    out = {}
    for i, h in enumerate(HZ):
        v = xs[i]
        out[f"{h}d"] = {"n": len(v), "pending": pending[i],
                        "up_rate": round(sum(1 for x in v if x > 0) / len(v) * 100, 1) if v else None,
                        "down_rate": round(sum(1 for x in v if x < 0) / len(v) * 100, 1) if v else None,
                        "mean_x": round(statistics.fmean(v), 2) if v else None,
                        "median_x": round(statistics.median(v), 2) if v else None,
                        "buy": buy_stats(bs[i], cost)}
    return out


def report(by_year, min_n, cost=(FEE, TAX), split=SPLIT):
    """by_year：{年: {(種類, 鍵, 等級, 新出現, 盤勢): Bucket}} -> 統計結果（JSON 用）"""
    years = sorted(by_year)
    regs = ("up", "down")

    def pick(kind, key=None, level=None, first=None, year=None, reg=None):
        return [b for y in years if year in (None, y) for (k, kk, lv, f, r), b in by_year[y].items()
                if k == kind and (key is None or kk == key) and (level is None or lv == level)
                and (first is None or f == first) and (reg is None or r == reg)]

    base = {"all": base_cell(pick("base"), cost),
            "by_year": {y: base_cell(pick("base", year=y), cost) for y in years},
            "by_regime": {r: base_cell(pick("base", reg=r), cost) for r in regs}}

    def full(kind, key, level, direction):
        out = {"all": cell(pick(kind, key, level), direction, base["all"], cost),
               "first": cell(pick(kind, key, level, first=True), direction, base["all"], cost),
               "by_year": {y: cell(pick(kind, key, level, year=y), direction, base["by_year"][y], cost) for y in years},
               "by_regime": {r: cell(pick(kind, key, level, reg=r), direction, base["by_regime"][r], cost)
                             for r in regs}}
        if direction in ("bull", "bear"):
            out["consistency"] = {}
            for h in HZ:
                edges = [c[f"{h}d"]["edge"] for c in out["by_year"].values()
                         if c[f"{h}d"]["n"] >= min_n and "edge" in c[f"{h}d"]]
                out["consistency"][f"{h}d"] = {"years": len(edges), "positive": sum(1 for e in edges if e > 0)}
                wins = [c[f"{h}d"]["buy"]["win_edge"] for c in out["by_year"].values()
                        if c[f"{h}d"]["buy"]["n"] >= min_n and "win_edge" in c[f"{h}d"]["buy"]]
                out["consistency"][f"{h}d"]["buy"] = {"years": len(wins), "positive": sum(1 for e in wins if e > 0)}
        return out

    sigs = []
    for key, title, direction in S.COLUMNS:
        for level in (2, 1):
            if pick("sig", key, level):
                sigs.append({"key": key, "title": title, "level": "●" if level == 2 else "○", "direction": direction,
                             **full("sig", key, level, direction)})
    dirs = {d: full("dir", d, None, d) for d in ("bull", "bear")}
    return {"years": years, "baseline": base, "signals": sigs, "by_direction": dirs,
            "strategies": strategies(pick, years, min_n, cost, split)}


def strat_cell(buckets, entry, cost, base=None):
    """策略在 5/10/20/60 日的買進結果（扣成本）；entry＝'o' 隔天開盤買、'c' 當天收盤買；base 有給就跟基準比"""
    out = {}
    for i, h in enumerate(SHZ):
        v = array("f")
        for b in buckets:
            v.extend(getattr(b, entry)[i])
        c = {**buy_stats(v, cost), "pending": sum(b.pending[i] for b in buckets)}
        if base is not None and c["n"] and base[f"{h}d"]["n"]:
            bb = base[f"{h}d"]
            c["base_win_rate"], c["base_mean"] = bb["win_rate"], bb["mean"]
            c["win_edge"] = round(c["win_rate"] - bb["win_rate"], 1)
            c["mean_vs_base"] = round(c["mean"] - bb["mean"], 2)
        out[f"{h}d"] = c
    return out


def strategies(pick, years, min_n, cost, split):
    """策略（成交量夠的股票）：全期、訓練期（split 以前）、驗證期（split 起）、逐年、盤勢；跟同範圍的 sbase 比"""
    train, test = [y for y in years if y < split], [y for y in years if y >= split]
    regs = ("up", "down")

    def grab(kind, name=None, ys=None, reg=None):
        return [b for y in (ys or years) for b in pick(kind, name, year=y, reg=reg)]

    def view(kind, name, entry, base=None):
        def one(ys=None, reg=None, key=None):
            return strat_cell(grab(kind, name, ys, reg), entry, cost, base[key] if base else None)
        out = {"all": one(key="all"),
               "train": one(train, key="train") if train else None,
               "test": one(test, key="test") if test else None,
               "by_year": {y: strat_cell(grab(kind, name, [y]), entry, cost, base["by_year"][y] if base else None)
                           for y in years},
               "by_regime": {r: strat_cell(grab(kind, name, reg=r), entry, cost, base["by_regime"][r] if base else None)
                             for r in regs}}
        if base:
            out["consistency"] = {}
            for h in SHZ:
                cs = [c[f"{h}d"] for c in out["by_year"].values() if c[f"{h}d"]["n"] >= min_n]
                out["consistency"][f"{h}d"] = {"years": len(cs),
                                               "beat_base": sum(1 for c in cs if c.get("mean_vs_base", 0) > 0),
                                               "positive": sum(1 for c in cs if c["mean"] > 0)}
        return out

    base = {e: view("sbase", None, e) for e in ("o", "c")}
    rows = []
    for name, price_only, _ in STRATEGIES:
        rows.append({"name": name, "price_only": price_only,
                     "open": view("strat", name, "o", base["o"]),
                     "close": view("strat", name, "c", base["c"]) if price_only else None})
    return {"horizons": list(SHZ), "split": split, "train_years": train, "test_years": test,
            "baseline": {"open": base["o"], "close": base["c"]}, "rows": rows}


# ---------------------------------------------------------------- 輸出

def fp(v, sign=False):
    if v is None:
        return "—"
    return (f"{v:+.1f}" if sign else f"{v:.1f}").replace("-", "−")


def fp2(v):
    return "—" if v is None else f"{v:+.2f}%".replace("-", "−")


def buy_markdown(res, rated, h):
    """買進角度：隔天開盤買、持有 h 天收盤賣，扣成本後的賺錢機率與報酬"""
    hk = f"{h}d"
    b, cost = res["baseline"]["all"][hk]["buy"], res["cost"]
    rb = {r: res["baseline"]["by_regime"][r][hk]["buy"]["mean"] for r in ("up", "down")}
    lines = ["", f"## 買進角度：訊號隔天開盤買、持有 {h} 個交易日收盤賣（扣成本後）", "",
             f"成本：手續費買賣各 {cost['fee']}%、證交稅 {cost['tax']}%，一趟約 {cost['fee'] * 2 + cost['tax']:.3f}%；"
             "用還原權息價（配息算進報酬）；沒考慮漲停買不到。"
             f"**基準**（每天每檔都隔天開盤買）：賺錢機率 {fp(b['win_rate'])}%、平均 {fp2(b['mean'])}、中位數 {fp2(b['median'])}"
             f"（大盤在季線上時平均 {fp2(rb['up'])}、季線下 {fp2(rb['down'])}）。", "",
             "| 訊號 | 筆數 | 賺錢機率 | 基準 | 差 | 平均報酬 | 比基準 | 中位數 | 10 日平均 | 季線上平均 | 季線下平均 | 機率高於基準的年數 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    rows = [(f"{x['title']} {x['level']}", x) for x in rated]
    rows.sort(key=lambda r: -(r[1]["all"][hk]["buy"]["mean"] or -99))
    rows += [("全部偏多（同一天同一檔合併）", res["by_direction"]["bull"]), ("全部偏空（同一天同一檔合併）", res["by_direction"]["bear"])]
    for name, x in rows:
        c, cs = x["all"][hk]["buy"], x["consistency"][hk]["buy"]
        up, dn = x["by_regime"]["up"][hk]["buy"]["mean"], x["by_regime"]["down"][hk]["buy"]["mean"]
        lines.append(f"| {name} | {c['n']:,} | {fp(c['win_rate'])}% | {fp(c.get('base_win_rate'))}% "
                     f"| {fp(c.get('win_edge'), True)} | {fp2(c['mean'])} | {fp2(c.get('mean_vs_base'))} | {fp2(c['median'])} "
                     f"| {fp2(x['all']['10d']['buy']['mean'])} | {fp2(up)} | {fp2(dn)} | {cs['positive']}/{cs['years']} |")
    lines += ["", "偏空訊號列在這裡是給「如果還是買了」參考：賺錢機率低於基準、平均報酬比基準差，代表訊號方向對。"]
    return lines


def strat_markdown(res):
    """策略：每個持有天數一張表，隔天開盤買、當天收盤買分開"""
    st = res["strategies"]
    lines = ["", f"## 策略：條件組合、持有 {'／'.join(str(h) for h in st['horizons'])} 天（扣成本後）", "",
             f"{res['strategy_rule']}。訓練期 {st['train_years'][0] if st['train_years'] else '—'}～"
             f"{st['train_years'][-1] if st['train_years'] else '—'}、驗證期 {st['test_years'][0] if st['test_years'] else '—'}～"
             f"{st['test_years'][-1] if st['test_years'] else '—'}：條件是看著整段結果想出來的，"
             "驗證期也成立、而且多數年份贏基準的才比較可信。報酬是平均每筆、扣成本後，不是年化。"]
    for entry, word in (("open", "隔天開盤買"), ("close", "當天收盤買（只有收盤前就知道的條件）")):
        for h in st["horizons"]:
            hk = f"{h}d"
            b = st["baseline"][entry]
            lines += ["", f"### {word}、持有 {h} 天", "",
                      "| 策略 | 筆數 | 賺錢機率 | 平均 | 中位數 | 比基準 | 訓練期平均 | 驗證期平均 | 驗證期比基準 | 贏基準的年數 | 正報酬的年數 |",
                      "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]

            def row(name, v, base=False):
                c, tr, te = v["all"][hk], (v["train"] or {}).get(hk, {}), (v["test"] or {}).get(hk, {})
                cs = v.get("consistency", {}).get(hk)
                vs_all = "—" if base else fp2(c.get("mean_vs_base"))
                vs_test = "—" if base else fp2(te.get("mean_vs_base"))
                beat = "—" if base else f"{cs['beat_base']}/{cs['years']}"
                pos = f"{cs['positive']}/{cs['years']}" if cs else "—"
                return (f"| {name} | {c['n']:,} | {fp(c['win_rate'])}% | {fp2(c['mean'])} | {fp2(c['median'])} "
                        f"| {vs_all} | {fp2(tr.get('mean'))} | {fp2(te.get('mean'))} | {vs_test} | {beat} | {pos} |")

            lines.append(row("基準（成交量夠的每天每檔）", b, base=True))
            for r in st["rows"]:
                if r[entry] is not None:
                    lines.append(row(r["name"], r[entry]))
    return lines


def to_markdown(res, h=5):
    hk = f"{h}d"
    b = res["baseline"]["all"][hk]
    lines = [f"# 訊號長期可靠度（{res['range']['from']}～{res['range']['to']}）", "",
             f"對象：{res['universe']}，共 {res['codes']:,} 檔、{res['range']['days']:,} 個交易日。{res['hit_rule']}", "",
             f"**基準**（每天每檔）{h} 日後：跑贏大盤 {fp(b['up_rate'])}%、跑輸 {fp(b['down_rate'])}%，"
             f"平均超額 {fp(b['mean_x'], True)}%、中位數 {fp(b['median_x'], True)}%。"
             "偏多訊號的命中率要高於「跑贏」比例、偏空訊號要高於「跑輸」比例才算有用。", "",
             f"## {h} 日後（依優勢排序）", "",
             "| 訊號 | 筆數 | 命中率 | 基準 | 優勢 | 10 日優勢 | 平均超額 | 中位數 | 有優勢的年數 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    rated = [x for x in res["signals"] if x["direction"] in ("bull", "bear")]
    rated.sort(key=lambda x: (x["direction"] != "bull", -(x["all"][hk].get("edge") or -99)))
    for x in rated:
        c, c10, cs = x["all"][hk], x["all"]["10d"], x["consistency"][hk]
        lines.append(f"| {x['title']} {x['level']} | {c['n']:,} | {fp(c.get('hit_rate'))}% | {fp(c.get('base_hit_rate'))}% "
                     f"| {fp(c.get('edge'), True)} | {fp(c10.get('edge'), True)} | {fp(c['mean_x'], True)}% "
                     f"| {fp(c['median_x'], True)}% | {cs['positive']}/{cs['years']} |")
    for d, word in (("bull", "全部偏多（同一天同一檔合併）"), ("bear", "全部偏空（同一天同一檔合併）")):
        c = res["by_direction"][d]["all"][hk]
        cs = res["by_direction"][d]["consistency"][hk]
        lines.append(f"| {word} | {c['n']:,} | {fp(c.get('hit_rate'))}% | {fp(c.get('base_hit_rate'))}% "
                     f"| {fp(c.get('edge'), True)} | {fp(res['by_direction'][d]['all']['10d'].get('edge'), True)} "
                     f"| {fp(c['mean_x'], True)}% | {fp(c['median_x'], True)}% | {cs['positive']}/{cs['years']} |")

    lines += buy_markdown(res, rated, h)
    if res.get("strategies"):
        lines += strat_markdown(res)

    years = res["years"]
    lines += ["", f"## {h} 日優勢逐年（百分點；筆數少於 {res['min_n']} 的年份留空）", "",
              "| 訊號 | " + " | ".join(years) + " |", "|---|" + "---:|" * len(years)]
    for x in rated:
        cells = []
        for y in years:
            c = x["by_year"][y][hk]
            cells.append(fp(c.get("edge"), True) if c["n"] >= res["min_n"] else "")
        lines.append(f"| {x['title']} {x['level']} | " + " | ".join(cells) + " |")

    lines += ["", f"## {h} 日優勢依盤勢（大盤在季線上／下）", "", "| 訊號 | 季線上 筆數 | 季線上 優勢 | 季線下 筆數 | 季線下 優勢 |",
              "|---|---:|---:|---:|---:|"]
    for x in rated:
        u, dn = x["by_regime"]["up"][hk], x["by_regime"]["down"][hk]
        lines.append(f"| {x['title']} {x['level']} | {u['n']:,} | {fp(u.get('edge'), True)} | {dn['n']:,} "
                     f"| {fp(dn.get('edge'), True)} |")

    ev = [x for x in res["signals"] if x["direction"] == "event"]
    if ev:
        lines += ["", f"## 事件類（沒有方向，只看 {h} 日平均超額與基準的差）", "", "| 訊號 | 筆數 | 平均超額 | 比基準 | 中位數 |",
                  "|---|---:|---:|---:|---:|"]
        for x in ev:
            c = x["all"][hk]
            lines.append(f"| {x['title']} {x['level']} | {c['n']:,} | {fp(c['mean_x'], True)}% "
                         f"| {fp(c.get('mean_vs_base'), True)} | {fp(c['median_x'], True)}% |")
    lines += ["", "同一天很多檔一起出現訊號（例如大盤大跌那天）時彼此不獨立，筆數大不代表結果穩；看「有優勢的年數」比較可靠。"
              "訊號只是客觀條件的統計，不構成投資建議。", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------- 主程式

def main(argv=None):
    t0 = time.perf_counter()
    ap = S.Parser(description=__doc__.split("\n")[0])
    ap.add_argument("--from", dest="start")
    ap.add_argument("--to", default="auto")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--min-n", type=int, default=30)
    ap.add_argument("--fee", type=float, default=FEE)
    ap.add_argument("--tax", type=float, default=TAX)
    ap.add_argument("--min-lots", type=int, default=MIN_LOTS)
    ap.add_argument("--split", default=SPLIT)
    ap.add_argument("--out", default="out")
    ap.add_argument("--data", default=str(S.build_db.DATA_DIR), help=argparse.SUPPRESS)   # 測試用
    args = ap.parse_args(argv)

    store = S.Store(Path(args.data))
    cal = S.calendar(store)
    if not cal:
        raise SystemExit("data/taiex/ 沒有資料，無法決定交易日")
    end = cal[-1] if args.to == "auto" else args.to
    start = args.start or cal[0]
    end_i = bisect.bisect_right(cal, end) - 1
    start_i = bisect.bisect_left(cal, start)
    if end_i < start_i:
        raise SystemExit(f"{start}～{end} 沒有交易日")
    jobs = []
    for year in sorted({d[:4] for d in cal[start_i:end_i + 1]}):
        i0 = max(start_i, bisect.bisect_left(cal, f"{year}-01-01"))
        i1 = min(end_i, bisect.bisect_right(cal, f"{year}-12-31") - 1)
        jobs.append((args.data, cal[:end_i + 1], i0, i1, end_i, year, args.min_lots))

    by_year, codes = {}, set()
    with ProcessPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for year, buckets, year_codes, sec in pool.map(run_year, jobs):
            by_year[year] = buckets
            codes |= year_codes
            print(f"  {year} {sec:.0f}s", file=sys.stderr, flush=True)

    res = report(by_year, args.min_n, (args.fee, args.tax), args.split)
    res = {"generated_at": dt.datetime.now(S.TZ).isoformat(timespec="seconds"),
           "range": {"from": cal[start_i], "to": cal[end_i], "days": end_i - start_i + 1},
           "universe": "上市櫃普通股（4 位數、不是 0 開頭的代號）",
           "codes": len(codes),
           "horizons": list(HZ), "min_n": args.min_n, "cost": {"fee": args.fee, "tax": args.tax},
           "hit_rule": "偏多：h 個交易日後跑贏所屬大盤算命中；偏空：跑輸算命中；優勢＝命中率 − 基準命中率（百分點）",
           "regime_rule": f"訊號當天所屬大盤收盤在 {REGIME_MA} 日均線之上為 up、之下為 down",
           "buy_rule": "訊號隔天（下一個有交易的日子）開盤買進、持有 h 個交易日（買進當天算第 1 天）收盤賣出，"
                       "還原權息、扣買賣手續費與證交稅；win_rate＝扣成本後賺錢的比例",
           "strategy_rule": f"只看前 20 日平均成交量至少 {args.min_lots} 張的股票；open＝隔天開盤買、close＝當天收盤買"
                            "（只有收盤前就知道的條件才算），持有 h 個交易日收盤賣，扣成本；"
                            f"{args.split} 年以前是訓練期、之後是驗證期", **res}
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    text, md_text = json.dumps(res, ensure_ascii=False, indent=1), to_markdown(res)
    for name in (cal[end_i], "latest"):
        (out_dir / f"reliability_{name}.json").write_text(text, encoding="utf-8")
        (out_dir / f"reliability_{name}.md").write_text(md_text, encoding="utf-8")
    b = res["baseline"]["all"]["5d"]
    print(f"{cal[start_i]}～{cal[end_i]} years={len(by_year)} codes={res['codes']} stock_days={b['n'] + b['pending']} "
          f"signals={len(res['signals'])} {time.perf_counter() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:   # noqa: BLE001
        traceback.print_exc()
        sys.exit(1)
