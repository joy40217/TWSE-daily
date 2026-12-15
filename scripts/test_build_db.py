"""build_db 增量更新的測試：python -m unittest scripts/test_build_db.py
每個情境都跟「同樣的資料全部重建」逐表、依 rowid 順序比對"""
import csv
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

DAY_COLS = ["Code", "Name", "OpeningPrice", "HighestPrice", "LowestPrice", "ClosingPrice",
            "TradeVolume", "TradeValue", "Transaction", "Change"]
EX_COLS = ["資料日期", "股票代號", "股票名稱", "除權息前收盤價", "除權息參考價"]


def write(path, header, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def day_rows(close):
    return [["2330", "台積電", close, close, close, close, 1000, close * 1000, 10, 0],
            ["1101", "台泥", close / 10, close / 10, close / 10, close / 10, 500, 50 * close, 5, 0]]


def dump(db):
    """每張資料表（不含匯入紀錄）的欄位與依 rowid 順序的內容，加上索引"""
    con = sqlite3.connect(db)
    try:
        out = {}
        for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
            if t.startswith("_build"):
                continue
            out[t] = (build_db.columns(con, t), con.execute(f"SELECT * FROM {build_db.q(t)} ORDER BY rowid").fetchall())
        out["_indexes"] = sorted(con.execute("SELECT name, tbl_name, sql FROM sqlite_master WHERE type='index'"))
        return out
    finally:
        con.close()


class IncrementalTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = self.root / "data"
        for p, v in (("DATA_DIR", self.data), ("DB", self.root / "twse.db")):
            patcher = mock.patch.object(build_db, p, v)
            patcher.start()
            self.addCleanup(patcher.stop)
        for i, day in enumerate(("2026-12-08", "2026-12-09", "2026-12-10")):
            write(self.data / "stock_day_all" / "2026" / f"{day}.csv", DAY_COLS, day_rows(100 + i))
            write(self.data / "margin" / "2026" / f"{day}.csv", ["代號", "融資今日餘額"], [["2330", 10 + i]])
        write(self.data / "ex_rights" / "2026" / "2026-12-09.csv", EX_COLS, [["115/12/09", "2330", "101", "96"]])
        write(self.data / "monthly_revenue" / "2026" / "2026-11.csv", ["公司代號", "營業收入-當月營收"], [["2330", "1"]])
        self.run_db()

    def run_db(self, full=False):
        out = StringIO()
        with redirect_stdout(out):
            build_db.main(full)
        return out.getvalue()

    def assert_same_as_full(self):
        """增量更新的結果跟全部重建一模一樣；回傳增量更新的輸出"""
        log = self.run_db()
        self.assertIn("增量更新", log)
        inc = dump(build_db.DB)
        self.run_db(full=True)
        self.assertEqual(inc, dump(build_db.DB))
        return log

    def test_new_day(self):
        write(self.data / "stock_day_all" / "2026" / "2026-12-11.csv", DAY_COLS, day_rows(110))
        write(self.data / "margin" / "2026" / "2026-12-11.csv", ["代號", "融資今日餘額"], [["2330", 20]])
        log = self.assert_same_as_full()
        self.assertIn("stock_day_all：匯入 1 個檔案 2 筆", log)
        self.assertIn("stock_day_adj", log)   # 日 K 有變動，還原價重算

    def test_only_other_tables_skip_adjusted(self):
        write(self.data / "margin" / "2026" / "2026-12-11.csv", ["代號", "融資今日餘額"], [["2330", 20]])
        log = self.assert_same_as_full()
        self.assertNotIn("stock_day_adj", log)

    def test_modified_last_file(self):
        # 月營收當月檔每天會重抓、內容變多
        write(self.data / "monthly_revenue" / "2026" / "2026-11.csv", ["公司代號", "營業收入-當月營收"],
              [["2330", "1"], ["1101", "2"]])
        log = self.assert_same_as_full()
        self.assertIn("monthly_revenue：匯入 1 個檔案 2 筆", log)

    def test_modified_middle_file_rebuilds_table(self):
        write(self.data / "stock_day_all" / "2026" / "2026-12-09.csv", DAY_COLS, day_rows(55))
        log = self.assert_same_as_full()
        self.assertIn("stock_day_all：stock_day_all/2026/2026-12-09.csv 不是最後面的檔案，整張表重建", log)

    def test_new_column_rebuilds_table(self):
        write(self.data / "margin" / "2026" / "2026-12-11.csv", ["代號", "融資今日餘額", "備註"], [["2330", 20, "x"]])
        log = self.assert_same_as_full()
        self.assertIn("margin：欄位不同", log)

    def test_removed_file(self):
        (self.data / "margin" / "2026" / "2026-12-08.csv").unlink()
        log = self.assert_same_as_full()
        self.assertIn("刪掉 1 個檔案的資料", log)

    def test_new_and_removed_dataset(self):
        write(self.data / "taiex" / "2026" / "2026-12-10.csv", ["Date", "ClosingIndex"], [["1151210", "28000"]])
        for f in (self.data / "monthly_revenue").rglob("*.csv"):
            f.unlink()
        self.assert_same_as_full()

    def test_touched_only(self):
        # git checkout 之後內容一樣、修改時間不同：不重新匯入，只更新紀錄
        f = self.data / "margin" / "2026" / "2026-12-08.csv"
        os.utime(f, ns=(f.stat().st_atime_ns, f.stat().st_mtime_ns + 10**9))
        log = self.assert_same_as_full()
        self.assertNotIn("匯入", log)
        self.assertIn("沒有新的資料", self.run_db())

    def test_nothing_new(self):
        self.assertIn("沒有新的資料", self.run_db())

    def test_interrupted_update_rebuilds(self):
        con = sqlite3.connect(build_db.DB)
        build_db.set_info(con, state="updating")
        con.commit()
        con.close()
        self.assertIn("全部重建：上次更新沒有完成", self.run_db())

    def test_version_change_rebuilds(self):
        with mock.patch.object(build_db, "version", return_value="other"):
            self.assertIn("全部重建：build_db.py 改過", self.run_db())

    def test_old_db_without_records_rebuilds(self):
        build_db.DB.unlink()
        sqlite3.connect(build_db.DB).close()
        self.assertIn("全部重建：沒有匯入紀錄", self.run_db())


if __name__ == "__main__":
    unittest.main()
