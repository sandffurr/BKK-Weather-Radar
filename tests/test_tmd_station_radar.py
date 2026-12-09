"""Station guardrails; optionally run all real-frame checks with TMD_STATION_FIXTURE_DIR."""
import io
import os
from pathlib import Path
from unittest import TestCase, mock

import numpy as np
from PIL import Image

import tmd_station_radar as radar


class StationRadarTests(TestCase):
    def setUp(self):
        self.station = radar.STATIONS[0]
        self.end = 1796838900  # fixture scan time, in unix seconds
        self.point = radar.CENTER.copy()

    def scan(self,x=None,y=None):
        out=np.zeros((800,965),dtype=bool)
        if x is not None and y is not None:
            out[y-4:y+5,x-4:x+5]=True
        return out

    def test_stale_preserves_original_timestamp(self):
        t=self.end
        r=radar._point_result([(t,self.scan(483,399))],self.station,self.point,t+radar.MAX_AGE)
        self.assertEqual((r["status"],r["reason"]),("unavailable","stale"))
        self.assertIsNotNone(r["frame_at"])
        self.assertEqual(r["expires_at"],t+radar.MAX_AGE)

    def test_future_is_not_usable(self):
        t=self.end
        r=radar._point_result([(t,self.scan(483,399))],self.station,self.point,t-60)
        self.assertEqual(r["reason"],"future_scan")

    def test_near_pin_distinguished_from_local_quiet(self):
        t=self.end
        n=radar._point_result([(t,self.scan(483,407))],self.station,self.point,t+60)
        self.assertEqual(n["status"],"near_pin")
        self.assertEqual(n["near_km"],radar.PIN_KM)
        b=radar._point_result([(t,self.scan(605,405))],self.station,self.point,t+60)
        self.assertEqual(b["status"],"no_clear_echo")
        blank=radar._point_result([(t,self.scan())],self.station,self.point,t+60)
        self.assertEqual(blank["reason"],"empty_frame")

    def test_approaching_requires_three_close_cadence_consistent_scans(self):
        t=self.end
        rows=[(t-600,self.scan(555,400)), (t-300,self.scan(542,400)), (t,self.scan(530,400))]
        motion=radar._point_result(rows,self.station,self.point,t+60)
        self.assertEqual(motion["status"],"approaching")
        self.assertEqual(motion["direction"],"ตะวันออก")
        self.assertNotIn("eta",motion)
        for weak in (rows[-2:],[(t-900,rows[0][1]),*rows[1:]],
                     [(t-600,self.scan(538,400)),*rows[1:]]):
            self.assertEqual(radar._point_result(weak,self.station,self.point,t+60)["status"],
                             "echo_nearby")

    def test_tangential_pass_does_not_count_as_approaching(self):
        t=self.end
        rows=[(t-600,self.scan(555,456)),(t-300,self.scan(542,456)),(t,self.scan(530,456))]
        self.assertEqual(radar._point_result(rows,self.station,self.point,t+60)["status"],"echo_nearby")

    def test_invalid_coordinates_do_not_poll_upstream(self):
        with mock.patch.object(radar,"_snapshot") as snapshot:
            rows=radar.statuses(float("nan"),100,self.end)
        self.assertEqual(set(rows),{"nong_khaem","nong_chok"})
        self.assertTrue(all(r["reason"]=="invalid_point" for r in rows.values()))
        snapshot.assert_not_called()

    def test_stations_are_independent(self):
        with mock.patch.object(radar,"_snapshot",
                side_effect=lambda s: ([(self.end,self.scan(500,400))],None)
                if s.key=="nong_khaem" else (None,"source_unavailable")):
            rows=radar.statuses(self.station.lat,self.station.lon,self.end+10)
        self.assertEqual(rows["nong_khaem"]["status"],"near_pin")
        self.assertEqual(rows["nong_chok"]["status"],"unavailable")

    def test_small_gif_does_not_fall_back_to_guessing_geometry(self):
        out=io.BytesIO()
        Image.new("RGB",(32,20)).save(out,format="GIF")
        with self.assertRaises(ValueError):
            radar._decode(out.getvalue(),self.station)

    def test_real_frames_when_fixtures_are_available(self):
        p=os.getenv("TMD_STATION_FIXTURE_DIR")
        if not p:
            self.skipTest("official GIFs are external; set TMD_STATION_FIXTURE_DIR for a live fixture check")
        expected={"nk":(1796835600,1796838900),"nc":(1796835300,1796838600)}
        for st,key in zip(radar.STATIONS,("nk","nc")):
            path=Path(p)/f"{key}.gif"
            with self.subTest(station=key), Image.open(path) as im:
                self.assertEqual(im.n_frames,12)
                stamps=[]
                for f in range(im.n_frames):
                    im.seek(f)
                    rgb=np.asarray(im.convert("RGB"))
                    self.assertTrue(radar._expected_basemap(rgb,st))
                    stamps.append(radar._scan_time(rgb,st))
                self.assertEqual(tuple(stamps),tuple(range(expected[key][0],expected[key][1]+1,300)))
                frames=radar._decode(path.read_bytes(),st)
                self.assertEqual(len(frames),5)
                self.assertEqual(frames[-1][0],expected[key][1])
                point=radar.pixel_point(st,13.7575,100.565)
                held=radar._point_result(frames,st,point,stamps[-1]+60)
                self.assertEqual(held["status"],"echo_nearby")
                self.assertNotIn("eta",held)

