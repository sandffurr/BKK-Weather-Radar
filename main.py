import base64
import hashlib
import hmac
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime

import requests
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import BackgroundTasks, FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import radar_engine
import advanced
import rain_timing
import tmd_radar
import point_radar
import multi_radar
import radar_previews
import line_radar
from line_weather import (STATE_LOCK, RainEpisode, local_datetime, read_json, retry_key,
                          weather_summary, write_json)

LINE_CHANNEL_SECRET = os.getenv("LINE_CHANNEL_SECRET", "")
LINE_CHANNEL_ACCESS_TOKEN = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "")
LINE_NOTIFY_USER_ID = os.getenv("LINE_NOTIFY_USER_ID", "")
UPLOAD_TOKEN = os.getenv("RADAR_UPLOAD_TOKEN", "")
# BMA currently responds with an access challenge for automated requests.
# Re-enable direct server retrieval only when BMA confirms a permitted feed.
BMA_DIRECT_ENABLED = os.getenv("BMA_DIRECT_ENABLED", "").strip().lower() in {"1","true","yes"}
LINE_STATE_DIR = os.getenv("LINE_STATE_DIR", "data")
SUBSCRIBERS_FILE = os.path.join("data", "line_subscribers.json")
PREFERENCES_FILE = os.path.join(LINE_STATE_DIR, "line_preferences.json")

scheduler = BackgroundScheduler(timezone="Asia/Bangkok")
line_episode = RainEpisode(os.path.join(LINE_STATE_DIR, "line_alert_episode.json"))
_PENDING_POINTS: dict[str, float] = {}



def _preferences() -> dict:
    saved = read_json(PREFERENCES_FILE, {})
    if not isinstance(saved, dict):
        raise ValueError("Invalid LINE preferences format")
    return saved


def _load_subscribers() -> list[str]:
    configured = [item.strip() for item in LINE_NOTIFY_USER_ID.split(",") if item.strip()]
    try:
        with STATE_LOCK:
            legacy = read_json(SUBSCRIBERS_FILE, [])
            prefs = _preferences()
            if not isinstance(legacy, list):
                raise ValueError("Invalid legacy LINE recipients format")
        existing = set(configured) | {x for x in legacy if isinstance(x, str) and x}
        existing.update(target for target, enabled in prefs.items() if enabled is True or isinstance(enabled, dict))
        return sorted(target for target in existing if prefs.get(target) is not False)
    except (ValueError, TypeError, OSError):
        # Don't re-enable opted-out users if their preferences can't be read.
        print("[LINE] Cannot read subscriber preferences")
        return []


def _set_subscription(target_id: str, enabled: bool) -> None:
    with STATE_LOCK:
        prefs = _preferences()
        previous = prefs.get(target_id)
        if not enabled:
            _PENDING_POINTS.pop(target_id, None)
        if enabled and isinstance(previous, dict):
            return
        if previous is not enabled:
            prefs[target_id] = enabled
            write_json(PREFERENCES_FILE, prefs)


def _point_entry(target_id):
    with STATE_LOCK:
        value = _preferences().get(target_id)
    if not isinstance(value, dict):
        return None
    try:
        rain_timing.key(*value["point"])
    except (KeyError, TypeError, ValueError):
        return None
    return value


def _request_point(target_id):
    with STATE_LOCK:
        now = time.monotonic()
        for other in list(_PENDING_POINTS):
            if _PENDING_POINTS[other] <= now:
                del _PENDING_POINTS[other]
        if len(_PENDING_POINTS) >= 256:
            del _PENDING_POINTS[next(iter(_PENDING_POINTS))]
        _PENDING_POINTS[target_id] = now + 600


def _save_requested_point(target_id, lat, lon):
    coords = rain_timing.key(lat, lon)
    with STATE_LOCK:
        if _PENDING_POINTS.get(target_id, 0) <= time.monotonic():
            return False
        prefs = _preferences()
        previous = prefs.get(target_id)
        if not isinstance(previous, dict) or previous.get("point") != list(coords):
            # Do not reset the cooldown just because a recipient changed their pin.
            hold = previous.get("cooldown_until", 0) if isinstance(previous, dict) else 0
            prefs[target_id] = {"point": list(coords), "cooldown_until": hold}
            write_json(PREFERENCES_FILE, prefs)
        _PENDING_POINTS.pop(target_id, None)
        return True


def send_line_push(to_id: str, text: str, episode: str) -> bool:
    if not LINE_CHANNEL_ACCESS_TOKEN:
        return False
    payload = {"to": to_id, "messages": [{"type": "text", "text": text}]}
    try:
        resp = requests.post(
            "https://api.line.me/v2/bot/message/push",
            headers={"Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}",
                     "X-Line-Retry-Key": retry_key(to_id, episode)},
            json=payload, timeout=8,
        )
        if 200 <= resp.status_code < 300 or (
            resp.status_code == 409 and resp.headers.get("x-line-accepted-request-id")
        ):
            return True
        print(f"[LINE] Push not accepted: HTTP {resp.status_code}")
    except requests.RequestException:
        print("[LINE] Push response unavailable")
    return False


def broadcast_line_alert(text: str, episode: str) -> int:
    if not LINE_CHANNEL_ACCESS_TOKEN:
        return 0
    count = 0
    for target in _load_subscribers():
        if _point_entry(target) is not None:
            continue
        if line_episode.delivered(target, episode):
            continue
        if send_line_push(target, text, episode):
            line_episode.mark_delivered(target, episode)
            count += 1
            time.sleep(0.15)
    return count


def _pin_radar_result(coords, deadline):
    try:
        return multi_radar.compare(*coords, deadline_seconds=deadline)
    except (ValueError, TypeError, OSError, RuntimeError):
        return {}


def _pin_forecast_reply(coords):
    # Fetch model and radar concurrently; LINE gets a bounded result even if
    # one provider is slow. The provider requests contain no LINE identifiers.
    start=datetime.now(radar_engine.BKK_TZ)
    with ThreadPoolExecutor(max_workers=1) as model:
        f=model.submit(rain_timing.fetch,*coords,now=start)
        radar=_pin_radar_result(coords,deadline=4.0)
        forecast=f.result()
    now=datetime.now(radar_engine.BKK_TZ)
    cause=("\nOpen-Meteo จำกัดคำขอชั่วคราว" if forecast.get("reason")=="provider_rate_limited" else "")
    return ("พยากรณ์ฝนใกล้หมุดที่ส่งไว้\n"
            +rain_timing.format_line(forecast,now)+cause+"\n\n"
            +line_radar.format_pin_radar(radar,now,on_demand=True)
            +"\n\nดูเรดาร์ย้อนหลัง https://bkk-weather-radar.onrender.com/#pointRadarTitle")


def scheduled_point_alerts(now):
    # Only opt-in, private pins. Legacy recipients keep the existing Bangkok alert.
    for target in _load_subscribers():
        point = _point_entry(target)
        if not point or point.get("cooldown_until", 0) > now.timestamp():
            continue
        forecast = rain_timing.fetch(*point["point"], now=now)
        if forecast.get("status") != "rain_window" or forecast.get("estimated_total_mm", 0) < 1:
            continue
        latest_start = rain_timing.row_time(forecast["start"]["to"])
        if (latest_start-now).total_seconds() > 3600:
            continue
        # Recheck the pin after the forecast call, including intervening opt-out.
        if _point_entry(target) != point:
            continue
        slot = rain_timing.row_time(forecast["wet_slot"]).replace(minute=0,second=0,microsecond=0)
        radar_result = _pin_radar_result(point["point"], deadline=3.0)
        # Still use the existing model-based trigger and cooldown. A radar
        # lookup must never start an alert or override a last-minute opt-out.
        if _point_entry(target) != point:
            continue
        radar_text=line_radar.format_pin_radar(radar_result,datetime.now(radar_engine.BKK_TZ),on_demand=False)
        message = ("🌧️ แนวโน้มฝนใกล้หมุดที่ส่งไว้\n" + rain_timing.format_line(forecast, now)
                   + ("\n\n"+radar_text if radar_text else "")
                   + "\nพิมพ์ ปิดแจ้งเตือน เพื่อลบหมุด\nhttps://bkk-weather-radar.onrender.com/")
        if send_line_push(target, message, "point-rain:"+slot.isoformat()):
            stop = rain_timing.row_time(forecast["stop"]["to"]) if forecast.get("stop") else None
            until = max(now.timestamp()+3600, stop.timestamp() if stop else now.timestamp()+7200)
            with STATE_LOCK:
                prefs = _preferences()
                if prefs.get(target) == point:
                    prefs[target] = dict(point, cooldown_until=until)
                    write_json(PREFERENCES_FILE, prefs)


def scheduled_radar_job() -> None:
    try:
        result = (radar_engine.fetch_and_analyze() if BMA_DIRECT_ENABLED else
                  {"weather": radar_engine.fetch_weather_forecast(),
                   "latest_image": (radar_engine._CACHE.get("last_image_path")
                                    if _primary_recent() else None),
                   "timestamp": radar_engine._CACHE.get("last_timestamp")})
        weather = result.get("weather") or {}
        try:
            advanced.record(weather)
        except (ValueError, TypeError, OSError, advanced.sqlite3.Error):
            print("[V3] Model statistics temporarily unavailable")
        if not LINE_CHANNEL_ACCESS_TOKEN:
            return
        now = datetime.now(radar_engine.BKK_TZ)
        episode = line_episode.update(weather, now)
        if episode:
            msg = weather_summary(weather, result, now, alert=True)
            broadcast_line_alert(msg, episode)
        scheduled_point_alerts(now)
    except (ValueError, TypeError, OSError):
        print("[LINE] Could not prepare rain notification")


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


def _primary_recent():
    image = radar_engine._CACHE.get("last_image_path")
    stamp = local_datetime(radar_engine._CACHE.get("last_timestamp"))
    return bool(image and stamp and os.path.isfile(image.lstrip("/")) and
                0 <= (datetime.now(radar_engine.BKK_TZ)-stamp).total_seconds() <= 1200)


@app.get("/api/radar")
def get_radar(lat: float = 13.7563, lon: float = 100.5018, force_fetch: bool = False):
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise HTTPException(422, "Invalid coordinates")
    if _primary_recent() and not (force_fetch and BMA_DIRECT_ENABLED):
        return {
            "ok": True,
            "timestamp": radar_engine._CACHE.get("last_timestamp"),
            "latest_image": radar_engine._CACHE.get("last_image_path"),
            "analysis": radar_engine._CACHE.get("last_analysis"),
            "weather": radar_engine.fetch_weather_forecast(lat=lat, lon=lon),
            "cached_upload": True,
        }
    if BMA_DIRECT_ENABLED:
        result=radar_engine.fetch_and_analyze(lat=lat,lon=lon)
        if result.get("ok") and _primary_recent():
            return result
    else:
        result={"ok":False,"weather":radar_engine.fetch_weather_forecast(lat=lat,lon=lon)}
    # The fallback may have a different projection or palette. Keep it out of
    # primary history, image-analysis data and LINE warning decisions.
    result.update(ok=False, timestamp=None, latest_image=None, analysis=None,
                  display_fallback=tmd_radar.public_status())
    return result


@app.get("/api/radar/tmd-image")
def tmd_display_image():
    item=tmd_radar.snapshot()
    if item is None:
        raise HTTPException(503, "Radar fallback temporarily unavailable")
    return Response(content=item[0], media_type="image/jpeg",
                    headers={"Cache-Control":"public, max-age=90", "X-Content-Type-Options":"nosniff"})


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


def _reply_line(reply_token, text, *, offer_location=False):
    if not reply_token or not LINE_CHANNEL_ACCESS_TOKEN:
        return
    message = {"type": "text", "text": text}
    if offer_location:
        message["quickReply"] = {"items": [{"type": "action",
                                           "action": {"type": "location", "label": "ส่งตำแหน่ง"}}]}
    try:
        resp = requests.post(
            "https://api.line.me/v2/bot/message/reply",
            headers={"Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}"},
            json={"replyToken": reply_token, "messages": [message]},
            timeout=6,
        )
        if not 200 <= resp.status_code < 300:
            print(f"[LINE] Reply not accepted: HTTP {resp.status_code}")
    except requests.RequestException:
        print("[LINE] Reply response unavailable")


LINE_HELP = (
    "คำสั่ง BKK Weather Radar\n"
    "ฝน • ดูพยากรณ์และเรดาร์ใกล้หมุดที่ตั้งไว้\n"
    "สถานะ • เช็กการรับแจ้งเตือน\n"
    "เปิดแจ้งเตือน • รับแจ้งเตือนกรุงเทพฯ\n"
    "แจ้งเตือนตามพิกัด • เลือกหมุดในแชตส่วนตัว\n"
    "ปิดแจ้งเตือน • หยุดแจ้งเตือนและลบหมุด"
)


def _line_event(event):
    if not isinstance(event, dict):
        return
    source = event.get("source") or {}
    target = source.get("groupId") or source.get("roomId") or source.get("userId")
    if not isinstance(target, str) or not target:
        return
    kind = event.get("type")
    if kind in {"unfollow", "leave"}:
        try:
            _set_subscription(target, False)
        except (ValueError, OSError):
            print("[LINE] Could not save opt-out")
        return
    if kind == "follow":
        _reply_line(event.get("replyToken"), LINE_HELP)
        return
    message = event.get("message") or {}
    if kind != "message" or event.get("mode") == "standby":
        return
    private = source.get("type") == "user" and target == source.get("userId")
    if message.get("type") == "location":
        if not private:
            return
        try:
            saved = _save_requested_point(target,message.get("latitude"),message.get("longitude"))
            reply = ("บันทึกหมุดแล้ว จะใช้พิกัดนี้พยากรณ์ฝน ไม่ติดตามตอนคุณย้ายที่ พิมพ์ ปิดแจ้งเตือน เพื่อลบหมุด"
                     if saved else "ยังไม่ได้บันทึกหมุด พิมพ์ แจ้งเตือนตามพิกัด ก่อนส่งหมุดครับ")
        except (ValueError, TypeError, OSError):
            reply = "บันทึกหมุดไม่สำเร็จ กรุณาลองอีกครั้ง"
        _reply_line(event.get("replyToken"), reply)
        return
    if message.get("type") != "text":
        return
    command = (message.get("text") or "").strip().casefold()
    if command == "แจ้งเตือนตามพิกัด":
        if private:
            _request_point(target)
            reply = ("กด ส่งตำแหน่ง หรือแนบหมุดในแชตนี้ภายใน 10 นาทีเพื่อยืนยัน "
                     "เราใช้พิกัดแบบปัดเศษกับ Open-Meteo เพื่อพยากรณ์ฝน "
                     "และเก็บไว้จนกว่าจะเปลี่ยนหมุดหรือพิมพ์ ปิดแจ้งเตือน")
            _reply_line(event.get("replyToken"), reply, offer_location=True)
            return
        reply = "ตั้งแจ้งเตือนตามพิกัดได้เฉพาะแชตส่วนตัวกับบัญชีนี้ครับ"
    elif command in {"เปิดแจ้งเตือน", "ปิดแจ้งเตือน", "หยุด"}:
        enabled = command == "เปิดแจ้งเตือน"
        if enabled and (source.get("type") != "user" or target != source.get("userId")):
            reply = "กรุณาพิมพ์ เปิดแจ้งเตือน ในแชตส่วนตัวกับบัญชีนี้ครับ"
        else:
            try:
                _set_subscription(target, enabled)
                reply = "เปิดแจ้งเตือนฝนแล้ว" if enabled else "ปิดแจ้งเตือนฝนแล้ว และลบหมุดที่เคยส่งไว้"
            except (ValueError, OSError):
                reply = "บันทึกการตั้งค่าไม่สำเร็จ กรุณาลองอีกครั้ง"
    elif command == "สถานะ":
        reply = ("สถานะ: เปิดแจ้งเตือนฝนตามหมุด" if private and _point_entry(target)
                 else "สถานะ: เปิดแจ้งเตือนฝน" if target in _load_subscribers()
                 else "สถานะ: ปิดแจ้งเตือนฝน") + "\n\n" + LINE_HELP
    elif command in {"ฝน", "อากาศ", "พยากรณ์", "weather"}:
        point = _point_entry(target) if private else None
        if point:
            reply=_pin_forecast_reply(point["point"])
            if _point_entry(target)!=point:
                reply="หมุดถูกเปลี่ยนหรือลบแล้ว พิมพ์ ฝน อีกครั้งเพื่อดูข้อมูลล่าสุด"
        else:
            weather = radar_engine.fetch_weather_forecast()
            radar = {"timestamp": radar_engine._CACHE.get("last_timestamp"),
                     "latest_image": radar_engine._CACHE.get("last_image_path")}
            reply = weather_summary(weather, radar, datetime.now(radar_engine.BKK_TZ))
    elif command in {"ช่วยเหลือ", "help", "เมนู"}:
        reply = LINE_HELP
    else:
        return
    _reply_line(event.get("replyToken"), reply)


def _line_batch(events):
    for event in events:
        try:
            _line_event(event)
        except (ValueError, TypeError, OSError, AttributeError, RuntimeError):
            print("[LINE] Could not handle an event")


@app.post("/callback")
async def line_webhook(request: Request, background_tasks: BackgroundTasks):
    if not LINE_CHANNEL_SECRET:
        raise HTTPException(503, "LINE not configured")
    body_bytes = await request.body()
    signature = request.headers.get("X-Line-Signature", "")
    digest = hmac.new(LINE_CHANNEL_SECRET.encode("utf-8"), body_bytes, hashlib.sha256).digest()
    expected_sig = base64.b64encode(digest).decode("utf-8")
    if not hmac.compare_digest(signature, expected_sig):
        raise HTTPException(status_code=400, detail="Invalid signature")
    try:
        payload = json.loads(body_bytes)
    except (ValueError, UnicodeError):
        return JSONResponse({"status": "ignored"})
    if not isinstance(payload, dict) or not isinstance(payload.get("events", []), list):
        return JSONResponse({"status": "ignored"})
    events=payload.get("events",[])
    if events:
        background_tasks.add_task(_line_batch,events)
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


@app.post("/api/radar-point")
def radar_point(point: ForecastPoint):
    if not (-90 <= point.lat <= 90 and -180 <= point.lon <= 180):
        raise HTTPException(422, "Invalid coordinates")
    return JSONResponse(point_radar.status(round(point.lat, 3), round(point.lon, 3)),
                        headers={"Cache-Control":"no-store"})



@app.post("/api/radar-sources")
def radar_sources(point: ForecastPoint):
    if not (-90 <= point.lat <= 90 and -180 <= point.lon <= 180):
        raise HTTPException(422, "Invalid coordinates")
    return JSONResponse(multi_radar.compare(round(point.lat,3),round(point.lon,3)),
                        headers={"Cache-Control":"no-store"})



@app.get("/api/radar-preview/{source}/{key}.jpg")
def radar_preview(source: str, key: str):
    item=radar_previews.fetch(source,key)
    if item is None:
        raise HTTPException(404,"Radar preview expired or unavailable")
    ttl=max(0,min(30,int(item.until-time.time())))
    return Response(content=item.body,media_type="image/jpeg",
                    headers={"Cache-Control":f"public, max-age={ttl}, must-revalidate",
                             "X-Content-Type-Options":"nosniff"})
