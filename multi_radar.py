"""Compare nearby radar echoes without treating related feeds as independent."""
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime
import math
import threading
import time

import point_radar
import radar_previews
import tmd_composite_radar
import tmd_station_radar

SOURCE_IDS = ("tmd_composite", "nong_khaem", "nong_chok", "rainviewer")
FRESH = {"near_pin", "echo_nearby", "approaching", "no_clear_echo"}
POSITIVE = {"near_pin", "echo_nearby", "approaching"}
DIRECTIONS = {"เหนือ","ตะวันออกเฉียงเหนือ","ตะวันออก","ตะวันออกเฉียงใต้",
              "ใต้","ตะวันตกเฉียงใต้","ตะวันตก","ตะวันตกเฉียงเหนือ"}
_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="radar-source")
_SLOT = threading.BoundedSemaphore(6)


def unavailable(reason):
    return {"status": "unavailable", "reason": reason}


def safe_feed(run, lat, lon, now):
    try:
        return run(lat, lon, now=now)
    except Exception:
        # Bad responses from one public feed must not suppress others.
        return unavailable("feed")


def _submit(run, lat, lon, now):
    if not _SLOT.acquire(blocking=False):
        return None
    try:
        future = _POOL.submit(safe_feed, run, lat, lon, now)
    except Exception:
        _SLOT.release()
        return None
    future.add_done_callback(lambda _: _SLOT.release())
    return future


def _finite(value, low, high):
    return isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value) and low<=value<=high


def checked(feed, now):
    """Whitelist JSON fields and reject unverified, expired or future frames."""
    if not isinstance(feed,dict):
        return unavailable("feed")
    status = feed.get("status")
    raw = feed.get("frame_at")
    stamp = None
    epoch = None
    if isinstance(raw,str) and len(raw)<50:
        try:
            dt = datetime.fromisoformat(raw)
            if dt.tzinfo is not None:
                stamp,epoch = dt.isoformat(),dt.timestamp()
        except (ValueError,OverflowError,OSError):
            pass
    if not isinstance(status,str) or status not in FRESH:
        reason = feed.get("reason")
        reasons={"feed","stale","coverage","out_of_area","empty_frame","timestamps","layout","no_data","timeout"}
        return dict(unavailable(reason if isinstance(reason,str) and reason in reasons else "feed"),
                    **({"frame_at":stamp} if stamp and epoch <= now+120 else {}))
    expires = feed.get("expires_at")
    if not stamp or not _finite(expires,epoch,epoch+1800) or epoch>now+120:
        return unavailable("timestamps")
    if now>expires:
        return dict(unavailable("stale"),frame_at=stamp)
    out = {"status": status,"frame_at":stamp,"expires_at":expires}
    if status=="near_pin":
        radius=feed.get("near_km")
        out["near_km"]=round(radius,1) if _finite(radius,1,15) else 5
    elif status in {"echo_nearby","approaching"}:
        direction, lo, hi = (feed.get(k) for k in ("direction","distance_low","distance_high"))
        if isinstance(direction,str) and direction in DIRECTIONS:
            out["direction"]=direction
        if _finite(lo,0,60) and _finite(hi,lo,70):
            out.update(distance_low=round(lo,1),distance_high=round(hi,1))
    elif status=="no_clear_echo":
        radius=feed.get("radius_km")
        out["radius_km"]=round(radius,1) if _finite(radius,5,50) else 30
    for label in ("arrival","departure"):
        interval=feed.get(label)
        if status not in ({"approaching"} if label=="arrival" else {"approaching","near_pin"}) or not isinstance(interval,dict):
            continue
        try:
            start,end=[datetime.fromisoformat(interval[k]) for k in ("from","to")]
            if start.tzinfo and end.tzinfo and epoch-120<=start.timestamp()<end.timestamp() and (
                now<end.timestamp()<=now+2700 and (end-start).total_seconds()>=600):
                if label=="departure" and status=="approaching":
                    previous=out.get("arrival")
                    if not previous or datetime.fromisoformat(previous["to"])>start:
                        continue
                out[label]={"from":start.isoformat(),"to":end.isoformat()}
        except (ValueError,OverflowError,TypeError,KeyError,OSError):
            pass
    return out


def summarize(rows):
    observed = [key for key in SOURCE_IDS if rows[key]["status"] in FRESH]
    wet = [key for key in observed if rows[key]["status"] in POSITIVE]
    dry = [key for key in observed if rows[key]["status"] == "no_clear_echo"]
    near = [key for key in wet if rows[key]["status"] == "near_pin"]
    approaching = [key for key in wet if rows[key]["status"] == "approaching"]
    if not observed:
        status = "insufficient"
    elif wet and dry:
        status = "varies"
    elif near:
        status = "near_pin"
    elif approaching:
        status = "approaching"
    elif wet:
        status = "echo_nearby"
    else:
        status = "no_clear_echo"
    return {"status":status, "available":len(observed), "echo_sources":wet,
            "near_sources":near, "approach_sources":approaching}


def compare(lat, lon, now=None, deadline_seconds=14):
    now = time.time() if now is None else now
    calls = {
        "tmd_composite": tmd_composite_radar.status,
        "stations": tmd_station_radar.statuses,
        "rainviewer": point_radar.status,
    }
    jobs = {k:_submit(run,lat,lon,now) for k,run in calls.items()}
    fs = [f for f in jobs.values() if f is not None]
    if fs:
        wait(fs,timeout=deadline_seconds)
    values = {}
    for key, job in jobs.items():
        if job is None or not job.done():
            values[key] = unavailable("timeout")
        elif job.cancelled():
            values[key] = unavailable("timeout")
        else:
            values[key] = job.result()
    station = values["stations"]
    station = station if isinstance(station,dict) else {}
    raw = {"tmd_composite":values["tmd_composite"],"rainviewer":values["rainviewer"]}
    raw.update({k:station.get(k,unavailable(station.get("reason","feed"))) for k in ("nong_khaem","nong_chok")})
    rows = {key:checked(raw.get(key), now) for key in SOURCE_IDS}
    project = {"tmd_composite":tmd_composite_radar.pixel_point,
               "rainviewer":point_radar.pixel_point,
               **{s.key: (lambda la,lo,station=s:tmd_station_radar.pixel_point(station,la,lo))
                  for s in tmd_station_radar.STATIONS}}
    for key,row in rows.items():
        if key=="rainviewer":
            # Mosaic generation times are not individual station scan times.
            row.pop("arrival",None)
            row.pop("departure",None)
        if row["status"] in FRESH:
            preview=radar_previews.public(key,row.get("frame_at"),project[key](lat,lon),now)
            if preview is not None:
                row["preview"]=preview
    result = summarize(rows)
    return {"summary":result,"sources":rows,"radargis":"not_available"}
