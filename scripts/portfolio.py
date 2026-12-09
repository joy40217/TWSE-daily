"""投資組合回測：把 reliability.py 的策略當成真的操作，模擬固定資金、最多持有 N 檔、每天依規則進出場的資金曲線

只讀 data/ 的 CSV、不連網、只用標準函式庫。進場訊號直接用 reliability.STRATEGIES（跟每天的訊號矩陣同一套規則）。

用法：
    python scripts/portfolio.py --from 2015-01-01 --to auto --workers 2 --out out/

    --from、--to   回測期間（預設 data/taiex/ 第一天～最新交易日）
    --workers      同時跑幾年（預設 2；每個程序約需 1～2 GB 記憶體）
    --fee、--tax   手續費（買、賣各一次，%）與證交稅（%），預設 0.1425、0.3
    --slip         滑價（買、賣各一次，%），預設 0.1
    --min-lots     只買前 20 日平均成交量至少這麼多張的股票（預設 500）
    --split        這一年以前是訓練期、之後是驗證期（預設 2023）
    --slots        最多同時持有幾檔，可以給好幾個（預設 10；例如 5,10,20 會讓變化數變三倍）
    --out          輸出資料夾（預設 out/）

規則：
- 資金分成 N 份，每次買進用「當下總資產 ÷ N」，現金不夠半份就不買；同一檔不重複持有；現金不計利息
- 同一天符合條件的股票比空位多時，依策略的排序（營收年增率高的、20 日漲幅大的或小的）優先
- 當天收盤買：收盤漲停的買不到（跳過、換下一檔）；隔天開盤買：開盤就漲停的買不到、停牌的不買
- 進場條件：reliability.STRATEGIES 裡的訊號與技術指標（突破均線、回測月線、黃金交叉、KD、MACD、RSI、布林通道、
  連續紅黑 K…），每個進場條件配一組出場條件（EXITS），全部組合都跑
- 出場都在收盤：持有滿 H 天（隔天開盤買的買進當天算第 1 天）、收盤跌破買進價 X%（停損）、從持有期間最高收盤
  回落 X%（移動停利）、漲到買進價 + X%（停利）、技術指標（跌破均線、死亡交叉、連續黑 K、KD 死亡交叉、MACD 柱翻負）；
  跌停收盤或停牌賣不掉，隔天再賣
- 大盤濾網：所屬大盤收盤在 60 日均線之下時不開新倉（已有的照規則出場）
- 基本面篩選（fundamentals.py）：只買通過篩選的股票。「品質」＝近四季 ROE ≥ 10%、營業利益率 > 0、負債比 < 60%；
  「品質＋成長」再加最近 3 個月營收年增率平均 > 0；「品質＋價值」再加本益比 0～20。季報從法定期限隔天起才用。
  有篩選的只配幾個較好的出場條件（SCREEN_EXITS），跟沒篩選的同一組合逐一比較
- 選股範圍：全部成交量夠的股票，或只在市值前 150 大、前 50 大裡挑（市值 ≈ 當天股價淨值比 × 已公布最新一季的
  歸屬母公司權益，上市櫃一起排名）。大型股範圍只配沒有基本面篩選的組合，跟全部股票的同一組合逐一比較
- 處置股不買：當天收盤買的，當天在處置期間就不買；隔天開盤買的，隔天在處置期間（當天收盤前已公布）就不買。
  已經持有的照規則出場（處置期間一樣賣得掉）。沒有基本面篩選的組合都分「可買」「不買」兩種跑
- 每月換股：每月第一個交易日收盤，依篩選挑 ROE 最高的 N 檔（沒篩選就是全部夠流動的股票），不在名單裡的賣掉、
  新進名單的買進（已持有的不動、不重新平衡權重）；沒有其他出場條件
- 用還原權息價（配息算在報酬裡）；漲跌停用漲跌幅判斷（10%，2015-06-01 以前 7%）
- 沒考慮：處置股的分盤交易與預收款（可以選處置股不買）、全額交割股、成交量占比（大資金買不到那麼多）、融資或放空

比較基準：0050 買進持有，以及每個選股範圍的等權持有（每月初等權買進範圍內全部成交量夠的股票、不扣成本）。

輸出 portfolio_<結束日>.json／.md 與 portfolio_latest.json／.md，stdout 印一行摘要；結束代碼 0 完成、1 錯誤。
同一份資料上試了很多組變化，挑「全期最好」的一定偏樂觀；報告依訓練期排序，再看它在驗證期的名次。
"""
import argparse
import csv
import bisect
import datetime as dt
import json
import math
import statistics
import sys
import time
import traceback
from array import array
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reliability as R  # noqa: E402
import signals as S  # noqa: E402
import fundamentals as F  # noqa: E402
import technical as T  # noqa: E402
from stock_data import roc_date  # noqa: E402

SLIP = 0.1
BENCH = "0050"

# 出場條件：名稱 -> {'hold': 最多持有天數, 'stop': 停損 %, 'trail': 移動停利 %, 'take': 停利 %, 'mask': 技術指標旗標}
def _exit(hold, stop=None, trail=None, take=None, mask=0):
    return {"hold": hold, "stop": stop, "trail": trail, "take": take, "mask": mask}


EXITS = {
    "持有 5 天": _exit(5), "持有 10 天": _exit(10), "持有 20 天": _exit(20), "持有 60 天": _exit(60),
    "停損 10%": _exit(60, stop=10), "移動停利 15%": _exit(60, trail=15),
    "停利 10%／停損 10%（最多 20 天）": _exit(20, stop=10, take=10),
    "跌破 5 日線（最多 20 天）": _exit(20, mask=T.BELOW_MA5),
    "跌破 10 日線": _exit(60, mask=T.BELOW_MA10), "跌破月線": _exit(60, mask=R.BELOW_MA20),
    "跌破季線": _exit(60, mask=T.BELOW_MA60), "死亡交叉 5/20": _exit(60, mask=T.DEATH_5_20),
    "連 3 黑K": _exit(60, mask=T.BLACK3), "KD 死亡交叉": _exit(60, mask=T.KD_DEATH),
    "KD 死亡交叉（最多 20 天）": _exit(20, mask=T.KD_DEATH), "MACD 柱翻負": _exit(60, mask=T.MACD_DOWN),
    "持有 120 天": _exit(120), "持有 250 天": _exit(250),
    "跌破季線（最多 120 天）": _exit(120, mask=T.BELOW_MA60), "跌破季線（最多 250 天）": _exit(250, mask=T.BELOW_MA60),
    "移動停利 15%（最多 250 天）": _exit(250, trail=15),
}
# 名稱沒寫最多幾天的都是最多 60 天
MOMENTUM_EXITS = ("持有 20 天", "持有 60 天", "停損 10%", "移動停利 15%", "跌破 10 日線", "跌破月線", "跌破季線",
                  "死亡交叉 5/20", "連 3 黑K", "KD 死亡交叉", "MACD 柱翻負",
                  "持有 120 天", "持有 250 天", "跌破季線（最多 120 天）", "跌破季線（最多 250 天）", "移動停利 15%（最多 250 天）")
REVERSAL_EXITS = ("持有 5 天", "持有 10 天", "持有 20 天", "停利 10%／停損 10%（最多 20 天）",
                  "跌破 5 日線（最多 20 天）", "KD 死亡交叉（最多 20 天）")

# (進場條件（reliability.STRATEGIES 的名稱）, 排序依據, 由大到小)
MOMENTUM = (
    ("新高●＋營收年增≥20%", "yoy", True), ("新高●", "ret20", True), ("連 3 紅K", "ret20", True),
    ("突破月線", "ret20", True), ("突破季線", "ret20", True), ("回測月線（月線向上）", "ret20", True),
    ("回測月線＋站上季線", "ret20", True), ("黃金交叉 5/20", "ret20", True), ("黃金交叉 5/20＋營收年增>0", "yoy", True),
    ("黃金交叉 20/60", "ret20", True), ("均線多頭排列（第一天）", "ret20", True), ("MACD 柱翻正", "ret20", True),
    ("突破 20 日高點", "ret20", True), ("突破 20 日高點＋量比≥1.5", "ret20", True), ("突破布林上軌", "ret20", True),
)
REVERSAL = (
    ("新低●＋爆量跌", "ret20", False), ("連跌≥5天", "ret20", False), ("連 3 黑K後紅K", "ret20", False),
    ("KD 低檔黃金交叉", "ret20", False), ("KD 低檔黃金交叉＋站上季線", "ret20", False),
    ("RSI 回升到 30 以上", "ret20", False), ("跌破布林下軌", "ret20", False),
)
GROUPS = (("順勢", MOMENTUM, MOMENTUM_EXITS), ("逆勢（跌深反彈）", REVERSAL, REVERSAL_EXITS))
SLOTS = (10,)
REBAL = "每月換股"
SCREEN_LIST = (("全部", 0),) + tuple(F.SCREENS.items())
SIZE_LIST = (("全部", 0), ("市值前 150 大", 150), ("市值前 50 大", 50))
SCREEN_EXITS = {"順勢": ("持有 60 天", "跌破季線", "停損 10%"), "逆勢（跌深反彈）": ("持有 20 天",)}
# 候選股票：(代號, 盤勢, 符合的條件, 營收年增率, 20 日漲幅, 通過的篩選位元, ROE, 市值名次, 處置旗標)
DISP_TODAY, DISP_NEXT = 1, 2   # 處置旗標：當天在處置期間、下一個交易日在處置期間（當天以前已公布）
DISP_LIST = (("可買", False), ("不買", True))
RANK_KEY = {"yoy": 3, "ret20": 4, "roe": 6}
RANK_WORD = {("yoy", True): "營收年增率高的優先", ("ret20", True): "20 日漲幅大的優先", ("ret20", False): "20 日跌幅大的優先",
             ("roe", True): "ROE 高的優先"}
NO_EXIT = _exit(10 ** 9)
IDLE_EXIT = 20   # 連續這麼多個交易日沒有成交（長期停牌、下市），就以最後收盤價出場，不然會永遠佔一個名額
# 出場原因（trades 的第 6 欄）
EXIT_REASON = {"hold": "持有滿 {hold} 天", "stop": "停損 {stop}%", "trail": "從最高收盤回落 {trail}%",
               "take": "停利 {take}%", "mask": "技術指標出場", "rebal": "每月換股剔除", "idle": f"停牌 {IDLE_EXIT} 天"}
EW_LABEL = "等權持有"


# ---------------------------------------------------------------- 候選股票

def run_year(job):
    """子程序：一年的
    - 候選股票：符合任一進場條件（或是月初，給每月換股用）、成交量夠的 (日期, 代號, 盤勢, 符合的條件, 營收年增率, 20 日漲幅,
      通過的篩選位元, ROE, 市值名次（fundamentals.size_ranks；沒有為 None）, 處置旗標（DISP_TODAY／DISP_NEXT）)
    - 每檔每天的價格：{代號: (收盤倍數, 開盤 ÷ 收盤, 旗標)}（reliability.price_rows，只含這一年的交易日）"""
    root, cal, i0, i1, end_i, min_lots = job
    t0 = time.perf_counter()
    out, prices = candidates(S.Store(Path(root)), cal, i0, i1, end_i, min_lots)
    return cal[i0], out, prices, time.perf_counter() - t0


def candidates(store, cal, i0, i1, end_i, min_lots, on_series=None):
    """cal[i0]～cal[i1] 的 (候選股票, 每檔每天的價格)（見 run_year）；on_series(代號, s) 每檔呼叫一次（策略選股用來取原始價格）"""
    names = frozenset(e[0] for _, entries, _ in GROUPS for e in entries)
    fund = F.load(store, int(cal[i0][:4]), int(cal[i1][:4]))
    prices, revs, vals, sizes = {}, [None], {}, {}

    def grab(code, s, days, lo, hi, rev):
        prices[code] = R.price_rows(s, days, lo, hi)
        revs[0] = rev
        if on_series:
            on_series(code, s)

    month_start = {cal[i] for i in range(i0, i1 + 1) if F.is_month_start(cal[i], cal[i - 1] if i else None)}
    disp = disposition_periods(store, cal[max(0, i0 - 40):min(len(cal), i1 + 3)])
    nxt = {cal[i]: cal[i + 1] if i + 1 < len(cal) else None for i in range(i0, i1 + 1)}
    out = []
    for t, code, reg, _, _, _, st in R.chunk_events(store, cal, i0, i1, end_i, min_lots=min_lots, feat=True,
                                                    on_series=grab):
        if st is None:
            continue
        hit = tuple(n for n in st["names"] if n in names) + ((REBAL,) if t in month_start else ())
        if not hit:
            continue
        if t not in vals:
            vals[t] = F.valuation(store, t)
            sizes[t] = F.size_ranks(fund, vals[t], t, R.is_common)
        m = F.latest(fund, code, t)
        bits = F.screen_bits(m, F.yoy_avg3(revs[0], code, t), vals[t].get(code, (None,))[0])
        out.append((t, code, reg, hit, st["feat"]["yoy"], st["feat"]["ret20"], bits, m["roe"] if m else None,
                    sizes[t].get(code), disp_flags(disp.get(code, ()), t, nxt[t])))
    return out, prices


def load_candidates(root, cal, start_i, end_i, min_lots, workers=2, log=True):
    """cal[start_i]～cal[end_i] 一年一段（workers 個程序同時跑）產生候選股票與價格，接成整段
    -> ({日期: [候選股票, ...]}, {代號: (收盤倍數, 開盤 ÷ 收盤, 旗標)，每個都跟 cal[start_i:end_i + 1] 一樣長})"""
    jobs = []
    for year in sorted({d[:4] for d in cal[start_i:end_i + 1]}):
        i0 = max(start_i, bisect.bisect_left(cal, f"{year}-01-01"))
        i1 = min(end_i, bisect.bisect_right(cal, f"{year}-12-31") - 1)
        jobs.append((str(root), cal[:end_i + 1], i0, i1, end_i, min_lots))
    days = cal[start_i:end_i + 1]
    n = len(days)
    cands, prices = {}, {}

    def merge(results):
        for first_day, rows, pr, sec in results:
            for t, *c in rows:
                cands.setdefault(t, []).append(tuple(c))
            off = days.index(first_day)
            for code, (r, o, f) in pr.items():
                if code not in prices:
                    prices[code] = (array("f", [1.0]) * n, array("f", [0.0]) * n, array("H", [R.NOT_TRADED]) * n)
                full = prices[code]
                full[0][off:off + len(r)], full[1][off:off + len(o)], full[2][off:off + len(f)] = r, o, f
            if log:
                print(f"  {first_day[:4]} {len(rows):,} 筆 {sec:.0f}s", file=sys.stderr, flush=True)

    if workers <= 1 or len(jobs) == 1:
        merge(map(run_year, jobs))
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            merge(pool.map(run_year, jobs))
    return cands, prices


def disposition_periods(store, days):
    """{代號: {(公布日, 起, 迄), ...}}：days 這些日子的處置股清單（上市、上櫃；每天的檔案列出當時還有效的處置）"""
    out = {}
    for d in days:
        for ds in ("disposition", "tpex_disposition"):
            text = store.text(ds, d)
            if not text:
                continue
            for r in csv.DictReader(text.splitlines()):
                try:
                    start, end = (roc_date(x) for x in r["處置起迄時間"].split("～"))
                    pub = roc_date(r["公布日期"])
                except (KeyError, ValueError, AttributeError):
                    continue
                out.setdefault((r.get("證券代號") or "").strip(), set()).add((pub, start, end))
    return out


def disp_flags(periods, t, nxt):
    """t 收盤時已經公布的處置：t 在處置期間 -> DISP_TODAY；下一個交易日 nxt 在處置期間 -> DISP_NEXT"""
    f = 0
    for pub, start, end in periods:
        if pub <= t and start <= t <= end:
            f |= DISP_TODAY
        if nxt and pub <= t and start <= nxt <= end:
            f |= DISP_NEXT
    return f


def ranked(cands, name, key, desc):
    """{日期: 符合 name 的候選股票，依 key 排序（沒有值的排最後，同分依代號）}"""
    ki = RANK_KEY[key]
    out = {}
    for d, lst in cands.items():
        hit = [c for c in lst if name in c[2]]
        if hit:
            has = sorted((c for c in hit if c[ki] is not None), key=lambda c: (-c[ki] if desc else c[ki], c[0]))
            out[d] = has + sorted((c for c in hit if c[ki] is None), key=lambda c: c[0])
    return out


def benchmark(store, days):
    """BENCH（0050）買進持有的資金曲線：用參考價逐日串接（配息、分割都算對；停牌沿用前一天），沒有資料的日子為 1"""
    s = S.load_series(store, days, [BENCH], days[-1]).get(BENCH)
    if s is None:
        return None
    eq, cur, prev = [], None, None
    for d in days:
        k = s.at.get(d)
        if k is not None and s.adj[k] is not None:
            cur = 1.0 if cur is None else cur * R.day_ratio(s, k, prev)[0]
            prev = k
        eq.append(cur or 1.0)
    return eq


def in_size(c, size):
    return not size or (c[7] is not None and c[7] <= size)


def equal_weight(days, cands, prices, size=0):
    """等權持有的資金曲線：每月第一個交易日收盤，等權買進當天所有成交量夠的股票（候選股票裡有 REBAL 的；size 有給就只買
    市值前 size 大），持有到下個月第一個交易日再重新分配；不扣成本。第一個月初之前為 1"""
    starts = [i for i, d in enumerate(days) if any(REBAL in c[2] for c in cands.get(d, ()))]
    eq, cur = [1.0] * len(days), 1.0
    for a, b in zip(starts, starts[1:] + [len(days) - 1]):
        codes = list(dict.fromkeys(c[0] for c in cands[days[a]]
                                   if REBAL in c[2] and c[0] in prices and in_size(c, size)))
        lv = [1.0] * len(codes)
        for k in range(a + 1, b + 1):
            for n, code in enumerate(codes):
                lv[n] *= prices[code][0][k]
            eq[k] = cur * (sum(lv) / len(lv) if lv else 1.0)
        cur = eq[b]
    return eq


def bench_stats(days, eq, train, test):
    return {"all": metrics(days, eq), "train": metrics(days, eq, train) if train else None,
            "test": metrics(days, eq, test) if test else None, "yearly": yearly(days, eq)}


# ---------------------------------------------------------------- 模擬

class Position:
    __slots__ = ("code", "si", "ej", "units", "cost", "entry", "px", "level", "last", "peak", "idle")

    def __init__(self, code, si, ej, units, cost, entry, px, level, last):
        self.code, self.si, self.ej = code, si, ej   # si：訊號那天在 days 的位置；ej：買進那天是第幾天（0 或 1）
        self.units, self.cost, self.entry = units, cost, entry
        self.px, self.level, self.last = px, level, last   # 買進價、最新收盤價（以訊號當天收盤為 1）、更新到哪一天
        self.peak = max(px, level)                          # 持有期間最高收盤（移動停利用）
        self.idle = 0                                       # 連續幾個交易日沒有成交


def simulate(days, cands, prices, plan, cost=(R.FEE, R.TAX), slip=SLIP):
    """days：交易日；cands：{日期: [候選股票, ...]}，已依優先順序排好（ranked）；
    prices：{代號: (收盤倍數, 開盤 ÷ 收盤, 旗標)}，每個都跟 days 一樣長；
    plan：{'name', 'entry': 'close'／'open', 'slots', 'filter', 'screen_bit', 'size'（市值前幾大，0＝不限）,
           'no_disp'（處置股不買）, 'rebalance',
           'hold', 'stop', 'trail', 'take'（% 或 None）, 'mask'}
    -> {'equity': 每天收盤的總資產（起始 1）, 'exposure': 每天持股市值比例,
        'trades': [(代號, 買進日, 賣出日, 報酬 %, 天數, 出場原因（EXIT_REASON 的鍵）)],
        最後一天收盤後的狀態（策略選股用）：'positions': {代號: Position}, 'cash', 'pending': 隔天開盤要買的候選名單,
        'unsold': 最後一天該賣但跌停或停牌賣不掉的代號}"""
    fee, tax, sl = cost[0] / 100, cost[1] / 100, slip / 100
    entry_j = 0 if plan["entry"] == "close" else 1
    blocked = R.LIMIT_UP if plan["entry"] == "close" else R.LIMIT_UP_OPEN | R.NOT_TRADED
    hold, stop, trail, take = (plan.get(k) for k in ("hold", "stop", "trail", "take"))
    mask = plan.get("mask") or 0
    name, flt, slots = plan["name"], plan["filter"], plan["slots"]
    bit, rebal, size = plan.get("screen_bit") or 0, plan.get("rebalance", False), plan.get("size") or 0
    dbit = (DISP_TODAY if entry_j == 0 else DISP_NEXT) if plan.get("no_disp") else 0
    cash, pos, equity, exposure, trades = 1.0, {}, [], [], []
    pending, prev_eq, unsold = [], 1.0, set()

    def ok_cand(c):
        return (name in c[2] and (not flt or c[1] == "up") and (not bit or c[5] & bit) and in_size(c, size)
                and c[0] in prices)

    def buy(lst, si, ref, i):
        """lst 依序買進到滿 slots 檔；si：訊號那天、i：買進那天"""
        nonlocal cash
        target = ref / slots
        for c in lst:
            if len(pos) >= slots:
                break
            code = c[0]
            if code in pos or not ok_cand(c) or c[8] & dbit:
                continue
            ratio, ofrac, flags = prices[code]
            if flags[i] & blocked:
                continue
            if entry_j == 0:
                px = level = 1.0
            else:
                if ofrac[i] <= 0:
                    continue
                px, level = ratio[i] * ofrac[i], ratio[i]
            amt = min(target, cash)
            if amt < target / 2:
                break
            units = amt / (px * (1 + sl) * (1 + fee))
            cash -= amt
            pos[code] = Position(code, si, entry_j, units, amt, days[i], px, level, i)

    def sell(code, p, i, d, why):
        nonlocal cash
        got = p.units * p.level * (1 - sl) * (1 - fee - tax)
        cash += got
        trades.append((code, p.entry, d, round((got / p.cost - 1) * 100, 3), i - p.si, why))
        del pos[code]

    for i, d in enumerate(days):
        if pending:   # 隔天開盤買：用前一天收盤挑好的名單、前一天收盤的總資產分配
            buy(pending, i - 1, prev_eq, i)
            pending = []
        today = cands.get(d, ())
        target = None
        unsold = set()
        if rebal and today:   # 每月換股：名單＝依序能買的前 slots 檔（已持有的直接算進去）
            target = []
            for c in today:
                if len(target) >= slots:
                    break
                if ok_cand(c) and (c[0] in pos or ((entry_j or not prices[c[0]][2][i] & R.LIMIT_UP)
                                                   and not c[8] & dbit)):
                    target.append(c[0])
            target = set(target)
        for code, p in list(pos.items()):   # 收盤：更新價格、出場
            ratio, _, flags = prices[code]
            if p.last < i:
                p.level *= ratio[i]
                p.last = i
            f, j, c = flags[i], i - p.si, p.level
            if rebal:
                why = "rebal" if target is not None and code not in target else None
            else:
                why = ("hold" if j >= hold   # 兩種進場都剛好是第 j 天（隔天開盤買的買進當天是 j＝1）
                       else "stop" if stop is not None and c <= p.px * (1 - stop / 100)
                       else "trail" if trail is not None and c <= p.peak * (1 - trail / 100)
                       else "take" if take is not None and c >= p.px * (1 + take / 100)
                       else "mask" if j > p.ej and f & mask else None)
            if f & R.NOT_TRADED:
                p.idle += 1
            else:
                p.idle = 0
                p.peak = max(p.peak, c)
            if p.idle >= IDLE_EXIT:   # 長期停牌、下市：以最後收盤價出場
                sell(code, p, i, d, "idle")
            elif why and not f & (R.NOT_TRADED | R.LIMIT_DOWN):   # 跌停收盤或停牌賣不掉，隔天再賣
                sell(code, p, i, d, why)
            elif why:
                unsold.add(code)
        value = sum(p.units * p.level for p in pos.values())
        lst = today if not rebal else [c for c in today if target and c[0] in target]
        if plan["entry"] == "close":
            buy(lst, i, cash + value, i)
            value = sum(p.units * p.level for p in pos.values())
        else:
            pending = lst
        prev_eq = cash + value
        equity.append(prev_eq)
        exposure.append(value / prev_eq if prev_eq else 0.0)
    return {"equity": equity, "exposure": exposure, "trades": trades,
            "positions": pos, "cash": cash, "pending": pending, "unsold": unsold}


# ---------------------------------------------------------------- 績效

def metrics(days, equity, years=None):
    """years（年份集合）有給就只看那幾年（以前一年最後一天為起點）：年化報酬、最大回撤、夏普值（年化、無風險利率 0）、波動度"""
    idx = [i for i, d in enumerate(days) if years is None or d[:4] in years]
    if len(idx) < 2:
        return {"cagr": None, "mdd": None, "sharpe": None, "vol": None, "total": None}
    i0, i1 = idx[0], idx[-1]
    start_i = i0 - 1 if i0 > 0 else i0
    seg = equity[start_i:i1 + 1]
    span = (dt.date.fromisoformat(days[i1]) - dt.date.fromisoformat(days[start_i])).days / 365.25
    rets = [b / a - 1 for a, b in zip(seg, seg[1:]) if a]
    peak, mdd = seg[0], 0.0
    for x in seg:
        peak = max(peak, x)
        mdd = min(mdd, x / peak - 1)
    per_year = len(rets) / span if span else 0
    sd = statistics.pstdev(rets) if len(rets) > 1 else 0
    total = seg[-1] / seg[0] - 1
    return {"cagr": round(((1 + total) ** (1 / span) - 1) * 100, 2) if span and total > -1 else None,
            "mdd": round(mdd * 100, 2),
            "sharpe": round(statistics.fmean(rets) / sd * math.sqrt(per_year), 2) if sd else None,
            "vol": round(sd * math.sqrt(per_year) * 100, 2),
            "total": round(total * 100, 2)}


def yearly(days, equity):
    """{年: 報酬 %}（以前一年最後一天收盤為起點，第一年以第一天）"""
    out, start = {}, equity[0]
    for i, d in enumerate(days):
        if i + 1 == len(days) or days[i + 1][:4] != d[:4]:
            out[d[:4]] = round((equity[i] / start - 1) * 100, 2)
            start = equity[i]
    return out


def trade_stats(trades):
    if not trades:
        return {"n": 0, "win_rate": None, "mean": None, "median": None, "days": None}
    r = [t[3] for t in trades]
    return {"n": len(r), "win_rate": round(sum(1 for x in r if x > 0) / len(r) * 100, 1),
            "mean": round(statistics.fmean(r), 2), "median": round(statistics.median(r), 2),
            "days": round(statistics.fmean(t[4] for t in trades), 1)}


def spearman(xs, ys):
    """名次相關係數（-1～1）：訓練期好的變化在驗證期是不是也比較好"""
    pairs = [(x, y) for x, y in zip(xs, ys) if x is not None and y is not None]
    if len(pairs) < 3:
        return None

    def ranks(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for q in range(i, j + 1):
                r[order[q]] = (i + j) / 2
            i = j + 1
        return r

    a, b = ranks([p[0] for p in pairs]), ranks([p[1] for p in pairs])
    ma, mb = statistics.fmean(a), statistics.fmean(b)
    num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    den = math.sqrt(sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b))
    return round(num / den, 2) if den else None


def plans(slots=SLOTS):
    """全部要試的變化：
    - 每組（順勢／逆勢）的進場條件 × 選股範圍、篩選與處置股（全部股票 × 各篩選；市值前幾大只配沒有篩選；
      沒有篩選的再分處置股可買／不買）× 出場條件（有篩選的只配 SCREEN_EXITS）× 進場時間（法人類只能隔天開盤）
      × 檔數 × 大盤濾網
    - 每月換股 × 選股範圍 × 篩選（沒有篩選的再分處置股可買／不買）× 進場時間 × 檔數 × 大盤濾網"""
    combos = [(u, size, screen, bit, dw, nd) for u, size in SIZE_LIST for screen, bit in SCREEN_LIST
              for dw, nd in DISP_LIST if not bit or (not size and not nd)]
    out = []
    for group, entries, exits in GROUPS:
        for name, rank, desc in entries:
            for universe, size, screen, bit, dw, nd in combos:
                for entry in (("close", "open") if R.PRICE_ONLY[name] else ("open",)):
                    for n in slots:
                        for label in (exits if not bit else SCREEN_EXITS[group]):
                            for flt in (False, True):
                                out.append({"group": group, "name": name, "universe": universe, "size": size,
                                            "screen": screen, "screen_bit": bit, "disp": dw, "no_disp": nd,
                                            "entry": entry, "slots": n, "exit": label, "filter": flt, "rank": rank,
                                            "desc": desc, "rebalance": False, **EXITS[label]})
    for universe, size in SIZE_LIST:
        for screen, bit in SCREEN_LIST:
            for dw, nd in DISP_LIST:
                if bit and nd:
                    continue
                for entry in ("close", "open"):
                    for n in slots:
                        for flt in (False, True):
                            out.append({"group": REBAL, "name": REBAL, "universe": universe, "size": size,
                                        "screen": screen, "screen_bit": bit, "disp": dw, "no_disp": nd, "entry": entry,
                                        "slots": n, "exit": "每月重新挑選", "filter": flt, "rank": "roe", "desc": True,
                                        "rebalance": True, **NO_EXIT})
    return out


def evaluate(days, cands, prices, split, cost, slip, slots=SLOTS):
    """跑全部變化 -> 結果列表（每個變化的全期、訓練期、驗證期績效、逐年、交易統計）"""
    train = {d[:4] for d in days if d[:4] < split}
    test = {d[:4] for d in days if d[:4] >= split}
    rows, index = [], {}
    for plan in plans(slots):
        key = (plan["name"], plan["rank"], plan["desc"])
        if key not in index:
            index = {key: ranked(cands, *key)}   # 同一個進場條件的變化是連續的，只留一份
            print(f"  {plan['name']}", file=sys.stderr, flush=True)
        sim = simulate(days, index[key], prices, plan, cost, slip)
        eq = sim["equity"]
        rows.append({**{k: plan[k] for k in ("group", "name", "universe", "screen", "disp", "entry", "slots", "exit",
                                             "filter")},
                     "all": metrics(days, eq), "train": metrics(days, eq, train) if train else None,
                     "test": metrics(days, eq, test) if test else None,
                     "yearly": yearly(days, eq), "trades": trade_stats(sim["trades"]),
                     "exposure": round(statistics.fmean(sim["exposure"]) * 100, 1)})
    return rows


DIMS = {"universe": "全部", "screen": "全部", "disp": "可買"}   # 欄位 -> 基準值


def dim(r, k):
    return r.get(k, DIMS[k])


def base_row(r):
    """全部股票、沒有篩選、處置股可買"""
    return all(dim(r, k) == v for k, v in DIMS.items())


def pair_effect(rows, field, values):
    """field（DIMS 裡的欄位）是 values 裡的值 vs 基準值，其他條件（進場條件、出場條件、進場時間、檔數、大盤濾網、
    其他欄位）都一樣的逐一比較：
    {值: {組: {n, 夏普變化中位數（全期／訓練期／驗證期）, 驗證期夏普變好的比例, 最大回撤變化中位數, 驗證期年化變化中位數}}}"""
    others = [k for k in DIMS if k != field]

    def key(r):
        return (r["name"], r["entry"], r["slots"], r["exit"], r["filter"]) + tuple(dim(r, k) for k in others)

    base = {key(r): r for r in rows if dim(r, field) == DIMS[field]}
    out = {}
    for value in values:
        for group in dict.fromkeys(r["group"] for r in rows):
            pairs = [(r, base[key(r)]) for r in rows if dim(r, field) == value and r["group"] == group
                     and key(r) in base]

            def med(f):
                v = [x for x in (f(a, b) for a, b in pairs) if x is not None]
                return round(statistics.median(v), 2) if v else None

            def diff(part, k):
                return lambda a, b: None if None in ((a[part] or {}).get(k), (b[part] or {}).get(k)) \
                    else a[part][k] - b[part][k]

            better = [diff("test", "sharpe")(a, b) for a, b in pairs]
            better = [x for x in better if x is not None]
            out.setdefault(value, {})[group] = {
                "n": len(pairs), "sharpe_all": med(diff("all", "sharpe")), "sharpe_train": med(diff("train", "sharpe")),
                "sharpe_test": med(diff("test", "sharpe")),
                "test_better": round(sum(1 for x in better if x > 0) / len(better) * 100, 1) if better else None,
                "mdd": med(diff("all", "mdd")), "cagr_test": med(diff("test", "cagr"))}
    return out


def _sharpes(rs):
    return [r["train"]["sharpe"] for r in rs], [r["test"]["sharpe"] for r in rs]


def summarize(rows):
    """每個進場條件（全部股票、沒篩選的變化）：變化數、依訓練期夏普值排第一的變化在驗證期排第幾、驗證期中位數、
    訓練期與驗證期名次相關；overall：全部變化的名次相關；screens、universes：基本面篩選、選股範圍的效果（pair_effect）"""
    out = {}
    for name in dict.fromkeys(r["name"] for r in rows if r["name"] != REBAL):
        rs = [r for r in rows if r["name"] == name and base_row(r) and r["train"] and r["test"]]
        if not rs:
            continue
        tr, te = _sharpes(rs)
        best = max(range(len(rs)), key=lambda i: (tr[i] is not None, tr[i] or 0))
        order = sorted(range(len(rs)), key=lambda i: -(te[i] if te[i] is not None else -99))
        cagrs = [r["test"]["cagr"] for r in rs if r["test"]["cagr"] is not None]
        out[name] = {"group": rs[0]["group"], "variants": len(rs), "train_best": best_label(rs[best]),
                     "train_best_test_rank": order.index(best) + 1,
                     "train_best_test_cagr": rs[best]["test"]["cagr"],
                     "train_best_test_sharpe": rs[best]["test"]["sharpe"],
                     "test_cagr_median": round(statistics.median(cagrs), 2) if cagrs else None,
                     "test_sharpe_median": round(statistics.median(x for x in te if x is not None), 2)
                     if any(x is not None for x in te) else None,
                     "rank_corr": spearman(tr, te)}
    rs = [r for r in rows if r["train"] and r["test"]]
    tr, te = _sharpes(rs)
    return {"by_entry": out, "overall": {"variants": len(rows), "rank_corr": spearman(tr, te)},
            "screens": pair_effect(rows, "screen", [s for s, bit in SCREEN_LIST if bit]),
            "universes": pair_effect(rows, "universe", [u for u, size in SIZE_LIST if size]),
            "disp": {u: pair_effect([r for r in rows if dim(r, "universe") == u], "disp", ["不買"])
                     for u, _ in SIZE_LIST}}


def best_label(r):
    return (f"{'' if r.get('universe', '全部') == '全部' else r['universe'] + '、'}"
            f"{'處置股不買、' if r.get('disp') == '不買' else ''}"
            f"{'' if r.get('screen', '全部') == '全部' else r['screen'] + '篩選、'}"
            f"{'當天收盤買' if r['entry'] == 'close' else '隔天開盤買'}、最多 {r['slots']} 檔、{r['exit']}"
            f"{'、大盤濾網' if r['filter'] else ''}")


# ---------------------------------------------------------------- 輸出

def pc(v, sign=False):
    if v is None:
        return "—"
    return (f"{v:+.1f}%" if sign else f"{v:.1f}%").replace("-", "−")


def num2(v):
    return "—" if v is None else f"{v:.2f}".replace("-", "−")


def to_markdown(res, top=20):
    b, sm = res["benchmark"], res["summary"]
    rows = res["rows"]
    bs = (b["train"] or {}).get("sharpe") if b else None
    bt = (b["test"] or {}).get("sharpe") if b else None
    lines = [f"# 投資組合回測（{res['range']['from']}～{res['range']['to']}）", "", res["rule"], "",
             f"訓練期 {res['train_years'][0]}～{res['train_years'][-1]}、驗證期 {res['test_years'][0]}～{res['test_years'][-1]}。"
             f"共試了 **{sm['overall']['variants']} 種變化**（進場條件 × 出場條件 × 進場時間 × 大盤濾網），"
             f"全部變化在訓練期與驗證期的夏普值名次相關 **{num2(sm['overall']['rank_corr'])}**"
             "（接近 1＝訓練期好的驗證期也好；接近 0 或負的＝訓練期的排名沒有參考價值）。"
             "試這麼多組，挑「全期最好」的一定偏樂觀，請看驗證期。", ""]
    ew = res.get("benchmark_ew") or {}
    marks = [(f"{BENCH} 買進持有", b, "市值最大的 50 家上市公司、依市值加權，台積電占一半以上", None)]
    marks += [(f"{EW_LABEL}{u}股票", ew.get(u), "每月初等權買進範圍內全部成交量夠的股票、不扣成本；"
               "同範圍的策略是在這些股票裡挑、每檔買一樣多，是比較公平的比較對象", u) for u, _ in SIZE_LIST]
    for label, x, note, u in marks:
        if not x:
            continue
        both = sum(1 for r in rows if r["train"] and r["test"] and x["train"] and x["test"]
                   and (u is None or r.get("universe", "全部") == u)
                   and (r["train"]["sharpe"] or -99) > (x["train"]["sharpe"] or 99)
                   and (r["test"]["sharpe"] or -99) > (x["test"]["sharpe"] or 99))
        lines += [f"**{label}**（{note}）：全期年化 {pc(x['all']['cagr'])}、最大回撤 {pc(x['all']['mdd'])}、"
                  f"夏普 {num2(x['all']['sharpe'])}；訓練期年化 {pc((x['train'] or {}).get('cagr'))}"
                  f"（夏普 {num2((x['train'] or {}).get('sharpe'))}）、驗證期年化 {pc((x['test'] or {}).get('cagr'))}"
                  f"（夏普 {num2((x['test'] or {}).get('sharpe'))}）。訓練期與驗證期夏普都贏它的"
                  f"{'變化' if u is None else '同範圍變化'}：**{both} 種**。", ""]

    lines += ["## 基本面篩選的效果（有篩選 − 沒篩選，同一組合逐一比較的中位數）", "",
              "條件：" + "；".join(f"**{k}**＝{v}" for k, v in F.SCREEN_RULE.items()) + "。"
              "有篩選的只配 " + "、".join(f"{g}：{'／'.join(e)}" for g, e in SCREEN_EXITS.items()) + "。", "",
              "| 篩選 | 組 | 比較組數 | 全期夏普 | 訓練期夏普 | 驗證期夏普 | 驗證期夏普變好的比例 | 最大回撤 | 驗證期年化 |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for screen, groups in sm["screens"].items():
        for group, e in groups.items():
            if e["n"]:
                lines.append(f"| {screen} | {group} | {e['n']} | {num2(e['sharpe_all'])} | {num2(e['sharpe_train'])} "
                             f"| {num2(e['sharpe_test'])} | {pc(e['test_better'])} | {pc(e['mdd'], True)} "
                             f"| {pc(e['cagr_test'], True)} |")
    lines += ["", "夏普、年化是差幾個單位／百分點；最大回撤是正的代表回撤變小。", ""]

    lines += ["## 選股範圍的效果（只在市值前幾大裡挑 − 全部股票，同一組合逐一比較的中位數）", "",
              "市值 ≈ 當天股價淨值比 × 已公布最新一季的歸屬母公司權益，上市櫃一起排名；每天依當天的名次決定能不能買。", "",
              "| 選股範圍 | 組 | 比較組數 | 全期夏普 | 訓練期夏普 | 驗證期夏普 | 驗證期夏普變好的比例 | 最大回撤 | 驗證期年化 |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for u, groups in sm.get("universes", {}).items():
        for group, e in groups.items():
            if e["n"]:
                lines.append(f"| {u} | {group} | {e['n']} | {num2(e['sharpe_all'])} | {num2(e['sharpe_train'])} "
                             f"| {num2(e['sharpe_test'])} | {pc(e['test_better'])} | {pc(e['mdd'], True)} "
                             f"| {pc(e['cagr_test'], True)} |")
    lines += ["", "### 選股範圍 × 進場條件（夏普值中位數：訓練期 → 驗證期；全部出場條件、沒有基本面篩選、處置股可買）", "",
              "| 組 | 進場條件 | " + " | ".join(u for u, _ in SIZE_LIST) + " |", "|---|---|" + "---:|" * len(SIZE_LIST)]
    for group, entries, _ in GROUPS:
        for name, _, _ in entries:
            cells = []
            for u, _ in SIZE_LIST:
                rs = [r for r in rows if r["name"] == name and dim(r, "universe") == u and r["screen"] == "全部"
                      and dim(r, "disp") == "可買"]
                tr = [r["train"]["sharpe"] for r in rs if r["train"] and r["train"]["sharpe"] is not None]
                te = [r["test"]["sharpe"] for r in rs if r["test"] and r["test"]["sharpe"] is not None]
                cells.append(f"{num2(statistics.median(tr)) if tr else '—'} → {num2(statistics.median(te)) if te else '—'}")
            lines.append(f"| {group} | {name} | " + " | ".join(cells) + " |")
    lines.append("")

    lines += ["## 處置股不買的效果（不買 − 可買，同一組合逐一比較的中位數）", "",
              "當天收盤買的：當天在處置期間就不買；隔天開盤買的：隔天在處置期間（當天收盤前已公布）就不買；已持有的照規則出場。", "",
              "| 選股範圍 | 組 | 比較組數 | 全期夏普 | 訓練期夏普 | 驗證期夏普 | 驗證期夏普變好的比例 | 最大回撤 | 驗證期年化 |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for u, eff in sm.get("disp", {}).items():
        for group, e in eff.get("不買", {}).items():
            if e["n"]:
                lines.append(f"| {u} | {group} | {e['n']} | {num2(e['sharpe_all'])} | {num2(e['sharpe_train'])} "
                             f"| {num2(e['sharpe_test'])} | {pc(e['test_better'])} | {pc(e['mdd'], True)} "
                             f"| {pc(e['cagr_test'], True)} |")
    lines += ["", "### 處置股可買 → 不買 × 進場條件（夏普值中位數：訓練期 → 驗證期；全部出場條件、沒有基本面篩選）", "",
              "| 組 | 進場條件 | " + " | ".join(f"{u}：可買 | {u}：不買" for u, _ in SIZE_LIST) + " |",
              "|---|---|" + "---:|" * (2 * len(SIZE_LIST))]
    for group, entries, _ in GROUPS:
        for name, _, _ in entries:
            cells = []
            for u, _ in SIZE_LIST:
                for dw, _ in DISP_LIST:
                    rs = [r for r in rows if r["name"] == name and dim(r, "universe") == u and r["screen"] == "全部"
                          and dim(r, "disp") == dw]
                    tr = [r["train"]["sharpe"] for r in rs if r["train"] and r["train"]["sharpe"] is not None]
                    te = [r["test"]["sharpe"] for r in rs if r["test"] and r["test"]["sharpe"] is not None]
                    cells.append(f"{num2(statistics.median(tr)) if tr else '—'} → "
                                 f"{num2(statistics.median(te)) if te else '—'}")
            lines.append(f"| {group} | {name} | " + " | ".join(cells) + " |")
    lines.append("")

    reb = [r for r in rows if r["name"] == REBAL]
    if reb:
        lines += [f"## 每月換股（每月第一個交易日，依篩選挑 ROE 最高的 {'／'.join(str(n) for n in res['slots'])} 檔）", "",
                  "| 選股範圍 | 篩選 | 處置股 | 進場 | 大盤濾網 | 全期年化 | 最大回撤 | 夏普 | 訓練期年化 | 訓練期夏普 "
                  "| 驗證期年化 | 驗證期夏普 | 交易數 | 平均每筆 | 平均天數 | 平均持股 |",
                  "|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for r in reb:
            a, tr, te, tt = r["all"], r["train"] or {}, r["test"] or {}, r["trades"]
            lines.append(f"| {dim(r, 'universe')} | {r['screen']} | {dim(r, 'disp')} "
                         f"| {'當天收盤' if r['entry'] == 'close' else '隔天開盤'} "
                         f"| {'有' if r['filter'] else '—'} "
                         f"| {pc(a['cagr'])} | {pc(a['mdd'])} | {num2(a['sharpe'])} | {pc(tr.get('cagr'))} "
                         f"| {num2(tr.get('sharpe'))} | {pc(te.get('cagr'))} | {num2(te.get('sharpe'))} | {tt['n']:,} "
                         f"| {pc(tt['mean'], True)} | {tt['days'] or '—'} | {pc(r['exposure'])} |")
        lines.append("")

    lines += ["## 篩選 × 進場條件（夏普值中位數：訓練期 → 驗證期；只比有篩選時也有跑的出場條件）", "",
              "| 組 | 進場條件 | " + " | ".join(s for s, _ in SCREEN_LIST) + " |", "|---|---|" + "---:|" * len(SCREEN_LIST)]
    for group, entries, _ in GROUPS:
        for name, _, _ in entries:
            cells = []
            for screen, _ in SCREEN_LIST:
                rs = [r for r in rows if r["name"] == name and r["screen"] == screen and r["exit"] in SCREEN_EXITS[group]
                      and dim(r, "universe") == "全部" and dim(r, "disp") == "可買"]
                tr = [r["train"]["sharpe"] for r in rs if r["train"] and r["train"]["sharpe"] is not None]
                te = [r["test"]["sharpe"] for r in rs if r["test"] and r["test"]["sharpe"] is not None]
                cells.append(f"{num2(statistics.median(tr)) if tr else '—'} → {num2(statistics.median(te)) if te else '—'}")
            lines.append(f"| {group} | {name} | " + " | ".join(cells) + " |")
    lines.append("")

    lines += [f"## 訓練期夏普值前 {top} 名的變化，在驗證期的表現", "",
              "| 進場條件 | 變化 | 訓練期夏普 | 驗證期夏普 | 驗證期年化 | 全期年化 | 最大回撤 | 交易數 | 勝率 | 平均每筆 | 平均天數 |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in sorted((r for r in rows if r["train"]), key=lambda r: -(r["train"]["sharpe"] or -99))[:top]:
        te, a, t = r["test"] or {}, r["all"], r["trades"]
        lines.append(f"| {r['name']} | {best_label(r)} | {num2(r['train']['sharpe'])} | {num2(te.get('sharpe'))} "
                     f"| {pc(te.get('cagr'))} | {pc(a['cagr'])} | {pc(a['mdd'])} | {t['n']:,} | {pc(t['win_rate'])} "
                     f"| {pc(t['mean'], True)} | {t['days'] or '—'} |")

    lines += ["", "## 各進場條件摘要", "",
              "| 組 | 進場條件 | 變化數 | 訓練期最好的變化 | 它在驗證期排第幾 | 它的驗證期夏普 | 驗證期夏普中位數 | 驗證期年化中位數 | 名次相關 |",
              "|---|---|---:|---|---:|---:|---:|---:|---:|"]
    for name, s in sm["by_entry"].items():
        lines.append(f"| {s['group']} | {name} | {s['variants']} | {s['train_best']} "
                     f"| {s['train_best_test_rank']}/{s['variants']} | {num2(s['train_best_test_sharpe'])} "
                     f"| {num2(s['test_sharpe_median'])} | {pc(s['test_cagr_median'])} | {num2(s['rank_corr'])} |")

    lines += ["", "## 進場 × 出場對照表（全部股票、沒有基本面篩選、處置股可買；夏普值：訓練期 → 驗證期）", "",
              f"每格是「訓練期夏普 → 驗證期夏普」；{BENCH} 同期是 {num2(bs)} → {num2(bt)}。最多同時持有 "
              f"{'／'.join(str(n) for n in res['slots'])} 檔。"]
    for group, entries, exits in GROUPS:
        for entry, word in (("open", "隔天開盤買"), ("close", "當天收盤買")):
            for flt in (False, True):
                for n in res["slots"]:
                    cell = {(r["name"], r["exit"]): r for r in rows if r["group"] == group and r["entry"] == entry
                            and r["filter"] == flt and r["slots"] == n and base_row(r)}
                    if not cell:
                        continue
                    lines += ["", f"### {group}：{word}、{'有' if flt else '沒有'}大盤濾網"
                              f"{'' if len(res['slots']) == 1 else f'、最多 {n} 檔'}", "",
                              "| 進場條件 | " + " | ".join(exits) + " |", "|---|" + "---:|" * len(exits)]
                    for name, _, _ in entries:
                        vals = []
                        for ex in exits:
                            r = cell.get((name, ex))
                            vals.append("" if r is None else
                                        f"{num2((r['train'] or {}).get('sharpe'))} → {num2((r['test'] or {}).get('sharpe'))}")
                        if any(vals):
                            lines.append(f"| {name} | " + " | ".join(vals) + " |")

    years = sorted({y for r in rows for y in r["yearly"]})
    lines += ["", "## 逐年報酬（各進場條件訓練期最好的變化）", "", "| | " + " | ".join(years) + " |",
              "|---|" + "---:|" * len(years)]
    if b:
        lines.append(f"| {BENCH} 買進持有 | " + " | ".join(pc(b["yearly"].get(y)) for y in years) + " |")
    for u, _ in SIZE_LIST:
        if ew.get(u):
            lines.append(f"| {EW_LABEL}{u}股票 | " + " | ".join(pc(ew[u]["yearly"].get(y)) for y in years) + " |")
    for name, s in sm["by_entry"].items():
        r = next(r for r in rows if r["name"] == name and best_label(r) == s["train_best"])
        lines.append(f"| {name} | " + " | ".join(pc(r["yearly"].get(y)) for y in years) + " |")
    for u, screen in [(u, "全部") for u, _ in SIZE_LIST] + [("全部", s) for s, bit in SCREEN_LIST if bit]:
        rs = [r for r in reb if dim(r, "universe") == u and r["screen"] == screen and dim(r, "disp") == "可買"
              and r["train"]]
        if rs:
            r = max(rs, key=lambda r: r["train"]["sharpe"] or -99)
            lines.append(f"| {REBAL}（{best_label(r)}） | " + " | ".join(pc(r["yearly"].get(y)) for y in years) + " |")
    lines += ["", "出場條件沒寫最多幾天的都是最多 60 天。年化、回撤、夏普都是資金曲線算的（含現金部位，現金不計利息）；"
              "勝率、平均每筆是每筆交易扣成本後。完整數字在同名的 .json。回測只是歷史資料的統計，不構成投資建議。", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------- 主程式

def main(argv=None):
    t0 = time.perf_counter()
    ap = S.Parser(description=__doc__.split("\n")[0])
    ap.add_argument("--from", dest="start")
    ap.add_argument("--to", default="auto")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--fee", type=float, default=R.FEE)
    ap.add_argument("--tax", type=float, default=R.TAX)
    ap.add_argument("--slip", type=float, default=SLIP)
    ap.add_argument("--min-lots", type=int, default=R.MIN_LOTS)
    ap.add_argument("--split", default=R.SPLIT)
    ap.add_argument("--slots", default=",".join(str(n) for n in SLOTS))
    ap.add_argument("--out", default="out")
    ap.add_argument("--data", default=str(S.build_db.DATA_DIR), help=argparse.SUPPRESS)   # 測試用
    args = ap.parse_args(argv)
    try:
        slots = tuple(int(x) for x in args.slots.split(",") if x.strip())
    except ValueError:
        ap.error("--slots 要是用逗號分開的整數，例如 5,10,20")
    if not slots or min(slots) < 1:
        ap.error("--slots 要是正整數")

    store = S.Store(Path(args.data))
    cal = S.calendar(store)
    if not cal:
        raise SystemExit("data/taiex/ 沒有資料，無法決定交易日")
    end = cal[-1] if args.to == "auto" else args.to
    end_i = bisect.bisect_right(cal, end) - 1
    start_i = bisect.bisect_left(cal, args.start or cal[0])
    if end_i < start_i:
        raise SystemExit(f"{args.start}～{end} 沒有交易日")
    days = cal[start_i:end_i + 1]
    cands, prices = load_candidates(args.data, cal, start_i, end_i, args.min_lots, args.workers)

    cost = (args.fee, args.tax)
    rows = evaluate(days, cands, prices, args.split, cost, args.slip, slots)
    train = {d[:4] for d in days if d[:4] < args.split}
    test = {d[:4] for d in days if d[:4] >= args.split}
    beq = benchmark(store, days)
    bench = None if beq is None else bench_stats(days, beq, train, test)
    bench_ew = {u: bench_stats(days, equal_weight(days, cands, prices, size), train, test) for u, size in SIZE_LIST}
    res = {"generated_at": dt.datetime.now(S.TZ).isoformat(timespec="seconds"),
           "range": {"from": days[0], "to": days[-1], "days": len(days)},
           "train_years": sorted(train), "test_years": sorted(test),
           "cost": {"fee": args.fee, "tax": args.tax, "slip": args.slip}, "min_lots": args.min_lots, "slots": list(slots),
           "exits": EXITS,
           "rule": f"上市櫃普通股、前 20 日平均成交量至少 {args.min_lots} 張。資金分成 N 份、同一檔不重複持有；"
                   f"手續費買賣各 {args.fee}%、證交稅 {args.tax}%、滑價買賣各 {args.slip}%；還原權息；"
                   f"收盤漲停（或隔天開盤漲停）買不到、跌停賣不掉、連續停牌 {IDLE_EXIT} 天以最後收盤價出場；大盤濾網＝所屬大盤在 60 日均線下不開新倉。"
                   "順勢的進場條件配順勢的出場條件、逆勢（跌深反彈）配短天期的出場條件；"
                   "基本面篩選的季報從法定公布期限隔天起才用；選股範圍的市值＝股價淨值比 × 最新已公布的權益；"
                   "處置股不買＝買進那天在處置期間就不買；沒考慮處置股的分盤交易與預收款、全額交割股、成交量占比。",
           "benchmark": bench, "benchmark_ew": bench_ew, "summary": summarize(rows), "rows": rows}
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    text, md_text = json.dumps(res, ensure_ascii=False, indent=1), to_markdown(res)
    for name in (days[-1], "latest"):
        (out_dir / f"portfolio_{name}.json").write_text(text, encoding="utf-8")
        (out_dir / f"portfolio_{name}.md").write_text(md_text, encoding="utf-8")
    print(f"{days[0]}～{days[-1]} candidates={sum(len(v) for v in cands.values())} variants={len(rows)} "
          f"{time.perf_counter() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:   # noqa: BLE001
        traceback.print_exc()
        sys.exit(1)
