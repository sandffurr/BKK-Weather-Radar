import unittest

import numpy as np
import tmd_station_radar as radar


class StationMotionTest(unittest.TestCase):
    point = np.array([480, 400])
    end = 1800000000

    def analyze(self, *tracks, gaps=(600, 300, 0)):
        frames = []
        for i, gap in enumerate(gaps):
            mask = np.zeros((800, 965), dtype=bool)
            for track in tracks:
                x, y = self.point + track[i]
                mask[y-4:y+5, x-4:x+5] = True
            frames.append((self.end-gap, mask))
        return radar._point_result(frames, radar.STATIONS[0], self.point, self.end)

    stationary = [(0, -35)] * 3
    east = [(100, 0), (85, 0), (70, 0)]
    west = [(-105, 0), (-90, 0), (-75, 0)]

    def test_moving_echo_behind_stationary_neighbor(self):
        result = self.analyze(self.stationary, self.east)
        self.assertEqual(result["status"], "approaching")
        self.assertEqual(result["direction"], "ตะวันออก")
        self.assertIn("arrival", result)

    def test_two_incoming_echoes_suppress_single_window(self):
        result = self.analyze(self.east, self.west)
        self.assertEqual(result["status"], "approaching")
        self.assertNotIn("arrival", result)
        self.assertNotIn("departure", result)

    def test_near_pin_has_priority(self):
        self.assertEqual(self.analyze([(0, 0)]*3, self.east)["status"], "near_pin")

    def test_missing_scan(self):
        self.assertEqual(self.analyze(self.east, gaps=(900, 300, 0))["status"], "echo_nearby")

    def test_receding_echo(self):
        self.assertEqual(self.analyze(self.east[::-1])["status"], "echo_nearby")
