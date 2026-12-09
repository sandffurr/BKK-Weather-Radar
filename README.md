# Map Info Weather Pro
Python 3.10+; run from this directory.

pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8000

Render start: uvicorn main:app --host 0.0.0.0 --port $PORT (one worker).
Set RADAR_UPLOAD_TOKEN to a strong random value on both server and sync client. Set LINE_CHANNEL_SECRET, LINE_CHANNEL_ACCESS_TOKEN, LINE_NOTIFY_USER_ID as needed. RENDER_UPLOAD_URL points to your upload endpoint. Run python sync_radar.py on a machine that can access BKK radar if hosting access fails. Do not enable SYNC_LINE_ALERTS unless you want separate experimental image-based alerts.

Move existing subscriber JSON from static/line_subscribers.json to data/line_subscribers.json and remove public copy. Use persistent storage for data and radar history if required. Forecast uses Open-Meteo model data, not local observations. Radar timestamps are receipt times, not verified scan times. No calibrated radar motion or ETA prediction. Live upstream/LINE/Render integration not tested. Use noncommercially subject to source terms.
