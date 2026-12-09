"""Thai, observational radar status for private opted-in LINE pin users."""
import math
from datetime import timedelta

from line_weather import local_datetime, number

LABEL = {
    "tmd_composite":"เรดาร์รวมกรมอุตุฯ",
    "nong_khaem":"หนองแขม",
    "nong_chok":"หนองจอก",
    "rainviewer":"RainViewer",
}
FRESH = {"near_pin","echo_nearby","approaching","no_clear_echo"}
NO_RADAR = "เรดาร์: ยังไม่มีภาพที่ใช้ประเมินช่วงเข้าใกล้หรือเคลื่อนพ้นหมุด"


def _minutes(window,now):
    if not isinstance(window,dict):
        return None
    start=local_datetime(window.get("from"))
    end=local_datetime(window.get("to"))
    if not start or not end or not start<end or not now<end<=now+timedelta(minutes=45):
        return None
    first=math.floor(max(0,(start-now).total_seconds())/300)*5
    last=math.ceil((end-now).total_seconds()/300)*5
    return f"อีกประมาณ {first}–{last} นาที" if first else f"ช่วงนี้ถึงอีกประมาณ {last} นาที"


def format_pin_radar(result, now, *, on_demand=True):
    by_source=result.get("sources",{}) if isinstance(result,dict) else {}
    if not isinstance(by_source,dict):
        return NO_RADAR if on_demand else ""
    observed={}
    found=[]
    near=[]
    clear=[]
    arrival=[]
    departure=[]
    for key,name in LABEL.items():
        row=by_source.get(key)
        if not isinstance(row,dict) or row.get("status") not in FRESH:
            continue
        stamp=local_datetime(row.get("frame_at"))
        expiry=number(row.get("expires_at"))
        if not stamp or not expiry or stamp>now+timedelta(minutes=2) or now.timestamp()>=expiry:
            continue
        status=row["status"]
        observed[key]=stamp
        if status=="near_pin":
            near.append(name)
        if status in {"near_pin","echo_nearby","approaching"}:
            found.append(name)
        if status=="no_clear_echo":
            clear.append(name)
        if key=="rainviewer" or now-stamp>timedelta(minutes=15 if key=="tmd_composite" else 8):
            continue
        if status=="approaching":
            when=_minutes(row.get("arrival"),now)
            if when:
                arrival.append(f"{when} ({name})")
        if status in {"approaching","near_pin"}:
            when=_minutes(row.get("departure"),now)
            if when:
                departure.append(f"{when} ({name})")
    if not observed or (not on_demand and not found):
        return NO_RADAR if on_demand else ""
    lines=["📡 ภาพเรดาร์รอบหมุด"]
    if near:
        lines.append("พบสัญญาณกลุ่มฝนในรัศมีประมาณ 5 กม. จาก "+" / ".join(near))
    elif found:
        lines.append("พบกลุ่มฝนบริเวณใกล้เคียง")
    else:
        lines.append("ยังไม่เห็นกลุ่มฝนชัดในภาพที่ใช้ได้ ไม่ได้แปลว่าจะไม่มีฝน")
    if found and clear:
        lines.append("บางแหล่งยังไม่เห็นสัญญาณชัด")
    if found or on_demand:
        lines.append("เข้าใกล้พื้นที่รอบหมุด: "+(" / ".join(arrival) if arrival else "ยังประเมินไม่ได้"))
        lines.append("กลุ่มฝนนี้เคลื่อนพ้นพื้นที่: "+(" / ".join(departure) if departure else "ยังประเมินไม่ได้"))
    if arrival or departure:
        lines.append("ประมาณจากการเคลื่อนของกลุ่มฝน ไม่ใช่เวลาฝนตกหรือหยุดที่หมุดแน่นอน")
    if observed:
        times=["%s %s"%(LABEL[k],t.strftime("%H:%M")) for k,t in observed.items()]
        lines.append("เวลาในข้อมูล: "+" | ".join(times)+" น. (เวลาไทย)")
    return "\n".join(lines)
