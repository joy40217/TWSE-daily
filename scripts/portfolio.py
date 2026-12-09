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
    --out          輸出資料夾（預設 out/）

規則：
- 資金分成 N 份，每次買進用「當下總資產 ÷ N」，現金不夠半份就不買；同一檔不重複持有；現金不計利息
- 同一天符合條件的股票比空位多時，依策略的排序（營收年增率高的、20 日漲幅大的或小的）優先
- 當天收盤買：收盤漲停的買不到（跳過、換下一檔）；隔天開盤買：開盤就漲停的買不到、停牌的不買
- 出場都在收盤：持有滿 H 天（隔天開盤買的買進當天算第 1 天）、收盤跌破買進價 X%（停損）、
  收盤跌破 20 日均線（趨勢出場）；跌停收盤或停牌賣不掉，隔天再賣
- 大盤濾網：所屬大盤收盤在 60 日均線之下時不開新倉（已有的照規則出場）
- 用還原權息價（配息算在報酬裡）；漲跌停用漲跌幅判斷（10%，2015-06-01 以前 7%）
- 沒考慮：處置股的分盤交易與預收款、全額交割股、成交量占比（大資金買不到那麼多）、融資或放空

輸出 portfolio_<結束日>.json／.md 與 portfolio_latest.json／.md，stdout 印一行摘要；結束代碼 0 完成、1 錯誤。
同一份資料上試了很多組變化，挑「全期最好」的一定偏樂觀；報告依訓練期排序，再看它在驗證期的名次。
"""
import argparse
import bisect
import datetime as dt
import json
import math
import statistics
import sys
import time
import traceback
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reliability as R  # noqa: E402
import signals as S  # noqa: E402

SLIP = 0.1
BENCH = "0050"

# (策略名稱（reliability.STRATEGIES 裡的）, 排序依據, 由大到小, 出場規則組)
MOMENTUM_EXITS = (("持有 20 天", 20, None, False), ("持有 60 天", 60, None, False),
                  ("持有 60 天、停損 10%", 60, 10, False), ("跌破月線出場（最多 60 天）", 60, None, True))
REVERSAL_EXITS = (("持有 10 天", 10, None, False), ("持有 20 天", 20, None, False),
                  ("持有 20 天、停損 10%", 20, 10, False))
PLANS = (
    ("新高●＋營收年增≥20%", "yoy", True, MOMENTUM_EXITS),
    ("新高●＋營收年增>0", "yoy", True, MOMENTUM_EXITS),
    ("新高●", "ret20", True, MOMENTUM_EXITS),
    ("新低●＋爆量跌", "ret20", False, REVERSAL_EXITS),
)
SLOTS = (5, 10, 20)
RANK_WORD = {("yoy", True): "營收年增率高的優先", ("ret20", True): "20 日漲幅大的優先", ("ret20", False): "20 日跌幅大的優先"}


# ---------------------------------------------------------------- 候選股票

def run_year(job):
    """子程序：一年裡符合 PLANS 任一策略的 (日期, 代號, 盤勢, 符合的策略, 特徵, 價格路徑)"""
    root, cal, i0, i1, end_i, min_lots = job
    t0 = time.perf_counter()
    names = frozenset(p[0] for p in PLANS)
    out = []
    for t, code, reg, _, _, _, st in R.chunk_events(S.Store(Path(root)), cal, i0, i1, end_i, min_lots=min_lots,
                                                    paths=names):
        if st is not None and "path" in st:
            out.append((t, code, reg, tuple(n for n in st["names"] if n in names), st["feat"], st["path"]))
    return cal[i0][:4], out, time.perf_counter() - t0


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


# ---------------------------------------------------------------- 模擬

class Position:
    __slots__ = ("code", "si", "ej", "closes", "flags", "units", "cost", "entry", "px")

    def __init__(self, code, si, ej, path, units, cost, entry, px):
        self.code, self.si, self.ej = code, si, ej   # si：訊號那天在 days 的位置；ej：買進那天是路徑第幾天
        self.closes, self.flags = path[0], path[2]
        self.units, self.cost, self.entry, self.px = units, cost, entry, px   # px：買進價（還原、未含滑價）

    def price(self, i):
        j = min(i - self.si, len(self.closes) - 1)
        return self.closes[j]


def simulate(days, cands, plan, cost=(R.FEE, R.TAX), slip=SLIP, path_len=max(R.SHZ) + 1):
    """days：交易日；cands：{日期: [(代號, 盤勢, 符合的策略, 特徵, 路徑), ...]}；
    plan：{'name', 'entry': 'close'／'open', 'slots', 'hold', 'stop'（% 或 None）, 'trend', 'filter', 'rank', 'desc'}
    -> {'equity': 每天收盤的總資產（起始 1）, 'exposure': 每天持股市值比例, 'trades': [(代號, 買進日, 賣出日, 報酬 %, 天數)]}"""
    fee, tax, sl = cost[0] / 100, cost[1] / 100, slip / 100
    entry_j = 0 if plan["entry"] == "close" else 1
    blocked = R.LIMIT_UP if plan["entry"] == "close" else R.LIMIT_UP_OPEN | R.NOT_TRADED
    cash, pos, equity, exposure, trades = 1.0, {}, [], [], []
    pending, prev_eq = [], 1.0

    def pick(d):
        out = [c for c in cands.get(d, ()) if plan["name"] in c[2] and (not plan["filter"] or c[1] == "up")]
        key, desc = plan["rank"], plan["desc"]
        has = [c for c in out if c[3].get(key) is not None]
        has.sort(key=lambda c: (-c[3][key] if desc else c[3][key], c[0]))
        return has + sorted((c for c in out if c[3].get(key) is None), key=lambda c: c[0])

    def buy(lst, si, ref):
        nonlocal cash
        target = ref / plan["slots"]
        for code, _, _, _, path in lst:
            if len(pos) >= plan["slots"]:
                break
            if code in pos or len(path[0]) <= entry_j or path[2][entry_j] & blocked:
                continue
            amt = min(target, cash)
            if amt < target / 2:
                break
            px = path[0][entry_j] if entry_j == 0 else path[1][entry_j]
            if px <= 0:
                continue
            units = amt / (px * (1 + sl) * (1 + fee))
            cash -= amt
            pos[code] = Position(code, si, entry_j, path, units, amt, days[si + entry_j], px)

    for i, d in enumerate(days):
        if pending:   # 隔天開盤買：用前一天收盤挑好的名單、前一天收盤的總資產分配
            buy(pending, i - 1, prev_eq)
            pending = []
        for code, p in list(pos.items()):   # 收盤：出場
            j = i - p.si
            if j >= len(p.closes):
                if len(p.closes) < path_len:   # 資料到底了：留著，用最後價格計值
                    continue
                c, ok = p.closes[-1], True       # 跌停連續賣不掉超過路徑長度（很少見）：用最後價格出場
                want = True
            else:
                c, f = p.closes[j], p.flags[j]
                ok = not f & (R.NOT_TRADED | R.LIMIT_DOWN)
                want = (j >= plan["hold"]   # 兩種進場都剛好是第 j 天（隔天開盤買的買進當天是 j＝1）
                        or (plan["stop"] is not None and c <= p.px * (1 - plan["stop"] / 100))
                        or (plan["trend"] and j > p.ej and bool(f & R.BELOW_MA20)))
            if want and ok:
                got = p.units * c * (1 - sl) * (1 - fee - tax)
                cash += got
                trades.append((code, p.entry, d, round((got / p.cost - 1) * 100, 3), j))
                del pos[code]
        value = sum(p.units * p.price(i) for p in pos.values())
        today = pick(d)
        if plan["entry"] == "close":
            buy(today, i, cash + value)
            value = sum(p.units * p.price(i) for p in pos.values())
        else:
            pending = today
        prev_eq = cash + value
        equity.append(prev_eq)
        exposure.append(value / prev_eq if prev_eq else 0.0)
    return {"equity": equity, "exposure": exposure, "trades": trades}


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


def plans():
    """全部要試的變化"""
    out = []
    for name, rank, desc, exits in PLANS:
        price_only = R.PRICE_ONLY[name]
        for entry in (("close", "open") if price_only else ("open",)):
            for slots in SLOTS:
                for label, hold, stop, trend in exits:
                    for flt in (False, True):
                        out.append({"name": name, "entry": entry, "slots": slots, "exit": label, "hold": hold,
                                    "stop": stop, "trend": trend, "filter": flt, "rank": rank, "desc": desc})
    return out


def evaluate(days, cands, split, cost, slip):
    """跑全部變化 -> 結果列表（每個變化的全期、訓練期、驗證期績效、逐年、交易統計）"""
    train = {d[:4] for d in days if d[:4] < split}
    test = {d[:4] for d in days if d[:4] >= split}
    rows = []
    for plan in plans():
        sim = simulate(days, cands, plan, cost, slip)
        eq = sim["equity"]
        rows.append({**{k: plan[k] for k in ("name", "entry", "slots", "exit", "filter")},
                     "all": metrics(days, eq), "train": metrics(days, eq, train) if train else None,
                     "test": metrics(days, eq, test) if test else None,
                     "yearly": yearly(days, eq), "trades": trade_stats(sim["trades"]),
                     "exposure": round(statistics.fmean(sim["exposure"]) * 100, 1)})
    return rows


def summarize(rows):
    """每個策略：變化數、依訓練期夏普值排第一的變化在驗證期排第幾、驗證期中位數、訓練期與驗證期名次相關"""
    out = {}
    for name in dict.fromkeys(r["name"] for r in rows):
        rs = [r for r in rows if r["name"] == name and r["train"] and r["test"]]
        if not rs:
            continue
        tr = [r["train"]["sharpe"] for r in rs]
        te = [r["test"]["sharpe"] for r in rs]
        best = max(range(len(rs)), key=lambda i: (tr[i] is not None, tr[i] or 0))
        order = sorted(range(len(rs)), key=lambda i: -(te[i] if te[i] is not None else -99))
        out[name] = {"variants": len(rs), "train_best": best_label(rs[best]),
                     "train_best_test_rank": order.index(best) + 1,
                     "train_best_test_cagr": rs[best]["test"]["cagr"],
                     "test_cagr_median": round(statistics.median(r["test"]["cagr"] for r in rs
                                                                 if r["test"]["cagr"] is not None), 2),
                     "rank_corr": spearman(tr, te)}
    return out


def best_label(r):
    return (f"{'當天收盤買' if r['entry'] == 'close' else '隔天開盤買'}、最多 {r['slots']} 檔、{r['exit']}"
            f"{'、大盤濾網' if r['filter'] else ''}")


# ---------------------------------------------------------------- 輸出

def pc(v, sign=False):
    if v is None:
        return "—"
    return (f"{v:+.1f}%" if sign else f"{v:.1f}%").replace("-", "−")


def num2(v):
    return "—" if v is None else f"{v:.2f}".replace("-", "−")


def to_markdown(res):
    b = res["benchmark"]
    lines = [f"# 投資組合回測（{res['range']['from']}～{res['range']['to']}）", "", res["rule"], "",
             f"訓練期 {res['train_years'][0]}～{res['train_years'][-1]}、驗證期 {res['test_years'][0]}～{res['test_years'][-1]}。"
             f"共試了 **{len(res['rows'])} 種變化**：挑全期最好的一定偏樂觀，所以先看「訓練期最好的那個在驗證期排第幾」"
             "和「名次相關」（接近 1＝訓練期好的驗證期也好；接近 0 或負的＝訓練期的排名沒有參考價值）。", ""]
    if b:
        lines += [f"**{BENCH} 買進持有**：全期年化 {pc(b['all']['cagr'])}、最大回撤 {pc(b['all']['mdd'])}、夏普 {num2(b['all']['sharpe'])}；"
                  f"訓練期年化 {pc(b['train']['cagr'] if b['train'] else None)}、驗證期年化 {pc(b['test']['cagr'] if b['test'] else None)}。", ""]
    lines += ["## 各策略摘要", "",
              "| 策略 | 變化數 | 訓練期最好的變化 | 它在驗證期排第幾 | 它的驗證期年化 | 驗證期年化中位數 | 名次相關 |",
              "|---|---:|---|---:|---:|---:|---:|"]
    for name, s in res["summary"].items():
        lines.append(f"| {name} | {s['variants']} | {s['train_best']} | {s['train_best_test_rank']}/{s['variants']} "
                     f"| {pc(s['train_best_test_cagr'])} | {pc(s['test_cagr_median'])} | {num2(s['rank_corr'])} |")
    for name, rank, desc, _ in PLANS:
        rs = [r for r in res["rows"] if r["name"] == name]
        if not rs:
            continue
        rs.sort(key=lambda r: -((r["train"] or {}).get("sharpe") or -99))
        lines += ["", f"## {name}（{RANK_WORD[(rank, desc)]}；依訓練期夏普值排序）", "",
                  "| 進場 | 檔數 | 出場 | 大盤濾網 | 全期年化 | 最大回撤 | 夏普 | 訓練期年化 | 訓練期夏普 | 驗證期年化 | 驗證期夏普 "
                  "| 交易數 | 勝率 | 平均每筆 | 平均天數 | 平均持股 |",
                  "|---|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for r in rs:
            a, tr, te, t = r["all"], r["train"] or {}, r["test"] or {}, r["trades"]
            lines.append(f"| {'當天收盤' if r['entry'] == 'close' else '隔天開盤'} | {r['slots']} | {r['exit']} "
                         f"| {'有' if r['filter'] else '—'} | {pc(a['cagr'])} | {pc(a['mdd'])} | {num2(a['sharpe'])} "
                         f"| {pc(tr.get('cagr'))} | {num2(tr.get('sharpe'))} | {pc(te.get('cagr'))} | {num2(te.get('sharpe'))} "
                         f"| {t['n']:,} | {pc(t['win_rate'])} | {pc(t['mean'], True)} | {t['days'] or '—'} | {pc(r['exposure'])} |")
    years = sorted({y for r in res["rows"] for y in r["yearly"]})
    lines += ["", "## 逐年報酬（各策略訓練期最好的變化）", "", "| | " + " | ".join(years) + " |", "|---|" + "---:|" * len(years)]
    if b:
        lines.append(f"| {BENCH} 買進持有 | " + " | ".join(pc(b["yearly"].get(y)) for y in years) + " |")
    for name, s in res["summary"].items():
        r = next(r for r in res["rows"] if r["name"] == name and best_label(r) == s["train_best"])
        lines.append(f"| {name} | " + " | ".join(pc(r["yearly"].get(y)) for y in years) + " |")
    lines += ["", "年化、回撤、夏普都是資金曲線算的（含現金部位，現金不計利息）。勝率、平均每筆是每筆交易扣成本後。"
              "回測只是歷史資料的統計，不構成投資建議。", ""]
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
    ap.add_argument("--out", default="out")
    ap.add_argument("--data", default=str(S.build_db.DATA_DIR), help=argparse.SUPPRESS)   # 測試用
    args = ap.parse_args(argv)

    store = S.Store(Path(args.data))
    cal = S.calendar(store)
    if not cal:
        raise SystemExit("data/taiex/ 沒有資料，無法決定交易日")
    end = cal[-1] if args.to == "auto" else args.to
    end_i = bisect.bisect_right(cal, end) - 1
    start_i = bisect.bisect_left(cal, args.start or cal[0])
    if end_i < start_i:
        raise SystemExit(f"{args.start}～{end} 沒有交易日")
    jobs = []
    for year in sorted({d[:4] for d in cal[start_i:end_i + 1]}):
        i0 = max(start_i, bisect.bisect_left(cal, f"{year}-01-01"))
        i1 = min(end_i, bisect.bisect_right(cal, f"{year}-12-31") - 1)
        jobs.append((args.data, cal[:end_i + 1], i0, i1, end_i, args.min_lots))

    cands = {}
    with ProcessPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for year, rows, sec in pool.map(run_year, jobs):
            for t, code, reg, names, feat, path in rows:
                cands.setdefault(t, []).append((code, reg, names, feat, path))
            print(f"  {year} {len(rows):,} 筆 {sec:.0f}s", file=sys.stderr, flush=True)

    days = cal[start_i:end_i + 1]
    cost = (args.fee, args.tax)
    rows = evaluate(days, cands, args.split, cost, args.slip)
    train = {d[:4] for d in days if d[:4] < args.split}
    test = {d[:4] for d in days if d[:4] >= args.split}
    beq = benchmark(store, days)
    bench = None if beq is None else {"all": metrics(days, beq), "train": metrics(days, beq, train) if train else None,
                                      "test": metrics(days, beq, test) if test else None, "yearly": yearly(days, beq)}
    res = {"generated_at": dt.datetime.now(S.TZ).isoformat(timespec="seconds"),
           "range": {"from": days[0], "to": days[-1], "days": len(days)},
           "train_years": sorted(train), "test_years": sorted(test),
           "cost": {"fee": args.fee, "tax": args.tax, "slip": args.slip}, "min_lots": args.min_lots,
           "rule": f"上市櫃普通股、前 20 日平均成交量至少 {args.min_lots} 張。資金分成 N 份、同一檔不重複持有；"
                   f"手續費買賣各 {args.fee}%、證交稅 {args.tax}%、滑價買賣各 {args.slip}%；還原權息；"
                   "收盤漲停（或隔天開盤漲停）買不到、跌停賣不掉；大盤濾網＝所屬大盤在 60 日均線下不開新倉。"
                   "沒考慮處置股、全額交割股、成交量占比。",
           "benchmark": bench, "summary": summarize(rows), "rows": rows}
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
