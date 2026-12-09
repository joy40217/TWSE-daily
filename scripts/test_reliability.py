"""reliability.py 的測試：python -m unittest scripts/test_reliability.py

- 假資料跨年：分年載入的事件要跟 signals.py 回測（一次載入）逐筆相同，跑 main() 的筆數也要對得上
- 手寫事件：基準、命中率、優勢、同方向合併、逐年一致性、盤勢
"""
import json
import random
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reliability as R  # noqa: E402
import signals  # noqa: E402
from test_signals import bizdays, make_data, write  # noqa: E402


def random_stocks(days, codes, seed=7):
    """隨機漫步的股價、成交量、法人、融資，讓各種訊號都有機會出現"""
    rnd = random.Random(seed)
    out = {}
    for code in codes:
        c, closes, vols, fi, tr, mf = 100.0, [], [], [], [], []
        m = 5000
        for _ in days:
            c = round(max(5.0, c * (1 + rnd.gauss(0, 0.025))), 2)
            closes.append(c)
            vols.append(rnd.choice([400, 800, 1000, 1200, 3000]))
            fi.append(rnd.choice([-300, -50, 0, 60, 400]))
            tr.append(rnd.choice([-20, 0, 30]))
            m += rnd.choice([-150, -20, 30, 80, 600])
            mf.append(m)
        out[code] = {"market": "上櫃" if code.startswith("6") else "上市", "close": closes, "vol": vols,
                     "fi": fi, "tr": tr, "mf": mf}
    return out


class AgainstSignals(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.days = bizdays("2025-09-01", 170)   # 跨 2025、2026 兩年
        cls.codes = ["1101", "2330", "3008", "6488"]
        make_data(cls.root, cls.days, {**random_stocks(cls.days, cls.codes), "0050": {"close": [80] * len(cls.days)}})
        cls.store = signals.Store(cls.root)
        cls.cal = signals.calendar(cls.store)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_events_match_signals_backtest(self):
        out = self.root / "out_sig"
        signals.main(["--date", self.days[-1], "--watch", ",".join(self.codes), "--backtest",
                      "--backtest-days", str(len(self.days)), "--data", str(self.root), "--out", str(out)])
        bt = json.loads((out / "backtest_latest.json").read_text(encoding="utf-8"))
        ref = {(e["date"], e["code"], e["key"]): (e["level"], e["first"],
                                                  tuple((e["fwd"][f"{h}d"] or {}).get("x") for h in signals.HORIZONS))
               for e in bt["events"]}
        end = len(self.cal) - 1
        mine = {(d, code, key): (level, first, xs)
                for d, code, _, xs, evs, _, _ in R.chunk_events(self.store, self.cal, 0, end, end)
                for key, level, first in evs if code in self.codes}
        self.assertGreater(len(ref), 300)
        self.assertEqual(mine, ref)
        kinds = {k for _, _, k in ref}
        self.assertTrue({"high60", "low60", "vol_up", "inst_buy", "inst_sell"} <= kinds, kinds)

    def test_main_splits_years_without_losing_events(self):
        out = self.root / "out_rel"
        self.assertEqual(R.main(["--workers", "1", "--data", str(self.root), "--out", str(out)]), 0)
        res = json.loads((out / "reliability_latest.json").read_text(encoding="utf-8"))
        self.assertEqual(res["years"], ["2025", "2026"])
        self.assertEqual(res["codes"], len(self.codes) + 2)   # 加上假資料的 9990、9991；0050 不算
        end = len(self.cal) - 1
        rows = list(R.chunk_events(self.store, self.cal, 0, end, end))
        for x in res["signals"]:
            level = 2 if x["level"] == "●" else 1
            want = sum(1 for _, _, _, _, evs, _, _ in rows for k, lv, _ in evs if k == x["key"] and lv == level)
            c = x["all"]["5d"]
            self.assertEqual(c["n"] + c["pending"], want, x["key"])
            self.assertEqual(sum(v["5d"]["n"] + v["5d"]["pending"] for v in x["by_year"].values()), want)
        base = res["baseline"]["all"]["5d"]
        self.assertEqual(base["n"] + base["pending"], len(rows))
        self.assertEqual(base["pending"], 5 * len({r[1] for r in rows}))   # 最後 5 天還沒有結果
        md = (out / "reliability_latest.md").read_text(encoding="utf-8")
        self.assertIn("基準", md)
        self.assertIn("| 2025 | 2026 |", md)
        self.assertIn("買進角度", md)

    def test_buy_next_open_hold_h_days(self):
        end = len(self.cal) - 1
        rows = {(d, code): buys for d, code, _, _, _, buys, _ in R.chunk_events(self.store, self.cal, 0, end, end)}
        close = random_stocks(self.days, self.codes)["2330"]["close"]
        i = 100   # 第 i 天收盤看到訊號，第 i+1 天開盤買（假資料開盤＝收盤），持有 h 天在第 i+h 天收盤賣
        want = tuple(round((close[i + h] / close[i + 1] - 1) * 100, 4) for h in signals.HORIZONS)
        for got, w in zip(rows[(self.days[i], "2330")], want):
            self.assertAlmostEqual(got, w, places=3)
        self.assertEqual(rows[(self.days[-1], "2330")], (None, None, None))           # 還沒有隔天
        self.assertEqual(rows[(self.days[-2], "2330")][0] is None, False)            # 隔天買、當天賣
        self.assertEqual(rows[(self.days[-2], "2330")][1:], (None, None))

    def test_strategy_rows(self):
        end = len(self.cal) - 1
        rows = {(d, code): (evs, st) for d, code, _, _, evs, _, st in R.chunk_events(self.store, self.cal, 0, end, end)}
        close = random_stocks(self.days, self.codes)["2330"]["close"]
        i = 100
        _, st = rows[(self.days[i], "2330")]
        want = tuple(round((close[i + h] / close[i] - 1) * 100, 4) for h in R.SHZ)   # 當天收盤買
        for got, w in zip(st["close"], want):
            self.assertAlmostEqual(got, w, places=3)
        self.assertEqual(st["open"][0], round((close[i + 5] / close[i + 1] - 1) * 100, 4))
        for (d, code), (evs, st) in rows.items():
            if st is None:
                continue
            high = any(k == "high60" and lvl == 2 for k, lvl, _ in evs)
            self.assertEqual("新高●" in st["names"], high, (d, code))
        self.assertIsNone(rows[(self.days[5], "2330")][1])                        # 還沒有 20 天均量
        low = list(R.chunk_events(self.store, self.cal, 0, end, end, min_lots=5000))
        self.assertTrue(all(r[6] is None for r in low))                          # 門檻太高就沒有策略資料


class BuyThroughDividend(unittest.TestCase):
    def test_dividend_counts_as_return(self):
        days = bizdays("2026-01-05", 120)
        close = [100.0] * 100 + [95.0] * 20     # 第 100 天除息 5 元，之後收盤 95
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_data(root, days, {"1234": {"close": close, "ex": {100: (100, 95)}}})
            store = signals.Store(root)
            cal = signals.calendar(store)
            rows = {(d, code): buys for d, code, _, _, _, buys, _ in R.chunk_events(store, cal, 0, len(cal) - 1, len(cal) - 1)}
        self.assertEqual(rows[(days[97], "1234")], (0.0, 0.0, 0.0))   # 第 98 天買、拿到股息，還原後不賺不賠

    def test_net_cost(self):
        self.assertAlmostEqual(R.net(0), -0.5842, places=3)           # 不漲不跌也要付約 0.58% 成本
        self.assertAlmostEqual(R.net(10, fee=0, tax=0), 10)
        self.assertAlmostEqual(R.net(10, fee=0.1, tax=0.3), (1.1 * 0.996 / 1.001 - 1) * 100)


class Aggregation(unittest.TestCase):
    def rows(self):
        """手寫事件：(日期, 代號, 盤勢, (1/5/10 日超額), [(訊號, 等級, 新出現)], (買進角度 1/5/10 日報酬，未扣成本), 策略)"""
        x = lambda v: (v, v, v)  # noqa: E731

        def st(names, o, c):   # 策略：隔天開盤買 o、當天收盤買 c（5/10/20/60 日都一樣）
            return {"names": names, "open": (o,) * 4, "close": (c,) * 4}

        return [
            # 2024：基準 4 筆，2 筆跑贏
            ("2024-01-02", "1101", "up", x(2.0), [("high60", 2, True), ("vol_up", 2, False)], x(3.0), st(["新高●"], 3.0, 2.0)),
            ("2024-01-02", "1102", "up", x(-1.0), [("high60", 2, False)], x(0.3), st(["新高●"], 0.3, 1.0)),   # 0.3% 扣成本後虧
            ("2024-01-03", "1101", "down", x(3.0), [("low60", 2, True)], x(-2.0), st([], -2.0, -1.0)),
            ("2024-01-03", "1102", "down", x(-4.0), [], x(1.0), None),                                    # 成交量不夠
            # 2025：基準 2 筆，1 筆跑贏；最後一筆 pending
            ("2025-01-02", "1101", "up", x(1.0), [("high60", 2, True)], x(2.0), st(["新高●"], 2.0, 4.0)),
            ("2025-01-03", "1101", "up", (0.0, None, None), [("high60", 2, False)], (0.5, None, None),
             st(["新高●"], None, None)),
        ]

    def result(self, min_n=1, split="2025"):
        by_year = {}
        for r in self.rows():
            by_year.setdefault(r[0][:4], []).append(r)
        return R.report({y: R.aggregate(rs)[0] for y, rs in by_year.items()}, min_n, split=split)

    def test_strategies(self):
        st = self.result()["strategies"]
        self.assertEqual((st["train_years"], st["test_years"]), (["2024"], ["2025"]))
        b = st["baseline"]["open"]["all"]["5d"]
        self.assertEqual((b["n"], b["pending"], b["win_rate"]), (4, 1, 50.0))   # 成交量不夠的那筆不算
        hi = next(r for r in st["rows"] if r["name"] == "新高●")
        net = lambda *g: round(sum(R.net(x) for x in g) / len(g), 2)  # noqa: E731
        o = hi["open"]
        self.assertEqual((o["all"]["20d"]["n"], o["all"]["20d"]["pending"], o["all"]["20d"]["win_rate"]), (3, 1, 66.7))
        self.assertEqual(o["all"]["60d"]["mean"], net(3.0, 0.3, 2.0))
        self.assertEqual(o["train"]["60d"]["mean"], net(3.0, 0.3))
        self.assertEqual(o["test"]["60d"]["mean"], net(2.0))
        self.assertEqual(o["test"]["60d"]["mean_vs_base"], 0.0)                  # 2025 只有這一筆，跟基準一樣
        self.assertEqual(o["consistency"]["5d"], {"years": 2, "beat_base": 1, "positive": 2})
        self.assertEqual(hi["close"]["all"]["10d"]["mean"], net(2.0, 1.0, 4.0))
        inst = next(r for r in st["rows"] if r["name"] == "法人連買●")
        self.assertIsNone(inst["close"])                                         # 法人資料收盤後才公布，不能當天收盤買
        self.assertEqual(inst["open"]["all"]["5d"]["n"], 0)

    def test_baseline_hit_and_edge(self):
        res = self.result()
        b = res["baseline"]["all"]["5d"]
        self.assertEqual((b["n"], b["pending"], b["up_rate"], b["down_rate"]), (5, 1, 60.0, 40.0))
        self.assertEqual(b["mean_x"], 0.2)
        hi = next(x for x in res["signals"] if x["key"] == "high60")
        c = hi["all"]["5d"]
        self.assertEqual((c["n"], c["pending"], c["hit_rate"], c["base_hit_rate"], c["edge"]), (3, 1, 66.7, 60.0, 6.7))
        self.assertEqual(hi["first"]["5d"]["n"], 2)                     # 2024-01-02 1101、2025-01-02
        self.assertEqual(hi["by_year"]["2024"]["5d"]["edge"], 0.0)       # 1/2 對基準 2/4
        self.assertEqual(hi["by_year"]["2025"]["5d"]["edge"], 0.0)       # 1/1 對基準 1/1
        self.assertEqual(hi["consistency"]["5d"], {"years": 2, "positive": 0, "buy": {"years": 2, "positive": 0}})
        lo = next(x for x in res["signals"] if x["key"] == "low60")
        self.assertEqual((lo["all"]["5d"]["hit_rate"], lo["all"]["5d"]["base_hit_rate"]), (0.0, 40.0))
        self.assertEqual(lo["by_regime"]["down"]["5d"]["base_hit_rate"], 50.0)

    def test_buy_side(self):
        res = self.result()
        b = res["baseline"]["all"]["5d"]["buy"]
        self.assertEqual((b["n"], b["win_rate"]), (5, 60.0))           # 3.0、1.0、2.0 賺；0.3、−2.0 虧
        self.assertEqual(b["mean"], round(sum(R.net(g) for g in (3.0, 0.3, -2.0, 1.0, 2.0)) / 5, 2))
        hi = next(x for x in res["signals"] if x["key"] == "high60")["all"]["5d"]["buy"]
        self.assertEqual((hi["n"], hi["win_rate"], hi["base_win_rate"], hi["win_edge"]), (3, 66.7, 60.0, 6.7))
        self.assertEqual(hi["mean"], round(sum(R.net(g) for g in (3.0, 0.3, 2.0)) / 3, 2))
        self.assertEqual(res["baseline"]["all"]["1d"]["buy"]["n"], 6)  # 1 日的 pending 那筆也有買進報酬
        free = R.report({"2024": R.aggregate(self.rows()[:4])[0]}, 1, cost=(0, 0), split="2025")
        self.assertEqual(free["baseline"]["all"]["5d"]["buy"]["win_rate"], 75.0)   # 不算成本時 0.3% 也算賺

    def test_direction_dedupe_and_min_n(self):
        res = self.result(min_n=2)
        bull = res["by_direction"]["bull"]["all"]["5d"]
        self.assertEqual(bull["n"] + bull["pending"], 4)   # 1101 在 2024-01-02 兩個偏多訊號只算一筆
        self.assertEqual(res["by_direction"]["bull"]["first"]["5d"]["n"], 2)
        hi = next(x for x in res["signals"] if x["key"] == "high60")
        self.assertEqual(hi["consistency"]["5d"], {"years": 1, "positive": 0, "buy": {"years": 1, "positive": 0}})   # 2025 只有 1 筆，不算

    def test_markdown(self):
        res = {**self.result(), "range": {"from": "2024-01-02", "to": "2025-01-03", "days": 4},
               "universe": "測試", "codes": 2, "hit_rule": "測試", "min_n": 1, "cost": {"fee": 0.1425, "tax": 0.3},
               "strategy_rule": "測試"}
        md = R.to_markdown(res)
        self.assertIn("### 隔天開盤買、持有 20 天", md)
        self.assertIn("| 新高● | 3 | 66.7% |", md)
        self.assertNotIn("| 法人連買● | 0 |", md.split("### 當天收盤買")[1])   # 收盤買的表沒有法人條件
        self.assertIn("🟢60日新高 ● | 3 | 66.7% | 60.0% | +6.7", md)
        self.assertIn("| 🟢60日新高 ● | +0.0 | +0.0 |", md)
        self.assertIn("| 🟢60日新高 ● | 3 | 66.7% | 60.0% | +6.7 |", md)   # 買進角度那張表

    def test_strategy_conditions(self):
        f = {"sig": {"high60": (2, ""), "inst_buy": (1, ""), "vol_up": (2, "")}, "first": {"high60": True},
             "down_days": 0, "yoy": 25.0, "vol_ratio": 2.0, "t": {}}
        hit = [name for name, _, cond in R.STRATEGIES if cond(f)]
        self.assertEqual(hit, ["新高●", "新高●（第一次）", "新高●＋法人連買", "新高●＋營收年增>0", "新高●＋營收年增≥20%",
                               "新高●＋法人連買＋營收年增>0"])
        f = {"sig": {"low60": (2, ""), "vol_down": (2, "")}, "first": {}, "down_days": 6, "yoy": None,
             "vol_ratio": None, "t": {}}
        self.assertEqual([name for name, _, cond in R.STRATEGIES if cond(f)],
                         ["新低●", "爆量跌●", "連跌≥5天", "新低●＋爆量跌", "新低●＋連跌≥5天＋爆量跌"])
        f = {"sig": {}, "first": {}, "down_days": 0, "yoy": 5.0, "vol_ratio": 1.6,
             "t": {"gc_5_20": True, "break_hi20": True, "kd_gc": True, "k": 25.0, "above_ma60": True,
                   "prev_black_run": 3, "red_run": 1}}
        self.assertEqual([name for name, _, cond in R.STRATEGIES if cond(f)],
                         ["連 3 黑K後紅K", "黃金交叉 5/20", "黃金交叉 5/20＋營收年增>0", "KD 低檔黃金交叉",
                          "KD 低檔黃金交叉＋站上季線", "突破 20 日高點", "突破 20 日高點＋量比≥1.5"])

    def test_revenue_known_from_11th_of_next_month(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            header = ["出表日期", "資料年月", "公司代號", "公司名稱", "營業收入-去年同月增減(%)"]
            write(root / "monthly_revenue" / "2026" / "2026-02.csv", header, [["", "11502", "1101", "x", "-5.5"]])
            write(root / "tpex_monthly_revenue" / "2026" / "2026-03.csv", header, [["", "11503", "1101", "x", "30.2"]])
            rev = R.revenue_yoy(signals.Store(root), "2026-04-01", "2026-04-30")
        self.assertEqual(R.latest_yoy(rev, "1101", "2026-03-10"), None)     # 2 月營收 3/11 才算公布
        self.assertEqual(R.latest_yoy(rev, "1101", "2026-03-11"), -5.5)
        self.assertEqual(R.latest_yoy(rev, "1101", "2026-04-10"), -5.5)
        self.assertEqual(R.latest_yoy(rev, "1101", "2026-04-11"), 30.2)
        self.assertEqual(R.latest_yoy(rev, "9999", "2026-04-11"), None)

    def test_common_stock_codes(self):
        self.assertEqual([c for c in ("2330", "1101", "0050", "00632R", "006208", "9105", "910322", "6488")
                          if R.is_common(c)], ["2330", "1101", "9105", "6488"])


if __name__ == "__main__":
    unittest.main()
