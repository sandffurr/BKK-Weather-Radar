import json
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timedelta
from unittest.mock import patch
from fastapi.testclient import TestClient

import main
import rain_timing as rt
from line_weather import BANGKOK, read_json

NOW=datetime(2026,12,9,19,7,tzinfo=BANGKOK)
FIRST=NOW.replace(minute=15)


def make_series(amounts):
    return {"time":[(FIRST+i*rt.STEP).isoformat() for i in range(len(amounts))],"precipitation":amounts}


class Timing(unittest.TestCase):
    def test_wet_window_has_separate_start_and_stop_ranges(self):
        r=rt.estimate(make_series([0,.4,.8,0,0,0]),NOW)
        self.assertEqual("rain_window",r["status"])
        self.assertEqual(1.2,r["estimated_total_mm"])
        self.assertEqual("2026-12-09T19:00:00+07:00",r["start"]["from"])
        self.assertEqual("2026-12-09T20:15:00+07:00",r["stop"]["to"])
        self.assertTrue(r["estimated"])
        self.assertIn("ฝนอาจเริ่ม",rt.format_line(r,NOW))

    def test_a_single_dry_slot_does_not_fabricate_end_time(self):
        r=rt.estimate(make_series([.2,.4,0,.4,0]),NOW)
        self.assertEqual("rain_window",r["status"])
        self.assertIsNone(r["stop"])
        self.assertIn("ยังประเมินไม่ได้",rt.format_line(r,NOW))

    def test_stale_gap_and_dry_windows_have_different_meanings(self):
        dry=rt.estimate(make_series([0,0,0,0]),NOW)
        stale=rt.estimate(make_series([0,0,0,0]),NOW+timedelta(hours=3))
        gap=make_series([0,0,.5,0,0])
        gap["time"][1]=(FIRST+rt.STEP*3).isoformat()
        self.assertEqual("no_rain_in_window",dry["status"])
        self.assertEqual("unavailable",stale["status"])
        self.assertEqual("unavailable",rt.estimate(gap,NOW)["status"])

    def test_public_endpoint_uses_selected_coordinates(self):
        c=TestClient(main.app)
        with patch.object(rt,"fetch",return_value={"status":"unavailable"}) as provider:
            r=c.post("/api/rain-timing",json={"lat":13.7,"lon":100.5})
            self.assertEqual(200,r.status_code)
            self.assertEqual("no-store",r.headers["Cache-Control"])
            provider.assert_called_with(13.7,100.5)
        self.assertEqual(422,c.post("/api/rain-timing",json={"lat":91,"lon":100.5}).status_code)


class LineLocation(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.p=Path(self.tmp.name)/"prefs.json"
        self.addCleanup(patch.stopall)
        patch.multiple(main,PREFERENCES_FILE=str(self.p),LINE_NOTIFY_USER_ID="",SUBSCRIBERS_FILE=str(Path(self.tmp.name)/"legacy.json"),_PENDING_POINTS={}).start()
        self.reply=patch.object(main,"_reply_line").start()

    def event(self, private=True, message=None):
        return {"type":"message","source":({"type":"user","userId":"one"} if private
                else {"type":"group","groupId":"g1","userId":"one"}),
                "replyToken":"fake","message":message or {"type":"location","latitude":13.75630,"longitude":100.5018}}

    def test_only_private_optin_stores_pin_and_stop_erases_it(self):
        main._line_event(self.event())
        self.assertFalse(self.p.exists())
        main._line_event(self.event(False,{"type":"text","text":"แจ้งเตือนตามพิกัด"}))
        main._line_event(self.event(False))
        self.assertFalse(self.p.exists())
        main._line_event(self.event(True,{"type":"text","text":"แจ้งเตือนตามพิกัด"}))
        self.assertFalse(self.p.exists())
        main._line_event(self.event())
        self.assertEqual([13.756,100.502],read_json(self.p,{})["one"]["point"])
        self.assertNotIn("100.502",self.reply.call_args.args[1])
        main._line_event(self.event(True,{"type":"text","text":"ปิดแจ้งเตือน"}))
        self.assertIs(read_json(self.p,{})["one"],False)

    def test_location_button_is_offered_only_after_direct_command(self):
        main._line_event(self.event(False,{"type":"text","text":"แจ้งเตือนตามพิกัด"}))
        self.assertFalse(self.reply.call_args.kwargs.get("offer_location"))
        main._line_event(self.event(True,{"type":"text","text":"แจ้งเตือนตามพิกัด"}))
        self.assertTrue(self.reply.call_args.kwargs.get("offer_location"))
        self.assertFalse(self.p.exists())

    def test_point_alert_repeats_neither_in_cooldown_nor_after_optout(self):
        main._request_point("one")
        self.assertTrue(main._save_requested_point("one",13.7563,100.5018))
        data=rt.estimate(make_series([0,.8,.8,0,0]),NOW)
        with patch.object(rt,"fetch",return_value=data) as fetch, patch.object(main,"send_line_push",return_value=True) as push, patch.object(main,"_pin_radar_result",return_value={}):
            main.scheduled_point_alerts(NOW)
            main.scheduled_point_alerts(NOW+timedelta(minutes=5))
            push.assert_called_once()
            fetch.assert_called_once()
            self.assertIn("ฝนอาจหยุด",json.dumps(push.call_args.args[1],ensure_ascii=False))
            main._set_subscription("one",False)
            main.scheduled_point_alerts(NOW+timedelta(hours=5))
            push.assert_called_once()


if __name__=="__main__":
    unittest.main()
