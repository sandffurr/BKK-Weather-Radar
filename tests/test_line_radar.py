import json
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch

import line_radar
import main


class LineRadarTests(TestCase):
    now=datetime(2026,12,10,2,0,tzinfo=timezone(timedelta(hours=7)))
    point={"point":[13.752,100.569],"cooldown_until":0}

    def when(self, minutes):
        return (self.now+timedelta(minutes=minutes)).isoformat()

    def radar(self, age=2):
        return {"sources":{"nong_khaem":{
            "status":"approaching","frame_at":self.when(-age),
            "expires_at":(self.now+timedelta(minutes=20-age)).timestamp(),
            "arrival":{"from":self.when(5),"to":self.when(15)},
            "departure":{"from":self.when(20),"to":self.when(35)},
        }}}

    def forecast(self):
        return {"status":"rain_window","estimated_total_mm":1.2,
                "start":{"from":self.when(10),"to":self.when(20)},
                "stop":{"from":self.when(35),"to":self.when(45)},
                "wet_slot":self.when(15)}

    def event(self, private=True):
        return {"type":"message","replyToken":"local-test",
                "source":{"type":"user","userId":"not-live"} if private else
                         {"type":"group","groupId":"not-live","userId":"not-live"},
                "message":{"type":"text","text":"ฝน"}}

    def test_formats_distinct_windows_and_never_calls_it_stopping_rain(self):
        text=line_radar.format_pin_radar(self.radar(),self.now)
        self.assertIn("เข้าใกล้พื้นที่รอบหมุด: อีกประมาณ 5–15 นาที",text)
        self.assertIn("กลุ่มฝนนี้เคลื่อนพ้นพื้นที่: อีกประมาณ 20–35 นาที",text)
        self.assertIn("ไม่ใช่เวลาฝนตกหรือหยุดที่หมุดแน่นอน",text)

    def test_fails_closed_on_old_or_mosaic_time(self):
        near=self.radar(11)
        self.assertNotIn("20–35",line_radar.format_pin_radar(near,self.now))
        self.assertIn("ยังประเมินไม่ได้",line_radar.format_pin_radar(near,self.now))
        photo=self.radar()
        photo["sources"]["rainviewer"]=photo["sources"].pop("nong_khaem")
        self.assertNotIn("20–35",line_radar.format_pin_radar(photo,self.now))
        self.assertEqual("",line_radar.format_pin_radar({},self.now,on_demand=False))

    def test_private_command_uses_saved_pin_even_if_model_unavailable(self):
        with patch.object(main,"_point_entry",return_value=self.point), \
             patch.object(main,"datetime",wraps=datetime) as current, \
             patch.object(main,"_pin_radar_result",return_value=self.radar()) as radar, \
             patch.object(main.rain_timing,"fetch",return_value={"status":"unavailable","reason":"provider_rate_limited"}), \
             patch.object(main,"_reply_line") as send:
            current.now.return_value=self.now
            main._line_event(self.event())
            radar.assert_called_once_with(self.point["point"],deadline=4.0)
            self.assertEqual("flex",send.call_args.args[1]["type"])
            msg=json.dumps(send.call_args.args[1],ensure_ascii=False)
            self.assertIn("จำกัดคำขอชั่วคราว",msg)
            self.assertIn("20–35 นาที",msg)
            self.assertIn("pointRadarTitle",msg)

    def test_private_changed_pin_does_not_show_old_result_and_group_has_no_radar_pin(self):
        with patch.object(main,"_point_entry",side_effect=[self.point,None]) as find, \
             patch.object(main,"_pin_forecast_reply",return_value="old result") as report, \
             patch.object(main.radar_engine,"fetch_weather_forecast",return_value={}), \
             patch.object(main,"_reply_line") as reply:
            main._line_event(self.event())
            self.assertIn("หมุดถูกเปลี่ยนหรือลบ",reply.call_args.args[1])
            main._line_event(self.event(False))
            report.assert_called_once()
            self.assertEqual(2,find.call_count)
            self.assertEqual("flex",reply.call_args.args[1]["type"])
            self.assertNotIn("old result",json.dumps(reply.call_args.args[1],ensure_ascii=False))

    def test_radar_never_starts_a_scheduled_alert(self):
        with patch.object(main,"_load_subscribers",return_value=["not-live"]), \
             patch.object(main,"_point_entry",return_value=self.point), \
             patch.object(main.rain_timing,"fetch",return_value={"status":"unavailable"}), \
             patch.object(main,"_pin_radar_result") as radar,patch.object(main,"send_line_push") as push:
            main.scheduled_point_alerts(self.now)
            radar.assert_not_called()
            push.assert_not_called()

    def test_existing_trigger_can_append_radar_but_honors_opt_out(self):
        with patch.object(main,"_load_subscribers",return_value=["not-live"]), \
             patch.object(main,"_point_entry",return_value=self.point) as entry, \
             patch.object(main.rain_timing,"fetch",return_value=self.forecast()), \
             patch.object(main,"datetime",wraps=datetime) as current, \
             patch.object(main,"_pin_radar_result",return_value=self.radar()), \
             patch.object(main,"send_line_push",return_value=False) as push:
            current.now.return_value=self.now
            main.scheduled_point_alerts(self.now)
            push.assert_called_once()
            self.assertIn("20–35 นาที",json.dumps(push.call_args.args[1],ensure_ascii=False))
            self.assertTrue(push.call_args.args[2].startswith("point-rain:"))
            push.reset_mock()
            entry.side_effect=[self.point,self.point,None]
            main.scheduled_point_alerts(self.now)
            push.assert_not_called()
