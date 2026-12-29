# -*- coding: utf-8 -*-
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import core
import send_resumes as sr


class SendResumesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.orig_state = sr.STATE_FILE
        self.orig_lock = core.LOCK_DIR
        self.orig_mark = sr._mark_applied_field
        sr.STATE_FILE = Path(self.tmp.name) / "resume_requests.json"
        core.LOCK_DIR = Path(self.tmp.name) / ".locks"
        sr._mark_applied_field = lambda *a, **k: None
        self.addCleanup(setattr, sr, "STATE_FILE", self.orig_state)
        self.addCleanup(setattr, core, "LOCK_DIR", self.orig_lock)
        self.addCleanup(setattr, sr, "_mark_applied_field", self.orig_mark)

    def test_is_resume_request_positive(self):
        for t in ("你好，方便发一份你的简历过来吗？", "方便发一份您的详细简历嘛", "可以发一份简历，和联系方式吗",
                  "我想要一份您的附件简历，您是否同意 拒绝 同意", "有简历吗"):
            self.assertTrue(sr.is_resume_request(t), t)

    def test_is_resume_request_negative(self):
        for t in ("是这样的，这边看了您的简历觉得不是很符合岗位要求，我这边将您的简历录入企业人才库",
                  "您好啊，我们这边刚好有个职位需要人手，有意向的话诚邀您投递简历。",
                  "收到", "你学历是学信网统招四年制本科吗？",
                  "您好，我们觉得您的背景不太匹配，暂不考虑"):
            self.assertFalse(sr.is_resume_request(t), t)

    def test_decide_actions(self):
        self.assertEqual(sr.decide_actions(False, False, True, "x"), (True, False))
        self.assertEqual(sr.decide_actions(True, False, True, "x", has_chat=False), (False, False))
        self.assertEqual(sr.decide_actions(False, False, False, "x"), (False, True))
        self.assertEqual(sr.decide_actions(False, True, False, "x"), (False, False))

    def test_parse_list_time(self):
        now = datetime(2026, 12, 29, 19, 0)
        self.assertEqual(sr.parse_list_time("15:29", now), datetime(2026, 12, 29, 15, 29))
        self.assertEqual(sr.parse_list_time("昨天", now).date(), datetime(2026, 12, 28).date())
        self.assertEqual(sr.parse_list_time("12月17日", now).date(), datetime(2026, 12, 17).date())
        self.assertIsNone(sr.parse_list_time("不支持此消息查看", now))

    def test_retry_backoff_and_process_actions(self):
        state = {"handled": {}, "replied": {}, "attempts": {}, "log": []}
        base = {"key": "boss:conv:甲|乙", "sig": "s1", "ts": "2026-12-29T19:00:00",
                "request_text": "发份简历", "mode": "submit"}
        calls = []
        res = sr._process_actions(
            base, state, True, True, True, False,
            lambda: (calls.append("r") or ("failed", "找不到按钮")),
            lambda t: True, "",
        )
        self.assertEqual(res["status"], "failed")
        self.assertEqual(state["attempts"][base["key"]]["resume"]["count"], 1)
        # 第二次：退避中 → 不再真正发送
        res2 = sr._process_actions(
            base, state, True, True, True, False,
            lambda: (calls.append("r2") or ("sent", "ok")),
            lambda t: True, "",
        )
        self.assertEqual(res2["status"], "skipped_retry_backoff")
        self.assertEqual(calls, ["r"])
        # 超过退避时间后成功 → 清除 attempts
        state["attempts"][base["key"]]["resume"]["last_attempt_at"] = "2020-01-01T00:00:00"
        res3 = sr._process_actions(
            base, state, True, True, True, False,
            lambda: ("sent", "ok"), lambda t: True, "",
        )
        self.assertEqual(res3["status"], "sent")
        self.assertIn(base["key"], state["handled"])
        self.assertNotIn(base["key"], state.get("attempts", {}))


if __name__ == "__main__":
    unittest.main()
