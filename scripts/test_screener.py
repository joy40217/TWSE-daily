"""策略選股的測試：python -m unittest scripts/test_screener.py"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reliability as R  # noqa: E402
import screener as SC  # noqa: E402
from test_signals import bizdays, make_data, write  # noqa: E402

DAYS = bizdays("2025-09-01", 170)   # 到 2026-04 底，2025 Q3 季報（11/15 起）可以用
N = len(DAYS)
START = DAYS[-25]                   # 模擬持股從這天收盤開始


def slash(day):
    """2026-04-24 -> 115/04/24（處置股檔案的民國日期）"""
    return f"{int(day[:4]) - 1911}/{day[5:7]}/{day[8:]}"


def add_fundamentals(root, days, equity):
    """2025 Q1～Q3 季報（只有權益會用到）與 days 每天的淨值比 1，市值就是權益"""
    for q in (1, 2, 3):
        rows = [[c, c, 100 * q, 50 * q, 20 * q, 10 * q] for c in equity]
        write(root / "income_statement" / "2025" / f"2025-Q{q}.csv",
              ["公司代號", "公司名稱", "營業收入", "營業毛利（毛損）", "營業利益（損失）", "淨利（損）歸屬於母公司業主"], rows)
        write(root / "balance_sheet" / "2025" / f"2025-Q{q}.csv",
              ["公司代號", "公司名稱", "資產總計", "負債總計", "歸屬於母公司業主之權益合計"],
              [[c, c, eq * 2, eq, eq] for c, eq in equity.items()])
    for day in days:
        for prefix, market in (("", "上市"), ("tpex_", "上櫃")):
            write(root / f"{prefix}bwibbu_all" / day[:4] / f"{day}.csv", ["Code", "Name", "PEratio", "DividendYield", "PBratio"],
                  [[c, c, 10, 1, 1] for c in equity if c.startswith("6") == (market == "上櫃")])


def jump_at(i, after=None):
    """第 i 天收盤從 50 跳到 60、量是前 20 天的 3 倍（突破 20 日高點＋量比≥1.5），之後照 after 走（預設停在 60）"""
    after = after or []
    closes = [50] * i + [60] + after + [60] * (N - i - 1 - len(after))
    return {"close": closes, "vol": [1000] * i + [3000] + [1000] * (N - i - 1)}


class Screen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = cls.root = Path(cls.tmp.name)
        t = DAYS[-1]
        make_data(root, DAYS, {
            "2330": jump_at(N - 1), "2317": jump_at(N - 1), "6488": {**jump_at(N - 1), "market": "上櫃"},
            "3008": jump_at(N - 20, [60] * 17 + [55, 50]),   # 隔天開盤買 60，最後一天 50（從高點回落 16.7%）出場
            "2412": jump_at(N - 10),                     # 隔天開盤買 60，還在持有
            "1101": {"close": [50] * N}},
            notice={(t, "上市"): [("2317", "測試")]})
        # 3008 最後兩天 55、50：每天跌不到 9.5%，不是跌停
        # 2317 前一天公布、明天起處置（make_data 的處置檔沒有公布日期，這裡自己寫）
        write(root / "disposition" / t[:4] / f"{t}.csv", ["公布日期", "證券代號", "證券名稱", "處置起迄時間", "處置措施"],
              [[slash(DAYS[-2]), "2317", "2317", f"{slash(DAYS[-1])}～{slash('2026-12-31')}", "測試"]])
        # 市值：6488 > 2330 > 2317 > 3008 > 2412 > 1101
        add_fundamentals(root, DAYS[-30:], {"6488": 9000, "2330": 5000, "2317": 3000, "3008": 2000, "2412": 1500,
                                            "1101": 1000})
        cls.res = SC.screen(SC.S.Store(root), min_lots=0, start=START)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def strategy(self, sid, res=None):
        return next(s for s in (res or self.res)["strategies"] if s["id"] == sid)

    def test_buys_tomorrow(self):
        s = self.strategy("breakout_vol")   # 沒有大盤濾網
        self.assertEqual([x["code"] for x in s["buys"]], ["2317", "2330", "6488"])   # 20 日漲幅一樣，依代號
        x = {x["code"]: x for x in s["buys"]}
        self.assertEqual((x["2330"]["close"], x["2330"]["ret20"], x["2330"]["vol_ratio"]), (60, 20.0, 3.0))
        self.assertEqual({c: x[c]["size"] for c in x}, {"6488": 1, "2330": 2, "2317": 3})
        self.assertEqual(x["6488"]["market"], "上櫃")
        self.assertEqual([x["code"] for x in s["signals"]], ["2317", "2330", "6488"])
        # 有大盤濾網的：指數持平（沒有在均線之上）不買，但還是列在符合條件
        s = self.strategy("big_high")
        self.assertEqual(s["buys"], [])
        self.assertEqual({x["code"] for x in s["signals"]}, {"2317", "2330", "6488", "2412"})   # 2412 收盤等於 60 日最高也算新高

    def test_sell_and_hold(self):
        s = self.strategy("breakout_vol")
        self.assertEqual([(x["code"], x["entry"], x["entry_price"], x["close"], x["days"], x["reason"]) for x in s["sells"]],
                         [("3008", DAYS[-19], 60, 50, 18, "從最高收盤回落 15%")])
        self.assertEqual((s["trades"][0]["entry_price"], s["trades"][0]["exit_price"]), (60, 50))
        self.assertAlmostEqual(s["sells"][0]["ret"], (50 / 60 * 0.999 * (1 - 0.001425 - 0.003) / 1.001 / 1.001425 - 1) * 100,
                               places=1)
        h = s["holdings"]
        self.assertEqual([(x["code"], x["entry"], x["entry_price"], x["days"], x["trail_price"]) for x in h],
                         [("2412", DAYS[-9], 60, 8, 51.0)])
        self.assertEqual(h[0]["ret"], 0.0)
        self.assertEqual(h[0]["days_left"], 250 - 9)
        self.assertEqual(s["closed"], 1)

    def test_full_slots(self):
        """已經持有幾檔，明天只補到 slots 檔"""
        old = SC.SLOTS
        try:
            SC.SLOTS = 2
            res = SC.screen(SC.S.Store(self.root), min_lots=0, start=START)
        finally:
            SC.SLOTS = old
        s = self.strategy("breakout_vol", res)
        self.assertEqual([x["code"] for x in s["holdings"]], ["2412"])
        self.assertEqual([x["code"] for x in s["buys"]], ["2317"])

    def test_flags(self):
        x = {x["code"]: x for x in self.strategy("breakout_vol")["buys"]}
        self.assertTrue(x["2317"]["notice"])
        self.assertFalse(x["2330"]["notice"])
        self.assertTrue(x["2317"]["disposition"] and x["2317"]["disposition_next"])
        self.assertFalse(x["2330"]["disposition"] or x["2330"]["disposition_next"])
        self.assertEqual(x["2330"]["regime"], "down")

    def test_meta(self):
        r = self.res
        self.assertEqual((r["date"], r["next_day"], r["start"]), (DAYS[-1], "2026-04-27", START))
        self.assertEqual(r["market"]["上市"], {"close": 100, "ma60": 100, "up": False})
        self.assertEqual([s["id"] for s in r["strategies"]], [s["id"] for s in SC.STRATEGIES])
        for s in r["strategies"]:
            self.assertIn(s["rule"], {name for name, _, _ in R.STRATEGIES})
            self.assertIn(s["exit"], SC.P.EXITS)
            self.assertNotIn("1101", [x["code"] for x in s["signals"]])
        self.assertIn("買進：2317 N2317、2330 N2330、6488 N6488", r["summary_md"])
        self.assertIn(f"賣出：3008 N3008（{DAYS[-19][5:]} 買進價 60、今天收盤 50，從最高收盤回落 15%", r["summary_md"])
        self.assertIn("2412 N2412（買進價 60，+0.0%）", r["summary_md"])

    def test_size_limit(self):
        """市值前 N 大以外的不買、不列"""
        old = SC.STRATEGIES
        try:
            SC.STRATEGIES = tuple({**s, "size": 2} for s in old)
            res = SC.screen(SC.S.Store(self.root), min_lots=0, start=START)
        finally:
            SC.STRATEGIES = old
        s = self.strategy("breakout_vol", res)
        self.assertEqual([x["code"] for x in s["buys"]], ["2330", "6488"])
        self.assertEqual(s["holdings"] + s["sells"], [])

    def test_start_after_date(self):
        """起始日在指定日期之後：只模擬那一天（空手）"""
        res = SC.screen(SC.S.Store(self.root), DAYS[-2], min_lots=0, start=DAYS[-1])
        self.assertEqual(res["start"], DAYS[-2])
        self.assertEqual(self.strategy("breakout_vol", res)["holdings"], [])

    def test_chunks_across_years(self):
        """模擬期間跨年時一年一段產生候選股票、接起來，結果跟只模擬最近一段一樣（之前都沒有訊號）"""
        res = SC.screen(SC.S.Store(self.root), min_lots=0, start=DAYS[0], workers=2)
        self.assertEqual(res["start"], DAYS[0])
        for a, b in zip(res["strategies"], self.res["strategies"]):
            for k in ("buys", "sells", "holdings", "signals", "trades"):
                self.assertEqual(a[k], b[k], (a["id"], k))

    def test_missing_valuation(self):
        """當天還沒有本益比、淨值比（上市或上櫃）就不產生名單，免得市值排名只排一個市場"""
        with self.assertRaises(SystemExit) as e:
            SC.screen(SC.S.Store(self.root), DAYS[-31], min_lots=0, start=DAYS[-35])
        self.assertIn("bwibbu_all", str(e.exception))
        p = self.root / "tpex_bwibbu_all" / DAYS[-1][:4] / f"{DAYS[-1]}.csv"
        p.rename(p.with_suffix(".bak"))
        try:
            with self.assertRaises(SystemExit) as e:
                SC.screen(SC.S.Store(self.root), min_lots=0, start=START)
            self.assertIn("tpex_bwibbu_all", str(e.exception))
            self.assertNotIn("、", str(e.exception).split("還沒有")[1].split("（")[0])
        finally:
            p.with_suffix(".bak").rename(p)

    def test_write_skips_unchanged(self):
        out = self.root / "w"
        self.assertTrue(SC.write(self.res, out)[1])
        self.assertFalse(SC.write({**self.res, "generated_at": "later"}, out)[1])   # 只差產生時間
        self.assertTrue(SC.write({**self.res, "next_day": "x"}, out)[1])

    def test_main_writes_file(self):
        out = self.root / "site"
        self.assertEqual(SC.main(["--data", str(self.root), "--out", str(out), "--date", DAYS[-1], "--start", START]), 0)
        res = json.loads((out / DAYS[-1][:4] / f"{DAYS[-1]}.json").read_text(encoding="utf-8"))
        self.assertEqual(res["date"], DAYS[-1])
        self.assertEqual(json.loads((out / "dates.json").read_text(encoding="utf-8")), [DAYS[-1]])

    def test_write_dates(self):
        out = self.root / "d"
        for d in ("2026-12-10", "2025-01-02", "2026-12-09"):
            (out / d[:4]).mkdir(parents=True, exist_ok=True)
            (out / d[:4] / f"{d}.json").write_text("{}", encoding="utf-8")
        (out / "2026" / "notes.json").write_text("{}", encoding="utf-8")   # 不是日期的檔案不算
        self.assertEqual(SC.write_dates(out), ["2025-01-02", "2026-12-09", "2026-12-10"])
        self.assertEqual(json.loads((out / "dates.json").read_text(encoding="utf-8")), ["2025-01-02", "2026-12-09", "2026-12-10"])

    def test_unknown_day(self):
        with self.assertRaises(SystemExit):
            SC.screen(SC.S.Store(self.root), "2025-08-30")


class Exits(unittest.TestCase):
    """持有上限出場的原因、停牌賣不掉"""

    def test_hold_limit_and_suspension(self):
        old = SC.STRATEGIES
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            held = jump_at(N - 12)
            held["close"][-3:] = [None] * 3   # 最後 3 天停牌：持有滿 10 天時賣不掉
            make_data(root, DAYS, {"2330": jump_at(N - 11), "2317": held})
            add_fundamentals(root, DAYS[-30:], {"2330": 5000, "2317": 3000})
            try:
                SC.STRATEGIES = ({**old[1], "id": "h", "exit": "持有 10 天"},)
                res = SC.screen(SC.S.Store(root), min_lots=0, start=START)
            finally:
                SC.STRATEGIES = old
        s = res["strategies"][0]
        self.assertEqual([(x["code"], x["days"], x["reason"]) for x in s["sells"]], [("2330", 9, "持有滿 10 天")])
        self.assertEqual(s["trades"][0]["reason"], "持有滿 10 天")
        h = s["holdings"]
        self.assertEqual([(x["code"], x["unsold"], x["idle"], x["days_left"], x["pct"]) for x in h],
                         [("2317", True, 3, 0, None)])
        self.assertIn("該賣但跌停／停牌賣不掉", res["summary_md"])
        self.assertIn("2317 N2317（停牌 3 天）", res["summary_md"])


if __name__ == "__main__":
    unittest.main()
