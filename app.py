import os
import urllib.request
from datetime import datetime, timedelta, date
import pandas as pd
import pytz
from supabase import create_client

TZ = pytz.timezone("America/New_York")
CALVIN_DOB = date(2026, 7, 12)
SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_KEY"]
NTFY_TOPIC = os.environ["NTFY_TOPIC"].strip()

db = create_client(SUPABASE_URL, SUPABASE_KEY)

def fmt_hm(total_mins):
    hrs = int(total_mins) // 60
    mins = int(total_mins) % 60
    return f"{hrs}h {mins}m" if hrs > 0 else f"{mins}m"

def get_age_bases(now_dt):
    age_months = max(4.0, (now_dt.date() - CALVIN_DOB).days / 30.4375)
    milestones = [
        (4.0, 100, 115, 120, 135, 225),
        (5.0, 115, 130, 140, 155, 195),
        (6.0, 130, 145, 155, 170, 180),
        (7.5, 155, 180, 180, 210, 165),
        (9.0, 175, 200, 200, 230, 150),
        (12.0, 195, 225, 225, 240, 135),
    ]
    if age_months <= milestones[0][0]:
        m0 = m1 = milestones[0]
        t = 0.0
    elif age_months >= milestones[-1][0]:
        m0 = m1 = milestones[-1]
        t = 0.0
    else:
        for idx in range(len(milestones) - 1):
            if milestones[idx][0] <= age_months <= milestones[idx + 1][0]:
                m0, m1 = milestones[idx], milestones[idx + 1]
                t = (age_months - m0[0]) / (m1[0] - m0[0])
                break
    lerp = lambda a, b: int(round(a + (b - a) * t))
    return {1: lerp(m0[1], m1[1]), 2: lerp(m0[2], m1[2]), 3: lerp(m0[3], m1[3])}, lerp(m0[4], m1[4]), lerp(m0[5], m1[5])

def send_push(title, message, priority="default", tags="baby_bottle", dedup_key=None):
    now_dt = datetime.now(TZ)
    if dedup_key:
        cutoff_iso = (now_dt - timedelta(hours=6)).isoformat()
        existing = db.table("alert_logs").select("id").eq("dedup_key", dedup_key).gte("sent_at", cutoff_iso).limit(1).execute()
        if existing.data:
            return

    clean_title = title.encode("ascii", "ignore").decode("ascii").strip() or "Calvin Sleep War Room"
    req = urllib.request.Request(f"https://ntfy.sh/{NTFY_TOPIC}", data=message.encode("utf-8"), method="POST")
    req.add_header("Title", clean_title)
    req.add_header("Priority", str(priority))
    req.add_header("Tags", tags)
    req.add_header("Click", "https://calvin-sleep.streamlit.app")
    urllib.request.urlopen(req, timeout=6)

    if dedup_key:
        db.table("alert_logs").insert({
            "dedup_key": dedup_key,
            "title": clean_title,
            "sent_at": now_dt.isoformat()
        }).execute()

def run():
    now = datetime.now(TZ)
    day_key = now.strftime("%Y%m%d")
    slot_map, bed_base, day_cap = get_age_bases(now)

    active_res = db.table("sleep_logs").select("*").is_("end_time", "null").order("id", desc=True).limit(1).execute()
    active_sleep = active_res.data[0] if active_res.data else None

    active_feed_res = db.table("feed_logs").select("*").is_("end_time", "null").order("id", desc=True).limit(1).execute()
    active_feed = active_feed_res.data[0] if active_feed_res.data else None

    last_wake_res = db.table("sleep_logs").select("*").not_.is_("end_time", "null").order("end_time", desc=True).limit(1).execute()
    last_wake = last_wake_res.data[0] if last_wake_res.data else None

    today_start = now.replace(hour=7, minute=0, second=0, microsecond=0)
    if now.hour < 7:
        today_start -= timedelta(days=1)

    seven_days_ago_iso = (now - timedelta(days=7)).isoformat()
    sleep_df = pd.DataFrame(db.table("sleep_logs").select("*").gte("start_time", seven_days_ago_iso).not_.is_("end_time", "null").execute().data)
    feed_df = pd.DataFrame(db.table("feed_logs").select("*").gte("timestamp", seven_days_ago_iso).not_.is_("end_time", "null").execute().data)
    diaper_df = pd.DataFrame(db.table("diaper_logs").select("*").gte("timestamp", seven_days_ago_iso).execute().data)
    mood_df = pd.DataFrame(db.table("mood_logs").select("*").gte("timestamp", seven_days_ago_iso).execute().data)

    total_day_mins = 0
    naps_today_count = 0
    tonight_started = False

    if not sleep_df.empty:
        sleep_df["start_dt"] = pd.to_datetime(sleep_df["start_time"], format="ISO8601", utc=True).dt.tz_convert(TZ)
        sleep_df["end_dt"] = pd.to_datetime(sleep_df["end_time"], format="ISO8601", utc=True).dt.tz_convert(TZ)
        sleep_df["dur"] = (sleep_df["end_dt"] - sleep_df["start_dt"]).dt.total_seconds() / 60

        anchor_cutoff = today_start - timedelta(minutes=30)
        today_naps = sleep_df[(sleep_df["sleep_type"] == "Nap") & (sleep_df["start_dt"] >= anchor_cutoff)].sort_values("start_dt")
        if not today_naps.empty:
            total_day_mins = int(today_naps["dur"].sum())
            naps_today_count = len(today_naps)

        evening_cutoff = today_start + timedelta(hours=10, minutes=30)
        if not sleep_df[(sleep_df["sleep_type"] == "Night") & (sleep_df["start_dt"] >= evening_cutoff)].empty:
            tonight_started = True

        if now.hour == 7 and 0 <= now.minute <= 15:
            night_start = today_start - timedelta(hours=13, minutes=30)
            ov = sleep_df[(sleep_df["sleep_type"] == "Night") & (sleep_df["end_dt"] > night_start) & (sleep_df["start_dt"] < today_start)]
            if not ov.empty:
                tot_n = int(ov["dur"].sum())
                long_n = int(ov["dur"].max())
                send_push(
                    f"Morning Debrief: {fmt_hm(tot_n)} Night Sleep",
                    f"Longest stretch: {fmt_hm(long_n)} across {len(ov)} stretches. Today's targets: N1 {slot_map[1]}m -> N2 {slot_map[2]}m -> N3+ {slot_map[3]}m -> Bed {bed_base}m.",
                    tags="sunrise",
                    dedup_key=f"morning_debrief_{day_key}"
                )

    if now.hour == 17 and 30 <= now.minute <= 45:
        send_push(
            f"Evening Debrief: {fmt_hm(total_day_mins)} Day Sleep ({naps_today_count}n)",
            "Tap to view tonight's target bedtime and overnight game plan.",
            tags="crescent_moon",
            dedup_key=f"evening_debrief_{day_key}"
        )

    if active_sleep and active_sleep.get("sleep_type") == "Night":
        tonight_started = True

    is_overnight = tonight_started or (now.hour < 7)
    last_end_dt = datetime.fromisoformat(last_wake["end_time"]).astimezone(TZ) if (not active_sleep and last_wake) else None
    anchor_key = f"sleep_{active_sleep['id']}" if active_sleep else (last_end_dt.strftime("%Y%m%d_%H%M") if last_end_dt else now.strftime("%Y%m%d_%H"))

    if active_sleep and active_sleep.get("sleep_type") == "Nap":
        s_dt = datetime.fromisoformat(active_sleep["start_time"]).astimezone(TZ)
        asleep_mins = max(0, int((now - s_dt).total_seconds() / 60))
        cur_nap = naps_today_count + 1
        if cur_nap >= 4 and asleep_mins >= 25:
            send_push("Wake Calvin Now (25m Bridge Cap)", f"Nap #{cur_nap} hit 25m. Wake him gently to protect bedtime.", priority="high", tags="alarm_clock", dedup_key=f"cap_bridge_{anchor_key}")
        elif asleep_mins >= 90:
            send_push("Wake Calvin Now (90m Cap)", f"Nap #{cur_nap} hit the 90-minute single-nap cap.", priority="high", tags="alarm_clock", dedup_key=f"cap_90m_{anchor_key}")
        elif total_day_mins + asleep_mins >= (day_cap - 5):
            send_push("Wake Calvin Now (Daily Sleep Cap)", f"Total daytime sleep reached ~{fmt_hm(day_cap)}.", priority="high", tags="alarm_clock", dedup_key=f"cap_day_{anchor_key}")
        elif 19 <= asleep_mins <= 25 and ((cur_nap <= 2) or (cur_nap == 3 and total_day_mins < 85)) and total_day_mins < 130 and now.hour < 15:
            send_push(f"Nap #{cur_nap} Cycle Transition (~{asleep_mins}m)", "Watch the monitor: pause 5m if he stirs, then rescue up to 15–30m.", priority="high", tags="eyes", dedup_key=f"rescue_watch_{anchor_key}")
        return

    if active_sleep or active_feed or is_overnight or not last_end_dt:
        return

    mins_awake = max(0, int((now - last_end_dt).total_seconds() / 60))
    aborted_late = False
    wired_now = False
    if not mood_df.empty:
        mood_df["ts_dt"] = pd.to_datetime(mood_df["timestamp"], format="ISO8601", utc=True).dt.tz_convert(TZ)
        ww_m = mood_df[mood_df["ts_dt"] >= last_end_dt].sort_values("ts_dt", ascending=False)
        if not ww_m.empty:
            if ww_m.iloc[0]["mood_tag"] in {"Wired / Fighting Sleep", "Crib Dance / Wired", "Night Party (Awake)"}:
                wired_now = True
            if not ww_m[ww_m["action_taken"].fillna("").str.strip() == "Aborted Crib (5m Reset)"].empty and now.hour >= 15:
                aborted_late = True

    target_ww = slot_map.get(naps_today_count + 1, slot_map[3])
    if wired_now:
        target_ww += 15

    natural_3nap = (naps_today_count == 3 and total_day_mins >= 120 and (last_end_dt.hour > 14 or (last_end_dt.hour == 14 and last_end_dt.minute >= 15)))
    is_bedtime_stretch = aborted_late or natural_3nap or naps_today_count >= 4 or (day_cap - total_day_mins < 20)

    if is_bedtime_stretch:
        bed_ww = max(165, bed_base + 15) if aborted_late else bed_base
        if wired_now:
            bed_ww += 15
        earliest_b = now.replace(hour=17, minute=45, second=0, microsecond=0) if (aborted_late or (natural_3nap and total_day_mins < 140)) else now.replace(hour=18, minute=15, second=0, microsecond=0)
        proj_bed = max(earliest_b, last_end_dt + timedelta(minutes=bed_ww))
        eff_ww = max(bed_ww, int((proj_bed - last_end_dt).total_seconds() / 60))
        mins_to_bed = (eff_ww - 15) - mins_awake
        bed_str = proj_bed.strftime("%I:%M %p").lstrip("0")
        if 10 <= mins_to_bed <= 18:
            send_push(f"Bedtime Routine in ~{mins_to_bed}m (Target: {bed_str})", "Wrap up evening play—bath, feed, and wind-down start soon.", tags="crescent_moon", dedup_key=f"bed_headsup_{anchor_key}")
        elif -4 <= mins_to_bed <= 4:
            send_push("Start Bedtime Routine Now", f"Calvin is at {mins_awake}m awake. Start bath/feed/wind-down now for ~{bed_str} bedtime.", priority="high", tags="crescent_moon", dedup_key=f"bed_routine_{anchor_key}")
    else:
        sweet_str = (last_end_dt + timedelta(minutes=target_ww)).strftime("%I:%M %p").lstrip("0")
        mins_to_wd = (target_ww - 10) - mins_awake
        if 10 <= mins_to_wd <= 16:
            send_push(f"Wind-Down in ~{mins_to_wd}m (Sweet Spot: {sweet_str})", f"Calvin is at {mins_awake}m awake. Start lowering stimulation soon.", tags="sleeping", dedup_key=f"winddown_soon_{anchor_key}")
        elif target_ww - 5 <= mins_awake <= target_ww + 6:
            send_push(f"Put Calvin Down Now ({sweet_str})", f"Hit {mins_awake}m / {target_ww}m wake window.", priority="high", tags="dart", dedup_key=f"putdown_now_{anchor_key}")

    if not feed_df.empty:
        feed_df["end_dt"] = pd.to_datetime(feed_df["end_time"], format="ISO8601", utc=True).dt.tz_convert(TZ)
        mins_since_f = max(0, int((now - feed_df["end_dt"].max()).total_seconds() / 60))
        mins_until_f = 145 - mins_since_f
        if 11 <= mins_until_f <= 18:
            send_push(f"Feed Coming Up in ~{mins_until_f}m", f"Calvin is at {mins_since_f}m since his last feed (~145m cycle).", tags="baby_bottle", dedup_key=f"feed_headsup_{anchor_key}")

    if not diaper_df.empty and not is_bedtime_stretch:
        diaper_df["ts_dt"] = pd.to_datetime(diaper_df["timestamp"], format="ISO8601", utc=True).dt.tz_convert(TZ)
        mins_since_d = max(0, int((now - diaper_df["ts_dt"].max()).total_seconds() / 60))
        mins_until_d = 85 - mins_since_d
        if 11 <= mins_until_d <= 18:
            send_push(f"Diaper Check in ~{mins_until_d}m", f"Calvin is at {mins_since_d}m since his last change.", tags="droplet", dedup_key=f"diaper_headsup_{anchor_key}")

if __name__ == "__main__":
    run()
