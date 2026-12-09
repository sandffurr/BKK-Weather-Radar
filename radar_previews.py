"""Bounded in-memory thumbnails of the exact input used for each radar result."""
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import io
import math
import re
import threading
import time

from PIL import Image

SOURCES = frozenset({"tmd_composite","nong_khaem","nong_chok","rainviewer"})
_LOCK = threading.Lock()
_FRAMES = {s:OrderedDict() for s in SOURCES}
_SERIES = {s:OrderedDict() for s in SOURCES}
_LIMIT=4

TOKEN_RE = re.compile(r"[0-9a-f]{16}")


@dataclass(frozen=True)
class Thumb:
    key: str
    bounds: tuple
    body: bytes
    until: float


def make(image, bounds=None):
    """Encode a presentation crop of the original raster, without new inference."""
    box = bounds if bounds is not None else (0,0,image.width,image.height)
    x0,y0,x1,y1=box
    if not (0<=x0<x1<=image.width and 0<=y0<y1<=image.height):
        raise ValueError("Invalid radar preview crop")
    view=image.crop(box)
    if "A" in view.getbands() or "transparency" in view.info:
        view=view.convert("RGBA")
        base=Image.new("RGB",view.size,(21,39,61))
        base.paste(view,mask=view.getchannel("A"))
        view=base
    else:
        view=view.convert("RGB")
    view.thumbnail((680,545),Image.Resampling.LANCZOS)
    buffer=io.BytesIO()
    view.save(buffer,"JPEG",quality=84,optimize=True)
    return box,buffer.getvalue()


def publish(source, stamp, until, holder):
    publish_series(source,stamp,until,[(stamp,holder)])


def publish_series(source, stamp, until, candidates):
    """Keep the last few verified observation times, anchored to a current frame."""
    if source not in SOURCES:
        return
    stamp=int(stamp)
    valid={}
    for when,holder in sorted(candidates,key=lambda f:f[0]):
        if holder is None or when>stamp:
            continue
        bounds,body=holder
        if not 0<len(body)<=400_000:
            continue
        mark=int(when)
        key=hashlib.sha256(str(mark).encode()+b"\0"+body).hexdigest()[:16]
        valid[mark]=Thumb(key,bounds,body,until)
    if stamp not in valid:
        return
    current=valid[stamp]
    # The pin is projected into the same crop in every frame. Time, not content
    # similarity or GIF playback milliseconds, identifies each observation.
    keep={t:f for t,f in list(valid.items())[-_LIMIT:] if f.bounds==current.bounds}
    with _LOCK:
        frames,series=_FRAMES[source],_SERIES[source]
        for t,photo in keep.items():
            frames[t]=photo
            frames.move_to_end(t)
        series[stamp]=tuple(keep)
        series.move_to_end(stamp)
        while len(series)>2:
            series.popitem(last=False)
        while len(frames)>2*_LIMIT:
            frames.popitem(last=False)


def public(source, frame_at, point, now):
    if source not in SOURCES or not frame_at:
        return None
    try:
        t=int(datetime.fromisoformat(frame_at).timestamp())
    except (TypeError,ValueError,OSError,OverflowError):
        return None
    with _LOCK:
        frames=_FRAMES[source]
        image=frames.get(t)
        if not image or image.until<=now:
            return None
        history=[]
        for at in _SERIES[source].get(t,()):
            f=frames.get(at)
            if f and f.until>now and f.bounds==image.bounds:
                history.append({"frame_at":datetime.fromtimestamp(at,timezone.utc).isoformat(),
                                "path":f"/api/radar-preview/{source}/{f.key}.jpg"})
    result={"path":f"/api/radar-preview/{source}/{image.key}.jpg"}
    if len(history)>=2 and history[-1]["path"]==result["path"]:
        result["history"]=history
    x,y=point
    x0,y0,x1,y1=image.bounds
    if math.isfinite(x) and math.isfinite(y) and x0<=x<x1 and y0<=y<y1:
        result["pin"]=[round(float((x-x0)*100/(x1-x0)),2),round(float((y-y0)*100/(y1-y0)),2)]
    return result


def fetch(source,key,now=None):
    if source not in SOURCES or not TOKEN_RE.fullmatch(key):
        return None
    now=time.time() if now is None else now
    with _LOCK:
        return next((v for v in _FRAMES[source].values() if v.key==key and now<v.until),None)
