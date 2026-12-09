import os, time, sqlite3, math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from datetime import datetime, timedelta
import cv2
import numpy as np
import requests
import radar_engine as r

DB=Path(os.getenv('DATA_DIR','data'))/'advanced.sqlite3'
def db():
    DB.parent.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(DB,timeout=15)
    c.execute('CREATE TABLE IF NOT EXISTS forecasts (valid TEXT PRIMARY KEY, predicted REAL, actual REAL)')
    return c

def motion(a,b):
    # phase correlation of changing image content; not a calibrated precipitation field
    def mask(im):
        hsv=cv2.cvtColor(im,cv2.COLOR_BGR2HSV)
        return cv2.inRange(hsv,np.array([0,100,90]),np.array([95,255,255])).astype('float32')/255
    x,y=mask(a),mask(b)
    if x.shape!=y.shape or min(x.shape)<32: raise ValueError('shape')
    if min(x.sum(),y.sum())<100: raise ValueError('insufficient signal')
    window=cv2.createHanningWindow((x.shape[1],x.shape[0]),cv2.CV_32F)
    (dx,dy),score=cv2.phaseCorrelate(x,y,window)
    if not all(map(math.isfinite,[dx,dy,score])) or score<.25 or math.hypot(dx,dy)>min(x.shape)/4: raise ValueError('weak motion')
    return dx,dy,score

def nowcast():
    files=sorted(Path(r.RADAR_HISTORY_DIR).glob('radar_*.jpg'))
    base={'status':'unavailable','reason':'ต้องมีภาพต่างกันอย่างน้อย 2 ภาพและเวลารับภาพเหมาะสม','calibrated':False}
    if len(files)<2:return base
    try:
        a,b=files[-2:]; t1,t2=[datetime.strptime(p.stem,'radar_%Y%m%d_%H%M%S').replace(tzinfo=r.BKK_TZ) for p in (a,b)]
        dt=(t2-t1).total_seconds()/60
        if not 2<=dt<=20 or not 0<=(datetime.now(r.BKK_TZ)-t2).total_seconds()<1200:return base
        x,y=cv2.imread(str(a)),cv2.imread(str(b))
        if x is None or y is None or x.shape!=y.shape or x.shape[0]*x.shape[1]>4_200_000 or np.array_equal(x,y):return base
        dx,dy,s=motion(x,y)
        return dict(status='experimental',calibrated=False,dx_px_per_min=round(dx/dt,2),dy_px_per_min=round(dy/dt,2),correlation=round(s,2),received_at=t2.isoformat(),projections=[dict(minutes=m,dx=round(dx*m/dt,1),dy=round(dy*m/dt,1)) for m in (15,30,60,120)],reason='การเลื่อนของสีในภาพเท่านั้น ไม่ใช่ทิศทางฝนที่ยืนยันแล้ว ไม่สามารถคำนวณ ETA หรือระยะทางจริง')
    except Exception:return base

_cache={}
def models(lat,lon):
    key=(round(lat,2),round(lon,2)); old=_cache.get(key)
    if old and time.time()-old[0] < (60 if any(not item["hours"] for item in old[1]) else 900):
        return old[1]
    def load(model):
        try:
            res=requests.get(r.OPEN_METEO_URL,params=dict(latitude=lat,longitude=lon,models=model,hourly='temperature_2m,precipitation',timezone='Asia/Bangkok',forecast_days=2),timeout=8)
            res.raise_for_status()
            h=res.json()['hourly']
            now=datetime.now(r.BKK_TZ).strftime('%Y-%m-%dT%H:%M')
            rows=[dict(time=t,temp=h['temperature_2m'][i],rain=h['precipitation'][i]) for i,t in enumerate(h['time']) if t>now][:12]
            return dict(model=model,hours=rows)
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError):
            return dict(model=model,hours=[],error='unavailable')
    with ThreadPoolExecutor(max_workers=3) as pool:
        out=list(pool.map(load,('ecmwf_ifs025','gfs_seamless','icon_seamless')))
    if len(_cache)>128:_cache.clear()
    _cache[key]=(time.time(),out);return out

def record(w):
    if not w.get('ok') or w.get('stale'):return
    # Archive next-hour temperature forecast; compare to later model analysis, not station observations.
    with db() as c:
        for h in w.get('hourly',[]):
            if h['time']>w['observed_at'] and h.get('temperature_2m') is not None:
                c.execute('INSERT OR IGNORE INTO forecasts(valid,predicted) VALUES(?,?)',(h['time'],h['temperature_2m']));break
        if w.get('temperature_c') is not None and w['observed_at'].endswith(':00'):
            c.execute('UPDATE forecasts SET actual=? WHERE valid=? AND actual IS NULL',(w['temperature_c'],w['observed_at']))

def verification():
    with db() as c: n,mae=c.execute('SELECT COUNT(actual),AVG(ABS(actual-predicted)) FROM forecasts WHERE actual IS NOT NULL').fetchone()
    return dict(samples=n,mae_c=mae,reference='Open-Meteo model analysis; not station observations')
