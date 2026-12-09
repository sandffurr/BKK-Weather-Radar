import os
import math
import requests
import numpy as np
from PIL import Image
from io import BytesIO
from datetime import datetime

# ตรวจสอบ URL รูปภาพเรดาร์ล่าสุดจาก Network Tab ของหน้าเว็บ กทม. แล้วนำมาอัปเดตที่นี่
RADAR_IMG_URL = os.getenv(
    "RADAR_IMG_URL",
    "https://weather.bangkok.go.th/Radar/NongKham/NongKham_Latest.jpg",
)
HISTORY_DIR = "static/radar_history"
os.makedirs(HISTORY_DIR, exist_ok=True)

# พิกัดอ้างอิงศูนย์กลางเรดาร์หนองแขมและรัศมีทำการโดยประมาณ
RADAR_CENTER_LAT = 13.7047
RADAR_CENTER_LON = 100.3488
RADAR_RADIUS_KM = 120.0


def latlon_to_pixel(lat: float, lon: float, img_width: int, img_height: int):
    dy_km = (lat - RADAR_CENTER_LAT) * 111.32
    dx_km = (lon - RADAR_CENTER_LON) * 111.32 * math.cos(math.radians(RADAR_CENTER_LAT))

    px_per_km_x = (img_width / 2) / RADAR_RADIUS_KM
    px_per_km_y = (img_height / 2) / RADAR_RADIUS_KM

    x = int((img_width / 2) + (dx_km * px_per_km_x))
    y = int((img_height / 2) - (dy_km * px_per_km_y))
    return max(0, min(img_width - 1, x)), max(0, min(img_height - 1, y))


def get_weather_data(lat: float, lon: float):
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


def fetch_and_analyze(lat: float = 13.7563, lon: float = 100.5018):
    headers = {"User-Agent": "Mozilla/5.0 (compatible; PersonalRadarApp/1.0)"}
    resp = requests.get(RADAR_IMG_URL, headers=headers, timeout=20)
    resp.raise_for_status()

    img = Image.open(BytesIO(resp.content)).convert("RGB")
    timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"radar_{timestamp_str}.jpg"
    filepath = os.path.join(HISTORY_DIR, filename)
    img.save(filepath, "JPEG", quality=85)

    # เก็บภาพเรดาร์ย้อนหลัง 12 เฟรมล่าสุด
    files = sorted(os.listdir(HISTORY_DIR))
    for old_file in files[:-12]:
        os.remove(os.path.join(HISTORY_DIR, old_file))

    img_np = np.array(img)
    h, w, _ = img_np.shape
    cx, cy = latlon_to_pixel(lat, lon, w, h)

    # ตรวจสอบพื้นที่รอบพิกัดรัศมีประมาณ 15 กม.
    r = max(5, int((w / 2) * (15.0 / RADAR_RADIUS_KM)))
    roi = img_np[max(0, cy - r) : min(h, cy + r), max(0, cx - r) : min(w, cx + r)]

    heavy_rain = int(np.sum((roi[:, :, 0] > 200) & (roi[:, :, 1] < 120) & (roi[:, :, 2] < 80)))
    mod_rain = int(np.sum((roi[:, :, 0] > 200) & (roi[:, :, 1] > 180) & (roi[:, :, 2] < 80)))
    light_rain = int(np.sum((roi[:, :, 1] > 160) & (roi[:, :, 0] < 120) & (roi[:, :, 2] < 120)))

    weather = get_weather_data(lat, lon)
    current = weather.get("current", {})

    status = "ปกติ: ไม่พบกลุ่มฝนเด่นชัดในรัศมี 15 กม."
    alert = False
    if heavy_rain > 15:
        status = "แจ้งเตือน: พบกลุ่มฝนตกหนักใกล้พิกัด"
        alert = True
    elif mod_rain > 25:
        status = "เฝ้าระวัง: พบกลุ่มฝนปานกลางใกล้พิกัด"
        alert = True
    elif light_rain > 40:
        status = "มีกลุ่มฝนเล็กน้อยในพื้นที่ใกล้เคียง"

    return {
        "timestamp": datetime.now().strftime("%H:%M น."),
        "latest_image": f"/static/radar_history/{filename}",
        "history_images": [f"/static/radar_history/{f}" for f in sorted(os.listdir(HISTORY_DIR))],
        "pixel_pos": {
            "x_pct": round((cx / w) * 100, 2),
            "y_pct": round((cy / h) * 100, 2),
        },
        "analysis": {
            "status": status,
            "alert": alert,
            "heavy_px": heavy_rain,
            "mod_px": mod_rain,
            "light_px": light_rain,
        },
        "weather": current,
    }