import os
import math
import hashlib
import requests
import numpy as np
from PIL import Image
from io import BytesIO
from datetime import datetime

# ตัวสร้างภาพเรดาร์สถานีหนองแขม
RADAR_HANDLER_URL = "https://weather.bangkok.go.th/radar/ImageHandlerNongkamHigh.ashx"

# โฟลเดอร์เก็บภาพเรดาร์ย้อนหลังสำหรับทำภาพเคลื่อนไหวใน Web App
HISTORY_DIR = "static/radar_history"
os.makedirs(HISTORY_DIR, exist_ok=True)

# พิกัดอ้างอิงศูนย์กลางเรดาร์หนองแขมและรัศมีทำการโดยประมาณ (สามารถปรับจูนตามภาพจริงได้)
RADAR_CENTER_LAT = float(os.getenv("RADAR_CENTER_LAT", "13.7047"))
RADAR_CENTER_LON = float(os.getenv("RADAR_CENTER_LON", "100.3488"))
RADAR_RADIUS_KM = float(os.getenv("RADAR_RADIUS_KM", "120.0"))
MAX_HISTORY_FRAMES = int(os.getenv("MAX_HISTORY_FRAMES", "12"))

# พิกัดเริ่มต้น: กรุงเทพมหานคร
DEFAULT_LAT = float(os.getenv("DEFAULT_LAT", "13.7563"))
DEFAULT_LON = float(os.getenv("DEFAULT_LON", "100.5018"))


def build_radar_url() -> str:
    """สร้าง URL แบบเติม Timestamp ปัจจุบันต่อท้าย ? เพื่อหลีกเลี่ยง Cache"""
    now = datetime.now()
    cache_buster = now.strftime("%Y%m%d%H%M%S") + f"{now.microsecond // 10000:02d}"
    return f"{RADAR_HANDLER_URL}?{cache_buster}"


def compute_md5(data: bytes) -> str:
    """คำนวณค่า MD5 Hash ของไฟล์ภาพเพื่อตรวจจับว่าภาพเปลี่ยนรอบหรือยัง"""
    return hashlib.md5(data).hexdigest()


def get_latest_saved_hash() -> str | None:
    """อ่านค่า MD5 Hash ของไฟล์เรดาร์ล่าสุดที่เซฟไว้ (ถ้ามี)"""
    files = sorted(os.listdir(HISTORY_DIR))
    if not files:
        return None
    latest_path = os.path.join(HISTORY_DIR, files[-1])
    with open(latest_path, "rb") as f:
        return compute_md5(f.read())


def cleanup_old_frames(keep: int = MAX_HISTORY_FRAMES) -> None:
    """ลบภาพเก่าออก เหลือไว้เฉพาะจำนวนเฟรมล่าสุดตามที่กำหนด"""
    files = sorted(os.listdir(HISTORY_DIR))
    for old_file in files[:-keep]:
        try:
            os.remove(os.path.join(HISTORY_DIR, old_file))
        except OSError:
            pass


def latlon_to_pixel(lat: float, lon: float, img_width: int, img_height: int) -> tuple[int, int]:
    """แปลงพิกัด Latitude/Longitude เป็นพิกเซล (x, y) บนภาพเรดาร์"""
    dy_km = (lat - RADAR_CENTER_LAT) * 111.32
    dx_km = (lon - RADAR_CENTER_LON) * 111.32 * math.cos(math.radians(RADAR_CENTER_LAT))

    px_per_km_x = (img_width / 2.0) / RADAR_RADIUS_KM
    px_per_km_y = (img_height / 2.0) / RADAR_RADIUS_KM

    x = int((img_width / 2.0) + (dx_km * px_per_km_x))
    y = int((img_height / 2.0) - (dy_km * px_per_km_y))

    x = max(0, min(img_width - 1, x))
    y = max(0, min(img_height - 1, y))
    return x, y


def offset_latlon_by_km(lat: float, lon: float, bearing_deg: float, distance_km: float) -> tuple[float, float]:
    """
    คำนวณพิกัดใหม่เมื่อเคลื่อนที่จาก (lat, lon) ไปในทิศ bearing_deg (องศา 0=เหนือ, 90=ตะวันออก)
    เป็นระยะทาง distance_km กิโลเมตร
    """
    earth_radius_km = 6371.0
    lat1 = math.radians(lat)
    lon1 = math.radians(lon)
    bearing = math.radians(bearing_deg)

    lat2 = math.asin(
        math.sin(lat1) * math.cos(distance_km / earth_radius_km)
        + math.cos(lat1) * math.sin(distance_km / earth_radius_km) * math.cos(bearing)
    )
    lon2 = lon1 + math.atan2(
        math.sin(bearing) * math.sin(distance_km / earth_radius_km) * math.cos(lat1),
        math.cos(distance_km / earth_radius_km) - math.sin(lat1) * math.sin(lat2),
    )
    return math.degrees(lat2), math.degrees(lon2)


def count_rain_pixels_in_area(img_np: np.ndarray, cx: int, cy: int, radius_px: int) -> dict[str, int]:
    """นับจำนวนพิกเซลสีฝน (หนัก / ปานกลาง / เล็กน้อย) ในพื้นที่วงกลมรอบจุด (cx, cy)"""
    h, w, _ = img_np.shape
    r = max(4, radius_px)

    x1 = max(0, cx - r)
    x2 = min(w, cx + r + 1)
    y1 = max(0, cy - r)
    y2 = min(h, cy + r + 1)

    if x1 >= x2 or y1 >= y2:
        return {"heavy": 0, "moderate": 0, "light": 0}

    roi = img_np[y1:y2, x1:x2]

    # กรองเฉพาะพิกเซลที่อยู่ภายในรัศมีวงกลมจริง
    yy, xx = np.ogrid[y1:y2, x1:x2]
    mask = ((xx - cx) ** 2 + (yy - cy) ** 2) <= (r ** 2)

    if not np.any(mask):
        return {"heavy": 0, "moderate": 0, "light": 0}

    red_ch = roi[:, :, 0][mask]
    green_ch = roi[:, :, 1][mask]
    blue_ch = roi[:, :, 2][mask]

    heavy = int(np.sum((red_ch > 200) & (green_ch < 120) & (blue_ch < 80)))
    moderate = int(np.sum((red_ch > 200) & (green_ch > 180) & (blue_ch < 80)))
    light = int(np.sum((green_ch > 160) & (red_ch < 120) & (blue_ch < 120)))

    return {"heavy": heavy, "moderate": moderate, "light": light}


def get_weather_data(lat: float, lon: float) -> dict:
    """ดึงข้อมูลสภาพอากาศปัจจุบันและรายชั่วโมงจาก Open-Meteo API"""
    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat}&longitude={lon}"
        "&current=temperature_2m,relative_humidity_2m,precipitation,wind_speed_10m,wind_direction_10m"
        "&hourly=precipitation_probability,precipitation"
        "&timezone=Asia/Bangkok"
        "&forecast_days=1"
    )
    resp = requests.get(url, timeout=15)
    resp.raise_for_status()
    return resp.json()


def fetch_radar_bytes() -> tuple[bytes, str]:
    """ดาวน์โหลดภาพเรดาร์ล่าสุดจาก ImageHandlerNongkam.ashx พร้อม Header มาตรฐาน"""
    url = build_radar_url()
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Referer": "https://weather.bangkok.go.th/radar/RadarNongkam.aspx",
    }
    resp = requests.get(url, headers=headers, timeout=20)
    resp.raise_for_status()
    return resp.content, url


def fetch_and_analyze(lat: float = DEFAULT_LAT, lon: float = DEFAULT_LON) -> dict:
    """
    ดึงภาพเรดาร์ล่าสุด วิเคราะห์กลุ่มฝนรอบพิกัดและทิศทางต้นลม
    พร้อมดึงข้อมูลลม/ความชื้นจาก Open-Meteo
    """
    raw_bytes, source_url = fetch_radar_bytes()
    new_hash = compute_md5(raw_bytes)
    latest_hash = get_latest_saved_hash()

    img = Image.open(BytesIO(raw_bytes)).convert("RGB")
    img_np = np.array(img)
    h, w, _ = img_np.shape

    is_new_frame = new_hash != latest_hash
    if is_new_frame:
        now = datetime.now()
        filename = f"radar_{now.strftime('%Y%m%d_%H%M%S')}_{now.microsecond // 1000:03d}.jpg"
        filepath = os.path.join(HISTORY_DIR, filename)
        img.save(filepath, "JPEG", quality=88)
        cleanup_old_frames(MAX_HISTORY_FRAMES)

    history_files = sorted(os.listdir(HISTORY_DIR))
    latest_filename = history_files[-1] if history_files else None

    # ข้อมูลลมจาก Open-Meteo (wind_direction_10m คือทิศที่ "ลมพัดมา" ในหน่วยองศา)
    weather_payload = get_weather_data(lat, lon)
    current = weather_payload.get("current", {})
    wind_speed = float(current.get("wind_speed_10m") or 0.0)
    wind_from_deg = float(current.get("wind_direction_10m") or 0.0)

    # พิกัดจุดเป้าหมายบนภาพเรดาร์
    cx, cy = latlon_to_pixel(lat, lon, w, h)
    local_radius_px = max(5, int((w / 2.0) * (15.0 / RADAR_RADIUS_KM)))
    local_rain = count_rain_pixels_in_area(img_np, cx, cy, local_radius_px)

    # ตรวจสอบพื้นที่ "ต้นลม" ห่างออกไปประมาณ 15 กม. ในทิศที่ลมพัดมา (wind_from_deg)
    upwind_dist_km = 15.0
    up_lat, up_lon = offset_latlon_by_km(lat, lon, wind_from_deg, upwind_dist_km)
    ux, uy = latlon_to_pixel(up_lat, up_lon, w, h)
    upwind_radius_px = max(5, int((w / 2.0) * (12.0 / RADAR_RADIUS_KM)))
    upwind_rain = count_rain_pixels_in_area(img_np, ux, uy, upwind_radius_px)

    # ประเมินเวลาโดยประมาณที่กลุ่มฝนต้นลมอาจเคลื่อนตัวมาถึง (หากความเร็วลม > 3 km/h)
    eta_minutes = None
    if wind_speed > 3.0 and (upwind_rain["heavy"] > 10 or upwind_rain["moderate"] > 15):
        eta_minutes = int(round((upwind_dist_km / wind_speed) * 60))

    # สรุปสถานะและเงื่อนไขการแจ้งเตือน
    status = "ปกติ: ไม่พบกลุ่มฝนเด่นชัดในรัศมี 15 กม."
    alert = False

    if local_rain["heavy"] > 15:
        status = "แจ้งเตือน: พบกลุ่มฝนตกหนักใกล้พิกัด"
        alert = True
    elif local_rain["moderate"] > 25:
        status = "เฝ้าระวัง: พบกลุ่มฝนปานกลางใกล้พิกัด"
        alert = True
    elif upwind_rain["heavy"] > 10 or upwind_rain["moderate"] > 15:
        if eta_minutes is not None:
            status = f"เฝ้าระวัง: พบกลุ่มฝนทางต้นลม คาดว่าอาจถึงใน ~{eta_minutes} นาที"
        else:
            status = "เฝ้าระวัง: พบกลุ่มฝนในทิศทางต้นลม"
        alert = True
    elif local_rain["light"] > 40 or upwind_rain["light"] > 50:
        status = "มีกลุ่มฝนเล็กน้อยในพื้นที่ใกล้เคียงหรือทิศต้นลม"

    return {
        "timestamp": datetime.now().strftime("%H:%M น."),
        "source_url": source_url,
        "is_new_frame": is_new_frame,
        "latest_image": f"/static/radar_history/{latest_filename}" if latest_filename else "",
        "history_images": [f"/static/radar_history/{f}" for f in history_files],
        "pixel_pos": {
            "x_pct": round((cx / w) * 100, 2),
            "y_pct": round((cy / h) * 100, 2),
        },
        "upwind_pos": {
            "x_pct": round((ux / w) * 100, 2),
            "y_pct": round((uy / h) * 100, 2),
            "distance_km": upwind_dist_km,
            "eta_minutes": eta_minutes,
        },
        "analysis": {
            "status": status,
            "alert": alert,
            "local_rain": local_rain,
            "upwind_rain": upwind_rain,
        },
        "weather": current,
    }
