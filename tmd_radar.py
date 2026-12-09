"""Display-only fallback from TMD's officially republished BMA station image."""
import hashlib
import io
import threading
import time
from PIL import Image
import requests

URL = "https://weather.tmd.go.th/pic_bmankm.jpg"
PAGE = "https://weather.tmd.go.th/bma_nkm.php"
MAX_BYTES = 2 * 1024 * 1024
MAX_PIXELS = 4_000_000
_SUCCESS_TTL = 240
_FAILURE_TTL = 60
_LOCK = threading.Lock()
_CACHE = (0.0, None)


def snapshot():
    global _CACHE
    with _LOCK:
        if time.monotonic() < _CACHE[0]:
            return _CACHE[1]
        item = None
        try:
            with requests.get(URL, timeout=8, stream=True, allow_redirects=False) as response:
                if response.status_code != 200 or not response.headers.get("Content-Type","").lower().startswith("image/jpeg"):
                    raise ValueError("TMD image unavailable")
                data=bytearray()
                for chunk in response.iter_content(32768):
                    data.extend(chunk)
                    if len(data)>MAX_BYTES:
                        raise ValueError("TMD radar image too large")
            raw=bytes(data)
            with Image.open(io.BytesIO(raw)) as image:
                if image.format!="JPEG" or not (100<=image.width and 100<=image.height) or image.width*image.height>MAX_PIXELS:
                    raise ValueError("Invalid TMD radar image")
                image.verify()
            item=(raw,hashlib.sha256(raw).hexdigest()[:16])
        except (requests.RequestException,ValueError,OSError,Image.DecompressionBombError):
            pass
        _CACHE=(time.monotonic()+(_SUCCESS_TTL if item is not None else _FAILURE_TTL),item)
        return item


def public_status():
    item=snapshot()
    if item is None:
        return None
    return {"image":"/api/radar/tmd-image?v="+item[1],
            "station":"เรดาร์หนองแขม",
            "credit":"สำนักการระบายน้ำ กทม. • เผยแพร่ผ่านกรมอุตุนิยมวิทยา",
            "source_url":PAGE,
            "scan_time_verified":False}
