from unittest import TestCase
from unittest.mock import patch
from datetime import datetime, timezone

from fastapi.testclient import TestClient
import main
import multi_radar as m


class MultiRadarTests(TestCase):
    now=1796840400

    def row(self,status,time_offset=-300,expiry_offset=300,**extra):
        return dict(status=status,frame_at=datetime.fromtimestamp(self.now+time_offset,timezone.utc).isoformat(),
                    expires_at=self.now+expiry_offset,**extra)

    def test_expiry_and_future_and_unknown_are_not_observations(self):
        self.assertEqual("stale",m.checked(self.row("near_pin",expiry_offset=-1),self.now)["reason"])
        self.assertEqual("timestamps",m.checked(self.row("near_pin",time_offset=135),self.now)["reason"])
        self.assertEqual("unavailable",m.checked({"status":"near_pin"},self.now)["status"])
        self.assertEqual("unavailable",m.checked({"status":[]},self.now)["status"])
        self.assertNotIn("start",m.checked(self.row("near_pin",start=42),self.now))

    def test_sources_conflict_and_one_downtime(self):
        def error(*a,**kw): raise OSError("source down")
        with patch.object(m.tmd_composite_radar,"status",return_value=self.row("near_pin",near_km=5)),              patch.object(m.tmd_station_radar,"statuses",return_value={"nong_khaem":self.row("no_clear_echo"),"nong_chok":self.row("near_pin",expiry_offset=-10)}),              patch.object(m.point_radar,"status",side_effect=error):
            out=m.compare(13.752,100.569,now=self.now)
        self.assertEqual("varies",out["summary"]["status"])
        self.assertEqual(["tmd_composite"],out["summary"]["near_sources"])
        self.assertEqual(2,out["summary"]["available"])
        self.assertEqual("stale",out["sources"]["nong_chok"]["reason"])
        self.assertEqual("unavailable",out["sources"]["rainviewer"]["status"])

    def test_api_rounded_json_and_no_line(self):
        c=TestClient(main.app)
        with patch.object(main.multi_radar,"compare",return_value={"summary":{},"sources":{}}) as cmp, patch.object(main,"send_line_push") as push:
            r=c.post("/api/radar-sources",json={"lat":13.75155,"lon":100.5687})
            self.assertEqual(200,r.status_code)
            self.assertEqual("no-store",r.headers["cache-control"])
            cmp.assert_called_once_with(13.752,100.569)
            push.assert_not_called()
        self.assertEqual(422,c.post("/api/radar-sources",json={"lat":97,"lon":0}).status_code)

    def test_no_confirmation_from_unavailable_sources(self):
        rows={key:m.unavailable("feed") for key in m.SOURCE_IDS}
        self.assertEqual("insufficient",m.summarize(rows)["status"])
        rows["rainviewer"]=self.row("approaching")
        self.assertEqual("approaching",m.summarize(rows)["status"])
        self.assertEqual(["rainviewer"],m.summarize(rows)["approach_sources"])

    def test_radar_arrival_only_when_valid_and_not_mosaic(self):
        now=self.now
        interval={
            "from":datetime.fromtimestamp(now+300,timezone.utc).isoformat(),
            "to":datetime.fromtimestamp(now+1500,timezone.utc).isoformat(),
        }
        row=self.row("approaching",arrival=interval)
        self.assertEqual(interval,m.checked(row,now)["arrival"])
        self.assertNotIn("arrival",m.checked(self.row("near_pin",arrival=interval),now))
        self.assertNotIn("arrival",m.checked(self.row("approaching",arrival={"from":interval["to"],"to":interval["from"]}),now))
        with patch.object(m.tmd_composite_radar,"status",return_value=row), \
             patch.object(m.tmd_station_radar,"statuses",return_value={"nong_khaem":row}), \
             patch.object(m.point_radar,"status",return_value=row):
            out=m.compare(13.752,100.569,now=now)
        self.assertEqual(interval,out["sources"]["nong_khaem"]["arrival"])
        self.assertNotIn("arrival",out["sources"]["rainviewer"])

    def test_departure_only_after_separate_qualified_arrival(self):
        now=self.now
        t=lambda m:datetime.fromtimestamp(now+m*60,timezone.utc).isoformat()
        arrival={"from":t(5),"to":t(15)}
        clear={"from":t(20),"to":t(35)}
        both=self.row("approaching",arrival=arrival,departure=clear)
        self.assertEqual(clear,m.checked(both,now)["departure"])
        self.assertNotIn("departure",m.checked(self.row("approaching",departure=clear),now))
        self.assertNotIn("departure",m.checked(self.row("approaching",arrival=arrival,departure={"from":t(10),"to":t(24)}),now))
        self.assertNotIn("departure",m.checked(self.row("echo_nearby",arrival=arrival,departure=clear),now))
        with patch.object(m.tmd_composite_radar,"status",return_value=both), \
             patch.object(m.tmd_station_radar,"statuses",return_value={"nong_khaem":both}), \
             patch.object(m.point_radar,"status",return_value=both):
            out=m.compare(13.752,100.569,now=now)
        self.assertIn("departure",out["sources"]["nong_khaem"])
        self.assertNotIn("departure",out["sources"]["rainviewer"])
