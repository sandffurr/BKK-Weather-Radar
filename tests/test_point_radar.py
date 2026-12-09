from unittest import TestCase
from unittest.mock import patch

import cv2
import numpy as np
from fastapi.testclient import TestClient

import main
import point_radar as radar


class PointRadarTests(TestCase):
    t = 1796839200
    pin = (120, 250)
    coverage = np.ones((512,256), dtype=bool)

    def result(self, centers, **kwargs):
        frames = []
        for i, pt in enumerate(centers):
            mask = np.zeros((512,256), dtype=np.uint8)
            if pt:
                cv2.circle(mask, pt, 5, 1, -1)
            frames.append((self.t-(len(centers)-1-i)*600, mask.astype(bool)))
        return radar._point_result(frames, kwargs.get("coverage", self.coverage), self.pin, 13.75, kwargs.get("now", self.t+180))

    def test_palette_and_projection(self):
        raster = np.array([[[0,163,224,255],[214,200,143,170],[0,0,0,0]]], dtype=np.uint8)
        self.assertEqual(radar.echo_mask(raster).tolist(), [[True,False,False]])
        x,y = radar.pixel_point(13.7515, 100.5687)
        self.assertTrue(193.0<x<195.0 and 271<y<273)

    def test_point_approach_and_distinguish_no_arrival_timestamp(self):
        r=self.result([(148,250),(144,250),(140,250)])
        self.assertEqual("approaching",r["status"])
        self.assertEqual("ตะวันออก",r["direction"])
        self.assertNotIn("start",r)
        self.assertEqual("mosaic_generation",r["timestamp_kind"])

    def test_near_and_passing_to_the_side(self):
        self.assertEqual("near_pin",self.result([(128,250),(127,250),(126,250)])["status"])
        self.assertEqual("echo_nearby",self.result([(146,263),(142,263),(138,263)])["status"])
        self.assertEqual("echo_nearby",self.result([(134,250),(138,250),(142,250)])["status"])
        self.assertEqual("echo_nearby",self.result([(148,250),(144,250),(148,250)])["status"])

    def test_only_one_frame_no_trend(self):
        self.assertEqual("echo_nearby",self.result([(140,250)])["status"])

    def test_empty_remote_stale_and_uncovered(self):
        self.assertEqual("empty_frame",self.result([None,None,None])["reason"])
        self.assertEqual("no_clear_echo",self.result([(220,360)])["status"])
        self.assertEqual("stale",self.result([(140,250)],now=self.t+1250)["reason"])
        cover=self.coverage.copy();cover[250,120]=False
        self.assertEqual("coverage",self.result([(140,250)],coverage=cover)["reason"])

    def test_catalog_allows_hex_and_rejects_external_paths(self):
        stages=[{"time":self.t-600,"path":"/v2/radar/ab01234567de"},
                {"time":self.t,"path":"/v2/radar/../external"}]
        self.assertEqual([(self.t-600,"/v2/radar/ab01234567de")],radar._manifest_frames({"host":radar.TILES,"radar":{"past":stages}}))
        with self.assertRaises(ValueError): radar._manifest_frames({"host":"https://example.com"})

    def test_api_rounds_coordinates_and_has_no_notifications(self):
        client=TestClient(main.app)
        with patch.object(main.point_radar,"status",return_value={"status":"unavailable"}) as st, patch.object(main,"send_line_push") as line:
            resp=client.post("/api/radar-point",json={"lat":13.75155,"lon":100.56870})
            self.assertEqual(200,resp.status_code)
            self.assertEqual("no-store",resp.headers["cache-control"])
            st.assert_called_once_with(13.752,100.569)
            line.assert_not_called()
        self.assertEqual(422,client.post("/api/radar-point",json={"lat":120,"lon":100}).status_code)
        self.assertIn("กลุ่มฝนใกล้พิกัดจากเรดาร์",client.get("/").text)
