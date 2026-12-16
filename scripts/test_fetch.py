"""fetch.py 的測試（不連外網）：python -m unittest scripts/test_fetch.py
查詢的總時間上限、各網站分開算的封鎖等待、季報什麼時候查、上市上櫃同時抓"""
import datetime as dt
import http.server
import io
import os
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch  # noqa: E402


class Slow(http.server.BaseHTTPRequestHandler):
    """/slow 每 0.2 秒送一點（一直有資料，requests 的 timeout 不會觸發）；其他路徑馬上回 JSON"""

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        if self.path == "/slow":
            self.send_header("Content-Length", "1000000")
            self.end_headers()
            try:
                for _ in range(50):
                    self.wfile.write(b" " * 20000)
                    self.wfile.flush()
                    time.sleep(0.2)
            except OSError:
                pass
            return
        body = b'{"stat": "OK"}'
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class RequestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_normal(self):
        r = fetch.request(self.url + "/ok", limit=5, timeout=5)
        self.assertEqual(r.json(), {"stat": "OK"})

    def test_total_limit(self):
        start = time.monotonic()
        with self.assertRaises(requests.exceptions.Timeout):
            fetch.request(self.url + "/slow", limit=1, timeout=5)
        self.assertLess(time.monotonic() - start, 3)

    def test_get_json_retries_after_limit(self):
        with mock.patch.object(fetch, "JSON_LIMIT", 0.5), mock.patch.object(fetch, "RETRY_WAITS", (0, 0)), \
                redirect_stdout(io.StringIO()) as out, self.assertRaises(RuntimeError):
            fetch.get_json(self.url + "/slow")
        self.assertEqual(out.getvalue().count("還沒下載完"), 3)


class BlockedTest(unittest.TestCase):
    def test_each_site_waits_separately(self):
        with mock.patch.object(fetch, "blocked_out", set()):
            e = fetch.Blocked("x")
            waits = [fetch.retry_wait(i, e, host="twse") for i in range(1, len(fetch.BLOCK_WAITS) + 2)]
            self.assertEqual(waits, list(fetch.BLOCK_WAITS) + [None])
            # 證交所放棄後再被擋就照一般的等待時間；櫃買中心還是用比較長的等待
            self.assertEqual(fetch.retry_wait(1, e, host="twse"), fetch.RETRY_WAITS[0])
            self.assertEqual(fetch.retry_wait(3, e, host="www.tpex.org.tw"), fetch.BLOCK_WAITS[2])

    def test_site(self):
        self.assertEqual(fetch.site("https://www.twse.com.tw/rwd/zh/x"), "twse")
        self.assertEqual(fetch.site("https://mopsov.twse.com.tw/mops/web/x"), "twse")
        self.assertEqual(fetch.site("https://www.tpex.org.tw/www/zh-tw/x"), "www.tpex.org.tw")


class QuarterTest(unittest.TestCase):
    def due(self, today, event, year, season):
        env = {"GITHUB_EVENT_NAME": event} if event else {}
        with mock.patch.object(fetch, "TODAY", today), mock.patch.dict(os.environ, env, clear=False):
            if not event:
                os.environ.pop("GITHUB_EVENT_NAME", None)
            return fetch.quarter_due(year, season)

    def test_due(self):
        dec, nov = dt.date(2026, 12, 17), dt.date(2026, 11, 20)
        self.assertFalse(self.due(dec, "workflow_dispatch", 2026, 3))   # 第 3 季期限 11/14，過了兩週
        self.assertTrue(self.due(nov, "workflow_dispatch", 2026, 3))    # 還在公布期間
        self.assertFalse(self.due(nov, "workflow_dispatch", 2026, 2))
        self.assertTrue(self.due(dec, "schedule", 2026, 3))             # 每天的排程備援都查
        self.assertTrue(self.due(dec, None, 2026, 3))                   # 本機、NAS 都查
        self.assertTrue(self.due(dt.date(2027, 4, 14), "workflow_dispatch", 2026, 4))   # 年報期限隔年 3/31
        self.assertFalse(self.due(dt.date(2027, 4, 15), "workflow_dispatch", 2026, 4))

    def test_skip_does_not_query(self):
        called = []
        with mock.patch.object(fetch, "quarter_due", return_value=False), redirect_stdout(io.StringIO()):
            fetch.fetch_by_quarter("income_statement", {"by_quarter": lambda y, q: called.append((y, q))})
        self.assertEqual(called, [])


class LaneTest(unittest.TestCase):
    def test_parallel_lanes(self):
        log, lock = [], threading.Lock()
        tpex_started = threading.Event()

        def make(name, fail=False):
            def run():
                if name == "tpex_a":
                    tpex_started.set()
                    time.sleep(0.2)
                if name == "b":   # 上市這邊等上櫃開始了才繼續：沒有同時抓就會等到逾時
                    self.assertTrue(tpex_started.wait(5))
                with lock:
                    log.append((name, threading.current_thread().name))
                print(f"  {name} 第二行")
                if fail:
                    raise RuntimeError("壞了")
                return [{"x": 1}]
            return {"snapshot": run}

        datasets = {"taiex": make("taiex"), "a": make("a"), "tpex_a": make("tpex_a", fail=True), "b": make("b"),
                    "tpex_b": make("tpex_b"), "tpex_income_statement": {"by_quarter": lambda y, q: [], "optional": True},
                    "shareholding": make("shareholding")}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(fetch, "DATASETS", datasets), \
                mock.patch.object(fetch, "DATA_DIR", Path(tmp)), mock.patch.object(fetch, "quarter_due", return_value=True), \
                redirect_stdout(io.StringIO()) as out:
            code = fetch.main()
        self.assertEqual(code, 1)
        names = [n for n, _ in log]
        self.assertEqual(names[0], "taiex")
        self.assertEqual(names[-1], "shareholding")
        self.assertEqual([n for n, t in log if t == "tpex"], ["tpex_a", "tpex_b"])
        self.assertEqual([n for n, t in log if t != "tpex"], ["taiex", "a", "b", "shareholding"])
        lines = out.getvalue().splitlines()
        self.assertIn("上櫃｜[tpex_a]", lines)
        self.assertIn("上櫃｜  tpex_a 第二行", lines)
        self.assertIn("  b 第二行", lines)
        self.assertIn("[tpex_income_statement]", lines)   # 上櫃季報跟上市同一邊
        self.assertEqual(lines[-1], "以下資料集失敗： tpex_a")


if __name__ == "__main__":
    unittest.main()
