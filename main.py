import base64
import hashlib
import hmac
import json
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime

import requests
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import radar_engine
import advanced
import rain_timing
from pydantic import BaseModel

LINE_CHANNEL_SECRET = os.getenv("LINE_CHANNEL_SECRET", "")
LINE_CHANNEL_ACCESS_TOKEN = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "")
LINE_NOTIFY_USER_ID = os.getenv("LINE_NOTIFY_USER_ID", "")
UPLOAD_TOKEN = os.getenv("RADAR_UPLOAD_TOKEN", "")
SUBSCRIBERS_FILE = os.path.join("data", "line_subscribers.json")

scheduler = BackgroundScheduler(timezone="Asia/Bangkok")
_LAST_ALERT_BY_TARGET: dict[str, str] = {}
_SUBSCRIBERS_CACHE: list[str] = []


def _load_subscribers() -> list[str]:
    global _SUBSCRIBERS_CACHE
    targets: list[str] = []

    if LINE_NOTIFY_USER_ID:
        for item in LINE_NOTIFY_USER_ID.split(","):
            clean = item.strip()
            if clean and clean not in targets:
                targets.append(clean)

    if os.path.exists(SUBSCRIBERS_FILE):
        try:
            with open(SUBSCRIBERS_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
                if isinstance(saved, list):
                    for item in saved:
                        clean = str(item).strip()
                        if clean and clean not in targets:
                            targets.append(clean)
        except Exception as exc:
            print(f"[Subscribers Load Error] {exc}")

    _SUBSCRIBERS_CACHE = targets
    return list(targets)


def _add_subscriber(target_id: str | None) -> bool:
    if not target_id:
        return False
    clean = target_id.strip()
    if not clean:
        return False

    current = _load_subscribers()
    if clean in current:
        return False

    current.append(clean)
    os.makedirs(os.path.dirname(SUBSCRIBERS_FILE), exist_ok=True)
    try:
        with open(SUBSCRIBERS_FILE, "w", encoding="utf-8") as f:
            json.dump(current, f, ensure_ascii=False, indent=2)
    except Exception as exc:
        print(f"[Subscribers Save Error] {exc}")

    _SUBSCRIBERS_CACHE = current
    return True


def send_line_push(to_id: str, text: str) -> bool:
    if not LINE_CHANNEL_ACCESS_TOKEN or not to_id:
        return False
    url = "https://api.line.me/v2/bot/message/push"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}",
    }
    payload = {
        "to": to_id,
        "messages": [{"type": "text", "text": text}],
    }
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=15)
        resp.raise_for_status()
        return True
    except Exception as exc:
        print(f"[LINE Push Error -> {to_id}] {exc}")
        return False


def broadcast_line_alert(text: str, alert_key: str) -> int:
    targets = _load_subscribers()
    if not targets or not LINE_CHANNEL_ACCESS_TOKEN:
        return 0

    sent_count = 0
    for target_id in targets:
        if _LAST_ALERT_BY_TARGET.get(target_id) == alert_key:
            continue
        if send_line_push(target_id, text):
            _LAST_ALERT_BY_TARGET[target_id] = alert_key
            sent_count += 1
            time.sleep(0.15)
    return sent_count


def scheduled_radar_job() -> None:
    try:
        result = radar_engine.fetch_and_analyze()
        weather = result.get("weather") or {}
        try:
            advanced.record(weather)
        except (ValueError, TypeError, OSError, advanced.sqlite3.Error):
            print("[V3] Model statistics temporarily unavailable")
        analysis = result.get("analysis") or {}

        should_alert = weather.get("ok") and not weather.get("stale") and (weather.get("precipitation_mm") or 0) >= 2
        intensity = (
            analysis.get("intensity")
            or weather.get("intensity")
            or weather.get("description")
            or "แจ้งเตือนสภาพอากาศ"
        )
        wind_summary = analysis.get("upwind_summary") or weather.get("upwind_summary") or "-"
        rain_1h = weather.get("precipitation_mm")
        temp_c = weather.get("temperature_c")
        source_name = weather.get("source") or "Open-Meteo"

        if should_alert:
            alert_key = "local-heavy-rain"
            msg = (
                f"แจ้งเตือนสภาพอากาศ กทม. ({source_name})\n"
                f"สถานะ: {intensity}\n"
                f"ฝนช่วงข้อมูลล่าสุด: {rain_1h if rain_1h is not None else '-'} mm\n"
                f"อุณหภูมิ: {temp_c if temp_c is not None else '-'} °C\n"
                f"ลม: {wind_summary}\n"
                f"เวลา: {result.get('timestamp')}"
            )
            broadcast_line_alert(msg, alert_key)
        else:
            _LAST_ALERT_BY_TARGET.clear()
    except Exception as exc:
        print(f"[Scheduler Error] {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    os.makedirs(radar_engine.RADAR_HISTORY_DIR, exist_ok=True)
    _load_subscribers()
    if not scheduler.running:
        scheduler.add_job(
            scheduled_radar_job,
            trigger="interval",
            minutes=5,
            next_run_time=datetime.now(radar_engine.BKK_TZ),
            id="radar_poll_job",
            replace_existing=True,
        )
        scheduler.start()
    yield
    if scheduler.running:
        scheduler.shutdown(wait=False)


app = FastAPI(title="BKK Weather Radar", lifespan=lifespan)

os.makedirs("static", exist_ok=True)
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/")
async def serve_index():
    index_path = os.path.join("static", "index.html")
    if not os.path.exists(index_path):
        raise HTTPException(status_code=404, detail="static/index.html not found")
    return FileResponse(index_path)


@app.head("/")
async def head_index():
    index_path = os.path.join("static", "index.html")
    if not os.path.exists(index_path):
        raise HTTPException(status_code=404, detail="static/index.html not found")
    return Response(status_code=200)


@app.get("/api/health")
def api_health():
    history_files = []
    if os.path.isdir(radar_engine.RADAR_HISTORY_DIR):
        history_files = sorted(os.listdir(radar_engine.RADAR_HISTORY_DIR))
    subscribers = _load_subscribers()
    return {
        "cached_image": radar_engine._CACHE.get("last_image_path"),
        "cached_timestamp": radar_engine._CACHE.get("last_timestamp"),
        "has_analysis": radar_engine._CACHE.get("last_analysis") is not None,
        "history_count": len(history_files),
        "latest_history_file": history_files[-1] if history_files else None,
        "subscriber_count": len(subscribers),
    }


@app.get("/api/radar")
def get_radar(lat: float = 13.7563, lon: float = 100.5018, force_fetch: bool = False):
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise HTTPException(422, "Invalid coordinates")
    has_cached_image = (
        radar_engine._CACHE.get("last_image_path")
        and os.path.exists(str(radar_engine._CACHE["last_image_path"]).lstrip("/"))
    )
    if not force_fetch and has_cached_image:
        weather = radar_engine.fetch_weather_forecast(lat=lat, lon=lon)
        return {
            "ok": True,
            "timestamp": radar_engine._CACHE.get("last_timestamp"),
            "latest_image": radar_engine._CACHE.get("last_image_path"),
            "analysis": radar_engine._CACHE.get("last_analysis"),
            "weather": weather,
            "cached_upload": True,
        }
    return radar_engine.fetch_and_analyze(lat=lat, lon=lon)


@app.post("/api/radar/upload")
async def upload_radar_image(
    file: UploadFile = File(...),
    x_radar_token: str | None = Header(default=None),
    wind_deg: float | None = Form(default=None),
):
    if not UPLOAD_TOKEN or not hmac.compare_digest(x_radar_token or "", UPLOAD_TOKEN):
        raise HTTPException(status_code=401, detail="Invalid upload token")

    raw_bytes = await file.read(10 * 1024 * 1024 + 1)
    if len(raw_bytes) > 10 * 1024 * 1024:
        raise HTTPException(413, "Image too large")
    try:
        from PIL import Image
        import io
        with Image.open(io.BytesIO(raw_bytes)) as im:
            if im.width * im.height > 16000000: raise ValueError()
            im.verify()
    except Exception:
        raise HTTPException(400, "Invalid image")
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Empty image file")

    now = datetime.now(radar_engine.BKK_TZ)
    timestamp_display = now.strftime("%Y-%m-%d %H:%M:%S")
    timestamp_file = now.strftime("%Y%m%d_%H%M%S")
    img_md5 = hashlib.md5(raw_bytes).hexdigest()

    image_url = radar_engine.save_radar_snapshot(raw_bytes, timestamp_file)
    analysis = radar_engine.analyze_radar_image(raw_bytes, wind_deg=wind_deg)

    radar_engine._CACHE["last_md5"] = img_md5
    radar_engine._CACHE["last_image_path"] = image_url
    radar_engine._CACHE["last_timestamp"] = timestamp_display
    radar_engine._CACHE["last_analysis"] = analysis

    return {
        "ok": True,
        "timestamp": timestamp_display,
        "latest_image": image_url,
        "analysis": analysis,
    }


@app.post("/callback")
async def line_webhook(request: Request):
    body_bytes = await request.body()
    signature = request.headers.get("X-Line-Signature", "")

    if not LINE_CHANNEL_SECRET:
        raise HTTPException(503, "LINE not configured")
    if LINE_CHANNEL_SECRET:
        digest = hmac.new(
            LINE_CHANNEL_SECRET.encode("utf-8"),
            body_bytes,
            hashlib.sha256,
        ).digest()
        expected_sig = base64.b64encode(digest).decode("utf-8")
        if not hmac.compare_digest(signature, expected_sig):
            raise HTTPException(status_code=400, detail="Invalid signature")

    try:
        payload = json.loads(body_bytes.decode("utf-8"))
    except Exception:
        return JSONResponse({"status": "ignored"})

    for event in payload.get("events", []):
        source = event.get("source") or {}
        user_id = source.get("userId")
        group_id = source.get("groupId")
        room_id = source.get("roomId")
        target_id = group_id or room_id or user_id

        added = _add_subscriber(target_id)
        print(
            f"[LINE Webhook] type={event.get('type')} userId={user_id} "
            f"groupId={group_id} roomId={room_id} added={added}"
        )

        if event.get("type") == "message" and event.get("message", {}).get("type") == "text":
            reply_token = event.get("replyToken")
            user_text = (event.get("message", {}).get("text") or "").strip()
            weather = radar_engine.fetch_weather_forecast()
            analysis = radar_engine._CACHE.get("last_analysis") or {}
            ts = radar_engine._CACHE.get("last_timestamp") or datetime.now(radar_engine.BKK_TZ).strftime(
                "%Y-%m-%d %H:%M:%S"
            )

            status_text = (
                analysis.get("intensity")
                or weather.get("description")
                or weather.get("intensity")
                or "ไม่พบข้อมูล"
            )
            wind_text = analysis.get("upwind_summary") or weather.get("upwind_summary") or "-"
            temp_text = (
                f"{weather.get('temperature_c')} °C"
                if weather.get("ok") and weather.get("temperature_c") is not None
                else "-"
            )

            reply_text = (
                f"ลงทะเบียนรับแจ้งเตือนแล้ว: {target_id or 'unknown'}\n"
                f"ข้อความ: {user_text}\n"
                f"อากาศ/ฝน: {status_text}\n"
                f"อุณหภูมิ: {temp_text} | ลม: {wind_text}\n"
                f"อัปเดต: {ts}"
            )

            if reply_token and LINE_CHANNEL_ACCESS_TOKEN:
                try:
                    requests.post(
                        "https://api.line.me/v2/bot/message/reply",
                        headers={
                            "Content-Type": "application/json",
                            "Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}",
                        },
                        json={
                            "replyToken": reply_token,
                            "messages": [{"type": "text", "text": reply_text}],
                        },
                        timeout=15,
                    )
                except Exception as exc:
                    print(f"[LINE Reply Error] {exc}")

    return {"status": "ok"}

@app.get("/api/history")
def history():
    from pathlib import Path
    return {"frames": ["/static/radar_history/"+p.name for p in sorted(Path(radar_engine.RADAR_HISTORY_DIR).glob("radar_*.jpg"))[-24:]]}


@app.get('/api/advanced')
def advanced_api(lat:float=13.7563,lon:float=100.5018):
    if not (-90<=lat<=90 and -180<=lon<=180): raise HTTPException(422,'Invalid coordinates')
    return dict(motion=advanced.nowcast(),models=advanced.models(lat,lon),verification=advanced.verification())


class ForecastPoint(BaseModel):
    lat: float
    lon: float


@app.post("/api/rain-timing")
def point_rain_timing(point: ForecastPoint):
    try:
        return JSONResponse(rain_timing.fetch(point.lat, point.lon), headers={"Cache-Control":"no-store"})
    except ValueError:
        raise HTTPException(422, "Invalid coordinates")
