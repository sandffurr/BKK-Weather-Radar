from datetime import datetime
import unittest

import cv2
import numpy as np

from radar_arrival import arrival_window
import tmd_composite_radar as composite
import tmd_station_radar as station


class EchoArrival(unittest.TestCase):
    t=1796839200

    def estimate(self, pixels=None, prior=(-.70,0), later=(-.77,0), age=120):
        if pixels is None:
            pixels=[[x,y] for x in (22,22.3,22.6) for y in (-.4,0,.4)]
        return arrival_window(
            self.t,self.t+age,pixels,prior,later,
            cadence_minutes=5,spatial_error_km=4,max_age_minutes=8,rounding_minutes=5,
        )

    def test_rounds_outward_with_uncertainty(self):
        value=self.estimate()
        self.assertEqual(set(value),{"from","to"})
        lo,hi=[datetime.fromisoformat(value[k]).timestamp() for k in ("from","to")]
        self.assertEqual((lo%300,hi%300),(0,0))
        self.assertGreater(hi-lo,900)
        self.assertLessEqual(hi,self.t+2700)

    def test_no_stale_future_or_inconsistent_velocity(self):
        for age in (-1,481):
            self.assertIsNone(self.estimate(age=age))
        self.assertIsNone(self.estimate(later=(-.55,.6)))
        self.assertIsNone(self.estimate(later=(-.25,0)))

    def test_no_near_miss_now_or_distant_or_single_edge_pixel(self):
        for pixels in (
            [[22+i*.3,4] for i in range(4)], [[10,i*.1] for i in range(4)],
            [[55,i*.1] for i in range(4)], [[22,0],[22,7],[22,8]],
        ):
            self.assertIsNone(self.estimate(pixels))

    def test_three_matching_station_frames_are_required(self):
        point=station.CENTER.copy()
        rows=[]
        for i,x in enumerate((580,565,550)):
            frame=np.zeros((800,965),bool)
            frame[396:405,x-4:x+5]=True
            rows.append((self.t-600+i*300,frame))
        r=station._point_result(rows,station.STATIONS[0],point,self.t+60)
        self.assertEqual(r["status"],"approaching")
        self.assertIn("arrival",r)
        self.assertNotIn("arrival",station._point_result(
            rows[-2:],station.STATIONS[0],point,self.t+60))
        self.assertNotIn("arrival",station._point_result(
            rows,station.STATIONS[0],point,self.t+481))

    def test_composite_uses_verified_timestamps_and_withholds_nearby_cell(self):
        lat,lon=13.75,100.56
        x,y=map(round,composite.pixel_point(lat,lon))
        rows=[]
        for i,dx in enumerate((61,47,33)):
            frame=np.zeros((composite.HEIGHT,composite.WIDTH),np.uint8)
            cv2.circle(frame,(x+dx,y),5,1,-1)
            rows.append((self.t-1800+i*900,frame.astype(bool),bytes([i])))
        r=composite._point_result(rows,lat,lon,self.t+120)
        self.assertEqual(r["status"],"approaching")
        self.assertIn("arrival",r)
        self.assertNotIn("arrival",composite._point_result(rows[-2:],lat,lon,self.t+120))
        self.assertNotIn("arrival",composite._point_result(rows,lat,lon,self.t+901))
