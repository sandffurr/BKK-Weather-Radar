import io
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image
import main
import tmd_radar


def jpg():
    b=io.BytesIO()
    Image.new("RGB",(200,200),color="white").save(b,"JPEG")
    return b.getvalue()


class Fallback(unittest.TestCase):
    def test_use_alternate_by_default_without_requesting_challenged_source(self):
        with patch.object(main,"BMA_DIRECT_ENABLED",False), patch.object(main,"_primary_recent",return_value=False), \
             patch.object(main.radar_engine,"fetch_and_analyze") as primary, \
             patch.object(main.radar_engine,"fetch_weather_forecast",return_value={"ok":True}), \
             patch.object(tmd_radar,"snapshot",return_value=(jpg(),"alternate")):
            client=TestClient(main.app)
            response=client.get("/api/radar")
            self.assertEqual(200,response.status_code)
            data=response.json()
            self.assertFalse(data["ok"])
            self.assertIsNone(data["latest_image"])
            self.assertIsNone(data["analysis"])
            self.assertFalse(data["display_fallback"]["scan_time_verified"])
            self.assertEqual(200,client.get(data["display_fallback"]["image"]).status_code)
            self.assertTrue(client.get(data["display_fallback"]["image"]).headers["content-type"].startswith("image/jpeg"))
            primary.assert_not_called()

    def test_valid_primary_beats_fallback(self):
        with patch.object(main,"_primary_recent",return_value=True), patch.object(tmd_radar,"snapshot") as alt, \
             patch.object(main.radar_engine,"fetch_weather_forecast",return_value={"ok":True}), \
             patch.dict(main.radar_engine._CACHE,{"last_image_path":"/static/radar_history/radar_primary.jpg"}):
            data=TestClient(main.app).get("/api/radar").json()
            self.assertIn("radar_primary",data["latest_image"])
            self.assertNotIn("display_fallback",data)
            alt.assert_not_called()

    def test_display_fallback_does_not_enter_nowcast_history(self):
        with tempfile.TemporaryDirectory() as d, patch.object(main.radar_engine,"RADAR_HISTORY_DIR",d), \
             patch.object(tmd_radar,"snapshot",return_value=(jpg(),"alternate")):
            client=TestClient(main.app)
            self.assertEqual(200,client.get("/api/radar/tmd-image").status_code)
            self.assertEqual([],client.get("/api/history").json()["frames"])
            self.assertEqual("unavailable",main.advanced.nowcast()["status"])

    def test_adapter_rejects_a_fake_jpeg(self):
        class Fake:
            status_code=200; headers={"Content-Type":"image/jpeg"}
            def __enter__(self):return self
            def __exit__(self,*a): return False
            def iter_content(self,n): return [b"<html>blocked</html>"]
        with patch.object(tmd_radar,"_CACHE",(0,None)),patch.object(tmd_radar.requests,"get",return_value=Fake()):
            self.assertIsNone(tmd_radar.snapshot())
