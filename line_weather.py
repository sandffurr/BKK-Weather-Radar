"""Weather in LINE is model guidance, never a radar observation."""

import json
import math
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from uuid import NAMESPACE_URL, uuid5

BANGKOK = timezone(timedelta(hours=7))
RAIN_THRESHOLD_MM = 2.0
REARM_MINUTES = 20
WEB_URL = "https://bkk-weather-radar.onrender.com/"
STATE_LOCK = RLock()


def local_datetime(value):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(BANGKOK) if dt.tzinfo else dt.replace(tzinfo=BANGKOK)


def number(value):
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        return None
    return float(value) if math.isfinite(value) else None


def fresh_weather(weather, now):
    if not weather.get("ok") or weather.get("stale"):
        return None
    report = local_datetime(weather.get("observed_at"))
    if report is None or not (-120 <= (now - report).total_seconds() <= 1800):
        return None
    return report


def visible_radar(radar, now):
    received = local_datetime(radar.get("timestamp"))
    if radar.get("latest_image") and received and -120 <= (now - received).total_seconds() <= 1800:
        return f"เรดาร์หนองแขม: รับภาพล่าสุด {received:%H:%M} น. (เวลารับภาพ)"
    return "เรดาร์หนองแขม: ไม่มีภาพล่าสุดให้ยืนยัน"


def bangkok_model_summary(weather, now, alert=False):
    report = fresh_weather(weather, now)
    if report is None:
        return "กรุงเทพฯ: ข้อมูลพยากรณ์ล่าสุดยังไม่พร้อม", []
    title = "🌧️ กรุงเทพฯ | แบบจำลองพบสัญญาณฝน" if alert else "☁️ กรุงเทพฯ | สภาพอากาศจากแบบจำลอง"
    lines = [f"Open-Meteo • {report:%d/%m/%Y %H:%M} น. (เวลาไทย)"]
    amount = number(weather.get("precipitation_mm"))
    interval = number(weather.get("interval_seconds"))
    if amount is not None and amount >= 0 and interval is not None and interval > 0:
        lines.append(f"ปริมาณฝนที่แบบจำลองประเมินในช่วง {interval / 60:g} นาทีล่าสุด: {amount:g} มม.")
    elif amount is not None and amount >= 0:
        lines.append(f"ปริมาณฝนที่แบบจำลองประเมินในช่วงข้อมูลล่าสุด: {amount:g} มม.")
    future = []
    for item in weather.get("hourly") or []:
        if not isinstance(item, dict):
            continue
        end = local_datetime(item.get("time"))
        chance = number(item.get("precipitation_probability"))
        if end and report < end <= report + timedelta(hours=2) and chance is not None and 0 <= chance <= 100:
            start = end - timedelta(hours=1)
            future.append(f"{start:%H:%M}–{end:%H:%M} น. {chance:g}%")
    if future:
        lines.append("โอกาสฝนรายชั่วโมง: " + " | ".join(future[:2]))
    temp = number(weather.get("temperature_c"))
    if temp is not None:
        lines.append(f"อุณหภูมิ {temp:g} °C")
    return title, lines


def weather_summary(weather, radar, now, alert=False):
    title, lines = bangkok_model_summary(weather, now, alert=alert)
    if not lines:
        return f"{title}\n{visible_radar(radar, now)}\n\n{WEB_URL}"
    return "\n".join([title, *lines, visible_radar(radar, now), "",
                      f"ดูพยากรณ์ตามพื้นที่: {WEB_URL}"])


def retry_key(target, episode):
    return str(uuid5(NAMESPACE_URL, f"{WEB_URL}line-rain:{target}:{episode}"))


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write_json(path, value):
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent, delete=False) as stream:
            temp = stream.name
            json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, destination)
    finally:
        if temp and os.path.exists(temp):
            os.unlink(temp)


class RainEpisode:
    """One alert per target per wet spell; invalid data never ends a spell."""

    def __init__(self, path):
        self.path = path

    def update(self, weather, now):
        report = fresh_weather(weather, now)
        amount = number(weather.get("precipitation_mm"))
        if report is None or amount is None or amount < 0:
            return None
        with STATE_LOCK:
            state = read_json(self.path, {})
            previous = local_datetime(state.get("last_report"))
            if previous and report < previous:
                return None
            if amount >= RAIN_THRESHOLD_MM:
                episode = state.get("episode") or report.isoformat()
                if not state.get("episode") or state.get("dry_since"):
                    state = {"episode":episode, "sent":state.get("sent",[]) if state.get("episode") else [],
                             "last_report":report.isoformat()}
                    write_json(self.path, state)
                return episode
            if not state.get("episode") or (previous and report <= previous):
                return None
            dry_since = local_datetime(state.get("dry_since"))
            if not dry_since or (previous and report - previous > timedelta(minutes=30)):
                dry_since = report
            if report - dry_since >= timedelta(minutes=REARM_MINUTES):
                write_json(self.path, {"last_report":report.isoformat()})
            else:
                state.update(dry_since=dry_since.isoformat(), last_report=report.isoformat())
                write_json(self.path, state)
            return None

    def delivered(self, target, episode):
        with STATE_LOCK:
            state = read_json(self.path, {})
            return state.get("episode") == episode and target in state.get("sent", [])

    def mark_delivered(self, target, episode):
        with STATE_LOCK:
            state = read_json(self.path, {})
            if state.get("episode") == episode and target not in state.get("sent", []):
                state.setdefault("sent", []).append(target)
                write_json(self.path, state)
