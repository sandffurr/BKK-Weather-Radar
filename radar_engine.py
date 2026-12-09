import hashlib
import io
import math
import os
import re
import time
from datetime import datetime, timezone, timedelta
from typing import Any
from urllib.parse import urljoin

import cv2
import numpy as np
import requests
from PIL import Image

RADAR_PAGE_URL = "https://weather.bangkok.go.th/radar/RadarHighResolutionNk.aspx"
RADAR_HANDLER_URL = "https://weather.bangkok.go.th/radar/ImageHandlerNongkamHigh.ashx"
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
OWM_CURRENT_URL = "https://api.openweathermap.org/data/2.5/weather"
OWM_FORECAST_URL = "https://api.openweathermap.org/data/2.5/forecast"

BKK_TZ = timezone(timedelta(hours=7))
RADAR_HISTORY_DIR = os.path.join("static", "radar_history")
WEATHER_TTL_SECONDS = 600

PAGE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://weather.bangkok.go.th/",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
}

IMAGE_HEADERS = {
    "User-Agent": PAGE_HEADERS["User-Agent"],
    "Referer": RADAR_PAGE_URL,
    "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
}

_CACHE: dict[str, Any] = {
    "last_md5": None,
    "last_image_path": None,
    "last_timestamp": None,
    "last_analysis": None,
}

_WEATHER_CACHE: dict[str, Any] = {
    "ts": 0.0,
    "key": None,
    "data": None,
}


def _request_with_retry(
    session_or_requests: Any,
    method: str,
    url: str,
    retries: int = 2,
    backoff: float = 1.5,
    **kwargs: Any,
) -> requests.Response:
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            resp = session_or_requests.request(method, url, **kwargs)
            resp.raise_for_status()
            return resp
        except (requests.ConnectionError, requests.Timeout) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(backoff * (attempt + 1))
                continue
            raise
        except requests.HTTPError:
            raise
    if last_exc:
        raise last_exc
    raise RuntimeError("Unexpected request failure")


def build_radar_url(now: datetime | None = None) -> str:
    dt = now or datetime.now(BKK_TZ)
    sub_sec = f"{int(dt.microsecond / 10000):02d}"
    stamp = dt.strftime("%Y%m%d%H%M%S") + sub_sec
    return f"{RADAR_HANDLER_URL}?{stamp}"


def extract_radar_image_url_from_html(html_text: str, base_url: str = RADAR_PAGE_URL) -> str:
    patterns = [
        r"""['"]([^'"]*ImageHandlerNongkamHigh\.ashx[^'"]*)['"]""",
        r"""['"]([^'"]*Nongkam[^'"]*\.(?:ashx|png|jpg|jpeg)[^'"]*)['"]""",
        r"""<img[^>]+src=['"]([^'"]+)['"]""",
    ]
    for pat in patterns:
        matches = re.findall(pat, html_text, flags=re.IGNORECASE)
        for m in matches:
            lower_m = m.lower()
            if any(k in lower_m for k in ("nongkam", "imagehandler", "radar")):
                return urljoin(base_url, m.replace("&amp;", "&"))
    return build_radar_url()


def fetch_radar_bytes_from_aspx(timeout: int = 20) -> tuple[bytes, str]:
    session = requests.Session()
    page_resp = _request_with_retry(session, "GET", RADAR_PAGE_URL, headers=PAGE_HEADERS, timeout=timeout)
    img_url = extract_radar_image_url_from_html(page_resp.text, RADAR_PAGE_URL)

    img_resp = _request_with_retry(session, "GET", img_url, headers=IMAGE_HEADERS, timeout=timeout)
    content_type = (img_resp.headers.get("Content-Type") or "").lower()
    if "text/html" in content_type or len(img_resp.content) < 500:
        raise ValueError(
            f"ปลายทางไม่ได้ส่งไฟล์ภาพกลับมา (Content-Type: {content_type}, size: {len(img_resp.content)})"
        )

    pil_img = Image.open(io.BytesIO(img_resp.content)).convert("RGB")
    buf = io.BytesIO()
    pil_img.save(buf, format="JPEG", quality=90)
    return buf.getvalue(), img_url


def fetch_radar_bytes(timeout: int = 20) -> tuple[bytes, str]:
    return fetch_radar_bytes_from_aspx(timeout=timeout)


def deg_to_compass_th(deg: float | None) -> str:
    if deg is None:
        return "ไม่ทราบทิศ"
    dirs = [
        "เหนือ",
        "ตะวันออกเฉียงเหนือ",
        "ตะวันออก",
        "ตะวันออกเฉียงใต้",
        "ใต้",
        "ตะวันตกเฉียงใต้",
        "ตะวันตก",
        "ตะวันตกเฉียงเหนือ",
    ]
    idx = int(((float(deg) % 360) + 22.5) // 45) % 8
    return dirs[idx]


def fetch_openweather(lat: float = 13.7563, lon: float = 100.5018, timeout: int = 10) -> dict[str, Any]:
    """ดึงข้อมูลสภาพอากาศปัจจุบันและพยากรณ์ฝนระยะสั้นจาก OpenWeatherMap"""
    api_key = os.getenv("OPENWEATHER_API_KEY", "").strip()
    if not api_key:
        return {"ok": False, "error": "missing_api_key", "message": "ยังไม่ได้ตั้งค่า OPENWEATHER_API_KEY"}

    params = {
        "lat": lat,
        "lon": lon,
        "appid": api_key,
        "units": "metric",
        "lang": "th",
    }

    resp = _request_with_retry(requests, "GET", OWM_CURRENT_URL, params=params, timeout=timeout)
    data = resp.json()

    main_info = data.get("main", {})
    wind_info = data.get("wind", {})
    rain_info = data.get("rain", {})
    weather_list = data.get("weather", [])
    weather_desc = weather_list[0].get("description") if weather_list else None

    rain_1h = rain_info.get("1h", 0.0)
    wind_speed_ms = wind_info.get("speed")
    wind_speed_kmh = round(float(wind_speed_ms) * 3.6, 1) if wind_speed_ms is not None else None
    wind_deg = wind_info.get("deg")

    # ประเมินสถานะฝนเบื้องต้นจากปริมาณฝน 1 ชม. และคำอธิบายอากาศ
    desc_text = (weather_desc or "").lower()
    if rain_1h >= 10.0 or "หนัก" in desc_text:
        intensity = "ฝนหนัก (OpenWeatherMap)"
        alert_recommended = True
    elif rain_1h > 0.0 or "ฝน" in desc_text:
        intensity = "มีฝน/ละอองฝน (OpenWeatherMap)"
        alert_recommended = True
    else:
        intensity = "ไม่พบฝนจากสถานีตรวจอากาศ"
        alert_recommended = False

    # ดึงโอกาสเกิดฝนถัดไปจาก forecast 3-hour (ถ้าเรียกได้)
    pop_next_pct = None
    try:
        f_resp = requests.get(
            OWM_FORECAST_URL,
            params={"lat": lat, "lon": lon, "appid": api_key, "units": "metric", "cnt": 2},
            timeout=timeout,
        )
        if f_resp.ok:
            f_list = f_resp.json().get("list", [])
            if f_list:
                pop_next_pct = round(float(f_list[0].get("pop", 0.0)) * 100)
    except Exception:
        pass

    wind_dir_th = deg_to_compass_th(wind_deg)
    return {
        "ok": True,
        "source": "OpenWeatherMap",
        "location_name": data.get("name") or "กรุงเทพมหานคร",
        "description": weather_desc or "-",
        "temperature_c": main_info.get("temp"),
        "feels_like_c": main_info.get("feels_like"),
        "humidity_pct": main_info.get("humidity"),
        "rain_1h_mm": rain_1h,
        "pop_next_pct": pop_next_pct,
        "wind_speed_kmh": wind_speed_kmh,
        "wind_direction_deg": wind_deg,
        "wind_direction_th": wind_dir_th,
        "upwind_summary": f"ลมจากทิศ{wind_dir_th}" if wind_deg is not None else "รอข้อมูลทิศลม",
        "intensity": intensity,
        "alert_recommended": alert_recommended,
    }


def fetch_weather_forecast(lat: float = 13.7563, lon: float = 100.5018, timeout: int = 10) -> dict[str, Any]:
    """ดึงข้อมูลสภาพอากาศ โดยลอง OpenWeatherMap ก่อนและสำรองด้วย Open-Meteo"""
    cache_key = f"{round(lat, 3)},{round(lon, 3)}"
    now_ts = time.time()

    if (
        _WEATHER_CACHE["data"] is not None
        and _WEATHER_CACHE["key"] == cache_key
        and (now_ts - _WEATHER_CACHE["ts"]) < WEATHER_TTL_SECONDS
    ):
        return _WEATHER_CACHE["data"]

    try:
        owm = fetch_openweather(lat=lat, lon=lon, timeout=timeout)
        if owm.get("ok"):
            _WEATHER_CACHE["ts"] = now_ts
            _WEATHER_CACHE["key"] = cache_key
            _WEATHER_CACHE["data"] = owm
            return owm
    except Exception:
        pass

    params = {
        "latitude": lat,
        "longitude": lon,
        "current": "temperature_2m,relative_humidity_2m,precipitation,rain,wind_speed_10m,wind_direction_10m,weather_code",
        "timezone": "Asia/Bangkok",
    }

    try:
        resp = _request_with_retry(requests, "GET", OPEN_METEO_URL, params=params, timeout=timeout)
        data = resp.json()
        current = data.get("current", {})
        wind_deg = current.get("wind_direction_deg")
        rain_mm = current.get("rain", 0.0) or 0.0
        result = {
            "ok": True,
            "source": "Open-Meteo",
            "location_name": "กรุงเทพมหานคร",
            "description": "ข้อมูลสภาพอากาศจาก Open-Meteo",
            "temperature_c": current.get("temperature_2m"),
            "humidity_pct": current.get("relative_humidity_2m"),
            "precipitation_mm": current.get("precipitation"),
            "rain_1h_mm": rain_mm,
            "wind_speed_kmh": current.get("wind_speed_10m"),
            "wind_direction_deg": wind_deg,
            "wind_direction_th": deg_to_compass_th(wind_deg),
            "upwind_summary": f"ลมจากทิศ{deg_to_compass_th(wind_deg)}" if wind_deg is not None else "รอข้อมูลทิศลม",
            "intensity": "มีฝน (Open-Meteo)" if rain_mm > 0 else "ไม่พบฝนจากสถานีตรวจอากาศ",
            "alert_recommended": rain_mm > 0,
        }
        _WEATHER_CACHE["ts"] = now_ts
        _WEATHER_CACHE["key"] = cache_key
        _WEATHER_CACHE["data"] = result
        return result
    except Exception as exc:
        if _WEATHER_CACHE["data"] is not None:
            return _WEATHER_CACHE["data"]
        return {"ok": False, "error": str(exc)}


def analyze_radar_image(raw_bytes: bytes, wind_deg: float | None = None) -> dict[str, Any]:
    pil_img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
    img_np = np.array(pil_img)
    h, w, _ = img_np.shape

    hsv = cv2.cvtColor(img_np, cv2.COLOR_RGB2HSV)

    lower_rain = np.array([25, 60, 70], dtype=np.uint8)
    upper_rain = np.array([95, 255, 255], dtype=np.uint8)
    mask_green_yellow = cv2.inRange(hsv, lower_rain, upper_rain)

    lower_heavy = np.array([0, 90, 90], dtype=np.uint8)
    upper_heavy = np.array([24, 255, 255], dtype=np.uint8)
    mask_orange_red = cv2.inRange(hsv, lower_heavy, upper_heavy)

    rain_mask = cv2.bitwise_or(mask_green_yellow, mask_orange_red)
    rain_pixels = int(np.count_nonzero(rain_mask))
    heavy_pixels = int(np.count_nonzero(mask_orange_red))
    total_pixels = max(w * h, 1)
    rain_ratio_pct = round((rain_pixels / total_pixels) * 100, 3)

    if heavy_pixels > 800 or rain_ratio_pct >= 2.0:
        intensity = "ฝนหนักถึงปานกลาง"
        alert_recommended = True
    elif rain_pixels > 250 or rain_ratio_pct >= 0.3:
        intensity = "ฝนเล็กน้อยถึงปานกลาง"
        alert_recommended = True
    else:
        intensity = "ไม่พบกลุ่มฝนเด่นชัด"
        alert_recommended = False

    wind_dir_th = deg_to_compass_th(wind_deg)
    upwind_hint = f"ลมจากทิศ{wind_dir_th}" if wind_deg is not None else "รอข้อมูลทิศลม"

    ys, xs = np.where(rain_mask > 0)
    centroid = None
    distance_from_center_px = None
    if len(xs) > 0:
        cx = float(np.mean(xs))
        cy = float(np.mean(ys))
        centroid = {"x": round(cx, 1), "y": round(cy, 1)}
        distance_from_center_px = round(math.hypot(cx - (w / 2.0), cy - (h / 2.0)), 1)

    return {
        "image_size": {"width": w, "height": h},
        "rain_pixels": rain_pixels,
        "heavy_pixels": heavy_pixels,
        "rain_ratio_pct": rain_ratio_pct,
        "intensity": intensity,
        "alert_recommended": alert_recommended,
        "wind_direction_th": wind_dir_th,
        "upwind_summary": upwind_hint,
        "centroid": centroid,
        "distance_from_center_px": distance_from_center_px,
    }


def save_radar_snapshot(raw_bytes: bytes, timestamp_str: str) -> str:
    os.makedirs(RADAR_HISTORY_DIR, exist_ok=True)
    filename = f"radar_{timestamp_str}.jpg"
    full_path = os.path.join(RADAR_HISTORY_DIR, filename)

    pil_img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
    pil_img.save(full_path, format="JPEG", quality=88)

    files = sorted(
        [f for f in os.listdir(RADAR_HISTORY_DIR) if f.startswith("radar_") and f.endswith(".jpg")]
    )
    if len(files) > 24:
        for old_file in files[:-24]:
            try:
                os.remove(os.path.join(RADAR_HISTORY_DIR, old_file))
            except OSError:
                pass

    return f"/static/radar_history/{filename}"


def fetch_and_analyze(lat: float = 13.7563, lon: float = 100.5018) -> dict[str, Any]:
    now = datetime.now(BKK_TZ)
    timestamp_display = now.strftime("%Y-%m-%d %H:%M:%S")
    timestamp_file = now.strftime("%Y%m%d_%H%M%S")
    weather = fetch_weather_forecast(lat=lat, lon=lon)
    wind_deg = weather.get("wind_direction_deg") if weather.get("ok") else None

    fallback_analysis = {
        "intensity": weather.get("intensity") if weather.get("ok") else "ไม่พบข้อมูลเรดาร์ชั่วคราว",
        "alert_recommended": bool(weather.get("alert_recommended")) if weather.get("ok") else False,
        "wind_direction_th": deg_to_compass_th(wind_deg),
        "upwind_summary": f"ลมจากทิศ{deg_to_compass_th(wind_deg)}" if wind_deg is not None else "รอข้อมูลทิศลม",
        "rain_1h_mm": weather.get("rain_1h_mm") if weather.get("ok") else 0.0,
        "pop_next_pct": weather.get("pop_next_pct") if weather.get("ok") else None,
    }

    try:
        raw_bytes, source_url = fetch_radar_bytes()
        img_md5 = hashlib.md5(raw_bytes).hexdigest()

        if (
            img_md5 == _CACHE["last_md5"]
            and _CACHE["last_image_path"]
            and os.path.exists(str(_CACHE["last_image_path"]).lstrip("/"))
        ):
            image_url = _CACHE["last_image_path"]
        else:
            image_url = save_radar_snapshot(raw_bytes, timestamp_file)
            _CACHE["last_md5"] = img_md5
            _CACHE["last_image_path"] = image_url

        analysis = analyze_radar_image(raw_bytes, wind_deg=wind_deg)
        _CACHE["last_timestamp"] = timestamp_display
        _CACHE["last_analysis"] = analysis

        return {
            "ok": True,
            "mode": "radar_image",
            "timestamp": timestamp_display,
            "source_url": source_url,
            "md5": img_md5,
            "latest_image": image_url,
            "analysis": analysis,
            "weather": weather,
        }

    except Exception as exc:
        return {
            "ok": bool(weather.get("ok")),
            "mode": "weather_fallback",
            "error": "radar_unavailable",
            "message": f"ดึงภาพเรดาร์ตรงไม่ได้ ({exc}) — แสดงข้อมูลสภาพอากาศแทน",
            "timestamp": timestamp_display,
            "latest_image": _CACHE["last_image_path"],
            "analysis": _CACHE["last_analysis"] or fallback_analysis,
            "weather": weather,
        }
