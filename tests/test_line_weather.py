import base64
import hashlib
import hmac
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from requests import Response

import main
from line_weather import BANGKOK, RainEpisode, local_datetime, retry_key, weather_summary


T = datetime(2026, 12, 9, 17, 0, tzinfo=BANGKOK)


def wx(t=T, amount=2.2, **overrides):
    return dict(ok=True, source="Open-Meteo", precipitation_mm=amount, interval_seconds=900,
                observed_at=t.isoformat(timespec="minutes"), **overrides)


class TestRainPolicy(unittest.TestCase):
    def test_message_distinguishes_missing_radar(self):
        message = weather_summary(wx(hourly=[{
            "time":"2026-12-09T18:00", "precipitation_probability": 80}]), {}, T, alert=True)
        self.assertIn("แบบจำลอง", message)
        self.assertIn("15 นาทีล่าสุด: 2.2 มม.", message)
        self.assertIn("17:00–18:00 น. 80%", message)
        self.assertIn("ไม่มีภาพล่าสุดให้ยืนยัน", message)
        self.assertIn("https://bkk-weather-radar.onrender.com/", message)
        self.assertNotIn("ฝนไม่ตก", message)

    def test_invalid_and_stale_weather_are_not_asserted(self):
        for data in [wx(stale=True), wx(T-timedelta(hours=2)), {"ok": False}]:
            self.assertIn("ยังไม่พร้อม",weather_summary(data, {}, T))

    def test_bangkok_time_and_radar_freshness(self):
        self.assertEqual(local_datetime("2026-12-09T10:00:00Z"),T)
        radar = {"latest_image":"/static/abc.jpg","timestamp":"2026-12-09 16:50:00"}
        self.assertIn("16:50 น.", weather_summary(wx(),radar,T))
        self.assertIn("ไม่มีภาพล่าสุด",weather_summary(wx(T+timedelta(hours=1)),radar,T+timedelta(hours=1)))

    def test_episode_persists_dedup_and_requires_valid_dry_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"state.json"
            store = RainEpisode(path)
            self.assertIsNone(store.update(wx(stale=True), T))
            first = store.update(wx(),T)
            self.assertTrue(first)
            store.mark_delivered("test",first)
            store = RainEpisode(path)
            self.assertTrue(store.delivered("test",first))
            self.assertIsNone(store.update(wx(stale=True),T))
            self.assertFalse(store.delivered("other",first))
            for offset, amount in ((15, 0), (30, 0), (35, 2.2), (45, 0), (60, 0), (75, 0), (90, 2.2)):
                now = T+timedelta(minutes=offset)
                episode=store.update(wx(now, amount),now)
                if offset==35: self.assertEqual(first,episode)
                if offset==90: self.assertNotEqual(first,episode); self.assertTrue(episode)
            self.assertEqual(retry_key("test",first),retry_key("test",first))
            self.assertNotEqual(retry_key("other",first),retry_key("test",first))


class TestWebhook(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        directory = Path(self.tmp.name)
        def use(patcher):
            result=patcher.start()
            self.addCleanup(patcher.stop)
            return result
        self.use=use
        use(patch.multiple(main, LINE_CHANNEL_SECRET="fake-local-test", LINE_NOTIFY_USER_ID="existing",
                           LINE_CHANNEL_ACCESS_TOKEN="mock-only",
                           PREFERENCES_FILE=str(directory/"prefs.json"),
                           SUBSCRIBERS_FILE=str(directory/"legacy.json")))
        self.reply=use(patch.object(main,"_reply_line"))
        self.client=TestClient(main.app)

    def request(self, events, valid=True):
        body=json.dumps({"events":events}, ensure_ascii=False).encode()
        sig=base64.b64encode(hmac.new(b"fake-local-test",body,hashlib.sha256).digest()).decode() if valid else "bad"
        return self.client.post("/callback", content=body,headers={"X-Line-Signature":sig})

    def message(self, text, source=None):
        return {"type":"message","source":source or {"type":"user","userId":"existing"},
                "message":{"type":"text","text":text},"replyToken":"fake"}

    def test_webhook_requires_signature(self):
        self.assertEqual(400,self.request([self.message("ปิดแจ้งเตือน")],False).status_code)
        self.assertEqual(["existing"],main._load_subscribers())
        self.reply.assert_not_called()

    def test_commands_never_echo_id_and_optout_survives_read(self):
        self.assertEqual(200,self.request([self.message("ปิดแจ้งเตือน")]).status_code)
        self.assertEqual([],main._load_subscribers())
        self.request([self.message("สถานะ")])
        self.assertIn("ปิดแจ้งเตือน",self.reply.call_args.args[1])
        self.assertNotIn("existing",self.reply.call_args.args[1])
        self.request([self.message("เปิดแจ้งเตือน")])
        self.assertEqual(["existing"],main._load_subscribers())

    def test_group_message_does_not_sign_up_or_reply_unasked(self):
        group={"type":"group","userId":"user","groupId":"g1"}
        self.request([self.message("ทั่วไป",group)])
        self.reply.assert_not_called()
        self.request([self.message("เปิดแจ้งเตือน",group)])
        self.assertNotIn("g1",main._load_subscribers())
        self.assertIn("แชตส่วนตัว",self.reply.call_args.args[1])

    def test_follow_does_not_subscribe_and_unfollow_removes(self):
        self.request([{"type":"unfollow","source":{"type":"user","userId":"existing"}}])
        self.assertEqual([],main._load_subscribers())
        self.request([{"type":"follow","replyToken":"fake","source":{"type":"user","userId":"existing"}}])
        self.assertEqual([],main._load_subscribers())
        self.assertIn("เปิดแจ้งเตือน",self.reply.call_args.args[1])

    def test_push_uses_retry_key_and_accepts_documented_conflict(self):
        response = Response()
        response.status_code = 409
        response.headers["X-Line-Accepted-Request-Id"] = "previous"
        with patch.object(main.requests,"post",return_value=response) as post:
            self.assertTrue(main.send_line_push("existing","sample","episode"))
            self.assertEqual(retry_key("existing","episode"),post.call_args.kwargs["headers"]["X-Line-Retry-Key"])
            del response.headers["X-Line-Accepted-Request-Id"]
            self.assertFalse(main.send_line_push("existing","sample","episode"))

    def test_scheduler_sends_once_even_without_radar_and_no_stale_push(self):
        now=datetime.now(BANGKOK)
        tracker=RainEpisode(Path(self.tmp.name)/"episode.json")
        with patch.object(main,"BMA_DIRECT_ENABLED",True), patch.object(main,"line_episode",tracker), patch.object(main,"send_line_push",return_value=True) as send, \
             patch.object(main.radar_engine,"fetch_and_analyze",return_value={"ok":False, "weather":wx(now,stale=True)} ) as fetch:
            main.scheduled_radar_job()
            send.assert_not_called()
            fetch.return_value={"ok":False,"weather":wx(now)}
            main.scheduled_radar_job()
            main.scheduled_radar_job()
            send.assert_called_once()
            self.assertIn("ไม่มีภาพล่าสุดให้ยืนยัน",json.dumps(send.call_args.args[1],ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
