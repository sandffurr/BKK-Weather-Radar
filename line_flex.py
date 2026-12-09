"""Render weather guidance as LINE Flex cards without changing alert policy."""
import line_radar
import rain_timing
from line_weather import WEB_URL, bangkok_model_summary, visible_radar

RADAR_URL = WEB_URL + "#pointRadarTitle"
NAVY = "#10273F"
TEAL = "#0B6869"
SLATE = "#213850"
MUTED = "#4A6279"
WHITE = "#FFFFFF"


def _text(value, *, color=SLATE, size="sm", weight="regular"):
    return {"type": "text", "text": value, "wrap": True, "size": size,
            "weight": weight, "color": color}


def _section(title, lines, background):
    contents = [_text(title, color=TEAL, weight="bold")]
    for line in lines:
        label, _, value = line.partition(": ")
        if value and label in {"ฝนอาจเริ่ม", "ฝนอาจหยุด", "เข้าใกล้พื้นที่รอบหมุด",
                               "กลุ่มฝนนี้เคลื่อนพ้นพื้นที่"}:
            contents.append({"type": "box", "layout": "vertical",
                             "contents": [_text(label, color=MUTED, size="xs"),
                                          _text(value, weight="bold" if value != "ยังประเมินไม่ได้" else "regular")]})
        else:
            meta = line.startswith(("คำนวณ ", "เวลาในข้อมูล:", "ประมาณจาก"))
            contents.append(_text(line, color=MUTED if meta else SLATE, size="xs" if meta else "sm"))
    return {"type": "box", "layout": "vertical", "spacing": "sm",
            "backgroundColor": background, "cornerRadius": "12px",
            "paddingAll": "12px", "contents": contents}


def _card(title, region, forecast_lines, radar_lines, *, alert, point):
    label = "แจ้งเตือนแนวโน้มฝน" if alert else "สรุปฝนล่าสุด"
    head = [_text("BKK WEATHER RADAR  •  " + label, color="#93E5E3", size="xs", weight="bold"),
            _text(title, color=WHITE, size="lg", weight="bold"),
            _text(region, color="#D5E5F2", size="xs")]
    blocks = [_section("พยากรณ์ · Open-Meteo", forecast_lines, "#EFF7FF"),
              _section("เรดาร์รอบหมุด" if point else "ภาพเรดาร์", radar_lines, "#EAF7F5")]
    if point and alert:
        blocks.append(_text("พิมพ์ ปิดแจ้งเตือน เพื่อหยุดรับและลบหมุด", color=MUTED, size="xs"))
    action = {"type": "uri", "label": "ดูเรดาร์บนเว็บ", "uri": RADAR_URL if point else WEB_URL}
    # The notification preview carries the main finding without any location
    # coordinates, user identifiers, or more than LINE's 400-character limit.
    alt_text = f"{label} · {region} | {forecast_lines[0]}"[:200]
    return {"type": "flex", "altText": alt_text, "contents": {
        "type": "bubble",
        "header": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "backgroundColor": NAVY, "paddingAll": "16px", "contents": head},
        "body": {"type": "box", "layout": "vertical", "spacing": "md",
                 "backgroundColor": WHITE, "paddingAll": "12px", "contents": blocks},
        "footer": {"type": "box", "layout": "vertical", "backgroundColor": WHITE,
                   "paddingAll": "12px", "contents": [
                       {"type": "button", "style": "primary", "height": "sm",
                        "color": TEAL, "action": action}]},
    }}


def point_card(forecast, radar, now, *, radar_now=None, alert=False):
    title = {"rain_window": "มีช่วงที่ฝนอาจตก",
             "no_rain_in_window": "ยังไม่พบช่วงฝนในพยากรณ์"}.get(
                 forecast.get("status"), "ยังประเมินเวลาฝนไม่ได้")
    forecast_lines = rain_timing.format_line(forecast, now).splitlines()
    if forecast.get("reason") == "provider_rate_limited":
        forecast_lines.append("Open-Meteo จำกัดคำขอชั่วคราว")
    radar_text = line_radar.format_pin_radar(radar, radar_now or now, on_demand=not alert)
    if radar_text.startswith("📡 ภาพเรดาร์รอบหมุด\n"):
        radar_text = radar_text.split("\n", 1)[1]
    elif radar_text == line_radar.NO_RADAR:
        radar_text = radar_text.removeprefix("เรดาร์: ")
    # An automatic alert still gets a card if only the model can be used.
    return _card(title, "หมุดที่คุณบันทึกไว้", forecast_lines,
                 radar_text.splitlines() or ["ไม่มีผลเรดาร์แนบในการแจ้งเตือนนี้"],
                 alert=alert, point=True)


def bangkok_card(weather, radar, now, *, alert=False):
    original_title, model_lines = bangkok_model_summary(weather, now, alert=alert)
    title = original_title.split(" | ", 1)[-1] if model_lines else "ยังไม่มีพยากรณ์ล่าสุด"
    model_lines = model_lines or ["ข้อมูลพยากรณ์ล่าสุดยังไม่พร้อม"]
    return _card(title, "กรุงเทพฯ", model_lines, [visible_radar(radar, now)],
                 alert=alert, point=False)


def message_object(message):
    return {"type": "text", "text": message} if isinstance(message, str) else message
