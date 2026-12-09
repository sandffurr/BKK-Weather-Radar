import base64
import hashlib
import hmac
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime

import requests
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import radar_engine

LINE_CHANNEL_SECRET = os.getenv("LINE_CHANNEL_SECRET", "")
LINE_CHANNEL_ACCESS_TOKEN = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "")
LINE_NOTIFY_USER_ID = os.getenv("LINE_NOTIFY_USER_ID", "")
UPLOAD_TOKEN = os.getenv("RADAR_UPLOAD_TOKEN", "change-me-secret")

scheduler = BackgroundScheduler(timezone="Asia/Bangkok")
_LAST_ALERT_KEY: str | None = None


def send_line_push(to_user_id: str, text: str) -> bool:
    if not LINE_CHANNEL_ACCESS_TOKEN or not to_user_id:
        return False
    url = "https://api.line.me/v2/bot/message/push"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}",
    }
    payload = {
        "to": to_user_id,
        "messages": [{"type": "text", "text": text}],
    }
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=15)
        resp.raise_for_status()
        return True
    except Exception as exc:
        print(f"[LINE Push Error] {exc}")
        return False


def scheduled_radar_job() -> None:
    global _LAST_ALERT_KEY
    try:
        result = radar_engine.fetch_and_analyze()
        if not result.get("ok"):
            print(f"[Scheduler Notice] {result.get('error')}: {result.get('message')}")
            return

        analysis = result.get("analysis") or {}
        if analysis.get("alert_recommended"):
            alert_key = f"{analysis.get('intensity')}|{analysis.get('wind_direction_th')}"
            if alert_key != _LAST_ALERT_KEY and LINE_NOTIFY_USER_ID:
                msg = (
                    f"แจ้งเตือนเรดาร์หนองแขม\n"
                    f"สถานะ: {analysis.get('intensity')}\n"
                    f"สัดส่วนกลุ่มฝน: {analysis.get('rain_ratio_pct')}%\n"
                    f"ลม: {analysis.get('upwind_summary')}\n"
                    f"เวลา: {result.get('timestamp')}"
                )
                if send_line_push(LINE_NOTIFY_USER_ID, msg):
                    _LAST_ALERT_KEY = alert_key
        else:
            _LAST_ALERT_KEY = None
    except Exception as exc:
        print(f"[Scheduler Error] {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    os.makedirs(radar_engine.RADAR_HISTORY_DIR, exist_ok=True)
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
    return {
        "cached_image": radar_engine._CACHE.get("last_image_path"),
        "cached_timestamp": radar_engine._CACHE.get("last_timestamp"),
        "has_analysis": radar_engine._CACHE.get("last_analysis") is not None,
        "history_count": len(history_files),
        "latest_history_file": history_files[-1] if history_files else None,
    }


@app.get("/api/radar")
def get_radar(lat: float = 13.7563, lon: float = 100.5018, force_fetch: bool = False):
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
    if UPLOAD_TOKEN and x_radar_token != UPLOAD_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid upload token")

    raw_bytes = await file.read()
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
        if event.get("type") == "message" and event.get("message", {}).get("type") == "text":
            reply_token = event.get("replyToken")
            user_text = (event.get("message", {}).get("text") or "").strip()
            img_path = radar_engine._CACHE.get("last_image_path")
            ts = radar_engine._CACHE.get("last_timestamp") or "ยังไม่มีข้อมูล"
            analysis = radar_engine._CACHE.get("last_analysis") or {}

            reply_text = (
                f"รับข้อความ: {user_text}\n"
                f"เรดาร์ล่าสุด: {analysis.get('intensity', 'ไม่พบข้อมูล')}\n"
                f"อัปเดต: {ts}\n"
                f"ภาพ: {'พร้อมแสดงบนเว็บ' if img_path else 'รอซิงก์ภาพเรดาร์'}"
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
