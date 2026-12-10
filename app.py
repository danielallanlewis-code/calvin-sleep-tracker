import streamlit as st
from supabase import create_client
from datetime import datetime, timedelta
import pandas as pd
import pytz

st.set_page_config(page_title="Calvin Sleep War Room", page_icon="🍼", layout="centered")
TZ = pytz.timezone("America/New_York")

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

# --- FETCH CURRENT STATE ---
active_res = db.table("sleep_logs").select("*").is_("end_time", "null").order("id", desc=True).limit(1).execute()
active_sleep = active_res.data[0] if active_res.data else None

last_wake_res = db.table("sleep_logs").select("*").not_.is_("end_time", "null").order("end_time", desc=True).limit(1).execute()
last_wake = last_wake_res.data[0] if last_wake_res.data else None

today_start = now.replace(hour=6, minute=0, second=0, microsecond=0).isoformat()
naps_res = db.table("sleep_logs").select("*").eq("sleep_type", "Nap").gte("start_time", today_start).not_.is_("end_time", "null").execute()
today_naps = pd.DataFrame(naps_res.data)

total_day_mins = 0
last_nap_mins = 0
if not today_naps.empty:
    today_naps["start_dt"] = pd.to_datetime(today_naps["start_time"])
    today_naps["end_dt"] = pd.to_datetime(today_naps["end_time"])
    today_naps["dur"] = (today_naps["end_dt"] - today_naps["start_dt"]).dt.total_seconds() / 60
    total_day_mins = int(today_naps["dur"].sum())
    last_nap_mins = int(today_naps.iloc[-1]["dur"])

mins_awake = 0
if not active_sleep and last_wake:
    last_end_dt = datetime.fromisoformat(last_wake["end_time"]).astimezone(TZ)
    mins_awake = int((now - last_end_dt).total_seconds() / 60)

# --- RECOMMENDATION ENGINE ---
def get_recommendation(active_sleep, mins_awake, last_nap_mins, total_day_mins, now):
    if active_sleep:
        start_dt = datetime.fromisoformat(active_sleep["start_time"]).astimezone(TZ)
        asleep_mins = int((now - start_dt).total_seconds() / 60)
        if active_sleep["sleep_type"] == "Nap":
            if asleep_mins >= 90:
                return "⏰ **Wake Gently:** Approaching 90-min single-nap cap to protect tonight's sleep pressure."
            if total_day_mins + asleep_mins >= 175:
                return "🛑 **Cap Nap Soon:** Total day sleep is near ~3 hrs. Wake gently to prevent a split night."
            if 18 <= asleep_mins <= 32:
                return "👀 **Cycle Transition Zone:** Pause 5 mins if he stirs. If rescuing, cap attempt at 10–15 mins."
        return f"💤 **Currently Asleep ({asleep_mins}m):** Hold steady."

    target_ww = 105 if (0 < last_nap_mins < 35) else 120
    if now.hour >= 17 and now.minute >= 35:
        return f"🌙 **Final Stretch ({mins_awake}m awake):** No naps after 5:35 PM. Target bedtime **7:15–7:45 PM**."
    if mins_awake < 80:
        return f"🔄 **Change Scenery ({mins_awake}m / {target_ww}m WW):** Too early for a nap. Switch rooms, step outside, or do floor play."
    if 80 <= mins_awake < target_ww - 10:
        return f"⚡ **Watch Boredom vs. Tired ({mins_awake}m / {target_ww}m WW):** Lower stimulation; wind-down starts in **{target_ww - 10 - mins_awake}m**."
    if target_ww - 10 <= mins_awake <= target_ww + 5:
        return f"🎯 **Sweet Spot Window ({mins_awake}m awake):** Start 10-min dark wind-down now. Abort & reset outside if screeching past 5m."
    return f"🚨 **Overtired Risk ({mins_awake}m awake):** Past {target_ww}m target. Use carrier/motion/rocking to get him down calmly."

st.title("🍼 Calvin Sleep & Mood War Room")
parent = st.radio("Logging as:", ["Daniel", "Ashley"], horizontal=True)

c1, c2, c3 = st.columns(3)
c1.metric("State", "Asleep" if active_sleep else f"Awake ({mins_awake}m)")
c2.metric("Day Sleep", f"{total_day_mins}m / 180m")
c3.metric("Naps Today", f"{len(today_naps)} / 4")

st.info(get_recommendation(active_sleep, mins_awake, last_nap_mins, total_day_mins, now))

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
    mood = st.selectbox("Mood / Event", ["Fussy / Bored", "Cortisol Screech", "Crib Dance / Wired", "Night Party (Awake)", "Happy / Content"])
    action = st.text_input("Action taken", placeholder="e.g., outside reset, carrier, teether")
    if st.button("📌 Log Mood Event", use_container_width=True):
        db.table("mood_logs").insert({
            "timestamp": now.isoformat(),
            "mood_tag": mood,
            "mins_awake": mins_awake,
            "logged_by": parent,
            "action_taken": action
        }).execute()
        st.success(f"Logged '{mood}' at {mins_awake}m awake.")

# --- BACKDATE / CUSTOM TIME EXPANDER ---
with st.expander("⏱️ Log Past Sleep or Wake Time"):
    mode = st.radio(
        "What do you need to log?",
        ["Woke Up Earlier (Set Wake Time)", "Fell Asleep Earlier (Start Active Timer)", "Completed Past Nap / Night"],
        horizontal=False
    )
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
                # Creates a baseline record so wake-window counts cleanly from wake_dt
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

# --- LIVE TIMELINE ---
st.subheader("Today's Mood & Discrepancy Log")
mood_res = db.table("mood_logs").select("*").gte("timestamp", today_start).order("timestamp", desc=True).execute()
if mood_res.data:
    df = pd.DataFrame(mood_res.data)
    df["Time"] = pd.to_datetime(df["timestamp"]).dt.tz_convert(TZ).dt.strftime("%I:%M %p")
    st.dataframe(df[["Time", "mood_tag", "mins_awake", "logged_by", "action_taken"]], use_container_width=True, hide_index=True)
else:
    st.caption("No mood events logged yet today.")
