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
- Existing LINE target configuration is retained; new subscribers opt in with an explicit command. Location-based LINE enrollment is not enabled.

## LINE notification update
The scheduled check uses fresh Bangkok Open-Meteo model data, retains the existing
2 mm threshold per reported model interval, and keeps radar status separate.
One push per recipient per wet spell; the spell rearms after at least 20 minutes
of recent below-threshold samples. Stale/unavailable data cannot trigger a push.
LINE retry keys deduplicate uncertain retries of the same notification.

In the official LINE account's direct chat, send `ฝน`, `สถานะ`,
`เปิดแจ้งเตือน`, or `ปิดแจ้งเตือน`. Other messages no longer auto-subscribe,
and unfollow/leave opts out. Existing target configuration is retained.
Set LINE_STATE_DIR to a persistent, private mounted directory if available to
retain preferences and alert state across deploys/restarts. Render free service
storage is ephemeral, so preferences and cooldowns cannot be guaranteed across
restarts on that plan. The free service can also sleep when idle.

For local LINE regression tests: install `httpx` alongside the app requirements and run
`python -m unittest discover -s tests -v`. Tests mock LINE and send no real messages.

## Rain timing by position
The site lets the visitor choose GPS or a map point, then displays relative
start and stop windows. Times are estimates, not observed rainfall or official
warnings. In Bangkok, Open-Meteo's 15-minute values may come from interpolated
hourly model data, so the UI displays broad ranges and does not claim minute
precision. If there is no usable signal or no end in the forecast, an unknown
state is shown rather than a made-up countdown.

LINE location alerts require an explicit command followed by a location pin in
a private conversation. Coordinates are rounded to 3 decimals, not echoed in
messages, not put in the browser's weather request URL, and never tracked in
the background. The selected coordinates are sent to Open-Meteo for forecast
requests. Opting out removes the stored pin without affecting other recipients.
The OpenWeather radar map and separate One Call minute forecasts were not
enabled here. Bangkok tile access requires a valid API key; no plan changes.

On LINE for iOS or Android, the private opt-in prompt includes a location picker.
The manual location attachment is a fallback when the button is unavailable.

## Official radar image fallback
When no recent authorized BMA upload is available, the web view displays the
Nong Khaem station JPEG that TMD republishes:
https://weather.tmd.go.th/bma_nkm.php. Treat it as a display-only image, credit
both agencies, and read the original scan time printed in the image. It is not
written to the app's primary radar history or used for nowcasting or LINE
decisions. Use this public data noncommercially under source terms.
BMA server-side access was challenged, so BMA_DIRECT_ENABLED defaults to off;
toggle it only if BMA confirms a permitted direct access method. Authenticated
uploads from an authorized source continue to take priority while recent.

### เรดาร์ตามหมุด (ทดลอง, เฉพาะเว็บ)

การ์ด “กลุ่มฝนใกล้พิกัดจากเรดาร์” ใช้ภาพย้อนหลังที่มีพิกัดจาก
[RainViewer](https://www.rainviewer.com/api/weather-maps-api.html)
แยกจากภาพหนองแขมและช่วงเวลาฝนที่พยากรณ์โดย Open-Meteo
ตรวจหากลุ่มสัญญาณรอบหมุด และแสดงแนวโน้มเข้าหาหมุดเมื่อภาพล่าสุดสามภาพสอดคล้องกัน
เวลาของ RainViewer เป็นเวลาสร้างภาพรวม ไม่ใช่เวลาตรวจจากสถานี จึงไม่มีตัวนับถอยหลังเวลาฝนเข้าหรือหยุดจากภาพ
และไม่ใช้ผลนี้ส่งข้อความ LINE หรือยืนยันว่าฝนตกที่พื้น

เซิร์ฟเวอร์ขอเฉพาะชิ้นภาพคงที่ที่ครอบคลุมกรุงเทพฯ และแคชภาพไม่กี่ชุดในหน่วยความจำ
ไม่ส่งหมุดของผู้ใช้ให้ RainViewer และไม่เก็บคลังภาพหรือประวัติหมุดสำหรับการ์ดนี้
ระบบจะไม่แสดงแนวโน้มจากภาพหมดอายุหรือพื้นที่ที่ไม่มีสัญญาณครอบคลุม
การใช้แผนที่ RainViewer เป็นการใช้เพื่อการศึกษา/ชุมชนขนาดเล็กตามเงื่อนไขของผู้ให้บริการ

### การเปรียบเทียบเรดาร์หลายแหล่ง

การ์ดตามหมุดแสดงเรดาร์รวมกรมอุตุฯ ภาพย้อนหลังสถานีหนองแขมและหนองจอก
(เผยแพร่ผ่านกรมอุตุฯ) และ RainViewer แยกตามเวลาในแต่ละแหล่ง
ภาพรวมของกรมอุตุฯ ใช้ขอบเขตแผนที่ที่ผู้ให้ข้อมูลเผยแพร่ ส่วนภาพรายสถานีใช้การสอบเทียบ
กับสถานีและแนวชายฝั่ง จึงเหมาะกับระยะคร่าว ๆ ระดับย่าน ไม่ใช่พิกัดฝนที่แม่นระดับบ้าน
ข้อมูลหมดอายุ ตอบช้า หรือไม่ครอบคลุมหมุดจะไม่ถูกนับในสรุป
เมื่อแหล่งให้ผลต่างกัน ระบบแสดงความต่าง ไม่เฉลี่ยผลหรือฟันธง
แหล่งต่าง ๆ อาจเป็นข้อมูลจากเรดาร์ชุดเดียวกัน จึงไม่ใช่การยืนยันอิสระจากหลายสถานี
ยังไม่นำ RadarGIS ที่ดึงภาพเพื่อวิเคราะห์ไม่ได้มาใช้
ไม่ใช้ผลนี้แทนตัวนับฝน Open-Meteo หรือการแจ้งเตือน LINE

ภาพตัวอย่างในแต่ละแหล่งสร้างจากเฟรมเดียวกับผลวิเคราะห์และหมดอายุพร้อมกัน
ภาพเรดาร์รวมกับ RainViewer ตัดเฉพาะบริเวณกรุงเทพฯ และรอบ ๆ
หมุดบนภาพเป็นตำแหน่งโดยประมาณ ภาพจากหมุดเดิมไม่แสดงค้างเมื่อเปลี่ยนพิกัด
การแสดงภาพไม่เพิ่มการดึงไฟล์ต้นทางหรือเก็บคลังภาพถาวร

การ์ดเรดาร์เล่นย้อนหลังจากเฟรมที่ตรวจเวลาแล้วสูงสุดสี่เฟรมต่อแหล่ง
มีปุ่มหยุด/เล่นรวม และเคารพการตั้งค่าลดการเคลื่อนไหวของอุปกรณ์
เวลาของเฟรมที่กำลังเล่นแยกจากเวลาเฟรมล่าสุดที่ใช้วิเคราะห์
ถ้ามีภาพเดียวให้แสดงภาพนิ่ง ภาพหมดอายุจะหยุดเล่นและไม่ใช้สรุปสภาพฝน

ช่วงที่กลุ่มฝนอาจเข้าใกล้เป็นผลทดลองจากการเคลื่อนตัวของกลุ่มเดิมที่ติดตามได้
จากสามเฟรมที่มีเวลาตรวจยืนยัน แสดงเป็นช่วงกว้างและแยกจาก Open-Meteo
ไม่คำนวณเวลาโดยใช้ตารางเวลาเฟรมรวมของ RainViewer
ถ้าพอเห็นขอบท้ายของกลุ่มเดิมและการเคลื่อนตัวสม่ำเสมอ ระบบอาจประเมินช่วงที่กลุ่มนั้นเคลื่อนพ้น
พื้นที่รอบหมุดได้ด้วย แยกจากเวลาฝนหยุด เพราะอาจมีกลุ่มฝนอื่นตามมา

บัญชี LINE เดิม: ในแชตส่วนตัวที่บันทึกหมุดแล้ว พิมพ์ “ฝน” เพื่อดูพยากรณ์จาก
Open-Meteo แยกจากภาพเรดาร์แถวหมุด ระบบแสดงช่วงที่กลุ่มฝนอาจเข้าใกล้/เคลื่อนพ้น
เฉพาะเมื่อตรวจภาพหลายเฟรมได้ และไม่ระบุว่าเวลาที่กลุ่มฝนผ่านคือเวลาฝนหยุด
แจ้งเตือนที่เปิดไว้จะแนบผลเรดาร์เมื่อมีข้อมูล แต่ยังใช้เกณฑ์พยากรณ์และการกันส่งซ้ำเดิม

### LINE Flex cards
Weather replies and existing automated rain alerts send a single Flex bubble:
a forecast panel, a separate radar panel, and a link to the weather website.
Location opt-in, opt-out, delivery conditions and cooldowns are unchanged.

On the existing weather LINE account, the optional Rich Menu offers ดูฝน,
ตั้งหมุด, and ดูเรดาร์. The one-time startup flag LINE_RICH_MENU_PROVISION=1
can create and verify this menu without sending any message. It refuses to
overwrite a different default; disable the flag for subsequent deploys.
