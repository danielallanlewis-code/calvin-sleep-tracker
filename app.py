import streamlit as st
from supabase import create_client
from datetime import datetime, timedelta
import pandas as pd
import pytz

st.set_page_config(page_title="Calvin Sleep War Room", page_icon="🍼", layout="centered")
TZ = pytz.timezone("America/New_York")

STANDARD_ACTIONS = [
    "Outside / Fresh Air Reset",
    "Dark Bathroom + Fan",
    "New Room / Toy Switch",
    "Carrier / Motion Rocking",
    "Dark Room Wind-Down",
    "Feed / Top-Off",
    "Teether / Pain Relief",
    "Aborted Crib (5m Reset)",
    "No Action Needed"
]

MOOD_OPTIONS = [
    "Fussy / Bored",
    "Cortisol Screech",
    "Crib Dance / Wired",
    "Night Party (Awake)",
    "Happy / Content"
]

# --- SIMPLE FAMILY PIN GATE ---
if "authenticated" not in st.session_state:
    st.session_state.authenticated = False

if not st.session_state.authenticated:
    st.title("🍼 Calvin Sleep War Room")
    pin = st.text_input("Enter Family PIN", type="password")
    if st.button("Unlock", type="primary"):
        if pin == st.secrets["FAMILY_PIN"]:
            st.session_state.authenticated = True
            st.rerun()
        else:
            st.error("Incorrect PIN")
    st.stop()

# --- SUPABASE CONNECTION ---
@st.cache_resource
def get_db():
    return create_client(st.secrets["SUPABASE_URL"], st.secrets["SUPABASE_KEY"])

db = get_db()
now = datetime.now(TZ)

# --- FETCH CURRENT & 7-DAY ROLLING STATE ---
active_res = db.table("sleep_logs").select("*").is_("end_time", "null").order("id", desc=True).limit(1).execute()
active_sleep = active_res.data[0] if active_res.data else None

last_wake_res = db.table("sleep_logs").select("*").not_.is_("end_time", "null").order("end_time", desc=True).limit(1).execute()
last_wake = last_wake_res.data[0] if last_wake_res.data else None

today_start = now.replace(hour=6, minute=0, second=0, microsecond=0)
if now.hour < 6:
    today_start -= timedelta(days=1)

seven_days_ago_iso = (now - timedelta(days=7)).isoformat()

hist_sleep_res = db.table("sleep_logs").select("*").gte("start_time", seven_days_ago_iso).not_.is_("end_time", "null").order("start_time", desc=False).execute()
hist_sleep_df = pd.DataFrame(hist_sleep_res.data)

hist_mood_res = db.table("mood_logs").select("*").gte("timestamp", seven_days_ago_iso).order("timestamp", desc=True).execute()
hist_mood_df = pd.DataFrame(hist_mood_res.data)

# --- PROCESS TODAY'S METRICS ---
total_day_mins = 0
last_nap_mins = 0
naps_today_count = 0

if not hist_sleep_df.empty:
    hist_sleep_df["start_dt"] = pd.to_datetime(hist_sleep_df["start_time"], format="ISO8601", utc=True).dt.tz_convert(TZ)
    hist_sleep_df["end_dt"] = pd.to_datetime(hist_sleep_df["end_time"], format="ISO8601", utc=True).dt.tz_convert(TZ)
    hist_sleep_df["dur"] = (hist_sleep_df["end_dt"] - hist_sleep_df["start_dt"]).dt.total_seconds() / 60

    today_naps = hist_sleep_df[(hist_sleep_df["sleep_type"] == "Nap") & (hist_sleep_df["start_dt"] >= today_start)]
    if not today_naps.empty:
        total_day_mins = int(today_naps["dur"].sum())
        last_nap_mins = int(today_naps.iloc[-1]["dur"])
        naps_today_count = len(today_naps)

mins_awake = 0
last_end_dt = None
if not active_sleep and last_wake:
    last_end_dt = datetime.fromisoformat(last_wake["end_time"]).astimezone(TZ)
    mins_awake = max(0, int((now - last_end_dt).total_seconds() / 60))

if not hist_mood_df.empty:
    hist_mood_df["ts_dt"] = pd.to_datetime(hist_mood_df["timestamp"], format="ISO8601", utc=True).dt.tz_convert(TZ)

# --- HELPER: CALCULATE MINS AWAKE AT ANY HISTORICAL TIMESTAMP ---
def get_mins_awake_at(target_dt, sleep_df):
    if sleep_df.empty:
        return 0
    during_sleep = sleep_df[(sleep_df["start_dt"] <= target_dt) & (sleep_df["end_dt"] > target_dt)]
    if not during_sleep.empty:
        return 0
    prior_wakes = sleep_df[sleep_df["end_dt"] <= target_dt]
    if prior_wakes.empty:
        return 0
    latest_wake = prior_wakes["end_dt"].max()
    return max(0, int((target_dt - latest_wake).total_seconds() / 60))

# --- CHECK ACTIVE MOOD EVENT IN CURRENT WAKE WINDOW ---
recent_mood_event = None
if not active_sleep and last_end_dt and not hist_mood_df.empty:
    curr_ww_moods = hist_mood_df[
        (hist_mood_df["ts_dt"] >= last_end_dt)
        & (hist_mood_df["ts_dt"] >= now - timedelta(minutes=25))
    ]
    if not curr_ww_moods.empty:
        recent_mood_event = curr_ww_moods.iloc[0]

# --- 7-DAY INTERVENTION & CALIBRATION ENGINE ---
def analyze_intelligence(sleep_df, mood_df):
    base_standard_ww = 120
    base_short_ww = 105
    sample_count = 0
    calibration_note = "Baseline rule (120m standard / 105m post-short nap)"
    best_calm_action = "Dark Bathroom + Fan"
    best_boredom_action = "Outside / Fresh Air Reset"
    action_stats = []

    overtired_times = []
    if not mood_df.empty:
        overtired_df = mood_df[mood_df["mood_tag"].isin(["Cortisol Screech", "Crib Dance / Wired"])]
        overtired_times = overtired_df["ts_dt"].tolist()

    if not sleep_df.empty and len(sleep_df) >= 2:
        df = sleep_df.sort_values("start_dt").reset_index(drop=True)
        clean_wws = []
        short_recovery_wws = []

        for i in range(1, len(df)):
            prev_row = df.iloc[i - 1]
            curr_row = df.iloc[i]
            if curr_row["sleep_type"] != "Nap":
                continue
            ww = (curr_row["start_dt"] - prev_row["end_dt"]).total_seconds() / 60
            if not (60 <= ww <= 180):
                continue

            had_meltdown = any(
                abs((curr_row["start_dt"] - m_ts).total_seconds()) <= 1800
                for m_ts in overtired_times
            )
            if had_meltdown:
                continue

            if prev_row["sleep_type"] == "Nap" and prev_row["dur"] < 35:
                short_recovery_wws.append(ww)
            else:
                clean_wws.append(ww)

        sample_count = len(clean_wws) + len(short_recovery_wws)
        if len(clean_wws) >= 3:
            learned_std = int(pd.Series(clean_wws).median())
            base_standard_ww = max(95, min(150, learned_std))
            if len(short_recovery_wws) >= 2:
                learned_short = int(pd.Series(short_recovery_wws).median())
                base_short_ww = max(85, min(base_standard_ww - 10, learned_short))
            else:
                base_short_ww = max(85, base_standard_ww - 15)
            calibration_note = f"Auto-calibrated from {sample_count} clean 7-day naps ({base_standard_ww}m std / {base_short_ww}m short)"

    if not mood_df.empty:
        valid_m = mood_df[mood_df["action_taken"].fillna("").str.strip() != ""].copy()
        if not valid_m.empty:
            for act, grp in valid_m.groupby("action_taken"):
                uses = len(grp)
                fast_sleeps = 0
                solid_naps = 0
                if not sleep_df.empty:
                    for _, m_row in grp.iterrows():
                        next_sleeps = sleep_df[
                            (sleep_df["start_dt"] >= m_row["ts_dt"])
                            & (sleep_df["start_dt"] <= m_row["ts_dt"] + timedelta(minutes=45))
                        ]
                        if not next_sleeps.empty:
                            first_s = next_sleeps.iloc[0]
                            mins_to_sleep = (first_s["start_dt"] - m_row["ts_dt"]).total_seconds() / 60
                            if mins_to_sleep <= 20:
                                fast_sleeps += 1
                            if first_s["dur"] >= 35:
                                solid_naps += 1
                action_stats.append({
                    "Action": act,
                    "Uses": uses,
                    "Asleep ≤20m": f"{int((fast_sleeps / uses) * 100)}%" if uses else "0%",
                    "Nap ≥35m": f"{int((solid_naps / uses) * 100)}%" if uses else "0%",
                    "_score": (fast_sleeps * 2 + solid_naps) / uses
                })

            stats_df = pd.DataFrame(action_stats).sort_values(by=["_score", "Uses"], ascending=False)
            calm_candidates = valid_m[valid_m["mood_tag"] == "Cortisol Screech"]["action_taken"].tolist()
            if calm_candidates:
                best_calm_row = stats_df[stats_df["Action"].isin(calm_candidates)]
                if not best_calm_row.empty:
                    best_calm_action = best_calm_row.iloc[0]["Action"]

            bored_candidates = valid_m[valid_m["mood_tag"] == "Fussy / Bored"]["action_taken"].tolist()
            if bored_candidates:
                best_bored_row = stats_df[stats_df["Action"].isin(bored_candidates)]
                if not best_bored_row.empty:
                    best_boredom_action = best_bored_row.iloc[0]["Action"]

            action_stats = stats_df.drop(columns=["_score"]).to_dict("records")

    return base_standard_ww, base_short_ww, calibration_note, best_calm_action, best_boredom_action, action_stats

std_ww, short_ww, cal_note, best_calm_act, best_bored_act, action_leaderboard = analyze_intelligence(hist_sleep_df, hist_mood_df)
target_ww = short_ww if (0 < last_nap_mins < 35) else std_ww

if recent_mood_event is not None and recent_mood_event["mood_tag"] == "Crib Dance / Wired":
    target_ww += 15

# --- LIVE NEXT NAP / BEDTIME PREDICTOR ---
def get_next_target_label(active_sleep, last_end_dt, target_ww, total_day_mins, now):
    if active_sleep:
        start_dt = datetime.fromisoformat(active_sleep["start_time"]).astimezone(TZ)
        if active_sleep["sleep_type"] == "Nap":
            max_cap = min(90, max(20, 180 - total_day_mins))
            cap_time = start_dt + timedelta(minutes=max_cap)
            return "Max Cap", cap_time.strftime("%I:%M %p").lstrip("0")
        return "Night Mode", "Target 6:30–7:30 AM"

    if not last_end_dt:
        return "Next Target", "Log wake time"

    ideal_nap_dt = last_end_dt + timedelta(minutes=target_ww)
    cutoff_dt = now.replace(hour=17, minute=35, second=0, microsecond=0)

    if ideal_nap_dt >= cutoff_dt or now >= cutoff_dt:
        return "Target Bedtime", "7:15–7:45 PM"

    return "Sweet Spot Nap", ideal_nap_dt.strftime("%I:%M %p").lstrip("0")

# --- MOOD-AWARE RECOMMENDATION ENGINE ---
def get_recommendation(active_sleep, mins_awake, target_ww, total_day_mins, now, recent_mood, best_calm, best_bored):
    if active_sleep:
        start_dt = datetime.fromisoformat(active_sleep["start_time"]).astimezone(TZ)
        asleep_mins = max(0, int((now - start_dt).total_seconds() / 60))
        if active_sleep["sleep_type"] == "Nap":
            if asleep_mins >= 90:
                return "⏰ **Wake Gently:** Hit 90-min single-nap cap to protect tonight's sleep pressure."
            if total_day_mins + asleep_mins >= 175:
                return "🛑 **Cap Nap Soon:** Total day sleep is near ~3 hrs. Wake gently to prevent a split night."
            if 18 <= asleep_mins <= 32:
                return "👀 **Cycle Transition Zone:** Pause 5 mins if he stirs. If rescuing, cap attempt at 10–15 mins."
        return f"💤 **Currently Asleep ({asleep_mins}m):** Hold steady."

    if recent_mood is not None:
        m_tag = recent_mood["mood_tag"]
        m_act = recent_mood.get("action_taken", "")
        if m_tag == "Cortisol Screech":
            return (
                f"🧯 **Active De-Escalation ({mins_awake}m awake):** Logged *{m_act}*. "
                f"Top proven reset: **{best_calm}**. Once calm, go straight into dark wind-down."
            )
        if m_tag == "Crib Dance / Wired":
            return (
                f"🤸 **Undertired Pivot (+15m WW → {target_ww}m):** Calvin wasn't ready yet. "
                f"Keep lights low, do calm floor play for 15m, and retry wind-down at **{target_ww - 10}m**."
            )
        if m_tag == "Fussy / Bored" and mins_awake < target_ww - 15:
            return (
                f"🔄 **Boredom Reset Active ({mins_awake}m / {target_ww}m WW):** Logged *{m_act}* "
                f"(Top reset: **{best_bored}**). Hold off on nap until **{target_ww - 10}m** awake."
            )

    if now.hour >= 17 and now.minute >= 35:
        return f"🌙 **Final Stretch ({mins_awake}m awake):** No naps after 5:35 PM. Target bedtime **7:15–7:45 PM**."
    if mins_awake < 80:
        return f"🔄 **Change Scenery ({mins_awake}m / {target_ww}m WW):** Too early for a nap. Try **{best_bored}**."
    if 80 <= mins_awake < target_ww - 10:
        return f"⚡ **Watch Boredom vs. Tired ({mins_awake}m / {target_ww}m WW):** Lower stimulation; wind-down starts in **{target_ww - 10 - mins_awake}m**."
    if target_ww - 10 <= mins_awake <= target_ww + 5:
        return f"🎯 **Sweet Spot Window ({mins_awake}m awake):** Start 10-min dark wind-down now. Abort & reset outside if screeching past 5m."
    return f"🚨 **Overtired Risk ({mins_awake}m awake):** Past {target_ww}m target. Use **{best_calm}** or carrier/motion to settle."

st.title("🍼 Calvin Sleep & Mood War Room")
parent = st.radio("Logging as:", ["Daniel", "Ashley"], horizontal=True)

target_label, target_val = get_next_target_label(active_sleep, last_end_dt, target_ww, total_day_mins, now)

c1, c2, c3 = st.columns(3)
c1.metric("State", "Asleep" if active_sleep else f"Awake ({mins_awake}m)")
c2.metric("Day Sleep", f"{total_day_mins}m / 180m", delta=f"{naps_today_count} naps")
c3.metric(target_label, target_val)

st.info(get_recommendation(active_sleep, mins_awake, target_ww, total_day_mins, now, recent_mood_event, best_calm_act, best_bored_act))
st.caption(f"🧠 {cal_note}")

# --- 1-TAP LIVE LOGGING ---
col_a, col_b = st.columns(2)
with col_a:
    if not active_sleep:
        sleep_kind = st.radio("Sleep Type", ["Nap", "Night"], horizontal=True)
        if st.button("▶️ Fell Asleep Now", use_container_width=True, type="primary"):
            db.table("sleep_logs").insert({
                "sleep_type": sleep_kind,
                "start_time": now.isoformat(),
                "logged_by": parent
            }).execute()
            st.rerun()
    else:
        rescued = st.checkbox("Nap was rescued / extended")
        if st.button("⏹️ Woke Up Now", use_container_width=True, type="primary"):
            db.table("sleep_logs").update({
                "end_time": now.isoformat(),
                "rescued": rescued
            }).eq("id", active_sleep["id"]).execute()
            st.rerun()

with col_b:
    mood = st.selectbox("Mood / Event", MOOD_OPTIONS)
    action = st.selectbox(
        "Action taken (select or type custom)",
        STANDARD_ACTIONS,
        index=0,
        accept_new_options=True
    )
    if st.button("📌 Log Mood Event", use_container_width=True):
        db.table("mood_logs").insert({
            "timestamp": now.isoformat(),
            "mood_tag": mood,
            "mins_awake": mins_awake,
            "logged_by": parent,
            "action_taken": action
        }).execute()
        st.rerun()

# --- BACKDATE / CUSTOM TIME & UNDO EXPANDER ---
with st.expander("⏱️ Log Past Event (Sleep / Mood) or Undo"):
    mode = st.radio(
        "What do you need to do?",
        [
            "Woke Up Earlier (Set Wake Time)",
            "Fell Asleep Earlier (Start Active Timer)",
            "Completed Past Nap / Night",
            "Past Mood / Event (Backdate)",
            "Undo / Delete Last Entry"
        ],
        horizontal=False
    )

    if mode == "Undo / Delete Last Entry":
        u_col1, u_col2 = st.columns(2)
        with u_col1:
            if st.button("↩️ Delete Last Sleep Log", use_container_width=True):
                latest_s = db.table("sleep_logs").select("id").order("id", desc=True).limit(1).execute()
                if latest_s.data:
                    db.table("sleep_logs").delete().eq("id", latest_s.data[0]["id"]).execute()
                    st.rerun()
        with u_col2:
            if st.button("↩️ Delete Last Mood Log", use_container_width=True):
                latest_m = db.table("mood_logs").select("id").order("id", desc=True).limit(1).execute()
                if latest_m.data:
                    db.table("mood_logs").delete().eq("id", latest_m.data[0]["id"]).execute()
                    st.rerun()

    elif mode == "Past Mood / Event (Backdate)":
        past_mood_t = st.time_input("Time mood / event happened", value=(now - timedelta(minutes=10)).time(), step=60)
        past_mood_tag = st.selectbox("Mood / Event", MOOD_OPTIONS, key="past_mood_tag")
        past_action = st.selectbox(
            "Action taken (select or type custom)",
            STANDARD_ACTIONS,
            index=0,
            accept_new_options=True,
            key="past_action"
        )
        if st.button("Save Past Mood Event", use_container_width=True):
            mood_dt = TZ.localize(datetime.combine(now.date(), past_mood_t))
            if mood_dt > now:
                mood_dt -= timedelta(days=1)
            calc_mins_awake = get_mins_awake_at(mood_dt, hist_sleep_df)
            db.table("mood_logs").insert({
                "timestamp": mood_dt.isoformat(),
                "mood_tag": past_mood_tag,
                "mins_awake": calc_mins_awake,
                "logged_by": parent,
                "action_taken": past_action
            }).execute()
            st.rerun()

    else:
        custom_type = st.radio("Type", ["Nap", "Night"], horizontal=True, key="custom_type")

        if mode == "Woke Up Earlier (Set Wake Time)":
            wake_t = st.time_input("Wake-up time", value=(now - timedelta(minutes=15)).time(), step=60)
            rescued_custom = st.checkbox("Nap was rescued / extended", key="rescued_wake")
            if st.button("Save Wake-Up Time", use_container_width=True):
                wake_dt = TZ.localize(datetime.combine(now.date(), wake_t))
                if wake_dt > now:
                    wake_dt -= timedelta(days=1)
                if active_sleep:
                    db.table("sleep_logs").update({
                        "end_time": wake_dt.isoformat(),
                        "rescued": rescued_custom
                    }).eq("id", active_sleep["id"]).execute()
                else:
                    db.table("sleep_logs").insert({
                        "sleep_type": custom_type,
                        "start_time": (wake_dt - timedelta(minutes=30)).isoformat(),
                        "end_time": wake_dt.isoformat(),
                        "rescued": rescued_custom,
                        "logged_by": parent,
                        "notes": "Manual wake-up baseline"
                    }).execute()
                st.rerun()

        elif mode == "Fell Asleep Earlier (Start Active Timer)":
            start_t = st.time_input("Fell asleep at", value=(now - timedelta(minutes=10)).time(), step=60)
            if st.button("Start Active Sleep from Time", use_container_width=True):
                start_dt = TZ.localize(datetime.combine(now.date(), start_t))
                if start_dt > now:
                    start_dt -= timedelta(days=1)
                if active_sleep:
                    db.table("sleep_logs").update({
                        "start_time": start_dt.isoformat(),
                        "sleep_type": custom_type
                    }).eq("id", active_sleep["id"]).execute()
                else:
                    db.table("sleep_logs").insert({
                        "sleep_type": custom_type,
                        "start_time": start_dt.isoformat(),
                        "logged_by": parent
                    }).execute()
                st.rerun()

        else:
            c_start, c_end = st.columns(2)
            past_start_t = c_start.time_input("Fell asleep", value=(now - timedelta(minutes=45)).time(), step=60)
            past_end_t = c_end.time_input("Woke up", value=(now - timedelta(minutes=10)).time(), step=60)
            rescued_past = st.checkbox("Nap was rescued / extended", key="rescued_past")
            if st.button("Save Completed Sleep", use_container_width=True):
                s_dt = TZ.localize(datetime.combine(now.date(), past_start_t))
                e_dt = TZ.localize(datetime.combine(now.date(), past_end_t))
                if e_dt > now:
                    e_dt -= timedelta(days=1)
                if s_dt > e_dt:
                    s_dt -= timedelta(days=1)
                db.table("sleep_logs").insert({
                    "sleep_type": custom_type,
                    "start_time": s_dt.isoformat(),
                    "end_time": e_dt.isoformat(),
                    "rescued": rescued_past,
                    "logged_by": parent
                }).execute()
                st.rerun()

# --- TODAY'S TIMELINE ---
st.subheader("Today's Sleep & Mood Log")

if not hist_sleep_df.empty:
    today_sleep_view = hist_sleep_df[hist_sleep_df["start_dt"] >= today_start].copy()
    if not today_sleep_view.empty:
        today_sleep_view["Window"] = (
            today_sleep_view["start_dt"].dt.strftime("%I:%M %p").str.lstrip("0")
            + " – "
            + today_sleep_view["end_dt"].dt.strftime("%I:%M %p").str.lstrip("0")
        )
        today_sleep_view["Mins"] = today_sleep_view["dur"].astype(int)
        st.dataframe(
            today_sleep_view[["Window", "sleep_type", "Mins", "rescued", "logged_by"]],
            use_container_width=True,
            hide_index=True
        )

if not hist_mood_df.empty:
    today_mood_view = hist_mood_df[hist_mood_df["ts_dt"] >= today_start].copy()
    if not today_mood_view.empty:
        today_mood_view["Time"] = today_mood_view["ts_dt"].dt.strftime("%I:%M %p").str.lstrip("0")
        st.dataframe(
            today_mood_view[["Time", "mood_tag", "mins_awake", "logged_by", "action_taken"]],
            use_container_width=True,
            hide_index=True
        )
    else:
        st.caption("No mood events logged yet today.")
else:
    st.caption("No mood events logged yet today.")

# --- 7-DAY PATTERN & RESCUE INTELLIGENCE ---
with st.expander("🧠 7-Day Pattern & Rescue Insights"):
    if not hist_sleep_df.empty:
        naps_7d = hist_sleep_df[hist_sleep_df["sleep_type"] == "Nap"]
        if not naps_7d.empty:
            avg_nap = int(naps_7d["dur"].mean())
            rescued_naps = naps_7d[naps_7d["rescued"] == True]
            unrescued_naps = naps_7d[naps_7d["rescued"] == False]

            i1, i2 = st.columns(2)
            i1.metric("7-Day Avg Nap", f"{avg_nap}m", delta=f"{len(naps_7d)} logged")
            if not rescued_naps.empty and not unrescued_naps.empty:
                rescue_gain = int(rescued_naps["dur"].mean() - unrescued_naps["dur"].mean())
                i2.metric("Rescue Gain", f"+{rescue_gain}m", delta=f"{len(rescued_naps)} rescued")
            else:
                i2.metric("Rescued Naps", f"{len(rescued_naps)}", delta="Keep logging to compare")
    else:
        st.caption("Log a few naps to unlock 7-day sleep trends.")

    if action_leaderboard:
        st.markdown("**Intervention Effectiveness Leaderboard (7-Day Conversion):**")
        st.dataframe(pd.DataFrame(action_leaderboard), use_container_width=True, hide_index=True)

    if not hist_mood_df.empty:
        fussy_rows = hist_mood_df[hist_mood_df["mood_tag"] == "Fussy / Bored"]
        if not fussy_rows.empty:
            st.caption(f"Avg boredom/fuss onset: **{int(fussy_rows['mins_awake'].mean())}m** awake (before true sleepiness).")
