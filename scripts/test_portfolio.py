"""portfolio.py 的測試：python -m unittest scripts/test_portfolio.py

- 每天價格：漲停、跌停、停牌、月線旗標、分割用參考價
- 模擬：持有天數、成本、檔數上限與排序、漲停買不到、跌停賣不掉、不重複持有、大盤濾網、隔天開盤買、
  停損、移動停利、停利、技術指標出場、基本面篩選、選股範圍（市值前幾大）、處置股不買、每月換股、等權基準
- 基本面：年初累計換近四季、公布期限、篩選條件、市值排名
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
import fundamentals as F  # noqa: E402
import portfolio as P  # noqa: E402
import reliability as R  # noqa: E402
import signals  # noqa: E402
import technical as TA  # noqa: E402
from test_reliability import random_stocks  # noqa: E402
from test_signals import bizdays, make_data, write  # noqa: E402

DAYS = bizdays("2025-01-02", 40)


def prices(closes, flags=None, opens=None, n=len(DAYS)):
    """收盤、旗標、開盤（從訊號那天起）-> simulate 的價格（補滿 n 天、之後都平盤）"""
    ratio = [1.0] + [b / a for a, b in zip(closes, closes[1:])]
    ofrac = [o / c if o else 0.0 for o, c in zip(opens or closes, closes)]
    flags = list(flags or [0] * len(closes))
    k = n - len(closes)
    return array("f", ratio + [1.0] * k), array("f", ofrac + [1.0] * k), array("H", flags + [0] * k)


def plan(**kw):
    p = {"name": "A", "entry": "close", "slots": 2, "filter": False, "hold": 3, "stop": None, "trail": None,
         "take": None, "mask": 0}
    p.update(kw)
    return p


def cand(code, reg="up", yoy=10.0, names=("A",), bits=0, roe=None, size=None, disp=0):
    return (code, reg, names, yoy, None, bits, roe, size, disp)


FLAT = prices([100.0] * 10)
ROUND_TRIP = (1 - P.SLIP / 100) * (1 - (R.FEE + R.TAX) / 100) / ((1 + P.SLIP / 100) * (1 + R.FEE / 100))


class PriceRows(unittest.TestCase):
    def test_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            closes = [100.0] * 25 + [110.0, 99.0, None, 99.0] + [99.0] * 5
            days = bizdays("2025-09-01", len(closes))
            make_data(tmp, days, {"1101": {"close": closes}})
            store = signals.Store(Path(tmp))
            s = signals.load_series(store, days, None, days[-1])["1101"]
            r, o, f = R.price_rows(s, days, 24, 30)
        self.assertEqual(len(r), 7)
        self.assertEqual(f[0], 0)
        self.assertTrue(f[1] & R.LIMIT_UP and f[1] & R.LIMIT_UP_OPEN)   # 100 -> 110
        self.assertAlmostEqual(r[1], 1.1, places=5)
        self.assertTrue(f[2] & R.LIMIT_DOWN and f[2] & R.BELOW_MA20)    # 110 -> 99
        self.assertEqual((f[3], r[3], o[3]), (R.NOT_TRADED, 1.0, 0.0))  # 停牌：價格不變
        self.assertAlmostEqual(r[4], 1.0)
        self.assertAlmostEqual(o[4], 1.0)
        self.assertFalse(f[4] & (R.LIMIT_UP | R.LIMIT_DOWN))
        self.assertTrue(f[4] & R.BELOW_MA20)

    def test_split_uses_reference_price(self):
        """一拆四：收盤從 100 變 25.5、參考價 25 -> 漲 2%，不是跌 74.5%"""
        with tempfile.TemporaryDirectory() as tmp:
            closes = [100.0] * 25 + [25.5, 25.5]
            days = bizdays("2025-09-01", len(closes))
            make_data(tmp, days, {"1101": {"close": closes}})
            s = signals.load_series(signals.Store(Path(tmp)), days, None, days[-1])["1101"]
            q = s.at[days[25]]
            s.chg[q] = 0.5   # 交易所的漲跌價差是相對參考價 25
            s.pct[q] = 2.0
            r, _, f = R.price_rows(s, days, 24, 26)
        self.assertAlmostEqual(r[1], 1.02, places=4)
        self.assertAlmostEqual(r[2], 1.0, places=4)
        self.assertFalse(f[1] & R.LIMIT_DOWN)


class Simulate(unittest.TestCase):
    def test_hold_and_cost(self):
        sim = P.simulate(DAYS, {DAYS[0]: [cand("1101")]}, {"1101": FLAT}, plan(slots=1))
        self.assertEqual(len(sim["trades"]), 1)
        code, entry, exit_day, ret, held, why = sim["trades"][0]
        self.assertEqual((code, entry, exit_day, held), ("1101", DAYS[0], DAYS[3], 3))
        self.assertAlmostEqual(ret, (ROUND_TRIP - 1) * 100, places=2)
        self.assertAlmostEqual(sim["equity"][-1], ROUND_TRIP, places=6)
        self.assertEqual(sim["exposure"][:3], [1.0, 1.0, 1.0])   # 買進當天收盤用買進價計值，成本在現金那邊
        self.assertEqual(sim["exposure"][3], 0.0)

    def test_open_entry_counts_entry_day_as_day_one(self):
        p = prices([100.0, 100.0, 100.0, 120.0, 120.0], opens=[100.0, 100.0, 0, 0, 0])
        sim = P.simulate(DAYS, {DAYS[0]: [cand("1101")]}, {"1101": p}, plan(entry="open", slots=1))
        code, entry, exit_day, ret, held, why = sim["trades"][0]
        self.assertEqual((entry, exit_day, held), (DAYS[1], DAYS[3], 3))
        self.assertAlmostEqual(ret, (1.2 * ROUND_TRIP - 1) * 100, places=2)
        blocked = prices([100.0] * 5, flags=[0, R.LIMIT_UP_OPEN, 0, 0, 0])
        self.assertEqual(P.simulate(DAYS, {DAYS[0]: [cand("1101")]}, {"1101": blocked}, plan(entry="open"))["trades"],
                         [])

    def test_open_entry_price_from_open(self):
        """隔天開盤 90、收盤 99 -> 買進價 90，報酬從 90 算"""
        p = prices([100.0, 99.0, 99.0, 99.0, 99.0], opens=[100.0, 90.0, 99.0, 99.0, 99.0])
        t = P.simulate(DAYS, {DAYS[0]: [cand("1101")]}, {"1101": p}, plan(entry="open", slots=1))["trades"][0]
        self.assertAlmostEqual(t[3], (99 / 90 * ROUND_TRIP - 1) * 100, places=2)

    def test_slots_rank_and_limit_up(self):
        lu = prices([100.0] * 10, flags=[R.LIMIT_UP] + [0] * 9)
        cs = {DAYS[0]: [cand("1101", yoy=5), cand("2330", yoy=50), cand("2317", yoy=30), cand("3008", yoy=None)]}
        px = {"1101": FLAT, "2330": lu, "2317": FLAT, "3008": FLAT}
        ranked = P.ranked(cs, "A", "yoy", True)
        self.assertEqual([c[0] for c in ranked[DAYS[0]]], ["2330", "2317", "1101", "3008"])
        sim = P.simulate(DAYS, ranked, px, plan(slots=2))
        self.assertEqual(sorted(t[0] for t in sim["trades"]), ["1101", "2317"])   # 2330 漲停買不到，換下一檔

    def test_no_double_holding_and_filter(self):
        px = {"1101": FLAT, "2317": FLAT}
        cs = {DAYS[0]: [cand("1101")], DAYS[1]: [cand("1101")], DAYS[2]: [cand("2317", reg="down")]}
        self.assertEqual([t[0] for t in P.simulate(DAYS, cs, px, plan())["trades"]], ["1101", "2317"])
        self.assertEqual([t[0] for t in P.simulate(DAYS, cs, px, plan(filter=True))["trades"]], ["1101"])
        self.assertEqual([t[0] for t in P.simulate(DAYS, cs, px, plan(name="B"))["trades"]], [])

    def test_screen_bit(self):
        px = {"1101": FLAT, "2317": FLAT}
        cs = {DAYS[0]: [cand("1101", bits=1), cand("2317", bits=3)]}
        self.assertEqual([t[0] for t in P.simulate(DAYS, cs, px, plan(screen_bit=2))["trades"]], ["2317"])
        self.assertEqual(len(P.simulate(DAYS, cs, px, plan(screen_bit=1))["trades"]), 2)

    def test_size_universe(self):
        px = {"1101": FLAT, "2317": FLAT, "3008": FLAT}
        cs = {DAYS[0]: [cand("1101", size=120), cand("2317", size=30), cand("3008")]}
        self.assertEqual(len(P.simulate(DAYS, cs, px, plan(slots=5))["trades"]), 3)
        self.assertEqual(sorted(t[0] for t in P.simulate(DAYS, cs, px, plan(slots=5, size=150))["trades"]), ["1101", "2317"])
        self.assertEqual([t[0] for t in P.simulate(DAYS, cs, px, plan(slots=5, size=50))["trades"]], ["2317"])

    def test_no_disposition(self):
        """當天收盤買看 DISP_TODAY、隔天開盤買看 DISP_NEXT；已持有的不受影響"""
        px = {"1101": FLAT, "2317": FLAT}
        cs = {DAYS[0]: [cand("1101", disp=P.DISP_TODAY), cand("2317", disp=P.DISP_NEXT)]}
        self.assertEqual(len(P.simulate(DAYS, cs, px, plan())["trades"]), 2)
        self.assertEqual([t[0] for t in P.simulate(DAYS, cs, px, plan(no_disp=True))["trades"]], ["2317"])
        self.assertEqual([t[0] for t in P.simulate(DAYS, cs, px, plan(entry="open", no_disp=True))["trades"]], ["1101"])

    def test_disp_flags(self):
        periods = {("2025-03-03", "2025-03-04", "2025-03-17")}
        self.assertEqual(P.disp_flags(periods, "2025-03-03", "2025-03-04"), P.DISP_NEXT)   # 3/3 收盤已公布、3/4 起處置
        self.assertEqual(P.disp_flags(periods, "2025-03-10", "2025-03-11"), P.DISP_TODAY | P.DISP_NEXT)
        self.assertEqual(P.disp_flags(periods, "2025-03-17", "2025-03-18"), P.DISP_TODAY)
        self.assertEqual(P.disp_flags(periods, "2025-02-28", "2025-03-03"), 0)               # 還沒公布
        late = {("2025-03-04", "2025-03-05", "2025-03-18")}
        self.assertEqual(P.disp_flags(late, "2025-03-04", "2025-03-05"), P.DISP_NEXT)
        self.assertEqual(P.disp_flags(late, "2025-03-03", "2025-03-04"), 0)

    def test_limit_down_delays_exit(self):
        p = prices([100.0, 100.0, 100.0, 90.0, 85.0, 85.0], flags=[0, 0, 0, R.LIMIT_DOWN, 0, 0])
        t = P.simulate(DAYS, {DAYS[0]: [cand("1101")]}, {"1101": p}, plan())["trades"][0]
        self.assertEqual((t[2], t[4]), (DAYS[4], 4))
        self.assertAlmostEqual(t[3], (0.85 * ROUND_TRIP - 1) * 100, places=2)

    def test_stop_and_trend(self):
        px = {"1101": prices([100.0, 95.0, 89.0, 89.0, 89.0] + [89.0] * 5, flags=[0, R.BELOW_MA20] + [0] * 8)}
        cs = {DAYS[0]: [cand("1101")]}
        self.assertEqual(P.simulate(DAYS, cs, px, plan(hold=8, stop=10))["trades"][0][4], 2)
        self.assertEqual(P.simulate(DAYS, cs, px, plan(hold=8, mask=R.BELOW_MA20))["trades"][0][4], 1)
        self.assertEqual(P.simulate(DAYS, cs, px, plan(hold=8, mask=TA.BLACK3))["trades"][0][4], 8)
        self.assertEqual(P.simulate(DAYS, cs, px, plan(hold=8))["trades"][0][4], 8)

    def test_exit_reasons(self):
        px = {"1101": prices([100.0, 95.0, 89.0, 89.0, 89.0] + [89.0] * 5, flags=[0, R.BELOW_MA20] + [0] * 8)}
        cs = {DAYS[0]: [cand("1101")]}
        why = lambda **kw: P.simulate(DAYS, cs, px, plan(**kw))["trades"][0][5]   # noqa: E731
        self.assertEqual(why(hold=8, stop=10), "stop")
        self.assertEqual(why(hold=8, mask=R.BELOW_MA20), "mask")
        self.assertEqual(why(hold=8), "hold")
        self.assertEqual(why(hold=8, trail=10), "trail")
        self.assertEqual(set(P.EXIT_REASON), {"hold", "stop", "trail", "take", "mask", "rebal", "idle"})

    def test_long_suspension_exits_at_last_close(self):
        """停牌（下市）連續 IDLE_EXIT 天就以最後收盤價出場；停牌期間該賣也賣不掉的列在 unsold"""
        px = {"1101": prices([100.0, 90.0] + [90.0] * (P.IDLE_EXIT + 1),   # 第 2 天起停牌（收盤倍數 1）
                             flags=[0, 0] + [R.NOT_TRADED] * (P.IDLE_EXIT + 1))}
        sim = P.simulate(DAYS, {DAYS[0]: [cand("1101")]}, px, plan(hold=10 ** 6))
        code, entry, out, ret, held, why = sim["trades"][0]
        self.assertEqual((out, held, why), (DAYS[1 + P.IDLE_EXIT], 1 + P.IDLE_EXIT, "idle"))
        self.assertAlmostEqual(ret, (0.9 * ROUND_TRIP - 1) * 100, places=2)
        # 停牌期間碰到持有上限：該賣但賣不掉，到第 IDLE_EXIT 天才出場
        sim = P.simulate(DAYS[:6], {DAYS[0]: [cand("1101")]}, {k: tuple(a[:6] for a in v) for k, v in px.items()},
                         plan(hold=3))
        self.assertEqual(sim["trades"], [])
        self.assertEqual(sim["unsold"], {"1101"})
        self.assertEqual(list(sim["positions"]), ["1101"])

    def test_trailing_stop_and_take_profit(self):
        px = {"1101": prices([100.0, 110.0, 120.0, 105.0, 101.0, 130.0] + [130.0] * 4)}
        cs = {DAYS[0]: [cand("1101")]}
        self.assertEqual(P.simulate(DAYS, cs, px, plan(hold=8, trail=10))["trades"][0][4], 3)   # 120 回落到 105
        self.assertEqual(P.simulate(DAYS, cs, px, plan(hold=8, take=15))["trades"][0][4], 2)    # 漲到 120（+20%）

    def test_monthly_rebalance(self):
        """月初挑 ROE 最高的 2 檔；下個月初 1101 掉出名單 -> 賣掉、換 3008；2317 留著不動"""
        px = {c: FLAT for c in ("1101", "2317", "3008")}
        names = (P.REBAL,)
        cs = {DAYS[0]: [cand("1101", names=names, roe=30), cand("2317", names=names, roe=20),
                        cand("3008", names=names, roe=10)],
              DAYS[20]: [cand("3008", names=names, roe=40), cand("2317", names=names, roe=20),
                         cand("1101", names=names, roe=5)]}
        ranked = P.ranked(cs, P.REBAL, "roe", True)
        sim = P.simulate(DAYS, ranked, px, plan(name=P.REBAL, rebalance=True, **P.NO_EXIT))
        self.assertEqual([(t[0], t[2], t[4]) for t in sim["trades"]], [("1101", DAYS[20], 20)])
        self.assertAlmostEqual(sim["exposure"][-1], 1.0, places=2)
        sim = P.simulate(DAYS, ranked, px, plan(name=P.REBAL, rebalance=True, screen_bit=1, **P.NO_EXIT))
        self.assertEqual(sim["trades"], [])   # 沒有一檔通過篩選：不買

    def test_every_exit_is_defined(self):
        for group, entries, exits in P.GROUPS:
            for name, rank, desc in entries:
                self.assertIn(name, R.PRICE_ONLY)
                self.assertIn((rank, desc), P.RANK_WORD)
            for ex in exits + P.SCREEN_EXITS[group]:
                self.assertIn(ex, P.EXITS)

    def test_equal_weight(self):
        """月初等權買進兩檔：一檔每天 +1%、一檔不動；下個月初重新分配"""
        up = prices([100.0 * 1.01 ** k for k in range(len(DAYS))])
        px = {"1101": up, "2317": FLAT, "3008": up}
        names = (P.REBAL,)
        cs = {DAYS[0]: [cand("1101", names=names, size=10), cand("2317", names=names, size=80), cand("3008")],
              DAYS[20]: [cand("2317", names=names, size=80)]}
        eq = P.equal_weight(DAYS, cs, px)
        self.assertEqual(eq[0], 1.0)
        self.assertAlmostEqual(eq[20], (1.01 ** 20 + 1) / 2, places=4)
        self.assertAlmostEqual(eq[-1], eq[20], places=4)   # 第二個月只有不動的那檔
        eq = P.equal_weight(DAYS, cs, px, size=50)          # 只有市值前 50 大：第一個月只有 1101、第二個月沒有股票
        self.assertAlmostEqual(eq[20], 1.01 ** 20, places=4)
        self.assertAlmostEqual(eq[-1], eq[20], places=4)

    def test_long_hold(self):
        """持有上限可以超過 60 天：一路上漲的股票抱滿 250 天，跌破季線（最多 120 天）在第 120 天賣"""
        days = bizdays("2024-01-02", 300)
        px = {"1101": prices([100.0 * 1.001 ** k for k in range(300)], n=300)}
        cs = {days[0]: [cand("1101")]}
        for name, held in (("持有 250 天", 250), ("跌破季線（最多 120 天）", 120)):
            t = P.simulate(days, cs, px, plan(slots=1, **P.EXITS[name]))["trades"][0]
            self.assertEqual(t[4], held)
            self.assertAlmostEqual(t[3], (1.001 ** held * ROUND_TRIP - 1) * 100, places=1)

    def test_data_end_keeps_position(self):
        px = {"1101": prices([100.0, 110.0, 120.0], n=3)}
        sim = P.simulate(DAYS[:3], {DAYS[0]: [cand("1101")]}, px, plan(hold=10, slots=1))
        self.assertEqual(sim["trades"], [])
        self.assertAlmostEqual(sim["equity"][-1], 1.2 / (1 + P.SLIP / 100) / (1 + R.FEE / 100), places=5)


class Fundamentals(unittest.TestCase):
    def test_ttm_and_availability(self):
        """年初累計 -> 單季 -> 近四季；Q3 從 11/15 起才用、年報從隔年 4/1 起"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for y in (2024, 2025):
                mult = 2 if y == 2025 else 1
                for q in (1, 2, 3, 4):
                    if (y, q) > (2025, 3):
                        continue
                    rev, ni = 100 * q * mult, 10 * q * mult   # 年初累計：每季 100（2025 年 200）、淨利 10（20）
                    write(root / "income_statement" / str(y) / f"{y}-Q{q}.csv",
                          ["公司代號", "公司名稱", "營業收入", "營業毛利（毛損）", "營業利益（損失）",
                           "淨利（損）歸屬於母公司業主"], [["2330", "A", rev, rev / 2, rev / 5, ni]])
                    write(root / "balance_sheet" / str(y) / f"{y}-Q{q}.csv",
                          ["公司代號", "公司名稱", "資產總計", "負債總計", "歸屬於母公司業主之權益合計"],
                          [["2330", "A", 1000, 304, 500]])
            fund = F.load(signals.Store(root), 2025, 2025)
        self.assertIsNone(F.latest(fund, "2330", "2025-03-31")["roe"])   # 2024 年報還沒公布、Q3 的近四季不滿
        m = F.latest(fund, "2330", "2025-04-01")                   # 2024 年報
        self.assertEqual((m["ttm_rev"], m["ttm_ni"], m["roe"], m["debt"]), (400, 40, 8.0, 30.4))
        self.assertEqual(F.latest(fund, "2330", "2025-11-14"), F.latest(fund, "2330", "2025-09-01"))
        m = F.latest(fund, "2330", "2025-11-15")                   # 2025 Q3：2024 Q4 ＋ 2025 Q1～Q3
        self.assertEqual((m["ttm_rev"], m["ttm_ni"]), (100 + 600, 10 + 60))
        self.assertEqual((m["gm"], m["om"]), (50.0, 20.0))

    def test_size_ranks(self):
        fund = {"2330": (["2025-05-16"], [{"eq": 1000}]), "2317": (["2025-05-16"], [{"eq": 3000}]),
                "3008": (["2025-08-31"], [{"eq": 100000}]), "1101": (["2025-05-16"], [{"eq": -5}])}
        val = {"2330": (20, 5.0, 1), "2317": (10, 1.0, 1), "3008": (10, 2.0, 1), "1101": (None, 1.0, 1),
               "0050": (None, 1.0, 1)}
        r = F.size_ranks(fund, val, "2025-06-02", keep=lambda c: not c.startswith("00"))
        self.assertEqual(r, {"2330": 1, "2317": 2})   # 3008 季報還沒公布、1101 權益為負、0050 不是普通股

    def test_screen_bits(self):
        good = {"roe": 15, "om": 5, "debt": 40}
        self.assertEqual(F.screen_bits(good, 3, 15), 7)
        self.assertEqual(F.screen_bits(good, -1, 25), 1)
        self.assertEqual(F.screen_bits(good, None, None), 1)
        self.assertEqual(F.screen_bits({**good, "debt": 70}, 3, 15), 0)
        self.assertEqual(F.screen_bits({**good, "roe": None}, 3, 15), 0)
        self.assertEqual(F.screen_bits(None, 3, 15), 0)
        rev = {"2330": (["2025-02-11", "2025-03-11", "2025-04-11"], [10.0, -4.0, 6.0])}
        self.assertIsNone(F.yoy_avg3(rev, "2330", "2025-04-10"))
        self.assertAlmostEqual(F.yoy_avg3(rev, "2330", "2025-04-11"), 4.0)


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
            self.assertEqual(set(res["benchmark_ew"]), {u for u, _ in P.SIZE_LIST})
            self.assertIsNotNone(res["benchmark_ew"]["全部"]["all"]["total"])
            self.assertIn(P.EW_LABEL, (out / "portfolio_latest.md").read_text(encoding="utf-8"))
            self.assertTrue(any(r["trades"]["n"] for r in res["rows"]))
            self.assertIn("投資組合回測", (out / "portfolio_latest.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
