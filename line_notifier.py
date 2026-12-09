import os
import requests

LINE_ACCESS_TOKEN = os.getenv("LINE_ACCESS_TOKEN", "")
LINE_USER_ID = os.getenv("LINE_USER_ID", "")


def send_line_alert(message_text: str, public_image_url: str | None = None):
    if not LINE_ACCESS_TOKEN or not LINE_USER_ID:
        print("[LINE Skipped] ยังไม่ได้ตั้งค่า LINE_ACCESS_TOKEN หรือ LINE_USER_ID")
        return None

    url = "https://api.line.me/v2/bot/message/push"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {LINE_ACCESS_TOKEN}",
    }

    messages = [{"type": "text", "text": message_text}]
    if public_image_url and public_image_url.startswith("https://"):
        messages.append(
            {
                "type": "image",
                "originalContentUrl": public_image_url,
                "previewImageUrl": public_image_url,
            }
        )

    payload = {"to": LINE_USER_ID, "messages": messages}
    resp = requests.post(url, headers=headers, json=payload, timeout=15)
    resp.raise_for_status()
    return resp.status_code
