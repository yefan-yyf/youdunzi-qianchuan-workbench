# -*- coding: utf-8 -*-
"""qc_board/ops.py 批量调价 adjust() 测试。

背景（P0，官方文档核对）：
  * budget/update 单次最多 10 个 update_budget_infos（doc 9000000000000001）
  * status/update 一次最多 10 个 ad_ids（doc 9000000000000002）
  * 应答是 data.results[]，不是 fail_ad_ids：
      budget: {ad_id, status: SUCCESS/FAILED, error_message}
      status: {ad_id, flag: bool, error: {error_code, error_message}}

原则：只 mock qc_api.post，零网络；不启动 board.py；不真睡。
运行（仓库根目录）：
    python3 -m unittest discover -s qc_board/tests -v
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))   # qc_board/

import ops       # noqa: E402
import qc_api    # noqa: E402


def _budget_ok(payload):
    """budget/update 全成功应答"""
    return {"code": 0, "message": "success", "data": {"results": [
        {"ad_id": x["ad_id"], "status": "SUCCESS", "error_message": ""}
        for x in payload["update_budget_infos"]]}}


def _status_ok(payload):
    """status/update 全成功应答"""
    return {"code": 0, "message": "success", "data": {"results": [
        {"ad_id": a, "flag": True, "error": {}}
        for a in payload["ad_ids"]]}}


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._patchers = [
            mock.patch.object(ops, "LOG_PATH", os.path.join(self.tmp, "ops_log.jsonl")),
            mock.patch.object(ops, "SNAP_DIR", self.tmp),
            mock.patch.object(ops, "ADJUST_BATCH_SLEEP", 0),
        ]
        for p in self._patchers:
            p.start()
        self.calls = []

    def tearDown(self):
        for p in reversed(self._patchers):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, responder, ad_ids, action, budget=None):
        def fake_post(path, payload=None, host=None):
            self.calls.append((path, payload))
            return responder(path, payload, len(self.calls))

        with mock.patch.object(qc_api, "post", side_effect=fake_post):
            return ops.adjust(123, "acct", list(ad_ids), action, budget)

    def _last_log(self):
        with open(ops.LOG_PATH, encoding="utf-8") as f:
            rows = [json.loads(x) for x in f if x.strip()]
        return rows[-1]


class BatchingTest(_Base):
    """超过 10 条必须自动分片，每片 ≤10，且逐批合并结果。"""

    def test_budget_25_splits_into_3_batches(self):
        ids = list(range(1001, 1026))
        r = self._run(lambda p, pl, n: _budget_ok(pl), ids, "budget", 500)
        self.assertEqual(len(self.calls), 3, "25 条预算应拆成 10+10+5 三批")
        sizes = [len(pl["update_budget_infos"]) for _, pl in self.calls]
        self.assertEqual(sizes, [10, 10, 5])
        self.assertTrue(all(path == ops.P_BUDGET for path, _ in self.calls))
        sent = [x["ad_id"] for _, pl in self.calls for x in pl["update_budget_infos"]]
        self.assertEqual(sent, ids)
        self.assertTrue(all(x["budget"] == 500 for _, pl in self.calls
                            for x in pl["update_budget_infos"]))
        self.assertTrue(r["ok"])
        self.assertEqual(r["code"], 0)
        self.assertEqual(r["done"], 25)
        self.assertEqual(r["failed"], [])
        self.assertEqual(r["failed_detail"], [])

    def test_status_23_splits_into_3_batches(self):
        ids = list(range(2001, 2024))
        r = self._run(lambda p, pl, n: _status_ok(pl), ids, "pause")
        self.assertEqual(len(self.calls), 3, "23 条状态应拆成 10+10+3 三批")
        sizes = [len(pl["ad_ids"]) for _, pl in self.calls]
        self.assertEqual(sizes, [10, 10, 3])
        self.assertTrue(all(path == ops.P_STATUS for path, _ in self.calls))
        self.assertTrue(all(pl["opt_status"] == "DISABLE" for _, pl in self.calls))
        sent = [a for _, pl in self.calls for a in pl["ad_ids"]]
        self.assertEqual(sent, ids)
        self.assertTrue(r["ok"])
        self.assertEqual(r["done"], 23)
        self.assertEqual(r["failed"], [])

    def test_enable_uses_enable_status(self):
        ids = [11, 12]
        r = self._run(lambda p, pl, n: _status_ok(pl), ids, "enable")
        self.assertTrue(r["ok"])
        self.assertEqual(self.calls[0][1]["opt_status"], "ENABLE")


class ResultsParseTest(_Base):
    """失败清单按官方 data.results[] 解析，并合并各批。"""

    def test_budget_results_failed_counted(self):
        ids = list(range(3001, 3013))          # 12 条 → 两批
        bad = {ids[1], ids[11]}                # 两批各挂一个

        def resp(path, payload, n):
            out = []
            for x in payload["update_budget_infos"]:
                if x["ad_id"] in bad:
                    out.append({"ad_id": x["ad_id"], "status": "FAILED",
                                "error_message": "预算不能低于 100 元"})
                else:
                    out.append({"ad_id": x["ad_id"], "status": "SUCCESS",
                                "error_message": ""})
            return {"code": 0, "message": "success", "data": {"results": out}}

        r = self._run(resp, ids, "budget", 300)
        self.assertEqual(len(self.calls), 2)
        self.assertFalse(r["ok"], "有失败就不能算全成功")
        self.assertEqual(r["code"], 0)
        self.assertEqual(r["done"], 10)
        self.assertEqual(r["failed"], [ids[1], ids[11]])
        self.assertEqual([x["ad_id"] for x in r["failed_detail"]], [ids[1], ids[11]])
        self.assertTrue(all("预算不能低于" in x["reason"] for x in r["failed_detail"]))
        self.assertIn("失败 2 条", r["msg"])
        row = self._last_log()
        self.assertEqual((row["ok"], row["fail"]), (10, 2))

    def test_status_results_flag_false_with_error_object(self):
        ids = [4001, 4002]
        bad_msg = "计划当前不可暂停"

        def resp(path, payload, n):
            out = []
            for a in payload["ad_ids"]:
                if a == 4002:
                    out.append({"ad_id": a, "flag": False,
                                "error": {"error_code": 40000,
                                          "error_message": bad_msg}})
                else:
                    out.append({"ad_id": a, "flag": True, "error": {}})
            return {"code": 0, "message": "success", "data": {"results": out}}

        r = self._run(resp, ids, "pause")
        self.assertEqual(r["done"], 1)
        self.assertEqual(r["failed"], [4002])
        self.assertEqual(r["failed_detail"][0]["reason"], bad_msg)
        self.assertFalse(r["ok"])

    def test_results_missing_plan_is_failure(self):
        """results 有返回却漏掉计划：不能悄悄算成功。"""
        ids = [5001, 5002, 5003]

        def resp(path, payload, n):
            return {"code": 0, "message": "success", "data": {"results": [
                {"ad_id": 5001, "status": "SUCCESS", "error_message": ""},
                {"ad_id": 5002, "status": "SUCCESS", "error_message": ""},
            ]}}

        r = self._run(resp, ids, "budget", 200)
        self.assertEqual(r["done"], 2)
        self.assertEqual(r["failed"], [5003])
        self.assertIn("未返回", r["failed_detail"][0]["reason"])

    def test_batch_request_failure_marks_whole_chunk(self):
        ids = list(range(6001, 6013))          # 12 条 → 两批

        def resp(path, payload, n):
            if n == 1:
                return {"code": 40000, "message": "参数错误"}
            return _budget_ok(payload)

        r = self._run(resp, ids, "budget", 100)
        self.assertEqual(r["code"], 40000)
        self.assertEqual(r["done"], 2)
        self.assertEqual(r["failed"], ids[:10])
        self.assertFalse(r["ok"])


class LegacyFallbackTest(_Base):
    """results 为空时回退旧字段 fail_ad_ids / failed_ad_ids。"""

    def test_fail_ad_ids_fallback(self):
        ids = [7001, 7002, 7003]

        def resp(path, payload, n):
            return {"code": 0, "message": "success",
                    "data": {"results": [], "fail_ad_ids": [7002]}}

        r = self._run(resp, ids, "budget", 100)
        self.assertEqual(r["done"], 2)
        self.assertEqual(r["failed"], [7002])
        self.assertFalse(r["ok"])

    def test_failed_ad_ids_fallback(self):
        ids = [7101, 7102]

        def resp(path, payload, n):
            return {"code": 0, "message": "success",
                    "data": {"failed_ad_ids": [7101]}}

        r = self._run(resp, ids, "pause")
        self.assertEqual(r["failed"], [7101])
        self.assertEqual(r["done"], 1)


class AllSuccessTest(_Base):
    def test_single_batch_all_success(self):
        ids = list(range(8001, 8011))
        r = self._run(lambda p, pl, n: _budget_ok(pl), ids, "budget", 800)
        self.assertEqual(len(self.calls), 1, "10 条正好一批，不应拆分")
        self.assertTrue(r["ok"])
        self.assertEqual(r["done"], 10)
        self.assertEqual(r["failed"], [])
        self.assertEqual(r["code"], 0)
        self.assertTrue(r["desc"].startswith("改预算为 800 元"))
        row = self._last_log()
        self.assertEqual((row["ok"], row["fail"]), (10, 0))


if __name__ == "__main__":
    unittest.main()
