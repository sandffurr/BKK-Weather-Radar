import base64
import hashlib
import hmac
import json
from datetime import datetime
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
from requests import Response

import line_flex
import main
from line_weather import BANGKOK, retry_key

NOW = datetime(2026, 12, 9, 19, 0, tzinfo=BANGKOK)


class LineFlex(TestCase):
    def check_card(self, message):
        self.assertEqual("flex", message["type"])
        self.assertTrue(message["altText"])
        self.assertLessEqual(len(message["altText"].encode("utf-16-le")) // 2, 400)
        bubble = message["contents"]
        self.assertEqual("bubble", bubble["type"])
        self.assertLess(len(json.dumps(bubble, ensure_ascii=False).encode()), 30000)
        sections = bubble["body"]["contents"]
        self.assertEqual("พยากรณ์ · Open-Meteo", sections[0]["contents"][0]["text"])
        action = bubble["footer"]["contents"][0]["action"]
        self.assertEqual("uri", action["type"])
        self.assertTrue(action["uri"].startswith(line_flex.WEB_URL))
        self.assertNotIn("?", action["uri"])
        return json.dumps(message, ensure_ascii=False)

    def test_unavailable_and_dry_forecasts_are_distinct(self):
        unavailable = line_flex.point_card({"status": "unavailable"}, {}, NOW)
        dry = line_flex.point_card({"status": "no_rain_in_window", "horizon":
                                    "2026-12-09T20:00:00+07:00"}, {}, NOW)
        a, b = self.check_card(unavailable), self.check_card(dry)
        self.assertIn("ยังประเมินเวลาฝนไม่ได้", a)
        self.assertIn("แบบจำลองยังไม่พบช่วงฝนถึง 20:00 น.", b)
        self.assertIn("ยังไม่มีภาพที่ใช้ประเมิน", a)
        self.assertNotIn("ฝนไม่ตก", a)

    def test_signed_weather_command_sends_one_flex_and_settings_stay_text(self):
        response = Response()
        response.status_code = 200
        with patch.multiple(main, LINE_CHANNEL_SECRET="test-only",
                            LINE_CHANNEL_ACCESS_TOKEN="test-only"), \
             patch.object(main, "_point_entry", return_value=None), \
             patch.object(main.radar_engine, "fetch_weather_forecast", return_value={}), \
             patch.object(main, "_request_point"), \
             patch.object(main.requests, "post", return_value=response) as send:
            for command, expected in (("ฝน", "flex"), ("แจ้งเตือนตามพิกัด", "text")):
                body = json.dumps({"events": [{"type":"message", "replyToken":"test-token",
                                               "source":{"type":"user", "userId":"test-user"},
                                               "message":{"type":"text", "text":command}}]}).encode()
                signature = base64.b64encode(hmac.digest(b"test-only", body, hashlib.sha256)).decode()
                res = TestClient(main.app).post("/callback", content=body,
                                                headers={"X-Line-Signature": signature})
                self.assertEqual(200, res.status_code)
                send.assert_called_once()
                self.assertTrue(send.call_args.args[0].endswith("/reply"))
                payload = send.call_args.kwargs["json"]
                self.assertEqual("test-token", payload["replyToken"])
                self.assertEqual(1, len(payload["messages"]))
                sent = payload["messages"][0]
                self.assertEqual(expected, sent["type"])
                if expected == "flex":
                    self.assertNotIn("test-user", self.check_card(sent))
                else:
                    self.assertEqual("location", sent["quickReply"]["items"][0]["action"]["type"])
                send.reset_mock()

    def test_push_uses_same_retry_key_and_one_flex(self):
        message = line_flex.bangkok_card({}, {}, NOW, alert=True)
        self.assertIn("แจ้งเตือนแนวโน้มฝน", self.check_card(message))
        response = Response()
        response.status_code = 200
        with patch.object(main, "LINE_CHANNEL_ACCESS_TOKEN", "test-only"), \
             patch.object(main.requests, "post", return_value=response) as send:
            self.assertTrue(main.send_line_push("test-user", message, "same-episode"))
            send.assert_called_once()
            self.assertTrue(send.call_args.args[0].endswith("/push"))
            self.assertEqual({"to": "test-user", "messages": [message]}, send.call_args.kwargs["json"])
            self.assertEqual(retry_key("test-user", "same-episode"),
                             send.call_args.kwargs["headers"]["X-Line-Retry-Key"])
