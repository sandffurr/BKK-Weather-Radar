"""Point analysis of TMD's public rain-rate composite raster, not a surface-rain forecast.

Geometry and palette are the same as the TMD MapLibre monitor. The 15-minute
catalog gives the frame time in UTC. Clear/transparent pixels are not proof of
dry weather. Only fixed public URLs are fetched, never the selected location.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import io
import logging
import math
import re
import threading
import time
from urllib.error import URLError

import cv2
import radar_previews
from radar_arrival import arrival_window, departure_window
import numpy as np
from PIL import Image
import requests

_LOG = logging.getLogger("uvicorn.error")

SOURCE = "https://weather.tmd.go.th/composite/index_composite.html"
ROOT = "https://weather.tmd.go.th/composite/"
CATALOG = ROOT + "images_composite.list"
WEST, EAST, SOUTH, NORTH = 95.0, 108.0, 4.0, 22.5
WIDTH, HEIGHT = 1800, 2644
MAX_AGE = 30 * 60
NEAR_KM, LOCAL_KM = 5, 30
_KM_PER_DEG = 111.19508
# Official public legend. Exclude the three weakest greens (<1 mm/h) from
# positive echo estimates. Colors are matched exactly, not interpolated.
_PALETTE = (
    0x54a431, 0x5eb738, 0x66c43c, 0x69cb5a, 0x73de45, 0x7bec4b,
    0xf3f453, 0xdedf4b, 0xd6d648, 0xf1c946, 0xd79c37, 0xe3622a,
    0xd43320, 0xca325d, 0xb72d54, 0xe345f5, 0xea8cf8, 0xf3cbfa, 0xefe6f1,
)
_MERCATOR_NORTH = math.asinh(math.tan(math.radians(NORTH)))
_MERCATOR_SOUTH = math.asinh(math.tan(math.radians(SOUTH)))
_PATTERN = re.compile(r'background_THA\.png\s+"(\d{4}-\d{2}-\d{2} \d{2}:\d{2})"\s+overlay=zr/(\d{2})\.png')
_LOCK = threading.Lock()
_cache = (0.0, None)


def _read(url, limit, content_types):
    with requests.get(url, timeout=(8,12), allow_redirects=False, stream=True) as res:
        media = res.headers.get("Content-Type","").split(";")[0].strip().lower()
        if res.status_code != 200:
            raise ValueError("HTTP "+str(res.status_code))
        # The public rolling catalog is sometimes served without a media type;
        # its parser still validates every line strictly. PNGs require image/png.
        if media not in content_types and not (url == CATALOG and not media):
            raise ValueError("Unexpected composite media type")
        raw=bytearray()
        for chunk in res.iter_content(65536):
            raw.extend(chunk)
            if len(raw)>limit:
                raise ValueError("Composite response too large")
        if not raw:
            raise ValueError("Empty composite response")
        return bytes(raw)

def _catalog():
    raw = _read(CATALOG, 12_000, ("text/plain", "application/octet-stream"))
    rows, names = [], set()
    for line in raw.decode("utf-8-sig").splitlines():
        if not line.strip():
            continue
        match = _PATTERN.fullmatch(line.strip())
        if not match:
            raise ValueError("Unknown composite frame format")
        utc = datetime.strptime(match[1], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        ts, frame = utc.timestamp(), match[2]
        if frame in names or (rows and ts - rows[-1][0] != 900) or utc.minute % 15:
            raise ValueError("Composite catalog order or cadence changed")
        names.add(frame)
        rows.append((ts, frame))
    if not 1 <= len(rows) <= 32:
        raise ValueError("Composite catalog unavailable")
    return tuple(rows)


def _mask(rgba):
    found = np.zeros(rgba.shape[:2], dtype=np.bool_)
    # Production files are RGBA indexed to the legend, despite storing a full image.
    # On unknown opaque colors reject the palette instead of treating new bins as clear.
    opaque = rgba[..., 3] == 255
    if np.any((rgba[..., 3] > 0) & ~opaque):
        raise ValueError("Unknown alpha in composite image")
    rgb = rgba[opaque, :3].astype(np.uint32)
    codes = (rgb[:, 0] << 16) | (rgb[:, 1] << 8) | rgb[:, 2]
    if codes.size and not np.all(np.isin(codes, _PALETTE)):
        raise ValueError("Unknown colors in composite image")
    found[opaque] = np.isin(codes, _PALETTE[3:])
    found.setflags(write=False)
    return found


def _frame(index):
    if not isinstance(index, str) or not re.fullmatch(r"\d{2}", index):
        raise ValueError("Invalid composite image index")
    raw = _read(ROOT + f"images/zr/{index}.png", 2_000_000, ("image/png",))
    with Image.open(io.BytesIO(raw)) as image:
        if image.format != "PNG" or image.size != (WIDTH, HEIGHT):
            raise ValueError("Unexpected composite projection size")
        rgba = image.convert("RGBA")
        mask = _mask(np.asarray(rgba))
        preview = None
        try:
            x,y=(round(v) for v in pixel_point(13.75,100.54))
            preview=radar_previews.make(rgba,(x-190,y-140,x+190,y+140))
        except (ValueError,OSError):
            pass
    fingerprint = hashlib.sha256(np.packbits(mask)).digest()
    return mask, fingerprint, preview


def _fresh(stamp, now):
    return -120 <= now - stamp <= MAX_AGE


def _snapshot(now):
    global _cache
    with _LOCK:
        retry_at, previous = _cache
        if time.monotonic() < retry_at:
            return previous
        try:
            catalog = _catalog()
            # A cache of old pixels may never acquire the HTTP request's newer time.
            if not _fresh(catalog[-1][0], now):
                _cache = (time.monotonic() + 60, ((catalog[-1][0], None, None),))
                return _cache[1]
            items = catalog[-3:]
            with ThreadPoolExecutor(max_workers=3) as pool:
                # Keep the newest frame usable if one historical PNG is missing.
                pending = [pool.submit(_frame, index) for _, index in items]
                masks, previews = [], {}
                for (stamp, _), item in zip(items, pending):
                    try:
                        decoded=item.result()
                        image, fingerprint=decoded[:2]
                        masks.append((stamp, image, fingerprint))
                        if len(decoded)>2:
                            previews[stamp]=decoded[2]
                    except (URLError, OSError, ValueError, Image.DecompressionBombError):
                        continue
            if not masks or masks[-1][0] != items[-1][0] or _catalog() != catalog:
                # Numbers are rolling slots; refuse a fetch through a rotation.
                raise ValueError("Composite changed during download")
            t=masks[-1][0]
            radar_previews.publish_series("tmd_composite",t,t+MAX_AGE,list(previews.items()))
            _cache = (time.monotonic() + 150, tuple(masks))
            return _cache[1]
        except (URLError, OSError, ValueError, Image.DecompressionBombError) as exc:
            _LOG.info("TMD composite not refreshed: %s",
                      str(exc) if isinstance(exc,ValueError) else type(exc).__name__)
            _cache = (time.monotonic() + 90, previous)
            return previous


def pixel_point(lat, lon):
    """MapLibre ImageSource projects all corners before interpolating pixels."""
    mercator = math.asinh(math.tan(math.radians(lat)))
    return ((lon - WEST) / (EAST - WEST) * WIDTH - .5,
            (_MERCATOR_NORTH - mercator) / (_MERCATOR_NORTH - _MERCATOR_SOUTH) * HEIGHT - .5)


def _scales(lat):
    cos_lat = math.cos(math.radians(lat))
    return np.array([_KM_PER_DEG * cos_lat * (EAST - WEST) / WIDTH,
                     _KM_PER_DEG * cos_lat * math.degrees(_MERCATOR_NORTH - _MERCATOR_SOUTH) / HEIGHT])


def _components(mask):
    size, labels, stats, centers = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
    cells = []
    for index in range(1, size):
        area = int(stats[index, cv2.CC_STAT_AREA])
        if area >= 6:
            ys, xs = np.where(labels == index)
            cells.append((centers[index], area, np.column_stack((xs, ys))))
    return cells


def _neighbor(cell, choices, scale, gap):
    pos, area, _ = cell
    distances = []
    for candidate in choices:
        center, candidate_area, _ = candidate
        d = float(np.linalg.norm((center - pos) * scale))
        if .5 <= candidate_area / area <= 2.0 and d <= 1.35 * gap:
            distances.append((d, candidate))
    distances.sort(key=lambda item: item[0])
    if not distances or (len(distances) > 1 and distances[1][0] - distances[0][0] < 3):
        return None
    return distances[0][1]


def _shape_match(before, after):
    delta = np.rint(after[0] - before[0]).astype(int)
    before_set = {tuple(p) for p in before[2] + delta}
    after_set = {tuple(p) for p in after[2]}
    return len(before_set & after_set) / len(before_set | after_set) >= .45


def _link(cell, last, earlier, scale, gap):
    pair = _neighbor(cell, earlier, scale, gap)
    if pair is not None and _neighbor(pair, last, scale, gap) is cell and _shape_match(pair, cell):
        return pair
    return None


def _direction(dx, dy):
    return ("เหนือ", "ตะวันออกเฉียงเหนือ", "ตะวันออก", "ตะวันออกเฉียงใต้",
            "ใต้", "ตะวันตกเฉียงใต้", "ตะวันตก", "ตะวันตกเฉียงเหนือ")[
        int(((math.degrees(math.atan2(dx, -dy)) + 22.5) % 360) // 45)]


def _point_result(frames, lat, lon, now):
    if not frames:
        return {"status": "unavailable", "reason": "feed", "source": SOURCE}
    stamp, frame, _ = frames[-1]
    base = {"source": SOURCE, "frame_at": datetime.fromtimestamp(stamp, timezone.utc).isoformat(),
            "expires_at": stamp + MAX_AGE, "radius_km": LOCAL_KM, "timestamp_kind": "tmd_catalog_utc"}
    if not _fresh(stamp, now):
        return dict(base, status="unavailable", reason="stale")
    scale = _scales(lat)
    point = np.asarray(pixel_point(lat, lon))
    x, y = np.rint(point).astype(int)
    # Three comparisons are only reported in an area clear of image boundaries.
    # A stationary proximity indication needs only the full 30 km neighborhood.
    mx, my = np.ceil(LOCAL_KM / scale).astype(int) + 1
    if not (mx <= x < WIDTH-mx and my <= y < HEIGHT-my):
        return dict(base, status="unavailable", reason="out_of_area")
    if not frame.any():
        return dict(base, status="unavailable", reason="empty_frame")
    bx, by = np.ceil((LOCAL_KM + 42) / scale).astype(int) + 1
    x0, y0, x1, y1 = max(0, x-bx), max(0, y-by), min(WIDTH, x+bx+1), min(HEIGHT, y+by+1)
    window = np.s_[y0:y1, x0:x1]
    point = point - [x0, y0]
    cur = _components(frame[window])

    def distance(cell):
        return float(np.min(np.linalg.norm((cell[2] - point) * scale, axis=1)))

    local = sorted((cell for cell in cur if distance(cell) <= LOCAL_KM), key=distance)
    if not local:
        return dict(base, status="no_clear_echo", reason="no_confirmed_echo_in_image")
    near = local[0]
    if distance(near) <= NEAR_KM:
        return dict(base, status="near_pin", near_km=NEAR_KM)

    def nearby(cell, status):
        low = 5 * int(distance(cell) // 5)
        return dict(base, status=status, direction=_direction(*((cell[0] - point) * scale)),
                    distance_low=low, distance_high=low + 5)

    # A change in the nearest unrelated echo is not an approach prediction.
    if len(frames) == 3 and len({row[2] for row in frames}) == 3 and all(
        b[0] - a[0] == 900 for a, b in zip(frames, frames[1:])
    ) and (x0, y0, x1, y1) == (x-bx, y-by, x+bx+1, y+by+1):
        masks=tuple(full[window] for _,full,_ in frames)
        first,middle=(_components(mask) for mask in masks[:2])
        approaching = None
        for cell in local[:8]:
            if cell[1] > 4000:
                continue
            prev = _link(cell, cur, middle, scale, 15)
            old = _link(prev, middle, first, scale, 15) if prev is not None else None
            if old is None:
                continue
            u, v = ((prev[0]-old[0]) * scale / 15, (cell[0]-prev[0]) * scale / 15)
            a, b = np.linalg.norm(u), np.linalg.norm(v)
            if not (.18 <= min(a, b) and max(a, b) <= 1.35 and u@v >= .9*a*b
                    and np.linalg.norm(u-v) <= .4*max(a, b)):
                continue
            distances = [np.linalg.norm((c[0]-point)*scale) for c in (old, prev, cell)]
            if not (distances[0]-distances[1] >= 2 and distances[1]-distances[2] >= 2):
                continue
            ahead = (point-cell[0])*scale
            vector = (u+v)/2
            speed = np.linalg.norm(vector)
            forward = float(ahead@vector/speed)
            lateral = math.sqrt(max(0.0, float(ahead@ahead-forward**2)))
            if forward > 0 and lateral <= NEAR_KM and forward/speed <= 45:
                if approaching is not None:
                    # Competing approaching echoes do not give a single
                    # confident timing window for this result.
                    approaching.pop("arrival",None)
                    approaching.pop("departure",None)
                    return approaching
                approaching = nearby(cell,"approaching")
                timing = arrival_window(
                    stamp, now, (cell[2]-point)*scale, u, v,
                    cadence_minutes=15, spatial_error_km=2, max_age_minutes=15,
                    rounding_minutes=10,
                )
                if timing is not None:
                    approaching["arrival"] = timing
                    clearing=departure_window(
                        stamp, now, (old,prev,cell), masks, point, scale, u, v,
                        arrival=timing, cadence_minutes=15, spatial_error_km=2,
                        max_age_minutes=15, rounding_minutes=10,
                    )
                    if clearing is not None:
                        approaching["departure"] = clearing
        if approaching is not None:
            return approaching
    return nearby(near, "echo_nearby")


def status(lat, lon, now=None):
    now = time.time() if now is None else now
    if not (SOUTH < lat < NORTH and WEST < lon < EAST):
        return {"status": "unavailable", "reason": "out_of_area", "source": SOURCE}
    return _point_result(_snapshot(now), lat, lon, now)

