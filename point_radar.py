"""Experimental point observations using RainViewer's georeferenced past radar.

These are reflectivity echoes, not rain gauges. Frame generation times mix
station scan times, so this module reports proximity/trend, not an arrival,
stop, or precipitation-total prediction. Exact pins never go to the provider.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import lru_cache
import io
import math
import re
import threading
import time
from urllib.error import URLError
from urllib.request import build_opener, HTTPRedirectHandler

import cv2
import radar_previews
import numpy as np
from PIL import Image

CATALOG = "https://api.rainviewer.com/public/weather-maps.json"
TILES = "https://tilecache.rainviewer.com"
SOURCE = "https://www.rainviewer.com/"
Z, X, Y, SIZE = 7, 99, 58, 256
MAX_AGE = 20 * 60
NEAR_KM, LOCAL_KM = 5, 30
_LOCK = threading.Lock()
_cache = (0.0, None)
# Opaque Universal Blue reflectivity colors for >= 20 dBZ (unsmoothed tiles).
# Source: https://www.rainviewer.com/api/color-schemes.html
PALETTE = np.array([0x0000ffff, 0x0002ffff, 0x0006ffff, 0x0009ffff, 0x000cffff, 0x000fffff, 0x0012ffff,
                    0x0015ffff, 0x0018ffff, 0x001bffff, 0x001fffff, 0x0022ffff, 0x0025ffff, 0x0028ffff,
                    0x002bffff, 0x002fffff, 0x0032ffff, 0x0035ffff, 0x0038ffff, 0x003bffff, 0x003fffff,
                    0x004768ff, 0x004a70ff, 0x004e78ff, 0x005180ff, 0x005588ff, 0x005b8eff, 0x006295ff,
                    0x00699cff, 0x0070a3ff, 0x0077aaff, 0x007fb4ff, 0x0088bfff, 0x0091caff, 0x009ad5ff,
                    0x00a3e0ff, 0x00ff00ff, 0x0242ffff, 0x0645ffff, 0x0948ffff, 0x0c4bffff, 0x0f4fffff,
                    0x1252ffff, 0x1555ffff, 0x1858ffff, 0x1b5bffff, 0x1f5fffff, 0x2262ffff, 0x2565ffff,
                    0x2868ffff, 0x2b6bffff, 0x2f6fffff, 0x3272ffff, 0x3575ffff, 0x3878ffff, 0x3b7bffff,
                    0x3f7fffff, 0x4282ffff, 0x4585ffff, 0x4888ffff, 0x4b8bffff, 0x4f8fffff, 0x5292ffff,
                    0x5595ffff, 0x5898ffff, 0x5b9bffff, 0x5d0000ff, 0x5f9fffff, 0x65a5ffff, 0x6babffff,
                    0x72b2ffff, 0x760000ff, 0x78b8ffff, 0x7fbfffff, 0x8f0000ff, 0xa80000ff, 0xc10000ff,
                    0xcd0d00ff, 0xd91b00ff, 0xe62800ff, 0xf23600ff, 0xff4400ff, 0xff4effff, 0xff58ffff,
                    0xff62ffff, 0xff6cffff, 0xff77ffff, 0xff8100ff, 0xff81ffff, 0xff8b00ff, 0xff8bffff,
                    0xff9500ff, 0xff95ffff, 0xff9f00ff, 0xff9fffff, 0xffaa00ff, 0xffaaffff, 0xffb700ff,
                    0xffc500ff, 0xffd200ff, 0xffe000ff, 0xffee00ff, 0xffffffff], dtype=np.uint32)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_HTTP = build_opener(_NoRedirect())


def _data(url, expected, limit):
    with _HTTP.open(url, timeout=10) as resp:
        if resp.status != 200 or not resp.headers.get("Content-Type", "").lower().startswith(expected):
            raise ValueError("Radar feed unavailable")
        body = resp.read(limit+1)
        if len(body)>limit:
            raise ValueError("Radar payload too large")
        return body


def echo_mask(rgba):
    channels = rgba.astype(np.uint32)
    packed = (channels[..., 0] << 24) | (channels[..., 1] << 16) | (channels[..., 2] << 8) | channels[..., 3]
    return np.isin(packed, PALETTE)


@lru_cache(maxsize=16)
def _tile(path, y, coverage=False):
    suffix = "0/0_0" if coverage else "2/0_0"
    data = _data(f"{TILES}{path}/{SIZE}/{Z}/{X}/{y}/{suffix}.png", "image/png", 500_000)
    with Image.open(io.BytesIO(data)) as im:
        if im.format != "PNG" or im.size != (SIZE, SIZE):
            raise ValueError("Unrecognized radar tile")
        rgba = np.asarray(im.convert("RGBA"))
        if not coverage and (rgba[..., 3] >= 254).any() and not echo_mask(rgba).any():
            # Known low-reflectivity colors legitimately yield an empty mask.
            # A tile with no catalog colors at all is not evidence of dry weather.
            if not ((rgba[..., 0] == 0) & (rgba[..., 3] == 255)).any() and not (rgba[..., 3] < 255).any():
                raise ValueError("Unrecognized radar palette")
        out = rgba[..., 3] == 0 if coverage else echo_mask(rgba)
        out.setflags(write=False)
        return out, (None if coverage else data)


def _manifest_frames(payload):
    if payload.get("host") != TILES:
        raise ValueError("Unrecognized radar host")
    raw = payload.get("radar", {}).get("past", [])
    if not isinstance(raw, list) or len(raw) > 30:
        raise ValueError("Unrecognized radar catalog")
    known = {}
    for r in raw:
        t, p = r.get("time"), r.get("path")
        if type(t) is int and 1_500_000_000 < t < 4_000_000_000 and isinstance(p, str) and re.fullmatch(r"/v2/radar/[0-9a-f]{8,32}", p):
            known[t] = p
    return sorted(known.items())[-3:]


def _snapshot(now):
    import json
    global _cache
    with _LOCK:
        if time.monotonic() < _cache[0]:
            return _cache[1]
        try:
            frames = _manifest_frames(json.loads(_data(CATALOG, "application/json", 64_000)))
            if not frames or not -120 <= now - frames[-1][0] <= MAX_AGE:
                raise ValueError("No fresh radar")
            jobs = [(p, y, False) for _, p in frames for y in (Y, Y+1)]
            jobs += [("/v2/coverage/0", y, True) for y in (Y, Y+1)]
            with ThreadPoolExecutor(max_workers=8) as pool:
                parts = list(pool.map(lambda row: _tile(*row), jobs))
            masks = [item[0] for item in parts]
            scan_data = [(t, np.vstack(masks[2*i:2*i+2])) for i, (t, _) in enumerate(frames)]
            value = (scan_data, np.vstack(masks[-2:]))
            try:
                previews=[]
                for i,(t,_) in enumerate(frames):
                    stacked=Image.new("RGBA",(SIZE,2*SIZE))
                    for row,item in enumerate(parts[2*i:2*i+2]):
                        with Image.open(io.BytesIO(item[1])) as original:
                            stacked.paste(original.convert("RGBA"),(0,row*SIZE))
                    previews.append((t,radar_previews.make(stacked,(68,178,256,338))))
                latest=frames[-1][0]
                radar_previews.publish_series("rainviewer",latest,latest+MAX_AGE,previews)
            except (ValueError,OSError,TypeError):
                pass
        except (URLError, ValueError, OSError, TypeError, AttributeError, Image.DecompressionBombError):
            previous = _cache[1]
            value = previous if previous and -120 <= now-previous[0][-1][0] <= MAX_AGE else None
            _cache = (time.monotonic()+45, value)
            return value
        _cache = (time.monotonic()+120, value)
        return value


def pixel_point(lat, lon):
    scale = SIZE * (1 << Z)
    return ((lon+180)*scale/360-X*SIZE,
            (1-math.asinh(math.tan(math.radians(lat)))/math.pi)*scale/2-Y*SIZE)


def _components(mask):
    count, labels, stats, centroids = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
    cells = []
    for i in range(1, count):
        area = int(stats[i, cv2.CC_STAT_AREA])
        if 5 <= area <= 1500:
            row, col = np.where(labels == i)
            cells.append((np.array(centroids[i]), area, np.column_stack((col, row))))
    return cells


def _neighbor(cell, candidates, km_px, gap_min):
    pos, area, _ = cell
    paths = []
    for other in candidates:
        at, size, _ = other
        km = float(np.linalg.norm(at-pos))*km_px
        if 0.45 <= size/area <= 2.2 and km <= 1.4*gap_min:
            paths.append((km, other))
    paths.sort(key=lambda item:item[0])
    if not paths or (len(paths)>1 and paths[1][0]-paths[0][0]<2.5):
        return None
    return paths[0][1]


def _shape_match(a, b):
    # Shift the previous component to the current centroid, then compare areas.
    delta = np.rint(b[0]-a[0]).astype(int)
    shifted = {tuple(point) for point in (a[2]+delta)}
    newer = {tuple(point) for point in b[2]}
    return len(shifted & newer) / len(shifted | newer) >= 0.35


def _direction(dx, dy):
    return ["เหนือ","ตะวันออกเฉียงเหนือ","ตะวันออก","ตะวันออกเฉียงใต้",
            "ใต้","ตะวันตกเฉียงใต้","ตะวันตก","ตะวันตกเฉียงเหนือ"][
         int((math.degrees(math.atan2(dx, -dy))+22.5)%360//45)]


def _point_result(frames, coverage, point, lat, now):
    missing = {"status": "unavailable"}
    if not frames or not -120 <= now-frames[-1][0] <= MAX_AGE:
        return dict(missing, reason="stale")
    px = 40075.0167*math.cos(math.radians(lat))/(SIZE*(1<<Z))
    point = np.array(point, dtype=float)
    x, y = np.rint(point).astype(int)
    margin = math.ceil(LOCAL_KM/px)
    h,w = coverage.shape
    if not (margin<=x<w-margin and margin<=y<h-margin):
        return dict(missing, reason="out_of_area")
    wide = margin + 22
    x0, y0 = max(0,x-wide),max(0,y-wide)
    box = np.s_[y0:min(h,y+wide+1), x0:min(w,x+wide+1)]
    point = point - [x0,y0]
    cover = coverage[box]
    yy, xx = np.ogrid[:cover.shape[0], :cover.shape[1]]
    distances = np.hypot(xx-point[0], yy-point[1])*px
    around = distances<=LOCAL_KM
    if not np.all(cover[around]):
        return dict(missing, reason="coverage")
    latest = frames[-1][1][box] & cover
    if not latest.any() and not frames[-1][1].any():
        # No valid echoes anywhere: cannot distinguish quiet radar from no feed.
        return dict(missing, reason="empty_frame")
    utc = datetime.fromtimestamp(frames[-1][0], timezone.utc)
    good = {"frame_at": utc.isoformat(), "expires_at": utc.timestamp()+MAX_AGE,
            "timestamp_kind": "mosaic_generation", "source": SOURCE, "radius_km": LOCAL_KM}
    components = _components(latest)
    def near_distance(c):
        return float(np.min(np.linalg.norm(c[2]-point, axis=1))*px)
    local = sorted((c for c in components if near_distance(c)<=LOCAL_KM), key=near_distance)
    if not local:
        return dict(good,status="no_clear_echo")
    near = local[0]
    near_km = near_distance(near)
    if near_km<=NEAR_KM:
        return dict(good,status="near_pin",near_km=NEAR_KM)

    def marked(c, status):
        dx, dy = c[0]-point
        return dict(good,status=status,direction=_direction(dx,dy),
                    distance_low=5*max(1,int(near_distance(c)//5)),
                    distance_high=5*(int(near_distance(c)//5)+1))

    gaps = [(b[0]-a[0])/60 for a,b in zip(frames,frames[1:])]
    if len(frames)!=3 or not all(8<=gap<=12 for gap in gaps):
        return marked(near,"echo_nearby")
    old, middle = (_components(frame[1][box] & cover) for frame in frames[:2])
    for cell in local[:8]:
        prev = _neighbor(cell,middle,px,gaps[1])
        if prev is None or _neighbor(prev,components,px,gaps[1]) is not cell or not _shape_match(prev,cell):
            continue
        first = _neighbor(prev,old,px,gaps[0])
        if first is None or _neighbor(first,middle,px,gaps[0]) is not prev or not _shape_match(first,prev):
            continue
        a,b = (prev[0]-first[0])*px/gaps[0],(cell[0]-prev[0])*px/gaps[1]
        va,vb = np.linalg.norm(a),np.linalg.norm(b)
        if min(va,vb)<0.20 or max(va,vb)>1.4 or a@b<.86*va*vb or np.linalg.norm(a-b)>.5*max(va,vb):
            continue
        ds = [np.linalg.norm(c[0]-point)*px for c in (first,prev,cell)]
        if not (ds[0]-ds[1]>=1.5 and ds[1]-ds[2]>=1.5):
            continue
        v = (a+b)/2
        vnorm = np.linalg.norm(v)
        toward = (point-cell[0])*px
        advance = float(toward@v/vnorm)
        cross_track = math.sqrt(max(0, float(toward@toward)-advance**2))
        # Only report a tendency toward the chosen area if the trajectory is
        # pointed at that area, not simply coming closer as it passes to one side.
        radius = min(6.0, math.sqrt(cell[1]/math.pi)*px)
        if advance>0 and cross_track<=NEAR_KM+radius and max(0,advance-radius-NEAR_KM)/vnorm<=35:
            return marked(cell,"approaching")
    return marked(near,"echo_nearby")


def status(lat, lon, now=None):
    if not (13.45<=lat<=14.15 and 100.15<=lon<=100.93):
        return {"status": "unavailable", "reason": "out_of_area"}
    now = time.time() if now is None else now
    snap = _snapshot(now)
    if snap is None:
        return {"status": "unavailable", "reason": "feed"}
    return _point_result(*snap, pixel_point(lat,lon), lat, now)
