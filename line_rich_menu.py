"""Optional, idempotent provisioning of the existing weather LINE OA's rich menu.

There is no public route and no LINE message is sent by this module.
Enable the startup operation explicitly with LINE_RICH_MENU_PROVISION=1.
"""

import hashlib
import logging
import os
import re
from pathlib import Path
from threading import Thread

import requests

API = "https://api.line.me/v2/bot"
DATA_API = "https://api-data.line.me/v2/bot"
DEFAULT = "/user/all/richmenu"
CALLBACK = "https://bkk-weather-radar.onrender.com/callback"
RADAR = "https://bkk-weather-radar.onrender.com/#pointRadarTitle"
ART_PATH = Path(__file__).with_name("assets") / "line-rich-menu-v1.png"
MENU_ID = re.compile(r"richmenu-[0-9a-f]{32}")
LOG = logging.getLogger("uvicorn.error")


def menu_payload(image):
    actions = (
        {"type": "message", "label": "ดูฝน", "text": "ฝน"},
        {"type": "message", "label": "ตั้งหมุด", "text": "แจ้งเตือนตามพิกัด"},
        {"type": "uri", "label": "ดูเรดาร์", "uri": RADAR},
    )
    edges = (0, 833, 1667, 2500)
    return {
        "size": {"width": 2500, "height": 843},
        "selected": True,
        "name": "BKK Weather Radar v1 " + hashlib.sha256(image).hexdigest()[:12],
        "chatBarText": "เมนูเรดาร์ฝน",
        "areas": [
            {"bounds": {"x": edges[i], "y": 0, "width": edges[i+1]-edges[i], "height": 843},
             "action": action}
            for i, action in enumerate(actions)
        ],
    }


class MenuProvisionError(Exception):
    pass


def _checked_id(data):
    value = data.get("richMenuId") if isinstance(data, dict) else None
    if not isinstance(value, str) or not MENU_ID.fullmatch(value):
        raise MenuProvisionError("invalid rich-menu ID response")
    return value


def _matches(data, wanted):
    return isinstance(data, dict) and all(data.get(key) == value for key, value in wanted.items())


def _get_default(call):
    response = call("GET", DEFAULT, allowed=(200, 403, 404))
    if response.status_code == 403:
        # LINE documents that Manager or another channel sets the default.
        # Other reasons for a 403 are also intentionally treated as protected.
        return "protected", None
    if response.status_code == 404:
        return "unset", None
    return "set", _checked_id(response.json())


def _same_default(call, menu_id, wanted, image):
    existing = call("GET", "/richmenu/" + menu_id).json()
    if not _matches(existing, wanted):
        return False
    content = call("GET", "/richmenu/" + menu_id + "/content", data_api=True)
    return content.content == image


def provision_default(token, request=None):
    """Install only if no default exists, or verify this exact existing menu."""
    if not token:
        return "not configured"
    if request is None:
        request = requests.request

    def call(method, path, *, data_api=False, allowed=(200,), **options):
        headers = {"Authorization": "Bearer " + token, **options.pop("headers", {})}
        response = request(method, (DATA_API if data_api else API) + path, headers=headers,
                           allow_redirects=False, timeout=(3, 5), **options)
        if response.status_code not in allowed:
            # Method/path/status only; never log the token, request, or response body.
            raise MenuProvisionError(f"{method} {path} returned HTTP {response.status_code}")
        return response

    # Refuse to modify a different channel, or one whose webhook is not active.
    webhook = call("GET", "/channel/webhook/endpoint").json()
    if not isinstance(webhook, dict) or webhook.get("endpoint") != CALLBACK or webhook.get("active") is not True:
        return "skipped: active weather webhook not matched"
    image = ART_PATH.read_bytes()
    if (not image.startswith(b"\x89PNG\r\n\x1a\n") or len(image) > 1_000_000
            or image[16:24] != (2500).to_bytes(4, "big") + (843).to_bytes(4, "big")):
        raise MenuProvisionError("bundled menu image does not meet LINE's requirements")
    wanted = menu_payload(image)
    state, current = _get_default(call)
    if state == "protected":
        return "skipped: default is protected or set outside this channel"
    if state == "set":
        return ("verified: already active" if _same_default(call, current, wanted, image)
                else "skipped: a different default menu is active")

    call("POST", "/richmenu/validate", json=wanted)
    items = call("GET", "/richmenu/list").json()
    menus = items.get("richmenus") if isinstance(items, dict) else None
    if not isinstance(menus, list):
        raise MenuProvisionError("invalid rich-menu list response")
    matches = [item for item in menus if _matches(item, wanted)]
    if len(matches) > 1:
        return "skipped: multiple matching drafts need review"
    if matches:
        # Resume an interrupted create/upload from its previous draft.
        menu_id = _checked_id(matches[0])
    elif any(isinstance(item, dict) and item.get("name") == wanted["name"] for item in menus):
        return "skipped: a different draft already uses this name"
    else:
        menu_id = _checked_id(call("POST", "/richmenu", json=wanted).json())

    content_path = "/richmenu/" + menu_id + "/content"
    if matches:
        uploaded = call("GET", content_path, data_api=True, allowed=(200, 404))
    else:
        uploaded = None
    if uploaded is None or uploaded.status_code == 404:
        call("POST", content_path, data_api=True, headers={"Content-Type": "image/png"}, data=image)
        uploaded = call("GET", content_path, data_api=True)
    if uploaded.content != image:
        raise MenuProvisionError("downloaded image differs; default not changed")

    # Recheck to avoid replacing a default added while the image was uploading.
    state, current = _get_default(call)
    if state != "unset":
        if current == menu_id:
            return "verified: already active"
        return "skipped: default changed while preparing menu"
    call("POST", DEFAULT + "/" + menu_id)
    state, current = _get_default(call)
    if state != "set" or current != menu_id:
        raise MenuProvisionError("LINE did not confirm the new default")
    if not _same_default(call, menu_id, wanted, image):
        raise MenuProvisionError("LINE default set, but its content did not verify")
    return "verified: activated"


def _startup(token):
    try:
        LOG.info("[LINE Rich Menu] %s", provision_default(token))
    except MenuProvisionError as exc:
        LOG.warning("[LINE Rich Menu] %s", exc)
    except (requests.RequestException, OSError, ValueError):
        LOG.warning("[LINE Rich Menu] provisioning unavailable")


def maybe_provision(token):
    if os.getenv("LINE_RICH_MENU_PROVISION") == "1":
        Thread(target=_startup, args=(token,), name="line-rich-menu-provision", daemon=True).start()
