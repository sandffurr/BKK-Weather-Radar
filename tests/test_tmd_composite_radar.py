from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import patch

import cv2
import numpy as np

import tmd_composite_radar as radar


class CompositeRadarTests(TestCase):
    lat, lon = 13.75, 100.56
    t = datetime(2026, 12, 9, 18, tzinfo=timezone.utc).timestamp()

    def frames(self, offsets):
        x, y = map(round, radar.pixel_point(self.lat, self.lon))
        out = []
        for i, (dx, dy) in enumerate(offsets):
            mask = np.zeros((radar.HEIGHT, radar.WIDTH), np.uint8)
            cv2.circle(mask, (x + dx, y + dy), 5, 1, -1)
            out.append((self.t - (len(offsets) - 1 - i) * 900, mask.astype(bool), bytes([i])))
        return out

    def result(self, frames, now=None):
        return radar._point_result(frames, self.lat, self.lon, self.t + 200 if now is None else now)

    def test_catalog_explicit_utc_and_strict_slot_names(self):
        good = b'background_THA.png "2026-12-09 17:45" overlay=zr/23.png\nbackground_THA.png "2026-12-09 18:00" overlay=zr/24.png'
        with patch.object(radar, "_read", return_value=good):
            self.assertEqual(radar._catalog(), ((self.t - 900, "23"), (self.t, "24")))
        for bad in [
            good.replace(b"zr/24.png", b"../24.png"),
            good.replace(b"18:00", b"18:15"),
            good.replace(b"24.png", b"23.png"),
            good + b"\nbackground_THA.png \"2026-12-09 18:00\" overlay=zr/25.png",
        ]:
            with patch.object(radar, "_read", return_value=bad):
                with self.assertRaises(ValueError):
                    radar._catalog()

    def test_maplibre_mercator_not_latitude_linear(self):
        self.assertEqual(radar.pixel_point(radar.NORTH, radar.WEST), (-.5, -.5))
        self.assertEqual(radar.pixel_point(radar.SOUTH, radar.EAST), (1799.5, 2643.5))
        x, y = radar.pixel_point(self.lat, self.lon)
        linear_y = (radar.NORTH - self.lat) / (radar.NORTH - radar.SOUTH) * radar.HEIGHT - .5
        self.assertGreater(y - linear_y, 20)
        self.assertAlmostEqual(x, 769.346, places=2)

    def test_palette_conservative_and_unknown_rejected(self):
        rgba = np.array([[[255, 255, 255, 0], [102, 196, 60, 255],
                          [105, 203, 90, 255], [227, 98, 42, 255]]], dtype=np.uint8)
        self.assertEqual(radar._mask(rgba).tolist(), [[False, False, True, True]])
        for value in ([17, 4, 1, 255], [105, 203, 90, 150]):
            with self.assertRaises(ValueError):
                radar._mask(np.array([[value]], dtype=np.uint8))

    def test_near_pin_stale_and_no_coverage(self):
        frames = self.frames([(8, 0)])
        self.assertEqual(self.result(frames)["status"], "near_pin")
        self.assertEqual(self.result(frames, self.t + 1801)["reason"], "stale")
        self.assertEqual(radar.status(35.0, 100)["reason"], "out_of_area")

    def test_no_clear_echo_is_not_dry_weather(self):
        r = self.result(self.frames([(260, 260)]))
        self.assertEqual(r["status"], "no_clear_echo")
        self.assertEqual(r["reason"], "no_confirmed_echo_in_image")
        blank = np.zeros((radar.HEIGHT, radar.WIDTH), bool)
        self.assertEqual(self.result([(self.t, blank, b"x")])["reason"], "empty_frame")

    def test_coherent_approach_and_single_frame_nearby(self):
        genuine = self.frames([(48, 0), (36, 0), (24, 0)])
        r = self.result(genuine)
        self.assertEqual(r["status"], "approaching")
        self.assertEqual(r["direction"], "ตะวันออก")
        self.assertNotIn("eta", r)
        self.assertEqual(self.result(genuine[-1:])["status"], "echo_nearby")
        duplicate = [(*row[:2], b"same") for row in genuine]
        self.assertEqual(self.result(duplicate)["status"], "echo_nearby")
        sideways = self.frames([(48, 16), (36, 16), (24, 16)])
        self.assertEqual(self.result(sideways)["status"], "echo_nearby")

    def test_rolling_slots_are_not_mislabeled(self):
        before = ((self.t - 900, "23"), (self.t, "24"))
        after = ((self.t, "23"), (self.t + 900, "24"))
        with patch.object(radar, "_cache", (0, None)), \
                patch.object(radar, "_catalog", side_effect=[before, after]), \
                patch.object(radar, "_frame", return_value=(np.ones((1, 1), bool), b"x")):
            self.assertIsNone(radar._snapshot(self.t))

