import os
import time
import requests
import radar_engine

RENDER_UPLOAD_URL = os.getenv(
    "RENDER_UPLOAD_URL",
    "https://bkk-weather-radar.onrender.com/api/radar/upload",
)
UPLOAD_TOKEN = os.getenv("RADAR_UPLOAD_TOKEN", "")
LINE_CHANNEL_ACCESS_TOKEN = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "")
LINE_NOTIFY_USER_ID = os.getenv("LINE_NOTIFY_USER_ID", "")
INTERVAL_SECONDS = int(os.getenv("SYNC_INTERVAL_SECONDS", "300"))

_LAST_ALERT_STATE: str | None = None


def send_line_alert(text: str) -> None:
    if not LINE_CHANNEL_ACCESS_TOKEN or not LINE_NOTIFY_USER_ID:
        return
    requests.post(
        "https://api.line.me/v2/bot/message/push",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}",
        },
        json={
            "to": LINE_NOTIFY_USER_ID,
            "messages": [{"type": "text", "text": text}],
        },
        timeout=15,
    ).raise_for_status()


def sync_once() -> None:
    global _LAST_ALERT_STATE

    raw_bytes, source_url = radar_engine.fetch_radar_bytes()
    weather = radar_engine.fetch_weather_forecast()
    wind_deg = weather.get("wind_direction_deg") if weather.get("ok") else None
    analysis = radar_engine.analyze_radar_image(raw_bytes, wind_deg=wind_deg)

    files = {"file": ("radar.jpg", raw_bytes, "image/jpeg")}
    data = {"wind_deg": str(wind_deg)} if wind_deg is not None else {}
    headers = {"X-Radar-Token": UPLOAD_TOKEN}

    resp = requests.post(RENDER_UPLOAD_URL, files=files, data=data, headers=headers, timeout=30)
    resp.raise_for_status()
    print(f"Uploaded OK | {analysis['intensity']} ({analysis['rain_ratio_pct']}%) | {source_url}")

    if os.getenv("SYNC_LINE_ALERTS") == "1" and analysis.get("alert_recommended"):
        state_key = f"{analysis.get('intensity')}|{analysis.get('wind_direction_th')}"
        if state_key != _LAST_ALERT_STATE:
            msg = (
                f"แจ้งเตือนเรดาร์หนองแขม\n"
                f"สถานะ: {analysis.get('intensity')}\n"
                f"สัดส่วนกลุ่มฝน: {analysis.get('rain_ratio_pct')}%\n"
                f"ลม: {analysis.get('upwind_summary')}"
            )
            send_line_alert(msg)
            _LAST_ALERT_STATE = state_key
    else:
        _LAST_ALERT_STATE = None


def run_loop() -> None:
    while True:
        try:
            sync_once()
        except Exception as exc:
            print(f"Sync error: {exc}")
        time.sleep(INTERVAL_SECONDS)


if __name__ == "__main__":
    run_loop()
