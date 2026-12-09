# Map Info Weather Pro
Python 3.10+; run from this directory.

pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8000

Render start: uvicorn main:app --host 0.0.0.0 --port $PORT (one worker).
Set RADAR_UPLOAD_TOKEN to a strong random value on both server and sync client. Set LINE_CHANNEL_SECRET, LINE_CHANNEL_ACCESS_TOKEN, LINE_NOTIFY_USER_ID as needed. RENDER_UPLOAD_URL points to your upload endpoint. Run python sync_radar.py on a machine that can access BKK radar if hosting access fails. Do not enable SYNC_LINE_ALERTS unless you want separate experimental image-based alerts.

Move existing subscriber JSON from static/line_subscribers.json to data/line_subscribers.json and remove public copy. Use persistent storage for data and radar history if required. Forecast uses Open-Meteo model data, not local observations. Radar timestamps are receipt times, not verified scan times. No calibrated radar motion or ETA prediction. Live upstream/LINE/Render integration not tested. Use noncommercially subject to source terms.

## V3
- Leaflet / OpenStreetMap selectable forecast location; no radar overlay without verified calibration.
- Experimental image phase correlation (not optical flow, no geographic ETA); 15–120 minute pixel projections in API only. Reception times are not scan times.
- Three independent model requests via Open-Meteo; availability varies by location and provider.
- SQLite stores only the V3 model verification data. Use persistent disk and DATA_DIR pointing to it on Render, one worker. Protect database. Verification compares model temperature forecasts to later model analysis, not observed station truth.
- Live provider access, LINE and browser integration require deployment testing. Do not use as official emergency warning.
- Existing LINE configuration and subscriber behavior are preserved on this web release. Location-based LINE enrollment is not enabled.

## Rain timing by position
The site lets the visitor choose GPS or a map point, then displays relative
start and stop windows. Times are estimates, not observed rainfall or official
warnings. In Bangkok, Open-Meteo's 15-minute values may come from interpolated
hourly model data, so the UI displays broad ranges and does not claim minute
precision. If there is no usable signal or no end in the forecast, an unknown
state is shown rather than a made-up countdown.

LINE notifications are unchanged.
