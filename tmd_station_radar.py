"""Observed echoes from the two public TMD/BMA station animations.

The latitude/longitude is used only locally. Direction describes previous scan
movement. An optional broad, conditional window describes echo entry into
the area around the pin and when that echo may clear it. Neither predicts
when surface rain will start or stop.
"""
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import io
import json
import logging
import math
import threading
import time
from http.client import HTTPException
import zlib

import cv2
import radar_previews
from radar_arrival import arrival_window, departure_window
import numpy as np
from PIL import Image
import requests

_LOG = logging.getLogger("uvicorn.error")

THAI_TZ = timezone(timedelta(hours=7))
MAX_AGE = 20 * 60
MAX_PAYLOAD = 5_500_000
MAX_FRAMES = 16
SIZE = (965, 800)
KM_PX = 0.300
CENTER = np.array([482.0, 399.5])
RADIUS_KM = 30
PIN_KM = 5

@dataclass(frozen=True)
class Station:
    key: str
    url: str
    lat: float
    lon: float
    digits: tuple
    sea: tuple

STATIONS = (
    Station("nong_khaem", "https://weather.tmd.go.th/pic_bmankLoop.gif",
            13.73781, 100.35897,
            ((829,837),(837,844),(844,851),(851,858),(862,870),(870,878),
             (882,890),(890,898),(900,908),(908,916),(919,926),(927,934),
             (936,944),(944,952)), ((600,600),(660,735),(500,510),(400,650))),
    Station("nong_chok", "https://weather.tmd.go.th/pic_bmancLoop.gif",
            13.83446, 100.84621,
            ((840,847),(847,854),(854,861),(861,868),(870,877),(878,884),
             (888,895),(895,902),(906,912),(912,919),(922,929),(929,936),
             (939,946),(946,953)), ((240,620),(438,642),(280,752),(400,650))),
)

# Packed, thresholded 8x10 glyphs from the decoded official 2026-12-10 station
# GIFs (both fonts, several raster alignments); no model or executable OCR.
# 7/8 and the Nong Khaem 9 were not in the available fixture. Ambiguous or
# unrecognized glyphs intentionally disable that source instead of guessing.
_GLYPHS = "eNp9l02S3CAMhe/S61mARQtPrpLKIq3Qm1TlAqm5e8SfEfAcU+3Fx/MTYBnUfx9/5PHt78M9vn1/OEdy8HFdxP58fCAsE+aGnVUzNuFLbbBeuUPvFC7MIXBvLDeY3IY540vN2ISt+gYTwnHHvOI6lYztdBrKMzWTz6TbHJPJhUmgmu8wNIk7ZhyScciKx3obzFjN2Dti9TLAlhDLCg4sK64LGzBmhBmpa0ixmPFIGJt03EPGM5jrytgNr2opeDERZCLAW7Bagkjr43PDegsQy4wLzB6y4+yxYWneAvDq3Qd4gwVhgWoJ/8Pn48fHw9dtzwmJC7aVZzo+Z+zP43RTq1g8MvHYm85nedRry3fnDPZXh8G+BfOzesLnhPtvwkN/4XgZTN7RGCzY7yOJ11Qa1uU9+qnC7FinrulMLjo3NhGLj5HrCrONy/1Pt2Byx39wsFiyya4eeFVnk+AiwsCE7kx4wmIH2L1lHkkQiJ9Y/cRqxvgmZDwRPhmqz82kTCc8jQmXeTpaxs19+uz8iXA4JizdxGPcv+gVC8RxU5/Yu2KBmC41W+/QsawvTZOfbPKXzSGfdMHb5DfYvoy6leSKxZVtKvRtSmMIhSPEFJNGLB/Zs8VJhwbXvYZdLa9aHIvZ4Pz6KHW1E4h1OTQCtwhn+TaklBTjbFox7ZhnNVu1wxioGaqbtw7z81rwUgty8pyX8tBV+vp4/Pk96tzk35+vt3950uY/f73PlH1n/GpYMyCxuSiVJFlxvMM0cEImUUXaSH8Aa4sDx1YyiS2ZNCUS0dGaXsnfYFkwVewmzFjNXR0MZhySsbfBAePZpId0GBtvwrMkPJ2fevtJr+o949wxq6/XMN5OxrGarOpovRfcvR3GQP2a8Qup87jqAIlnnHOKlnGPZCOMkVo7COMbdYR4hKSSyNufqoGn/KYr7QPGvJtw/w/S/27seFHfhEzDe9SLPpUtUs9KV1vdljYcBk6bmiSKs+0cJZP4N5HLRRGXo/btKD+zY8b4DbGPM05N/cK4mhAeCWFvWk0I4qKue2JZkQyz+hfEvmCJFVcL924bq8FU8NEyrGI9MEt1qQfmgqngJ8azOmH1hXnHUbHH2JgEYzJCJhwyLSa9xvAtgteArh85V9UQ9JmUUzCWpusUrqoh7ydqps/n5b7OsKKdMM34wOqDbXhumayHdiwvyZx7A8cZ067+8fX1D5OQH8A="
_ALLOWED = ("12","09","0123456789","0123456789","01","0123456789",
            "0123","0123456789","012","0123456789","012345","05","0","0")
_LOCKS = {s.key: threading.Lock() for s in STATIONS}
_CACHE = {}

@lru_cache(maxsize=2)
def _bank(key):
    data = json.loads(zlib.decompress(b64decode(_GLYPHS)))
    return {d: np.unpackbits(np.array([list(bytes.fromhex(x)) for x in arr],
                                     dtype=np.uint8), axis=1).astype(bool)
            for d, arr in data[{"nong_khaem":"nk","nong_chok":"nc"}[key]].items()}

def _scan_time(rgb, station):
    result = []
    glyphs = _bank(station.key)
    for (left, right), domain in zip(station.digits, _ALLOWED):
        crop = np.min(rgb[776:786, left:right, :2], axis=2) > 196
        glyph = np.pad(crop, ((0,0),(0,8-(right-left)))).ravel()
        candidates = sorted((int(np.min(np.count_nonzero(rows != glyph, axis=1))), d)
                            for d, rows in glyphs.items())
        eligible = [c for c in candidates if c[1] in domain]
        if not eligible:
            return None
        error, digit = eligible[0]
        # Reject unsupported or substantially different typography. Narrow
        # field domains reflect the explicit 5-minute format, never wall time.
        if error > 8 or (candidates[0][1] not in domain and candidates[0][0] + 2 < error):
            return None
        if len(eligible) > 1 and eligible[1][0] - error < 3:
            return None
        result.append(digit)
    try:
        stamp = datetime.strptime("".join(result), "%Y%m%d%H%M%S").replace(tzinfo=THAI_TZ)
    except ValueError:
        return None
    return int(stamp.timestamp())

def pixel_point(station, lat, lon):
    # Station-centered, north-up local approximation, checked against real
    # independent shorelines. This supports coarse district-scale distances.
    return CENTER + np.array([(lon-station.lon) * 111.32 * math.cos(math.radians(station.lat)),
                              -(lat-station.lat) * 110.64]) / KM_PX

def _echo_mask(rgb):
    r, g, b = rgb.astype(np.int16).transpose(2,0,1)
    # Only saturated green/yellow/orange/red/magenta weather echoes. Coast,
    # blue river strokes and yellow-tinted administrative basemap are excluded.
    strong = ((g>=165)&(g>b+68)&((g>r+28)|((r>178)&(b<85)))) | \
             ((r>=178)&(r>g+65)&((b<85)|((b>=125)&(b>g+65))))
    y, x = np.ogrid[:SIZE[1], :SIZE[0]]
    strong &= ((x-CENTER[0])**2+(y-CENTER[1])**2 < 397**2)
    strong[:, :76] = False
    strong[674:, 765:] = False
    strong[770:, 817:] = False
    clean = cv2.morphologyEx(strong.astype(np.uint8), cv2.MORPH_CLOSE,
                             np.ones((3,3), dtype=np.uint8)).astype(bool)
    clean.setflags(write=False)
    return clean

def _expected_basemap(rgb, station):
    n = 0
    for x,y in station.sea:
        r,g,b = np.median(rgb[y-3:y+4, x-3:x+4, :], axis=(0,1))
        n += bool(r<95 and 42<g<125 and b>g+36 and b>r+55)
    return n >= 3

def _fetch(station):
    # Fixed official URLs only. No cookies, credentials, redirects, or GPS.
    with requests.get(station.url, timeout=(8,14), allow_redirects=False, stream=True) as r:
        if r.status_code != 200:
            raise ValueError("HTTP "+str(r.status_code))
        if r.headers.get("Content-Type","").split(";")[0].strip().lower() != "image/gif":
            raise ValueError("unexpected media type")
        body = bytearray()
        for chunk in r.iter_content(65536):
            body.extend(chunk)
            if len(body)>MAX_PAYLOAD:
                raise ValueError("station animation exceeds configured size")
    if body[:6] not in (b"GIF89a",b"GIF87a"):
        raise ValueError("invalid GIF")
    return bytes(body)

def _decode(body, station, thumbnail=None):
    with Image.open(io.BytesIO(body)) as im:
        if im.format != "GIF" or im.size != SIZE:
            raise ValueError("unexpected image geometry")
        frames,raster = [],[]
        # Bound frame traversal without Pillow scanning every frame of a hostile GIF.
        for i in range(MAX_FRAMES+1):
            try:
                im.seek(i)
            except EOFError:
                break
            if i==MAX_FRAMES:
                raise ValueError("too many scans")
            rgb = np.asarray(im.convert("RGB"))
            t = _scan_time(rgb, station)
            if t is None or not _expected_basemap(rgb,station):
                # Bad past frames cannot support motion; a bad latest frame
                # must not turn into a valid older scan or a quiet status.
                frames,raster = [],[]
                continue
            if frames and t-frames[-1][0] not in (300,600):
                frames,raster = [],[]
            frames.append((t,_echo_mask(rgb)))
            frames = frames[-5:]
            if thumbnail is not None:
                raster.append((t,rgb))
                raster=raster[-4:]
    if i<2 or not frames:
        raise ValueError("scan time unreadable or altered station geometry")
    if thumbnail is not None:
        for t,rgb in raster:
            try:
                thumbnail.append((t,radar_previews.make(Image.fromarray(rgb))))
            except (ValueError,OSError):
                continue
    return frames

def _snapshot(station):
    with _LOCKS[station.key]:
        at, previous, reason = _CACHE.get(station.key, (0,None,None))
        now = time.monotonic()
        if now<at:
            return previous, reason
        thumb=[]
        try:
            value = _decode(_fetch(station), station, thumb)
        except (OSError, ValueError, SyntaxError, RuntimeError, EOFError, HTTPException,
                Image.DecompressionBombError, cv2.error):
            # Keep last verified scans on a transient upstream error, but never
            # extend their actual expiration.
            _CACHE[station.key] = (now+110, previous, "source_unavailable")
            return previous, "source_unavailable"
        if previous and value[-1][0]<previous[-1][0]:
            value = previous
        elif thumb:
            t=value[-1][0]
            radar_previews.publish_series(station.key,t,t+MAX_AGE,thumb)
        _CACHE[station.key] = (now+270, value, None)
        return value, None

def _components(mask):
    count, labels, stats, centers = cv2.connectedComponentsWithStats(
        mask.astype(np.uint8), connectivity=8)
    groups = []
    for i in range(1,count):
        x,y,w,h,area = stats[i]
        if not 30<=area<=9000:
            continue
        yy,xx = np.where(labels[y:y+h,x:x+w]==i)
        groups.append((centers[i], int(area), np.column_stack((xx+x,yy+y))))
    return groups

def _track(cell, previous):
    center, size, pixels = cell
    candidates = []
    for c in previous:
        distance = np.linalg.norm(c[0]-center)*KM_PX
        if distance>7.5 or not 0.62<=c[1]/size<=1.60:
            continue
        offset = np.rint(center-c[0]).astype(int)
        older = set(map(tuple,c[2]+offset))
        newer = set(map(tuple,pixels))
        if len(older & newer)/len(older | newer)>=.38:
            candidates.append((distance,c))
    candidates.sort(key=lambda e:e[0])
    if not candidates or (len(candidates)>1 and candidates[1][0]-candidates[0][0]<3):
        return None
    return candidates[0][1]

def _direction(dx, dy):
    words=("เหนือ","ตะวันออกเฉียงเหนือ","ตะวันออก","ตะวันออกเฉียงใต้",
           "ใต้","ตะวันตกเฉียงใต้","ตะวันตก","ตะวันตกเฉียงเหนือ")
    return words[int((math.degrees(math.atan2(dx,-dy))+22.5)%360//45)]

def _approach(cell, earlier, oldest, target, nearest):
    a,b,c=oldest[0],earlier[0],cell[0]
    p,q=b-a,c-b
    dp,dq=float(np.linalg.norm(p)),float(np.linalg.norm(q))
    near_before,near_middle,distance=nearest(oldest),nearest(earlier),nearest(cell)
    trajectory=p+q
    unit=trajectory/max(1e-9,float(np.linalg.norm(trajectory)))
    toward=target-c
    ahead=float(np.dot(toward,unit))
    cross_km=float(np.linalg.norm(toward-ahead*unit))*KM_PX
    if (ahead>0 and cross_km<=6 and dp>3 and dq>3 and float(np.dot(p,q))/(dp*dq)>.65 and
        near_before>near_middle+1 and near_middle>distance+1 and
        near_before-distance>=4 and
        np.linalg.norm(a-target)-np.linalg.norm(c-target)>=4/KM_PX):
        return p*KM_PX/5, q*KM_PX/5
    return None


def _point_result(frames, station, point, now, reason=None):
    data = {"status":"unavailable","source":station.url,"frame_at":None,"expires_at":None}
    if not frames:
        return dict(data,reason=reason or "source_unavailable")
    end = frames[-1][0]
    data.update(frame_at=datetime.fromtimestamp(end,timezone.utc).isoformat(),
                expires_at=end+MAX_AGE,timestamp_kind="station_scan")
    if now>=end+MAX_AGE or end>now+45:
        return dict(data,reason="stale" if end<=now else "future_scan")
    if np.linalg.norm(point-CENTER)*KM_PX+RADIUS_KM>109:
        return dict(data,reason="out_of_area")
    # Retain enough margin for matching the same echo in preceding scans.
    x,y=np.rint(point).astype(int)
    pad=math.ceil((RADIUS_KM+16)/KM_PX)
    x0,y0=max(76,x-pad),max(0,y-pad)
    x1,y1=min(SIZE[0],x+pad+1),min(SIZE[1],y+pad+1)
    box=np.s_[y0:y1,x0:x1]
    if not (76<=x-100 and x+100<SIZE[0] and y-100>=0 and y+100< SIZE[1]):
        return dict(data,reason="out_of_area")
    if x+100>=765 and y+100>=674:
        return dict(data,reason="out_of_area")
    data["radius_km"]=RADIUS_KM
    target=point-[x0,y0]
    latest=frames[-1][1]
    # An entirely blank station product can indicate outage as well as quiet.
    if not latest.any():
        return dict(data,reason="empty_frame")
    groups=_components(latest[box])
    nearest=lambda c: float(np.min(np.linalg.norm(c[2]-target,axis=1))*KM_PX)
    nearby=sorted((c for c in groups if nearest(c)<=RADIUS_KM),key=nearest)
    if not nearby:
        return dict(data,status="no_clear_echo")
    if nearest(nearby[0])<=PIN_KM:
        return dict(data,status="near_pin",near_km=PIN_KM)

    def describe(cell, status):
        dx,dy=cell[0]-target
        bracket=5*math.floor(nearest(cell)/5)
        return dict(data,status=status,direction=_direction(dx,dy),
                    distance_low=max(PIN_KM,bracket-5),distance_high=bracket+10)

    fallback=describe(nearby[0],"echo_nearby")
    recent=frames[-3:]
    if len(recent)<3 or any(b[0]-a[0]!=300 for a,b in zip(recent,recent[1:])):
        return fallback
    masks=tuple(frame[box] for _,frame in recent)
    old_groups,middle_groups=(_components(mask) for mask in masks[:2])
    match=None
    for cell in nearby[:8]:
        earlier=_track(cell,middle_groups)
        oldest=_track(earlier,old_groups) if earlier is not None else None
        if oldest is None or _track(earlier,groups) is not cell or _track(oldest,middle_groups) is not earlier:
            continue
        velocity=_approach(cell,earlier,oldest,target,nearest)
        if velocity is None:
            continue
        if match is not None:
            return describe(match[0],"approaching")
        match=cell,earlier,oldest,velocity
    if match is None:
        return fallback

    cell,earlier,oldest,(u,v)=match
    result=describe(cell,"approaching")
    # Additional unexamined echoes could also cross the pin.
    if len(nearby)>8:
        return result
    parameters=dict(cadence_minutes=5,spatial_error_km=4,max_age_minutes=8,rounding_minutes=5)
    timing=arrival_window(end,now,(cell[2]-target)*KM_PX,u,v,**parameters)
    if timing is None:
        return result
    result["arrival"]=timing
    full_crop=(x0,y0,x1,y1)==(x-pad,y-pad,x+pad+1,y+pad+1)
    full_scan=all(np.linalg.norm(np.array([a,b])-CENTER)<394
                  for a in (x0,x1-1) for b in (y0,y1-1))
    no_overlays=x0>=78 and (x1<=763 or y1<=672)
    if full_crop and full_scan and no_overlays:
        clearing=departure_window(end,now,(oldest,earlier,cell),masks,target,KM_PX,
                                  u,v,arrival=timing,**parameters)
        if clearing is not None:
            result["departure"]=clearing
    return result

def statuses(lat, lon, now=None):
    """Current independently verified station statuses; now is unix seconds."""
    try:
        lat,lon=float(lat),float(lon)
        now=time.time() if now is None else (now.timestamp() if isinstance(now,datetime) else float(now))
        sane = -90<=lat<=90 and -180<=lon<=180 and math.isfinite(now)
    except (TypeError, ValueError, OverflowError, OSError):
        sane = False
    if not sane:
        return {s.key: dict(status="unavailable",reason="invalid_point",source=s.url,
                            frame_at=None,expires_at=None) for s in STATIONS}
    with ThreadPoolExecutor(max_workers=2) as work:
        snapshots=list(work.map(_snapshot,STATIONS))
    return {s.key:_point_result(fr,s,pixel_point(s,lat,lon),now,why)
            for s,(fr,why) in zip(STATIONS,snapshots)}

