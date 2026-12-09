import hashlib
import io
import math
import logging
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

from rain_timing import ProviderThrottled, forecast_json, provider_reason

_LOG = logging.getLogger("uvicorn.error")

RADAR_PAGE_URL = "https://weather.bangkok.go.th/radar/RadarHighResolutionNk.aspx"
RADAR_HANDLER_URL = "https://weather.bangkok.go.th/radar/ImageHandlerNongkamHigh.ashx"
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"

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


def build_radar_url(now: datetime | None = None) -> str:
    """สร้าง URL ภาพเรดาร์หนองแขมความละเอียดสูงพร้อม Timestamp ต่อท้าย"""
    dt = now or datetime.now(BKK_TZ)
    sub_sec = f"{int(dt.microsecond / 10000):02d}"
    stamp = dt.strftime("%Y%m%d%H%M%S") + sub_sec
    return f"{RADAR_HANDLER_URL}?{stamp}"


def extract_radar_image_url_from_html(html_text: str, base_url: str = RADAR_PAGE_URL) -> str:
    """ค้นหา URL ภาพเรดาร์หนองแขมจาก HTML / JS ของหน้า RadarHighResolutionNk.aspx"""
    patterns = [
        r'''['"]([^'"]*ImageHandlerNongkamHigh\.ashx[^'"]*)['"]''',
        r'''['"]([^'"]*Nongkam[^'"]*\.(?:ashx|png|jpg|jpeg)[^'"]*)['"]''',
        r'''<img[^>]+src=['"]([^'"]+)['"]''',
    ]
    for pat in patterns:
        matches = re.findall(pat, html_text, flags=re.IGNORECASE)
        for m in matches:
            lower_m = m.lower()
            if any(k in lower_m for k in ("nongkam", "imagehandler", "radar")):
                return urljoin(base_url, m.replace("&amp;", "&"))

    return build_radar_url()


def fetch_radar_bytes_from_aspx(timeout: int = 20) -> tuple[bytes, str]:
    """เปิดหน้า RadarHighResolutionNk.aspx แกะ URL ภาพจริง แล้วดาวน์โหลดไบต์ภาพ"""
    session = requests.Session()
    page_resp = session.get(RADAR_PAGE_URL, headers=PAGE_HEADERS, timeout=timeout)
    page_resp.raise_for_status()

    img_url = extract_radar_image_url_from_html(page_resp.text, RADAR_PAGE_URL)

    img_resp = session.get(img_url, headers=IMAGE_HEADERS, timeout=timeout)
    img_resp.raise_for_status()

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
    """ดาวน์โหลดไบต์ภาพเรดาร์ โดยเริ่มจากหน้า RadarHighResolutionNk.aspx"""
    return fetch_radar_bytes_from_aspx(timeout=timeout)


def fetch_weather_forecast(lat=13.7563, lon=100.5018, timeout=10):
    key = (round(lat, 3), round(lon, 3))
    now = time.time()
    cached = _WEATHER_CACHE.get(key)
    if cached and now-cached[0] < WEATHER_TTL_SECONDS:
        return cached[1]
    params = dict(latitude=lat, longitude=lon, timezone="Asia/Bangkok", forecast_days=7,
        current="temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,rain,wind_speed_10m,wind_direction_10m,weather_code",
        hourly="temperature_2m,precipitation_probability,precipitation,weather_code,wind_speed_10m",
        daily="weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,precipitation_sum,uv_index_max,sunrise,sunset")
    try:
        d=forecast_json(OPEN_METEO_URL,params,timeout=timeout); c=d["current"]
        def rows(section):
            x=d[section]; return [{k:v[i] for k,v in x.items()} for i in range(len(x["time"]))]
        hourly=[x for x in rows("hourly") if x["time"] >= c["time"][:13]+":00"]
        result=dict(ok=True,source="Open-Meteo",stale=False,observed_at=c["time"],interval_seconds=c.get("interval"),temperature_c=c.get("temperature_2m"),humidity_pct=c.get("relative_humidity_2m"),feels_like=c.get("apparent_temperature"),rain_mm=c.get("rain"),precipitation_mm=c.get("precipitation"),wind_speed_kmh=c.get("wind_speed_10m"),wind_direction_deg=c.get("wind_direction_10m"),weather_code=c.get("weather_code"),upwind_summary="ลมจากทิศ"+deg_to_compass_th(c.get("wind_direction_10m")),hourly=hourly[:48],daily=rows("daily"))
        if len(_WEATHER_CACHE)>=256: _WEATHER_CACHE.pop(next(iter(_WEATHER_CACHE)))
        _WEATHER_CACHE[key]=(now,result)
        return result
    except (ProviderThrottled,requests.RequestException,ValueError,TypeError,KeyError,IndexError,AttributeError) as exc:
        reason=provider_reason(exc)
        if not isinstance(exc,ProviderThrottled):
            _LOG.info("Open-Meteo weather unavailable: %s",reason)
        if cached and now-cached[0]<3600: return dict(cached[1],stale=True,reason=reason)
        return dict(ok=False,source="Open-Meteo",error="weather_unavailable",reason=reason)


def deg_to_compass_th(deg: float | None) -> str:
    """แปลงองศาทิศทางลมเป็นทิศภาษาไทย"""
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


def analyze_radar_image(raw_bytes: bytes, wind_deg: float | None = None) -> dict[str, Any]:
    """วิเคราะห์สัดส่วนพิกเซลกลุ่มฝนและทิศทางต้นลมจากภาพเรดาร์"""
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
    """บันทึกภาพเรดาร์ลงโฟลเดอร์ static/radar_history และคืนพาธเว็บ"""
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
    """ดึงภาพเรดาร์และข้อมูลสภาพอากาศ พร้อมดัก Error ไม่ให้แอปพัง"""
    now = datetime.now(BKK_TZ)
    timestamp_display = now.strftime("%Y-%m-%d %H:%M:%S")
    timestamp_file = now.strftime("%Y%m%d_%H%M%S")
    weather = fetch_weather_forecast(lat=lat, lon=lon)
    wind_deg = weather.get("wind_direction_deg") if weather.get("ok") else None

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
        if image_url != _CACHE.get("timestamp_image"):
            _CACHE["last_timestamp"] = timestamp_display
            _CACHE["timestamp_image"] = image_url
        _CACHE["last_analysis"] = analysis

        return {
            "ok": True,
            "timestamp": _CACHE.get("last_timestamp"),
            "source_url": source_url,
            "md5": img_md5,
            "latest_image": image_url,
            "analysis": analysis,
            "weather": weather,
        }

    except requests.HTTPError as exc:
        status_code = exc.response.status_code if exc.response is not None else "unknown"
        fallback_analysis = _CACHE["last_analysis"] or {
            "intensity": "ไม่พบข้อมูลเรดาร์ชั่วคราว",
            "alert_recommended": False,
            "wind_direction_th": deg_to_compass_th(wind_deg),
            "upwind_summary": f"ลมจากทิศ{deg_to_compass_th(wind_deg)}" if wind_deg is not None else "รอข้อมูลทิศลม",
            "rain_ratio_pct": 0.0,
        }
        return {
            "ok": False,
            "error": f"radar_http_{status_code}",
            "message": f"ต้นทางเรดาร์ตอบกลับ HTTP {status_code} (อาจถูกบล็อกคำขอจากเซิร์ฟเวอร์โฮสต์)",
            "timestamp": _CACHE.get("last_timestamp"),
            "latest_image": _CACHE["last_image_path"],
            "analysis": fallback_analysis,
            "weather": weather,
        }

    except Exception as exc:
        fallback_analysis = _CACHE["last_analysis"] or {
            "intensity": "ไม่พบข้อมูลเรดาร์ชั่วคราว",
            "alert_recommended": False,
            "wind_direction_th": deg_to_compass_th(wind_deg),
            "upwind_summary": f"ลมจากทิศ{deg_to_compass_th(wind_deg)}" if wind_deg is not None else "รอข้อมูลทิศลม",
            "rain_ratio_pct": 0.0,
        }
        return {
            "ok": False,
            "error": "radar_fetch_failed",
            "message": str(exc),
            "timestamp": _CACHE.get("last_timestamp"),
            "latest_image": _CACHE["last_image_path"],
            "analysis": fallback_analysis,
            "weather": weather,
        }
