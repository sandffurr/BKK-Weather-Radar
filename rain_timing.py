"""Approximate rainfall windows from model guidance, not observations."""
from math import isfinite, ceil
from threading import Lock
from time import monotonic
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import logging

import requests

from line_weather import BANGKOK, local_datetime

URL = "https://api.open-meteo.com/v1/forecast"
SOURCE = "Open-Meteo"
STEP = timedelta(minutes=15)
MARGIN = timedelta(minutes=15)
CACHE_TTL = 150
WET_MM = 0.1
_CACHE = {}
_LOCK = Lock()

_PROVIDER_LOCK = Lock()
_PROVIDER_RETRY_AT = 0.0
_LOG = logging.getLogger("uvicorn.error")


class ProviderThrottled(RuntimeError):
    pass


def provider_reason(exc):
    if isinstance(exc, ProviderThrottled):
        return "provider_rate_limited"
    if isinstance(exc, requests.HTTPError):
        status = exc.response.status_code if exc.response is not None else None
        if status == 429:
            return "provider_rate_limited"
        if status in (401, 403):
            return "provider_denied"
        return "provider_unavailable"
    if isinstance(exc, requests.Timeout):
        return "provider_timeout"
    if isinstance(exc, requests.exceptions.JSONDecodeError):
        return "invalid_provider_data"
    if isinstance(exc, requests.RequestException):
        return "provider_unavailable"
    return "invalid_provider_data"


def _retry_after(value):
    if not value:
        return 60.0
    try:
        delay = float(value)
        if isfinite(delay) and delay >= 0:
            return max(1.0, delay)
    except (TypeError, ValueError):
        pass
    try:
        retry = parsedate_to_datetime(value)
        if retry.tzinfo is None:
            retry = retry.replace(tzinfo=timezone.utc)
        return max(1.0, (retry-datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return 60.0


def forecast_json(url, params, timeout):
    """Share a conservative throttle across the two Open-Meteo forecasts.

    A fast transient failure is retried once if the original time budget allows.
    A refusal or rate limit is never retried here. Never log user coordinates.
    """
    global _PROVIDER_RETRY_AT
    deadline = monotonic() + timeout
    for attempt in range(2):
        with _PROVIDER_LOCK:
            if monotonic() < _PROVIDER_RETRY_AT:
                raise ProviderThrottled()
        remaining = deadline - monotonic()
        remaining = max(.1, remaining)
        connect = min(2.5, remaining/2)
        try:
            res = requests.get(url, params=params, timeout=(connect, remaining-connect))
            res.raise_for_status()
        except requests.RequestException as exc:
            status = exc.response.status_code if isinstance(exc,requests.HTTPError) and exc.response is not None else None
            if status == 429:
                delay = _retry_after(exc.response.headers.get("Retry-After"))
                with _PROVIDER_LOCK:
                    _PROVIDER_RETRY_AT = max(_PROVIDER_RETRY_AT,monotonic()+delay)
            transient = isinstance(exc,(requests.ConnectionError,requests.Timeout)) or status in (500,502,503,504)
            directed_pause = status is not None and exc.response.headers.get("Retry-After")
            if not (attempt == 0 and transient and not directed_pause and deadline-monotonic() >= 2.5):
                raise
        else:
            return res.json()


def key(lat, lon):
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and isfinite(x) for x in (lat, lon)):
        raise ValueError("invalid coordinates")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("invalid coordinates")
    return round(lat, 3), round(lon, 3)


def row_time(s):
    return local_datetime(s)


def output_window(begin, end):
    return {"from":begin.isoformat(), "to":end.isoformat()}


def estimate(series, now):
    base = {"source":SOURCE, "step_minutes":15, "estimated":True, "status":"unavailable",
            "checked_at":now.isoformat(), "start":None, "stop":None, "horizon":None,
            "peak_mm":None, "estimated_total_mm":None, "wet_slot":None}
    times, amounts = series.get("time"), series.get("precipitation")
    if not isinstance(times,list) or not isinstance(amounts,list) or len(times)!=len(amounts):
        return base
    rows=[]
    for t,v in zip(times,amounts):
        t=row_time(t)
        if t is None:
            return base
        if t<=now:
            continue
        if (not isinstance(v,(int,float)) or isinstance(v,bool) or not isfinite(v) or v<0
                or (rows and t-rows[-1][0]!=STEP)):
            break
        rows.append((t,float(v)))
    if len(rows)<3 or rows[0][0] > now + STEP:
        return base
    base["horizon"]=rows[-1][0].isoformat()
    first=next((i for i,(_,v) in enumerate(rows) if v>=WET_MM),None)
    if first is None:
        return dict(base,status="no_rain_in_window")
    wet_end=rows[first][0]
    wet_start=wet_end-STEP
    start_window=output_window(wet_start-MARGIN,wet_end+MARGIN)
    dry=0
    total=0.0
    peak=0.0
    first_dry=None
    for end,amount in rows[first:]:
        if amount>=WET_MM:
            dry=0
            peak=max(amount,peak)
            total+=amount
        else:
            if not dry:
                first_dry=end
            dry+=1
            if dry==2:
                break
    stop_window=output_window(max(wet_start,first_dry-STEP-MARGIN),first_dry+MARGIN) if dry>=2 else None
    return dict(base, status="rain_window", start=start_window, stop=stop_window,
                wet_slot=wet_end.isoformat(), peak_mm=round(peak,2), estimated_total_mm=round(total,2))


def fetch(lat, lon, now=None):
    coords=key(lat,lon)
    now=now or datetime.now(BANGKOK)
    clock=monotonic()
    with _LOCK:
        entry=_CACHE.get(coords)
    if entry and clock-entry[0]<CACHE_TTL:
        return estimate(entry[1],now)
    try:
        data=forecast_json(URL,{
            "latitude":coords[0], "longitude":coords[1], "timezone":"Asia/Bangkok",
            "minutely_15":"precipitation", "past_minutely_15":1, "forecast_minutely_15":13,
        },timeout=9)
        series=data["minutely_15"]
        if not isinstance(series,dict) or data.get("minutely_15_units",{}).get("precipitation")!="mm":
            return dict(estimate({},now),reason="invalid_provider_data")
    except (ProviderThrottled,requests.RequestException,ValueError,TypeError,KeyError,AttributeError) as exc:
        reason=provider_reason(exc)
        if not isinstance(exc,ProviderThrottled):
            _LOG.info("Open-Meteo rain timing unavailable: %s",reason)
        return dict(estimate({},now),reason=reason)
    result=estimate(series,now)
    if result["status"]=="unavailable":
        result["reason"]="forecast_gap"
    if result["status"]!="unavailable":
        with _LOCK:
            if len(_CACHE)>=256:
                del _CACHE[next(iter(_CACHE))]
            _CACHE[coords]=(clock,series)
    return result


def countdown(window, now):
    if not window:
        return "ยังประเมินไม่ได้"
    start=row_time(window["from"])
    end=row_time(window["to"])
    if not start or not end or end<=now:
        return "เลยช่วงคาดการณ์แล้ว"
    lo=max(0,ceil((start-now).total_seconds()/60))
    hi=max(1,ceil((end-now).total_seconds()/60))
    prefix=f"อีกประมาณ {lo}–{hi} นาที" if lo else f"ช่วงนี้ถึงอีกประมาณ {hi} นาที"
    return f"{prefix} ({start:%H:%M}–{end:%H:%M} น.)"


def format_line(data, now):
    if data["status"]=="no_rain_in_window":
        limit=row_time(data["horizon"])
        text=f"แบบจำลองยังไม่พบช่วงฝนถึง {limit:%H:%M} น."
    elif data["status"]=="rain_window":
        text=f"ฝนอาจเริ่ม: {countdown(data['start'],now)}\nฝนอาจหยุด: {countdown(data['stop'],now)}"
    else:
        text="ยังไม่มีข้อมูลพอให้ประเมินเวลาฝนเริ่มหรือหยุด"
    return text+f"\nคำนวณ {now:%H:%M} น. ตามเวลาไทย • Open-Meteo แบบจำลอง ไม่ใช่การยืนยันจากเรดาร์"
