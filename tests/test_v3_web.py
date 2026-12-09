import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import main


class V3Web(unittest.TestCase):
    def setUp(self):
        self.client=TestClient(main.app)

    def test_home_exposes_leaflet_and_no_location_line_enrollment(self):
        r=self.client.get("/")
        self.assertEqual(200,r.status_code)
        self.assertIn("Weather Pro V3",r.text)
        self.assertIn("leaflet@1.9.4",r.text)
        self.assertIn("ฝนจะเริ่มและหยุดเมื่อไร",r.text)

    def test_advanced_routes_and_coordinates(self):
        with patch.object(main.advanced,"models",return_value=[{"model":"test","hours":[]}]) as models, \
             patch.object(main.advanced,"nowcast",return_value={"status":"unavailable","calibrated":False}), \
             patch.object(main.advanced,"verification",return_value={"samples":0,"mae_c":None}):
            resp=self.client.get("/api/advanced",params={"lat":13.67,"lon":100.62})
            self.assertEqual(200,resp.status_code)
            self.assertEqual("unavailable",resp.json()["motion"]["status"])
            models.assert_called_once_with(13.67,100.62)
            self.assertEqual(422,self.client.get("/api/advanced?lat=91&lon=100").status_code)

    def test_empty_history_never_fabricates_nowcast(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp, patch.object(main.radar_engine,"RADAR_HISTORY_DIR",tmp):
            self.assertEqual("unavailable",main.advanced.nowcast()["status"])
            self.assertEqual([],self.client.get("/api/history").json()["frames"])

    def test_v3_verification_runs_even_when_line_not_configured(self):
        data={"ok":True,"temperature_c":29}
        with patch.object(main,"BMA_DIRECT_ENABLED",True), patch.object(main,"LINE_CHANNEL_ACCESS_TOKEN",""), \
             patch.object(main.radar_engine,"fetch_and_analyze",return_value={"weather":data}), \
             patch.object(main.advanced,"record") as record, \
             patch.object(main,"broadcast_line_alert") as send:
            main.scheduled_radar_job()
            record.assert_called_once_with(data)
            send.assert_not_called()

    def test_line_signature_still_required(self):
        with patch.object(main,"LINE_CHANNEL_SECRET","fake-test-only"), patch.object(main.requests,"post") as send:
            self.assertEqual(400,self.client.post("/callback",json={"events":[]}).status_code)
            send.assert_not_called()


if __name__=="__main__":
    unittest.main()
