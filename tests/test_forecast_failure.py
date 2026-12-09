from datetime import datetime
from unittest import TestCase
from unittest.mock import patch
import json
import requests

import radar_engine as radar
import rain_timing as timing
from line_weather import BANGKOK


NOW = datetime(2026, 12, 9, 19, 7, tzinfo=BANGKOK)


def _resp(status, json_body=None, headers=None):
    response = requests.Response()
    response.status_code = status
    response.url = timing.URL
    response.headers.update(headers or {})
    response._content = json.dumps(json_body or {}).encode()
    return response


class ForecastFailureTests(TestCase):
    def setUp(self):
        for patcher in (patch.object(timing, "_CACHE", {}),
                        patch.object(timing, "_PROVIDER_RETRY_AT", 0.0),
                        patch.object(radar, "_WEATHER_CACHE", {})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_shared_throttle_on_429_does_not_retry_or_continue_through_weather(self):
        with patch.object(timing.requests, "get", return_value=_resp(429, headers={"Retry-After":"90"})) as get:
            result = timing.fetch(13.752, 100.569, NOW)
            weather = radar.fetch_weather_forecast(13.752, 100.569)
        self.assertEqual(1, get.call_count)
        self.assertEqual("provider_rate_limited", result["reason"])
        self.assertEqual("provider_rate_limited", weather["reason"])
        self.assertEqual("unavailable", result["status"])
        self.assertIsNone(result["start"])
        self.assertFalse(weather["ok"])

    def test_forbidden_is_reported_and_not_retried(self):
        with patch.object(timing.requests, "get", return_value=_resp(403)) as get:
            result = timing.fetch(13.752, 100.569, NOW)
        get.assert_called_once()
        self.assertEqual("provider_denied", result["reason"])
        self.assertIsNone(result["stop"])

    def test_fast_transient_error_retries_once_to_valid_forecast(self):
        result = {
            "minutely_15_units":{"precipitation":"mm"},
            "minutely_15":{"time":[(NOW.replace(minute=15)+i*timing.STEP).isoformat() for i in range(5)],
                         "precipitation":[0,.4,.6,0,0]},
        }
        with patch.object(timing.requests, "get", side_effect=[_resp(503),_resp(200,result)]) as get:
            data = timing.fetch(13.752, 100.569, NOW)
        self.assertEqual(2,get.call_count)
        self.assertEqual("rain_window",data["status"])
        self.assertNotIn("reason",data)
        self.assertIsNotNone(data["stop"])

    def test_provider_retry_after_prevents_retry_even_on_503(self):
        with patch.object(timing.requests,"get",return_value=_resp(503,headers={"Retry-After":"30"})) as get:
            data=timing.fetch(13.752,100.569,NOW)
        get.assert_called_once()
        self.assertEqual("provider_unavailable",data["reason"])

    def test_valid_but_insufficient_series_does_not_make_up_a_window(self):
        data = {"minutely_15_units":{"precipitation":"mm"},
                "minutely_15":{"time":[NOW.replace(minute=15).isoformat()],"precipitation":[1]}}
        with patch.object(timing.requests,"get",return_value=_resp(200,data)):
            result=timing.fetch(13.752,100.569,NOW)
        self.assertEqual("forecast_gap",result["reason"])
        self.assertIsNone(result["start"])

    def test_malformed_units_are_distinct_from_valid_but_short_series(self):
        with patch.object(timing.requests,"get",return_value=_resp(200,{"minutely_15":{},"minutely_15_units":None})):
            result=timing.fetch(13.752,100.569,NOW)
        self.assertEqual("invalid_provider_data",result["reason"])
        self.assertEqual("unavailable",result["status"])

    def test_timing_does_not_fall_back_to_an_expired_success_cache(self):
        timing._CACHE[(13.752,100.569)] = (100.0, {"time":[NOW.replace(minute=15).isoformat()], "precipitation":[2]})
        with patch.object(timing,"monotonic",return_value=1000.0), patch.object(timing.requests,"get",side_effect=requests.Timeout):
            data=timing.fetch(13.752,100.569,NOW)
        self.assertEqual("provider_timeout",data["reason"])
        self.assertEqual("unavailable",data["status"])
        self.assertIsNone(data["start"])

    def test_weather_can_return_its_existing_stale_cache_but_keeps_original_timestamp(self):
        radar._WEATHER_CACHE[(13.752,100.569)] = (400.0,{"ok":True,"observed_at":"2026-12-09T19:00","stale":False})
        with patch.object(radar.time,"time",return_value=1200.0), patch.object(timing.requests,"get",return_value=_resp(403)):
            data=radar.fetch_weather_forecast(13.752,100.569)
        self.assertEqual("2026-12-09T19:00",data["observed_at"])
        self.assertTrue(data["stale"])
        self.assertEqual("provider_denied",data["reason"])
