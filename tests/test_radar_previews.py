import io
from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

import main
import multi_radar
import radar_previews as previews


class PreviewTest(TestCase):
    stamp=1796840000

    def setUp(self):
        for frames in previews._FRAMES.values():
            frames.clear()

    def tearDown(self):
        self.setUp()

    def test_picture_is_the_separate_raster_cropped_with_fractional_pin(self):
        image=Image.new("RGBA",(120,100),(255,12,12,255))
        box=(10,20,110,70)
        preview=previews.make(image,box)
        previews.publish("rainviewer",self.stamp,self.stamp+60,preview)
        t=datetime.fromtimestamp(self.stamp,timezone.utc).isoformat()
        spec=previews.public("rainviewer",t,(60,45),self.stamp+1)
        self.assertEqual([50,50],spec["pin"])
        token=spec["path"].split("/")[-1].removesuffix(".jpg")
        received=previews.fetch("rainviewer",token,now=self.stamp+1)
        with Image.open(io.BytesIO(received.body)) as photo:
            self.assertEqual(photo.size,(100,50))
            self.assertEqual(photo.format,"JPEG")
            self.assertGreater(photo.getpixel((30,30))[0],200)
        self.assertNotIn("pin",previews.public("rainviewer",t,(2,2),self.stamp+1))
        self.assertIsNone(previews.public("rainviewer",t,(60,45),self.stamp+61))
        self.assertIsNone(previews.fetch("nong_chok",token,now=self.stamp+1))
        self.assertIsNone(previews.fetch("rainviewer",token,now=self.stamp+61))

    def test_api_http_valid_image_and_no_old_frame(self):
        preview=previews.make(Image.new("RGB",(20,20)))
        previews.publish("nong_khaem",self.stamp,self.stamp+60,preview)
        t=datetime.fromtimestamp(self.stamp,timezone.utc).isoformat()
        url=previews.public("nong_khaem",t,(10,10),self.stamp+1)["path"]
        c=TestClient(main.app)
        with patch.object(previews.time,"time",return_value=self.stamp+42):
            res=c.get(url)
            self.assertEqual(200,res.status_code)
            self.assertIn("max-age=18",res.headers["Cache-Control"])
            self.assertEqual("image/jpeg",res.headers["Content-Type"])
        self.assertEqual(404,c.get(url).status_code)

    def test_current_result_never_receives_a_different_frame_image(self):
        preview=previews.make(Image.new("RGB",(20,20)))
        t=datetime.fromtimestamp(self.stamp,timezone.utc).isoformat()
        previews.publish("rainviewer",self.stamp-600,self.stamp+100,preview)
        data={"status":"echo_nearby","frame_at":t,"expires_at":self.stamp+600}
        with patch.object(multi_radar.tmd_composite_radar,"status",return_value={}), \
             patch.object(multi_radar.tmd_station_radar,"statuses",return_value={}), \
             patch.object(multi_radar.point_radar,"status",return_value=data):
            row=multi_radar.compare(13.752,100.569,now=self.stamp+1)["sources"]["rainviewer"]
            self.assertNotIn("preview",row)
            previews.publish("rainviewer",self.stamp,self.stamp+50,preview)
            row=multi_radar.compare(13.752,100.569,now=self.stamp+1)["sources"]["rainviewer"]
            self.assertIn("preview",row)

    def test_history_is_bounded_ordered_and_expires_with_latest(self):
        stamps=[self.stamp+i*300 for i in range(7)]
        render=previews.make(Image.new("RGB",(40,35),(220,0,0)))
        wrong=previews.make(Image.new("RGB",(35,40),(0,220,0)))
        until=stamps[-1]+1200
        records=[(t,render) for t in stamps]+[(stamps[-2],wrong),(until+1,render)]
        previews.publish_series("nong_chok",stamps[-1],until,records)
        now=stamps[-1]+15
        when=datetime.fromtimestamp(stamps[-1],timezone.utc).isoformat()
        data=previews.public("nong_chok",when,(10,10),now)
        frames=data["history"]
        self.assertEqual(len(frames),3)  # four last slots, excluding mismatched geometry
        self.assertEqual(frames[-1]["path"],data["path"])
        self.assertEqual([f["frame_at"] for f in frames],sorted(f["frame_at"] for f in frames))
        for frame in frames:
            key=frame["path"].rsplit("/",1)[1].removesuffix(".jpg")
            self.assertIsNotNone(previews.fetch("nong_chok",key,now=until-1))
            self.assertIsNone(previews.fetch("nong_chok",key,now=until))
