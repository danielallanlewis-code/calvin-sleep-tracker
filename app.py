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


def get_short_nap_ww_trim(last_nap_mins, is_bedtime=False):
    if not last_nap_mins or last_nap_mins <= 0:
        return 0
    if is_bedtime:
        if last_nap_mins < 20:
            return -40
        if last_nap_mins < 35:
            return -20
        if last_nap_mins < 45:
            return -10
        return 0
    else:
        if last_nap_mins < 20:
            return -25
        if last_nap_mins < 35:
            return -15
        if last_nap_mins < 45:
            return -5
        return 0


def score_overnight_quality(n_total_mins, n_longest_mins, n_wakes, n_awake_mins, n_false_start=False, age_months=5.0):
    if not n_total_mins or n_total_mins <= 0:
        return {"score": None, "tier": "No Data", "efficiency": 0, "is_poor": False}

    total_span = max(n_total_mins, n_total_mins + max(0, n_awake_mins))
    efficiency = int(round((n_total_mins / total_span) * 100)) if total_span > 0 else 100

    stretch_goal = 240 if age_months < 4.5 else (270 if age_months < 6.0 else (330 if age_months < 8.0 else 390))
    ideal_wakes = 2 if age_months < 6.5 else (1 if age_months < 9.0 else 0)

    stretch_pts = min(35.0, (n_longest_mins / stretch_goal) * 35.0)
    extra_wakes = max(0, n_wakes - ideal_wakes)
    wake_pts = max(0.0, 30.0 - (extra_wakes * 6.5))
    eff_pts = max(0.0, min(20.0, ((efficiency - 75.0) / 17.0) * 20.0))
    dur_pts = max(0.0, min(15.0, ((n_total_mins - 420.0) / 180.0) * 15.0))
    fs_penalty = 8.0 if n_false_start else 0.0

    score = int(round(max(0.0, min(100.0, stretch_pts + wake_pts + eff_pts + dur_pts - fs_penalty))))
    if score >= 78:
        tier = "High Quality"
    elif score >= 55:
        tier = "Mediocre Quality"
    else:
        tier = "Low Quality"

    return {
        "score": score,
        "tier": tier,
        "efficiency": efficiency,
        "is_poor": bool(score < 55),
    }


def get_age_developmental_profile(now_dt):
    age_days = max(90, (now_dt.date() - CALVIN_DOB).days)
    age_months = age_days / 30.4375

    milestones = [
        (4.0,  510, 540, 570, 100, 115, 120, 135, 225),
        (5.0,  555, 585, 615, 115, 130, 140, 155, 195),
        (6.0,  585, 615, 645, 130, 145, 155, 170, 180),
        (7.5,  600, 635, 675, 155, 180, 180, 210, 165),
        (9.0,  615, 655, 690, 175, 200, 200, 230, 150),
        (12.0, 645, 680, 720, 195, 225, 225, 240, 135),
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
                m0 = milestones[idx]
                m1 = milestones[idx + 1]
                t = (age_months - m0[0]) / (m1[0] - m0[0])
                break

    def lerp(a, b):
        return int(round(a + (b - a) * t))

    return {
        "age_months": round(age_months, 1),
        "n1_base": lerp(m0[4], m1[4]),
        "n2_base": lerp(m0[5], m1[5]),
        "n3_base": lerp(m0[6], m1[6]),
        "bed_base": lerp(m0[7], m1[7]),
        "day_cap": lerp(m0[8], m1[8]),
    }


def send_push(title, message, priority="default", tags="baby_bottle", dedup_key=None):
    now_dt = datetime.now(TZ)
    if dedup_key:
        cutoff_iso = (now_dt - timedelta(hours=6)).isoformat()
        existing = (
            db.table("alert_logs")
            .select("id")
            .eq("dedup_key", dedup_key)
            .gte("sent_at", cutoff_iso)
            .limit(1)
            .execute()
        )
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
    dev_profile = get_age_developmental_profile(now)
    day_cap = dev_profile["day_cap"]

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
    last_nap_mins = 0
    tonight_started = False
    last_night_total_mins = None
    last_night_quality = None

    if not sleep_df.empty:
        sleep_df["start_dt"] = pd.to_datetime(sleep_df["start_time"], format="ISO8601", utc=True).dt.tz_convert(TZ)
        sleep_df["end_dt"] = pd.to_datetime(sleep_df["end_time"], format="ISO8601", utc=True).dt.tz_convert(TZ)
        sleep_df["dur"] = (sleep_df["end_dt"] - sleep_df["start_dt"]).dt.total_seconds() / 60

        anchor_cutoff = today_start - timedelta(minutes=30)
        today_naps = sleep_df[(sleep_df["sleep_type"] == "Nap") & (sleep_df["start_dt"] >= anchor_cutoff)].sort_values("start_dt")
        if not today_naps.empty:
            total_day_mins = int(today_naps["dur"].sum())
            naps_today_count = len(today_naps)
            last_nap_mins = int(today_naps.iloc[-1]["dur"])

        prev_night_cutoff = today_start - timedelta(hours=13, minutes=30)
        prev_night_sleeps = sleep_df[
            (sleep_df["sleep_type"] == "Night")
            & (sleep_df["start_dt"] >= prev_night_cutoff)
            & (sleep_df["end_dt"] <= today_start + timedelta(hours=2))
            & (~sleep_df["notes"].fillna("").str.contains("morning wake anchor"))
        ].sort_values("start_dt")
        if not prev_night_sleeps.empty:
            last_night_total_mins = int(prev_night_sleeps["dur"].sum())
            pn_longest = int(prev_night_sleeps["dur"].max())
            pn_wakes = max(0, len(prev_night_sleeps) - 1)
            pn_false = bool(prev_night_sleeps.iloc[0]["dur"] <= 45)
            pn_span = max(last_night_total_mins, int((prev_night_sleeps.iloc[-1]["end_dt"] - prev_night_sleeps.iloc[0]["start_dt"]).total_seconds() / 60))
            pn_awake = max(0, pn_span - last_night_total_mins)
            last_night_quality = score_overnight_quality(
                last_night_total_mins, pn_longest, pn_wakes, pn_awake, pn_false, dev_profile["age_months"]
            )

        evening_cutoff = today_start + timedelta(hours=10, minutes=30)
        if not sleep_df[(sleep_df["sleep_type"] == "Night") & (sleep_df["start_dt"] >= evening_cutoff)].empty:
            tonight_started = True

        if now.hour == 7 and 0 <= now.minute <= 15 and last_night_quality and last_night_quality["score"] is not None:
            long_n = int(prev_night_sleeps["dur"].max())
            w_cnt = max(0, len(prev_night_sleeps) - 1)
            trim_msg = " -10m recovery trim active today." if (last_night_total_mins < 570 or last_night_quality["is_poor"]) else " Full wake windows active today."
            send_push(
                f"Morning Debrief: {last_night_quality['tier']} ({last_night_quality['score']}/100)",
                f"{fmt_hm(last_night_total_mins)} asleep ({last_night_quality['efficiency']}% efficiency, longest {fmt_hm(long_n)}, {w_cnt} wakes).{trim_msg}",
                tags="sunrise",
                dedup_key=f"morning_debrief_{day_key}"
            )

    if now.hour == 17 and 30 <= now.minute <= 45:
        send_push(
            f"Evening Debrief: {fmt_hm(total_day_mins)} Day Sleep ({naps_today_count}n)",
            "Tap to view tonight's target bedtime and three-tier overnight plan.",
            tags="crescent_moon",
            dedup_key=f"evening_debrief_{day_key}"
        )

    if active_sleep and active_sleep.get("sleep_type") == "Night":
        tonight_started = True

    is_overnight = tonight_started or (now.hour < 7)
    last_end_dt = datetime.fromisoformat(last_wake["end_time"]).astimezone(TZ) if (not active_sleep and last_wake) else None
    anchor_key = (
        f"sleep_{active_sleep['id']}"
        if active_sleep
        else (last_end_dt.strftime("%Y%m%d_%H%M") if last_end_dt else now.strftime("%Y%m%d_%H"))
    )

    if active_sleep and active_sleep.get("sleep_type") == "Nap":
        s_dt = datetime.fromisoformat(active_sleep["start_time"]).astimezone(TZ)
        asleep_mins = max(0, int((now - s_dt).total_seconds() / 60))
        cur_nap = naps_today_count + 1

        if cur_nap >= 4 and asleep_mins >= 25:
            send_push(
                "Wake Calvin Now (25m Bridge Cap)",
                f"Nap #{cur_nap} hit 25m. Wake him gently to protect bedtime.",
                priority="high",
                tags="alarm_clock",
                dedup_key=f"cap_bridge_{anchor_key}"
            )
        elif cur_nap in (1, 2) and asleep_mins >= 120:
            send_push(
                "Wake Calvin Now (120m Morning Cap)",
                f"Nap #{cur_nap} hit 2 full hours. Wake gently so afternoon sleep stays balanced.",
                priority="high",
                tags="alarm_clock",
                dedup_key=f"cap_120m_{anchor_key}"
            )
        elif cur_nap == 3 and (asleep_mins >= 90 or (now.hour == 15 and now.minute >= 45) or now.hour >= 16):
            send_push(
                "Wake Calvin Now (N3 Cutoff)",
                "Nap #3 reached the 3:45 PM / 90m cutoff. Wake gently so bedtime stays on track.",
                priority="high",
                tags="alarm_clock",
                dedup_key=f"cap_n3_{anchor_key}"
            )
        elif total_day_mins + asleep_mins >= (day_cap - 5):
            send_push(
                "Wake Calvin Now (Daily Sleep Cap)",
                f"Total daytime sleep reached ~{fmt_hm(day_cap)}. Wake gently now to prevent a split night.",
                priority="high",
                tags="alarm_clock",
                dedup_key=f"cap_day_{anchor_key}"
            )
        elif 19 <= asleep_mins <= 25 and cur_nap <= 2 and total_day_mins < 135 and now.hour < 15:
            send_push(
                f"Nap #{cur_nap} Cycle Transition (~{asleep_mins}m)",
                "Watch the monitor: pause 5m if he stirs, then rescue up to 15m (tap Aborted Nap if still awake past 15m).",
                priority="high",
                tags="eyes",
                dedup_key=f"rescue_watch_{anchor_key}"
            )
        return

    if active_sleep or active_feed or is_overnight or not last_end_dt:
        return

    mins_awake = max(0, int((now - last_end_dt).total_seconds() / 60))
    is_short_night = (last_night_total_mins is not None and 240 <= last_night_total_mins < 570)
    is_frag_night = bool(last_night_quality and last_night_quality["is_poor"] and last_night_total_mins is not None and last_night_total_mins >= 240)
    sleep_debt_trim = 10 if (is_short_night or is_frag_night) else 0

    aborted_current_ww = False
    aborted_late = False
    ww_fussy_count = 0
    ww_screech_count = 0
    if not mood_df.empty:
        mood_df["ts_dt"] = pd.to_datetime(mood_df["timestamp"], format="ISO8601", utc=True).dt.tz_convert(TZ)
        ww_m = mood_df[mood_df["ts_dt"] >= last_end_dt]
        if not ww_m.empty:
            ww_fussy_count = int((ww_m["mood_tag"] == "Fussy / Bored").sum())
            ww_screech_count = int((ww_m["mood_tag"] == "Cortisol Screech").sum())
            if not ww_m[ww_m["action_taken"].fillna("").str.strip() == "Aborted Crib (5m Reset)"].empty:
                aborted_current_ww = True
                if now.hour > 15 or (now.hour == 15 and now.minute >= 15):
                    aborted_late = True

    if ww_screech_count >= 1 and mins_awake >= 80:
        send_push(
            "Early Sleep Pivot — Cortisol Screech",
            f"Calvin hit a cortisol screech at {mins_awake}m awake. Switch to dark room wind-down now.",
            priority="high",
            tags="warning",
            dedup_key=f"pivot_screech_{anchor_key}"
        )
        return
    elif ww_fussy_count >= 3 and mins_awake >= 85:
        send_push(
            "Early Sleep Pivot Triggered",
            f"Multiple fussy resets logged ({mins_awake}m awake). Skip more play and start dark wind-down now.",
            priority="high",
            tags="sleeping",
            dedup_key=f"pivot_fussy_{anchor_key}"
        )
        return
    elif ww_fussy_count >= 2 and mins_awake < 80:
        send_push(
            f"WFH Station Swap / Inward Carrier ({mins_awake}m awake)",
            "Early-window high-alert boredom—rotate stations (piano mat, sit-me-up, window) or wear inward-facing in carrier.",
            priority="default",
            tags="arrows_counterclockwise",
            dedup_key=f"wfh_swap_{anchor_key}"
        )

    next_nap_num = naps_today_count + 1
    slot_map = {
        1: dev_profile["n1_base"],
        2: dev_profile["n2_base"],
        3: dev_profile["n3_base"],
    }
    midday_short_trim = get_short_nap_ww_trim(last_nap_mins, is_bedtime=False) if naps_today_count >= 1 else 0
    rescue_fail_trim = -10 if aborted_current_ww else 0
    nap_floor = 95 if next_nap_num == 2 else 105
    target_ww = max(
        nap_floor,
        slot_map.get(next_nap_num, slot_map[3]) - sleep_debt_trim + midday_short_trim + rescue_fail_trim,
    )

    natural_3nap = (
        naps_today_count == 3
        and (
            total_day_mins >= 120
            or (last_end_dt.hour > 15 or (last_end_dt.hour == 15 and last_end_dt.minute >= 15))
        )
        and (last_end_dt.hour > 14 or (last_end_dt.hour == 14 and last_end_dt.minute >= 15))
    )
    cutoff_345 = now.replace(hour=15, minute=45, second=0, microsecond=0)
    is_bedtime_stretch = (
        aborted_late
        or natural_3nap
        or naps_today_count >= 4
        or (day_cap - total_day_mins < 20)
        or (last_end_dt + timedelta(minutes=target_ww) >= cutoff_345)
        or now >= cutoff_345
    )

    if is_bedtime_stretch:
        short_nap_trim = get_short_nap_ww_trim(last_nap_mins, is_bedtime=True) if naps_today_count >= 1 else 0
        if aborted_late:
            bed_ww = max(145, dev_profile["bed_base"] + 10)
            earliest_bed = now.replace(hour=17, minute=45, second=0, microsecond=0)
        else:
            bed_ww = max(105, dev_profile["bed_base"] + short_nap_trim + rescue_fail_trim - sleep_debt_trim)
            earliest_bed = now.replace(
                hour=17 if short_nap_trim <= -20 else 18,
                minute=45 if short_nap_trim <= -20 else (15 if sleep_debt_trim > 0 else 30),
                second=0,
                microsecond=0
            )

        proj_bed = max(earliest_bed, last_end_dt + timedelta(minutes=bed_ww))
        eff_ww = max(bed_ww, int((proj_bed - last_end_dt).total_seconds() / 60))
        mins_to_bed = (eff_ww - 15) - mins_awake
        bed_str = proj_bed.strftime("%I:%M %p").lstrip("0")
        trim_note = f" (includes {short_nap_trim}m trim for {last_nap_mins}m final nap)" if short_nap_trim < 0 else ""

        if 10 <= mins_to_bed <= 18:
            send_push(
                f"Bedtime Routine in ~{mins_to_bed}m (Target: {bed_str})",
                f"Wrap up evening play—bath, feed, and wind-down start soon{trim_note}.",
                tags="crescent_moon",
                dedup_key=f"bed_headsup_{anchor_key}"
            )
        elif -4 <= mins_to_bed <= 4:
            send_push(
                "Start Bedtime Routine Now",
                f"Calvin is at {mins_awake}m awake. Start bath/feed/wind-down now for ~{bed_str} bedtime{trim_note}.",
                priority="high",
                tags="crescent_moon",
                dedup_key=f"bed_routine_{anchor_key}"
            )
    else:
        sweet_str = (last_end_dt + timedelta(minutes=target_ww)).strftime("%I:%M %p").lstrip("0")
        mins_to_wd = (target_ww - 10) - mins_awake
        if 10 <= mins_to_wd <= 16:
            send_push(
                f"Wind-Down in ~{mins_to_wd}m (Sweet Spot: {sweet_str})",
                f"Calvin is at {mins_awake}m awake. Start lowering stimulation soon.",
                tags="sleeping",
                dedup_key=f"winddown_soon_{anchor_key}"
            )
        elif target_ww - 5 <= mins_awake <= target_ww + 6:
            send_push(
                f"Put Calvin Down Now ({sweet_str})",
                f"Hit {mins_awake}m / {target_ww}m wake window.",
                priority="high",
                tags="dart",
                dedup_key=f"putdown_now_{anchor_key}"
            )

    if not feed_df.empty:
        feed_df["end_dt"] = pd.to_datetime(feed_df["end_time"], format="ISO8601", utc=True).dt.tz_convert(TZ)
        mins_since_f = max(0, int((now - feed_df["end_dt"].max()).total_seconds() / 60))
        mins_until_f = 145 - mins_since_f
        if 11 <= mins_until_f <= 18:
            send_push(
                f"Feed Coming Up in ~{mins_until_f}m",
                f"Calvin is at {mins_since_f}m since his last feed (~145m cycle).",
                tags="baby_bottle",
                dedup_key=f"feed_headsup_{anchor_key}"
            )

    if not diaper_df.empty and not is_bedtime_stretch:
        diaper_df["ts_dt"] = pd.to_datetime(diaper_df["timestamp"], format="ISO8601", utc=True).dt.tz_convert(TZ)
        mins_since_d = max(0, int((now - diaper_df["ts_dt"].max()).total_seconds() / 60))
        mins_until_d = 95 - mins_since_d
        if 11 <= mins_until_d <= 18:
            send_push(
                f"Diaper Check in ~{mins_until_d}m",
                f"Calvin is at {mins_since_d}m since his last change.",
                tags="droplet",
                dedup_key=f"diaper_headsup_{anchor_key}"
            )


if __name__ == "__main__":
    run()
