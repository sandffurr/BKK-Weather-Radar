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


class EchoDeparture(unittest.TestCase):
    t=EchoArrival.t

    def station_case(self, kind="bounded", age=60):
        point=station.CENTER.copy()
        if kind=="clipped_scan":
            point+=[215,0]
        elif kind=="tangent":
            point+=[0,4]
        rows=[]
        for i in range(3):
            x=int(point[0])+51+(2-i)*14
            if kind=="already_near":
                x-=38
            frame=np.zeros((800,965),dtype=bool)
            width={"horizon":48,"overlap":7}.get(kind,11)
            frame[395:405,x:x+width]=True
            if kind=="hole":
                frame[398:402,x+4:x+7]=False
            if kind=="competing":
                frame[421,502:505]=True
            rows.append((self.t-600+i*300,frame))
        return station._point_result(rows,station.STATIONS[0],point,self.t+age)

    def test_station_clearance_is_after_arrival_and_conservatively_rounded(self):
        value=self.station_case()
        keys=("from","to")
        en0,en1=(datetime.fromisoformat(value["arrival"][k]).timestamp() for k in keys)
        ex0,ex1=(datetime.fromisoformat(value["departure"][k]).timestamp() for k in keys)
        self.assertTrue(self.t<en0<en1<=ex0<ex1<=self.t+2700)
        self.assertGreaterEqual(ex1-ex0,900)
        self.assertEqual([ex0%300,ex1%300],[0,0])
        self.assertNotIn("stop",value)

    def test_station_no_clearance_with_hole_competitor_tangent_or_clipping(self):
        for reason in ("hole","competing","tangent","clipped_scan","horizon","overlap"):
            with self.subTest(reason=reason):
                value=self.station_case(reason)
                self.assertEqual(value["status"],"approaching")
                self.assertIn("arrival",value)
                self.assertNotIn("departure",value)

    def test_station_no_clearance_if_already_overlapping_or_stale(self):
        self.assertEqual(self.station_case("already_near")["status"],"near_pin")
        self.assertNotIn("departure",self.station_case("already_near"))
        self.assertNotIn("departure",self.station_case(age=481))

    def test_composite_clearance_uses_complete_three_scan_crossing(self):
        lat,lon=13.75,100.56
        x,y=map(round,composite.pixel_point(lat,lon))
        t=self.t+900  # 18:15 UTC, a verified 15-minute catalog slot
        rows=[]
        for i in range(3):
            left=x+26+(2-i)*19
            frame=np.zeros((composite.HEIGHT,composite.WIDTH),bool)
            frame[y-4:y+5,left:left+13]=True
            rows.append((t-1800+i*900,frame,bytes([i])))
        def result(use, age=60):
            return composite._point_result(use,lat,lon,t+age)
        value=result(rows)
        self.assertEqual(value["status"],"approaching")
        self.assertIn("arrival",value)
        self.assertIn("departure",value)
        self.assertLessEqual(value["arrival"]["to"],value["departure"]["from"])
        self.assertEqual(datetime.fromisoformat(value["departure"]["to"]).timestamp(),t+2700)
        self.assertNotIn("departure",result(rows[-2:]))
        self.assertNotIn("departure",result(rows,age=901))
        rows[0][1][y+7,x:x+3]=True
        self.assertNotIn("departure",result(rows))
