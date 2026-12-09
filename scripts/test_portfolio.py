"""portfolio.py 的測試：python -m unittest scripts/test_portfolio.py

- 價格路徑：漲停、跌停、停牌、月線旗標
- 模擬：持有天數、成本、檔數上限與排序、漲停買不到、跌停賣不掉、不重複持有、大盤濾網、隔天開盤買、
  停損、移動停利、停利、技術指標出場
- 技術指標：均線、連續紅黑 K、黃金交叉、KD、MACD、出場旗標
- 績效計算、整支程式跑得完
"""
import json
import sys
import tempfile
import unittest
from array import array
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import portfolio as P  # noqa: E402
import reliability as R  # noqa: E402
import signals  # noqa: E402
import technical as TA  # noqa: E402
from test_reliability import random_stocks  # noqa: E402
from test_signals import bizdays, make_data  # noqa: E402

DAYS = bizdays("2025-01-02", 40)


def path(closes, flags=None, opens=None):
    n = len(closes)
    return (array("f", closes), array("f", opens or closes), bytes(flags or [0] * n))


def plan(**kw):
    p = {"name": "A", "entry": "close", "slots": 2, "filter": False, "hold": 3, "stop": None, "trail": None,
         "take": None, "mask": 0}
    p.update(kw)
    return p


def cand(code, p, reg="up", yoy=10.0, names=("A",)):
    return (code, reg, names, yoy, None, p)


ROUND_TRIP = (1 - P.SLIP / 100) * (1 - (R.FEE + R.TAX) / 100) / ((1 + P.SLIP / 100) * (1 + R.FEE / 100))


class PricePath(unittest.TestCase):
    def test_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            closes = [100.0] * 25 + [110.0, 99.0, None, 99.0] + [99.0] * 5
            days = bizdays("2025-09-01", len(closes))
            make_data(tmp, days, {"1101": {"close": closes}})
            store = signals.Store(Path(tmp))
            s = signals.load_series(store, days, None, days[-1])["1101"]
            c, o, f = R.price_path(s, 24, days, len(days) - 1, n=6)
        self.assertEqual(len(c), 7)
        self.assertEqual(f[0], 0)
        self.assertTrue(f[1] & R.LIMIT_UP and f[1] & R.LIMIT_UP_OPEN)   # 100 -> 110
        self.assertTrue(f[2] & R.LIMIT_DOWN and f[2] & R.BELOW_MA20)    # 110 -> 99
        self.assertEqual(f[3], R.NOT_TRADED)
        self.assertAlmostEqual(c[3], 99.0)                              # 停牌沿用前一天
        self.assertFalse(f[4] & (R.LIMIT_UP | R.LIMIT_DOWN))
        self.assertTrue(f[4] & R.BELOW_MA20)

    def test_split_uses_reference_price(self):
        """一拆四：收盤從 100 變 25.5、參考價 25 -> 路徑漲 2%，不是跌 74.5%"""
        with tempfile.TemporaryDirectory() as tmp:
            closes = [100.0] * 25 + [25.5, 25.5]
            days = bizdays("2025-09-01", len(closes))
            make_data(tmp, days, {"1101": {"close": closes}})
            s = signals.load_series(signals.Store(Path(tmp)), days, None, days[-1])["1101"]
            q = s.at[days[25]]
            s.chg[q] = 0.5   # 交易所的漲跌價差是相對參考價 25
            s.pct[q] = 2.0
            c, _, f = R.price_path(s, 24, days, len(days) - 1, n=2)
        self.assertAlmostEqual(c[1] / c[0], 1.02, places=4)
        self.assertAlmostEqual(c[2] / c[0], 1.02, places=4)
        self.assertFalse(f[1] & R.LIMIT_DOWN)


class Simulate(unittest.TestCase):
    def test_hold_and_cost(self):
        sim = P.simulate(DAYS, {DAYS[0]: [cand("1101", path([100.0] * 10))]}, plan(slots=1))
        self.assertEqual(len(sim["trades"]), 1)
        code, entry, exit_day, ret, held = sim["trades"][0]
        self.assertEqual((code, entry, exit_day, held), ("1101", DAYS[0], DAYS[3], 3))
        self.assertAlmostEqual(ret, (ROUND_TRIP - 1) * 100, places=2)
        self.assertAlmostEqual(sim["equity"][-1], ROUND_TRIP, places=6)
        self.assertEqual(sim["exposure"][:3], [1.0, 1.0, 1.0])   # 買進當天收盤用買進價計值，成本在現金那邊
        self.assertEqual(sim["exposure"][3], 0.0)

    def test_open_entry_counts_entry_day_as_day_one(self):
        p = path([100.0, 100.0, 100.0, 120.0, 120.0], opens=[100.0, 100.0, 0, 0, 0])
        sim = P.simulate(DAYS, {DAYS[0]: [cand("1101", p)]}, plan(entry="open", slots=1))
        code, entry, exit_day, ret, held = sim["trades"][0]
        self.assertEqual((entry, exit_day, held), (DAYS[1], DAYS[3], 3))
        self.assertAlmostEqual(ret, (1.2 * ROUND_TRIP - 1) * 100, places=2)
        blocked = path([100.0] * 5, flags=[0, R.LIMIT_UP_OPEN, 0, 0, 0])
        self.assertEqual(P.simulate(DAYS, {DAYS[0]: [cand("1101", blocked)]}, plan(entry="open"))["trades"], [])

    def test_slots_rank_and_limit_up(self):
        flat = [100.0] * 10
        lu = path(flat, flags=[R.LIMIT_UP] + [0] * 9)
        cs = {DAYS[0]: [cand("1101", path(flat), yoy=5), cand("2330", lu, yoy=50), cand("2317", path(flat), yoy=30),
                        cand("3008", path(flat), yoy=None)]}
        ranked = P.ranked(cs, "A", "yoy", True)
        self.assertEqual([c[0] for c in ranked[DAYS[0]]], ["2330", "2317", "1101", "3008"])
        sim = P.simulate(DAYS, ranked, plan(slots=2))
        self.assertEqual(sorted(t[0] for t in sim["trades"]), ["1101", "2317"])   # 2330 漲停買不到，換下一檔

    def test_no_double_holding_and_filter(self):
        flat = path([100.0] * 10)
        cs = {DAYS[0]: [cand("1101", flat)], DAYS[1]: [cand("1101", flat)], DAYS[2]: [cand("2317", flat, reg="down")]}
        self.assertEqual([t[0] for t in P.simulate(DAYS, cs, plan())["trades"]], ["1101", "2317"])
        self.assertEqual([t[0] for t in P.simulate(DAYS, cs, plan(filter=True))["trades"]], ["1101"])
        self.assertEqual([t[0] for t in P.simulate(DAYS, cs, plan(name="B"))["trades"]], [])

    def test_limit_down_delays_exit(self):
        p = path([100.0, 100.0, 100.0, 90.0, 85.0, 85.0], flags=[0, 0, 0, R.LIMIT_DOWN, 0, 0])
        t = P.simulate(DAYS, {DAYS[0]: [cand("1101", p)]}, plan())["trades"][0]
        self.assertEqual((t[2], t[4]), (DAYS[4], 4))
        self.assertAlmostEqual(t[3], (0.85 * ROUND_TRIP - 1) * 100, places=2)

    def test_stop_and_trend(self):
        p = path([100.0, 95.0, 89.0, 89.0, 89.0] + [89.0] * 5, flags=[0, R.BELOW_MA20] + [0] * 8)
        cs = {DAYS[0]: [cand("1101", p)]}
        self.assertEqual(P.simulate(DAYS, cs, plan(hold=8, stop=10))["trades"][0][4], 2)
        self.assertEqual(P.simulate(DAYS, cs, plan(hold=8, mask=R.BELOW_MA20))["trades"][0][4], 1)
        self.assertEqual(P.simulate(DAYS, cs, plan(hold=8, mask=TA.BLACK3))["trades"][0][4], 8)
        self.assertEqual(P.simulate(DAYS, cs, plan(hold=8))["trades"][0][4], 8)

    def test_trailing_stop_and_take_profit(self):
        p = path([100.0, 110.0, 120.0, 105.0, 101.0, 130.0] + [130.0] * 4)
        cs = {DAYS[0]: [cand("1101", p)]}
        self.assertEqual(P.simulate(DAYS, cs, plan(hold=8, trail=10))["trades"][0][4], 3)   # 120 回落到 105（−12.5%）
        self.assertEqual(P.simulate(DAYS, cs, plan(hold=8, take=15))["trades"][0][4], 2)    # 漲到 120（+20%）

    def test_every_exit_is_defined(self):
        for _, entries, exits in P.GROUPS:
            for name, rank, desc in entries:
                self.assertIn(name, R.PRICE_ONLY)
                self.assertIn((rank, desc), P.RANK_WORD)
            for ex in exits:
                self.assertIn(ex, P.EXITS)

    def test_data_end_keeps_position(self):
        sim = P.simulate(DAYS[:3], {DAYS[0]: [cand("1101", path([100.0, 110.0, 120.0]))]}, plan(hold=10, slots=1))
        self.assertEqual(sim["trades"], [])
        self.assertAlmostEqual(sim["equity"][-1], 1.2 / (1 + P.SLIP / 100) / (1 + R.FEE / 100), places=5)


def fake_series(closes, opens=None):
    """technical.tech 需要的欄位（全部有交易、還原因子 1）"""
    n = len(closes)
    opens = opens or closes
    return SimpleNamespace(ac=list(closes), traded=list(range(n)), c=list(closes), o=list(opens),
                           h=[max(a, b) for a, b in zip(closes, opens)], l=[min(a, b) for a, b in zip(closes, opens)],
                           rsi=signals.wilder_rsi(list(closes)))


class Technical(unittest.TestCase):
    def test_helpers(self):
        self.assertEqual(TA.sma([1, 2, 3, 4], 2), [None, 1.5, 2.5, 3.5])
        self.assertEqual(TA.runs([True, True, False, True]), [1, 2, 0, 1])
        self.assertEqual(TA.ema([10, 10, 10], 3), [10, 10, 10])

    def test_candles_and_exit_flags(self):
        closes = [100.0] * 25 + [101, 102, 103, 102, 101, 100]
        opens = [100.0] * 25 + [100, 101, 102, 103, 102, 101]
        s = fake_series(closes, opens)
        f = TA.entry_feats(s, 27)
        self.assertEqual((f["red_run"], f["black_run"]), (3, 0))
        self.assertEqual(TA.entry_feats(s, 30)["black_run"], 3)
        self.assertTrue(TA.exit_flags(s, 30) & TA.BLACK3)
        self.assertFalse(TA.exit_flags(s, 29) & TA.BLACK3)
        self.assertTrue(TA.exit_flags(s, 29) & TA.BLACK2)
        self.assertTrue(TA.exit_flags(s, 30) & TA.BELOW_MA5)

    def test_crosses_and_oscillators(self):
        closes = [100.0 - i * 0.5 for i in range(40)] + [80.0 + i * 2 for i in range(30)]
        s = fake_series(closes)
        gc = [p for p in range(len(closes)) if TA.entry_feats(s, p)["gc_5_20"]]
        self.assertEqual(len(gc), 1)
        t = TA.tech(s)
        p = gc[0]
        self.assertTrue(t["ma5"][p] > t["ma20"][p] and t["ma5"][p - 1] <= t["ma20"][p - 1])
        self.assertTrue(TA.entry_feats(s, p)["above_ma20"])
        self.assertTrue(all(0 <= x <= 100 for x in t["k"] if x is not None))
        self.assertIsNone(t["hist"][32])
        self.assertIsNotNone(t["hist"][33])
        self.assertEqual(sum(1 for q in range(len(closes)) if TA.entry_feats(s, q)["macd_up"]), 1)
        self.assertTrue(any(TA.entry_feats(s, q)["kd_gc"] for q in range(40, 45)))


class Metrics(unittest.TestCase):
    def test_metrics_and_yearly(self):
        days = ["2024-12-31", "2025-06-30", "2025-12-31", "2026-06-30"]
        eq = [1.0, 0.8, 1.2, 1.5]
        m = P.metrics(days, eq, {"2025"})
        self.assertAlmostEqual(m["total"], 20.0)
        self.assertAlmostEqual(m["mdd"], -20.0)
        self.assertAlmostEqual(m["cagr"], 20.0, delta=0.1)
        self.assertEqual(P.yearly(days, eq), {"2024": 0.0, "2025": 20.0, "2026": 25.0})
        self.assertEqual(P.spearman([1, 2, 3, 4], [10, 20, 30, 40]), 1.0)
        self.assertEqual(P.spearman([1, 2, 3, 4], [4, 3, 2, 1]), -1.0)


class Main(unittest.TestCase):
    def test_runs_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            days = bizdays("2025-09-01", 170)
            codes = ["1101", "2330", "3008", "6488"]
            make_data(tmp, days, {**random_stocks(days, codes), "0050": {"close": [80] * len(days)}})
            out = Path(tmp) / "out"
            self.assertEqual(P.main(["--workers", "1", "--min-lots", "0", "--split", "2026", "--data", tmp,
                                     "--out", str(out)]), 0)
            res = json.loads((out / "portfolio_latest.json").read_text(encoding="utf-8"))
            self.assertEqual(len(res["rows"]), len(P.plans()))
            self.assertEqual(res["benchmark"]["all"]["total"], 0.0)
            self.assertTrue(any(r["trades"]["n"] for r in res["rows"]))
            self.assertIn("投資組合回測", (out / "portfolio_latest.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
