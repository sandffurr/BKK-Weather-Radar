import os
import time
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from apscheduler.schedulers.background import BackgroundScheduler

from radar_engine import fetch_and_analyze
from line_notifier import send_line_alert

# พิกัดเริ่มต้น: กรุงเทพมหานคร
DEFAULT_LAT = float(os.getenv("DEFAULT_LAT", "13.7563"))
DEFAULT_LON = float(os.getenv("DEFAULT_LON", "100.5018"))
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")

scheduler = BackgroundScheduler()
last_alert_time = 0.0


def scheduled_radar_check():
    global last_alert_time
    try:
        data = fetch_and_analyze(DEFAULT_LAT, DEFAULT_LON)
        print(f"[{data['timestamp']}] {data['analysis']['status']}")

        # แจ้งเตือนซ้ำไม่ถี่กว่าทุก 45 นาที
        if data["analysis"]["alert"] and (time.time() - last_alert_time > 2700):
            w = data["weather"]
            msg = (
                f"{data['analysis']['status']}\n"
                f"เวลา: {data['timestamp']}\n"
                f"อุณหภูมิ: {w.get('temperature_2m')}°C | ความชื้น: {w.get('relative_humidity_2m')}%\n"
                f"ลม: {w.get('wind_speed_10m')} km/h (ทิศ {w.get('wind_direction_10m')}°)"
            )
            img_url = f"{PUBLIC_BASE_URL}{data['latest_image']}" if PUBLIC_BASE_URL else None
            send_line_alert(msg, img_url)
            last_alert_time = time.time()
    except Exception as exc:
        print(f"[Scheduler Error] {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    scheduled_radar_check()
    scheduler.add_job(scheduled_radar_check, "interval", minutes=10, id="radar_job", replace_existing=True)
    scheduler.start()
    yield
    scheduler.shutdown(wait=False)


app = FastAPI(title="BKK Radar & Weather PWA", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/")
def read_root():
    return FileResponse("static/index.html")


@app.get("/api/radar")
def get_radar(lat: float = DEFAULT_LAT, lon: float = DEFAULT_LON):
    return fetch_and_analyze(lat, lon)