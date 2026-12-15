"""stock_data 平行產生的測試：python -m unittest scripts/test_stock_data.py
用小資料庫比對一個程序與多個程序產生的檔案完全相同（摘要的產生時間除外）"""
import csv
import datetime as dt
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_db  # noqa: E402
import stock_data  # noqa: E402

DAY_COLS = ["Code", "Name", "OpeningPrice", "HighestPrice", "LowestPrice", "ClosingPrice",
            "TradeVolume", "TradeValue", "Transaction", "Change"]
REV_COLS = ["公司代號", "公司名稱", "產業別", "營業收入-當月營收", "營業收入-去年同月增減(%)", "營業收入-上月比較增減(%)",
            "累計營業收入-當月累計營收", "累計營業收入-前期比較增減(%)"]
STOCKS = (("2330", "台積電", "半導體業", 1000), ("2317", "鴻海", "其他電子業", 200), ("3008", "大立光", "光電業", 2500),
          ("1101", "台泥", "水泥工業", 30), ("0050", "元大台灣50", "", 180))


def write(path, header, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def snapshot(root):
    """site/data 底下產生的檔案 {相對路徑: 內容}；摘要去掉產生時間"""
    out = {}
    for p in sorted((root / "site" / "data").rglob("*.json")):
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.pop("generated_at", None)
        out[p.relative_to(root).as_posix()] = data
    return out


class ParallelTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        data = self.root / "data"
        site = self.root / "site" / "data"
        for module, name, value in ((build_db, "DATA_DIR", data), (build_db, "DB", self.root / "twse.db"),
                                    (stock_data, "ROOT", self.root), (stock_data, "OUT_DIR", site / "stocks"),
                                    (stock_data, "SUMMARY_DIR", site / "summary"),
                                    (stock_data, "INDUSTRY_DIR", site / "industry")):
            patcher = mock.patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        day = dt.date(2026, 11, 2)
        for i in range(30):
            while day.weekday() >= 5:
                day += dt.timedelta(days=1)
            rows = []
            for j, (code, name, _, price) in enumerate(STOCKS):
                if code == "1101" and i >= 25:   # 已經不交易的股票
                    continue
                c = round(price * (1 + ((i * (j + 3)) % 7 - 3) / 100), 2)
                rows.append([code, name, c, c * 1.01, c * 0.99, c, 1000 * (i + 1), c * 1000 * (i + 1), 10, 0])
            write(data / "stock_day_all" / "2026" / f"{day}.csv", DAY_COLS, rows)
            write(data / "taiex" / "2026" / f"{day}.csv", ["ClosingIndex"], [[20000 + i * 10]])
            day += dt.timedelta(days=1)
        for month, k in (("2026-10", 1), ("2026-11", 2)):
            write(data / "monthly_revenue" / "2026" / f"{month}.csv", REV_COLS,
                  [[code, name, industry, price * 100 * k, 10 * k, 5, price * 1000 * k, 8] for code, name, industry, price in STOCKS
                   if industry])
        with redirect_stdout(StringIO()):
            build_db.main()

    def build(self, workers):
        con = sqlite3.connect(build_db.DB)
        try:
            have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertEqual(stock_data.build(con, have, workers), len(STOCKS))
        finally:
            con.close()
        return snapshot(self.root)

    def test_same_output(self):
        one = self.build(1)
        self.assertIn("site/data/industry/半導體業.json", one)
        self.assertEqual(len([k for k in one if k.startswith("site/data/summary/")]), len(STOCKS))
        self.assertEqual(one, self.build(3))

    def test_worker_count(self):
        with mock.patch.dict(os.environ, {"STOCK_DATA_WORKERS": "2"}):
            self.assertEqual(stock_data.worker_count(), min(2, stock_data.MAX_WORKERS, os.cpu_count()))
        with mock.patch.dict(os.environ, {"STOCK_DATA_WORKERS": "999"}):
            self.assertLessEqual(stock_data.worker_count(), stock_data.MAX_WORKERS)
        with mock.patch.dict(os.environ, {"STOCK_DATA_WORKERS": "0"}):
            self.assertEqual(stock_data.worker_count(), 1)
        with mock.patch.dict(os.environ, {"STOCK_DATA_WORKERS": "abc"}), self.assertRaises(SystemExit):
            stock_data.worker_count()


if __name__ == "__main__":
    unittest.main()
