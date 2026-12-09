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


