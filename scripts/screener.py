"""策略選股：照回測規則模擬持有幾個策略，列出每天要進場、出場的股票，給網頁「策略選股」區塊和排程任務用

用法：
    python scripts/screener.py                 # 最新交易日
    python scripts/screener.py --date 2026-12-10

- 每個策略是 portfolio.py 回測過的一組設定（進場條件、選股範圍、排序、出場、大盤濾網、最多 10 檔），
  候選股票與模擬都直接用 portfolio.candidates／portfolio.simulate，跟回測同一套
- 模擬持股從 START 收盤開始（空手），每次都從 START 重新模擬到指定的那天，所以每天的結果前後一致
- 輸出 site/data/screener/<年>/<日期>.json（會 commit 進 repo，留下每天的名單）：
  明天開盤要買的、今天出場的、目前持有的、今天符合進場條件的（含沒買的），以及給排程任務讀的 summary_md
- 只用公開的市場資料；不碰自選股、持股（自選股只存在瀏覽器）
- 結束代碼 0 完成、1 錯誤
"""
import argparse
import bisect
import datetime as dt
import json
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import portfolio as P  # noqa: E402
import reliability as R  # noqa: E402
import signals as S  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "site" / "data" / "screener"
START = "2026-12-09"   # 模擬持股從這天收盤開始（空手）；改了這個，之前保存的名單就跟新的模擬接不起來
SLOTS = 10
TRADES = 30            # 輸出最近幾筆已出場的交易
BACKTEST = "2016-04～2026-12 回測（最多 10 檔、手續費＋證交稅＋滑價；訓練期 2016～2022、驗證期 2023～2026）"

# rule 是 reliability.STRATEGIES 的名稱，排序依據取自 portfolio.MOMENTUM；exit 是 portfolio.EXITS 的名稱。
# 全部隔天開盤買（收盤後才知道訊號，照著做只能隔天開盤買）。
# backtest 是那組設定的結果（python scripts/portfolio.py --from 2016-04-01 的 out/portfolio_latest.json，處置股可買），
# 換策略或重跑回測後要手動更新
STRATEGIES = (
    {"id": "high_rev", "title": "新高＋營收成長", "rule": "新高●＋營收年增≥20%", "size": 150, "filter": True,
     "exit": "移動停利 15%（最多 250 天）", "desc": "收盤創 60 日新高（還原權息），且最新月營收年增率 ≥ 20%",
     "backtest": {"cagr": 24.3, "mdd": -23.9, "sharpe_train": 0.97, "sharpe_test": 1.81}},
    {"id": "breakout_vol", "title": "突破＋爆量", "rule": "突破 20 日高點＋量比≥1.5", "size": 50, "filter": False,
     "exit": "移動停利 15%（最多 250 天）", "desc": "收盤高於前 20 個交易日的最高價，且成交量 ≥ 前 20 日均量的 1.5 倍",
     "backtest": {"cagr": 21.2, "mdd": -26.0, "sharpe_train": 0.93, "sharpe_test": 1.67}},
    {"id": "golden_rev", "title": "黃金交叉＋營收", "rule": "黃金交叉 5/20＋營收年增>0", "size": 150, "filter": True,
     "exit": "持有 60 天", "desc": "5 日均線由下往上穿過 20 日均線（還原權息），且最新月營收年增率 > 0",
     "backtest": {"cagr": 21.2, "mdd": -31.0, "sharpe_train": 0.81, "sharpe_test": 1.43}},
    {"id": "big_high", "title": "大型股新高", "rule": "新高●", "size": 50, "filter": True,
     "exit": "持有 60 天", "desc": "收盤創 60 日新高（還原權息）",
     "backtest": {"cagr": 23.0, "mdd": -38.7, "sharpe_train": 0.87, "sharpe_test": 1.23}},
)
BENCH_NOTE = {"cagr": 21.2, "mdd": -34.0, "sharpe_train": 0.74, "sharpe_test": 1.42}   # 0050 同期
RANK = {name: (key, desc) for name, key, desc in P.MOMENTUM}
RANK_TEXT = {"yoy": "營收年增率高的優先", "ret20": "20 日漲幅大的優先"}
# 輸出的 days：買進後持有幾個交易日（買進當天算 0）；days_left：再幾個交易日到持有上限（到 0 那天收盤出場）


def exit_text(e):
    """portfolio.EXITS 的設定 -> 說明"""
    if e["trail"]:
        return f"收盤從持有期間最高收盤回落 {e['trail']}% 就賣，最多持有 {e['hold']} 個交易日"
    return f"持有 {e['hold']} 個交易日後賣出"


def market_regime(store, cal, i):
    """{'上市': {'close', 'ma60', 'up'}, '上櫃': {...}}：大盤收盤在 60 日均線之上 up＝True（跟回測的大盤濾網相同）"""
    closes = {m: [] for m in S.INDEX_TABLE}
    for d in cal[max(0, i - R.REGIME_MA + 1):i + 1]:
        got = S.index_close(store, d)
        for m in closes:
            closes[m].append(got.get(m))
    out = {}
    for m, w in closes.items():
        c = w[-1] if w else None
        if c is None or len(w) < R.REGIME_MA or None in w:
            out[m] = {"close": c, "ma60": None, "up": None}
            continue
        ma = sum(w) / len(w)
        out[m] = {"close": round(c, 2), "ma60": round(ma, 2), "up": c > ma}
    return out


def next_trading_day(store, day):
    """day 之後的下一個交易日（跳過週末與休市表的休市日）"""
    off, _, _ = S.holidays(store)
    d = dt.date.fromisoformat(day)
    while True:
        d += dt.timedelta(days=1)
        if d.weekday() < 5 and d.isoformat() not in off:
            return d.isoformat()


def last_k(s, day):
    """s 在 day 或之前最後一個有收盤價的位置"""
    k = s.at.get(day)
    if k is not None and s.c[k] is not None:
        return k
    ks = [j for j in s.traded if s.d[j] <= day]
    return ks[-1] if ks else None


def vol_ratio(s, k):
    """當天成交量 ÷ 前 20 日均量（跟 signals.py 相同）"""
    p = s.pos.get(k)
    if p is None or p < 20 or s.v[k] is None:
        return None
    vols = [s.v[j] for j in s.traded[p - 20:p] if s.v[j] is not None]
    return round(s.v[k] / (sum(vols) / 20), 2) if len(vols) == 20 and sum(vols) else None


def price_on(s, day, field="o"):
    """day 那天的原始開盤價（field＝'c' 為收盤價）；沒有交易為 None"""
    k = s.at.get(day)
    return None if k is None else getattr(s, field)[k]


def r2(v):
    return None if v is None else round(v, 2)


VALUATION = ("bwibbu_all", "tpex_bwibbu_all")   # 市值排名要用的淨值比（上市、上櫃都要有，不然排名會偏）


def screen(store, day=None, min_lots=R.MIN_LOTS, start=START, workers=2):
    """-> 網頁、排程任務用的 dict（欄位見 README「策略選股」）"""
    cal = S.calendar(store)
    if not cal:
        raise SystemExit("data/taiex/ 沒有資料，無法決定交易日")
    i = len(cal) - 1 if day is None else bisect.bisect_right(cal, day) - 1
    if i < 0 or (day and cal[i] != day):
        raise SystemExit(f"{day} 不是有資料的交易日")
    t = cal[i]
    missing = [ds for ds in VALUATION if not store.path(ds, t).exists()]
    if missing:   # 少了其中一個市場，市值排名就只排另一個市場，名單會錯；寧可不產生
        raise SystemExit(f"{t} 還沒有 {'、'.join(missing)}（算市值排名要用），先不產生名單")
    s0 = min(i, bisect.bisect_left(cal, start))
    days = cal[s0:i + 1]
    # 一年一段產生候選股票（記憶體不會隨模擬期間一直變大，好幾年可以同時跑）
    cands, prices = P.load_candidates(store.root, cal, s0, i, min_lots, workers, log=False)

    sims = []
    for x in STRATEGIES:
        key, desc = RANK[x["rule"]]
        ex = P.EXITS[x["exit"]]
        plan = {"name": x["rule"], "entry": "open", "slots": SLOTS, "filter": x["filter"], "screen_bit": 0,
                "size": x["size"], "no_disp": False, "rebalance": False, **ex}
        rk = P.ranked(cands, x["rule"], key, desc)
        sims.append((x, key, ex, rk, P.simulate(days, rk, prices, plan)))

    # 原始價格（名稱、收盤、買進價、量比）只載入要列出的股票，從最早的買進日（或 40 天前，量比要用）開始
    codes, first = set(), cal[max(0, i - 40)]
    for _, _, _, rk, sim in sims:
        codes.update(c[0] for c in rk.get(t, ()))
        codes.update(sim["positions"])
        for code, entry, *_ in sim["trades"][-TRADES:]:
            codes.add(code)
            first = min(first, entry)
        first = min([first] + [p.entry for p in sim["positions"].values()])
    lo = bisect.bisect_left(cal, first)
    series = S.load_series(store, cal[lo:i + 1], codes, t) if codes else {}

    nxt = next_trading_day(store, t)
    disp = P.disposition_periods(store, cal[max(0, i - 40):i + 1])
    notice = set()
    for ds in ("notice", "tpex_notice"):
        notice.update(store.rows(ds, t, None) or {})

    def base(code):
        s = series[code]
        k = last_k(s, t)
        flags = P.disp_flags(disp.get(code, ()), t, nxt)
        return {"code": code, "name": s.name[k], "market": s.market[k], "close": s.c[k],
                "pct": s.pct[k] if s.d[k] == t else None, "disposition": bool(flags & P.DISP_TODAY),
                "disposition_next": bool(flags & P.DISP_NEXT), "notice": code in notice}

    def cand_row(c):
        s = series[c[0]]
        return {**base(c[0]), "regime": c[1], "yoy": r2(c[3]), "ret20": r2(c[4]), "size": c[7],
                "vol_ratio": vol_ratio(s, s.at[t])}

    out = []
    for x, key, ex, rk, sim in sims:
        pos, eq = sim["positions"], sim["equity"][-1]

        def ok(c, x=x):
            return (x["rule"] in c[2] and (not x["filter"] or c[1] == "up") and P.in_size(c, x["size"])
                    and c[0] in prices)

        # 明天開盤要買：跟 simulate 一樣依序補到 10 檔、現金不到半份就停（開盤漲停買不到要到明天才知道）
        buys, cash, target = [], sim["cash"], eq / SLOTS
        for c in sim["pending"]:
            if len(pos) + len(buys) >= SLOTS:
                break
            if c[0] in pos or not ok(c):
                continue
            amt = min(target, cash)
            if amt < target / 2:
                break
            cash -= amt
            buys.append(cand_row(c))

        why = lambda w: P.EXIT_REASON[w].format(**ex)   # noqa: E731
        sells = [{**base(code), "entry": entry, "entry_price": price_on(series[code], entry), "ret": round(ret, 2),
                  "days": held - 1, "reason": why(w)}
                 for code, entry, sold, ret, held, w in sim["trades"] if sold == t]
        holdings = []
        for code, p in pos.items():
            s = series[code]
            k = last_k(s, t)
            j = len(days) - 1 - p.si
            row = {**base(code), "entry": p.entry, "entry_price": price_on(s, p.entry),
                   "ret": round((p.level / p.px - 1) * 100, 2), "days": j - p.ej, "days_left": max(0, ex["hold"] - j),
                   "unsold": code in sim["unsold"], "idle": p.idle}
            if ex["trail"]:   # 移動停利線換算成今天的原始價格
                row["trail_price"] = round(s.c[k] * p.peak * (1 - ex["trail"] / 100) / p.level, 2)
            holdings.append(row)
        holdings.sort(key=lambda r: (r["entry"], r["code"]))
        signals = [cand_row(c) for c in rk.get(t, ()) if P.in_size(c, x["size"])]
        trades = [{"code": c, "name": series[c].name[last_k(series[c], t)], "entry": e, "exit": d,
                   "entry_price": price_on(series[c], e), "exit_price": price_on(series[c], d, "c"), "ret": round(r, 2),
                   "days": n - 1, "reason": why(w)} for c, e, d, r, n, w in sim["trades"][-TRADES:]]
        out.append({"id": x["id"], "title": x["title"], "rule": x["rule"], "desc": x["desc"], "size": x["size"],
                    "filter": x["filter"], "exit": x["exit"], "exit_text": exit_text(ex), "rank": RANK_TEXT[key],
                    "backtest": x["backtest"], "slots": SLOTS, "equity": round((eq - 1) * 100, 2),
                    "buys": buys, "sells": sells, "holdings": holdings, "signals": signals, "trades": trades,
                    "closed": len(sim["trades"])})
    res = {"date": t, "generated_at": dt.datetime.now(S.TZ).isoformat(timespec="seconds"), "next_day": nxt,
           "start": days[0], "market": market_regime(store, cal, i), "min_lots": min_lots,
           "backtest_note": BACKTEST, "benchmark": BENCH_NOTE, "strategies": out}
    res["summary_md"] = to_markdown(res)
    return res


def px(v):
    return "—" if v is None else f"{v:g}"


def pc(v):
    return "—" if v is None else f"{v:+.1f}%"


def to_markdown(res):
    """給排程任務直接貼的摘要"""
    name = {"上市": "加權", "上櫃": "櫃買"}
    m = "、".join(f"{name[k]}{'在季線上' if x['up'] else '跌破季線'}" if x["up"] is not None else f"{name[k]}資料不足"
                 for k, x in res["market"].items())
    lines = [f"## 策略選股 {res['date']}（明天 {res['next_day']} 開盤執行）",
             f"大盤：{m}。模擬持股從 {res['start']} 收盤空手開始，每個策略最多 10 檔、每檔一成資金。", ""]
    for s in res["strategies"]:
        lines.append(f"### {s['title']}（市值前 {s['size']} 大；{s['rule']}；{s['exit']}"
                     f"{'；大盤濾網' if s['filter'] else ''}）")
        lines.append("- 買進：" + ("、".join(f"{x['code']} {x['name']}" for x in s["buys"]) or "無"))
        lines.append("- 賣出：" + ("、".join(f"{x['code']} {x['name']}（{x['entry'][5:]} 買進價 {px(x['entry_price'])}、"
                                          f"今天收盤 {px(x['close'])}，{x['reason']}，{pc(x['ret'])}）"
                                          for x in s["sells"]) or "無"))
        unsold = [x for x in s["holdings"] if x["unsold"] or x["idle"]]
        if unsold:
            lines.append("- 該賣但跌停／停牌賣不掉，明天再賣（停牌滿 20 天以最後收盤價出場）：" +
                         "、".join(f"{x['code']} {x['name']}" + (f"（停牌 {x['idle']} 天）" if x["idle"] else "")
                                  for x in unsold))
        lines.append(f"- 持有 {len(s['holdings'])}/{s['slots']} 檔" +
                     ("：" + "、".join(f"{x['code']} {x['name']}（買進價 {px(x['entry_price'])}，{pc(x['ret'])}）"
                                     for x in s["holdings"])
                      if s["holdings"] else "") + f"；模擬報酬 {pc(s['equity'])}")
        lines.append("")
    lines.append("回測以出場訊號當天收盤賣出；收盤後才知道訊號，實際上是隔天開盤賣，價格會有差。不構成投資建議。")
    return "\n".join(lines)


def write(res, out_dir=OUT_DIR):
    """寫入 <年>/<日期>.json；內容跟已經有的一樣（只差產生時間）就不寫，晚上再跑一次不會多一個 commit -> (路徑, 有沒有寫)"""
    p = Path(out_dir) / res["date"][:4] / f"{res['date']}.json"
    text = json.dumps(res, ensure_ascii=False, separators=(",", ":"))
    if p.exists():
        try:
            old = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            old = None
        if old is not None and {**old, "generated_at": None} == {**json.loads(text), "generated_at": None}:
            return p, False
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p, True


def write_dates(out_dir=OUT_DIR):
    """dates.json：有名單的日期（由舊到新），策略選股頁的日期選單用；沒變就不寫 -> 日期清單"""
    out = Path(out_dir)
    dates = sorted(f.stem for f in out.glob("[0-9][0-9][0-9][0-9]/[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].json"))
    p = out / "dates.json"
    text = json.dumps(dates, separators=(",", ":"))
    if not p.exists() or p.read_text(encoding="utf-8") != text:
        out.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return dates


def main(argv=None):
    ap = argparse.ArgumentParser(description="策略選股：照回測規則模擬持有，列出每天要進場、出場的股票")
    ap.add_argument("--date", help="哪一天（預設最新交易日）")
    ap.add_argument("--start", default=START, help=f"模擬持股從哪天收盤開始（預設 {START}）")
    ap.add_argument("--workers", type=int, default=2, help="同時跑幾個程序（一年一段，預設 2）")
    ap.add_argument("--min-lots", type=int, default=R.MIN_LOTS, help=argparse.SUPPRESS)   # 測試用
    ap.add_argument("--data", default=str(S.build_db.DATA_DIR), help="資料夾（預設 data/）")
    ap.add_argument("--out", default=str(OUT_DIR), help="輸出資料夾（預設 site/data/screener/）")
    args = ap.parse_args(argv)
    t0 = time.perf_counter()
    res = screen(S.Store(Path(args.data)), args.date, args.min_lots, args.start, args.workers)
    p, wrote = write(res, args.out)
    write_dates(args.out)
    print(f"{res['date']} " + "、".join(f"{x['title']} 買 {len(x['buys'])} 賣 {len(x['sells'])} 持有 {len(x['holdings'])}"
                                        for x in res["strategies"]) +
          f" -> {p}{'' if wrote else '（內容沒變，不重寫）'} {time.perf_counter() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:   # noqa: BLE001
        traceback.print_exc()
        sys.exit(1)
