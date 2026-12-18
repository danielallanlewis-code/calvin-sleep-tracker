import streamlit as st
from supabase import create_client
from datetime import datetime, timedelta, date
import pandas as pd
import altair as alt
import pytz
import urllib.request

st.set_page_config(page_title="Calvin Sleep War Room", page_icon="🍼", layout="centered")
TZ = pytz.timezone("America/New_York")
CALVIN_DOB = date(2026, 7, 12)

# --- FERBER PROGRESSIVE CHECK-IN SCHEDULE (MINUTES) ---
FERBER_SCHEDULES = {
    1: [3, 5, 10],
    2: [5, 10, 12],
    3: [10, 12, 15],
    4: [12, 15, 17],
    5: [15, 17, 20],
    6: [15, 20, 20],
    7: [20, 20, 20],
}

def get_ferber_checkins(elapsed_mins, day_num):
    schedule = FERBER_SCHEDULES.get(day_num, [20, 20, 20])
    cum = 0
    for idx, gap in enumerate(schedule):
        cum += gap
        if elapsed_mins < cum:
            return idx + 1, gap, cum, cum - elapsed_mins
    last_gap = schedule[-1]
    extra = elapsed_mins - cum
    repeats = (extra // last_gap) + 1
    next_due = cum + (repeats * last_gap)
    return len(schedule) + repeats, last_gap, next_due, next_due - elapsed_mins

# --- CUSTOM CSS TO PREVENT METRIC ELLIPSIS TRUNCATION ---
st.markdown(
    """
    <style>
    [data-testid="stMetricValue"] {
        font-size: 1.35rem !important;
        line-height: 1.2 !important;
        white-space: normal !important;
        overflow: visible !important;
        text-overflow: unset !important;
    }
    [data-testid="stMetricValue"] > div {
        white-space: normal !important;
        overflow: visible !important;
        text-overflow: unset !important;
    }
    [data-testid="stMetricLabel"] {
        font-size: 0.85rem !important;
    }
    [data-testid="stMetricDelta"] {
        font-size: 0.8rem !important;
    }
    </style>
    """,
    unsafe_allow_html=True
)

STANDARD_ACTIONS = [
    "Outside / Fresh Air Reset",
    "New Room / Toy Switch",
    "WFH Station Swap (5–10m)",
    "Car Ride / Errands",
    "Dark Room / Fan Wind-Down",
    "Crib Pause / Parent Breather (3–5m)",
    "Feed Offered / Refused",
    "Early Wind-Down / Bedtime Reading",
    "Carrier / Motion Rocking",
    "Feed / Top-Off",
    "Diaper Change",
    "Teether / Pain Relief",
    "Aborted Crib (5m Reset)",
    "Ferber Check-In",
    "No Action Needed"
]

ACTION_ALIASES = {
    "Dark Bathroom + Fan": "Dark Room / Fan Wind-Down",
    "Dark Room Wind-Down": "Dark Room / Fan Wind-Down"
}

MOOD_OPTIONS = [
    "Fussy / Bored",
    "Wired / Fighting Sleep",
    "Cortisol Screech"
]

DIAPER_TYPES = [
    "Wet",
    "Dirty",
    "Wet + Dirty"
]

WIRED_TAGS = {"Wired / Fighting Sleep", "Crib Dance / Wired", "Night Party (Awake)"}
DAYTIME_BOREDOM_ACTIONS = {
    "New Room / Toy Switch",
    "WFH Station Swap (5–10m)",
    "Outside / Fresh Air Reset",
    "Carrier / Motion Rocking"
}
CALMING_SOOTHE_ACTIONS = {
    "Dark Room / Fan Wind-Down",
    "Carrier / Motion Rocking",
    "Outside / Fresh Air Reset",
    "Car Ride / Errands",
    "Early Wind-Down / Bedtime Reading"
}
ACTIVE_RESET_ACTIONS = DAYTIME_BOREDOM_ACTIONS | {"Car Ride / Errands", "Early Wind-Down / Bedtime Reading"}

def normalize_action(act_str):
    if not act_str:
        return ""
    return ACTION_ALIASES.get(act_str.strip(), act_str.strip())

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

# --- AGE-CALIBRATED OVERNIGHT QUALITY SCORER (0–100 + HIGH / MEDIOCRE / LOW TIER) ---
def score_overnight_quality(n_total_mins, n_longest_mins, n_wakes, n_awake_mins, n_false_start=False, age_months=5.0):
    if not n_total_mins or n_total_mins <= 0:
        return {
            "score": None,
            "tier": "No Data",
            "badge": "—",
            "efficiency": 0,
            "is_poor": False,
            "reason": "No overnight segments logged yet."
        }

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
        badge = "🟢 High"
    elif score >= 55:
        tier = "Mediocre Quality"
        badge = "🟡 Mediocre"
    else:
        tier = "Low Quality"
        badge = "🔴 Low"

    reasons = []
    if n_longest_mins < 150:
        reasons.append(f"longest stretch only {fmt_hm(n_longest_mins)}")
    if n_wakes >= 5:
        reasons.append(f"{n_wakes} wakes")
    elif n_wakes >= 3:
        reasons.append(f"{n_wakes} wakes")
    if efficiency < 83:
        reasons.append(f"{efficiency}% sleep efficiency ({n_awake_mins}m awake)")
    elif efficiency < 90:
        reasons.append(f"{efficiency}% efficiency")
    if n_false_start:
        reasons.append("≤45m false start")
    if n_total_mins < 570:
        reasons.append(f"total under 9h 30m ({fmt_hm(n_total_mins)})")

    if not reasons:
        reason_str = f"Consolidated {fmt_hm(n_longest_mins)} longest stretch at {efficiency}% sleep efficiency."
    else:
        reason_str = ", ".join(reasons).capitalize() + "."

    return {
        "score": score,
        "tier": tier,
        "badge": badge,
        "efficiency": efficiency,
        "is_poor": bool(score < 55),
        "reason": reason_str
    }

# --- AGE-ANCHORED DEVELOPMENTAL CURVE (JULY 12, 2026 DOB) ---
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

    awake_min = lerp(m0[1], m1[1])
    awake_mid = lerp(m0[2], m1[2])
    awake_max = lerp(m0[3], m1[3])
    n1_base = lerp(m0[4], m1[4])
    n2_base = lerp(m0[5], m1[5])
    n3_base = lerp(m0[6], m1[6])
    bed_base = lerp(m0[7], m1[7])
    day_cap = lerp(m0[8], m1[8])

    slot_bases = {1: n1_base, 2: n2_base, 3: n3_base, "bed": bed_base}
    slot_bounds = {
        1: (max(90, n1_base - 10), n1_base + 20),
        2: (max(105, n2_base - 10), n2_base + 20),
        3: (max(115, n3_base - 10), n3_base + 20),
        "bed": (max(130, bed_base - 10), bed_base + 25),
    }

    whole_m = int(age_days // 30.4375)
    rem_w = int((age_days % 30.4375) // 7)
    age_label = f"{whole_m}m {rem_w}w" if rem_w > 0 else f"{whole_m}m"

    return {
        "age_days": age_days,
        "age_months": round(age_months, 1),
        "age_label": age_label,
        "awake_min": awake_min,
        "awake_mid": awake_mid,
        "awake_max": awake_max,
        "slot_bases": slot_bases,
        "slot_bounds": slot_bounds,
        "day_cap": day_cap,
    }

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

# --- NTFY PUSH NOTIFICATION ENGINE (CROSS-DEVICE SUPABASE + MEMORY DEDUP) ---
@st.cache_resource
def get_sent_push_registry():
    return {}

def was_alert_sent_recently(dedup_key, window_hours=6):
    if not dedup_key:
        return False
    registry = get_sent_push_registry()
    now_dt = datetime.now(TZ)
    now_ts = now_dt.timestamp()

    stale_keys = [k for k, ts in registry.items() if now_ts - ts > window_hours * 3600]
    for k in stale_keys:
        del registry[k]
    if dedup_key in registry:
        return True

    try:
        cutoff_iso = (now_dt - timedelta(hours=window_hours)).isoformat()
        res = db.table("alert_logs").select("id").eq("dedup_key", dedup_key).gte("sent_at", cutoff_iso).limit(1).execute()
        if res.data:
            registry[dedup_key] = now_ts
            return True
    except Exception:
        pass
    return False

def record_sent_alert(dedup_key, title):
    if not dedup_key:
        return
    get_sent_push_registry()[dedup_key] = datetime.now(TZ).timestamp()
    try:
        db.table("alert_logs").insert({
            "dedup_key": dedup_key,
            "title": title,
            "sent_at": datetime.now(TZ).isoformat()
        }).execute()
    except Exception:
        pass

def send_ntfy_alert(title, message, priority="default", tags="baby_bottle", dedup_key=None):
    topic = st.secrets.get("NTFY_TOPIC", "").strip()
    if not topic:
        return False
    if dedup_key and was_alert_sent_recently(dedup_key):
        return False

    try:
        clean_title = title.encode("ascii", "ignore").decode("ascii").strip() or "Calvin Sleep War Room"
        req = urllib.request.Request(
            f"https://ntfy.sh/{topic}",
            data=message.encode("utf-8"),
            method="POST"
        )
        req.add_header("Title", clean_title)
        req.add_header("Priority", str(priority))
        req.add_header("Tags", tags)
        req.add_header("Click", "https://calvin-sleep.streamlit.app")
        urllib.request.urlopen(req, timeout=4)
        record_sent_alert(dedup_key, clean_title)
        return True
    except Exception:
        return False

# --- SMART MOBILE TIME PARSER ---
def resolve_mobile_time(t_val, now_dt):
    dt = TZ.localize(datetime.combine(now_dt.date(), t_val))
    if 1 <= t_val.hour <= 5 and now_dt.hour >= 12:
        pm_candidate = dt + timedelta(hours=12)
        if pm_candidate <= now_dt + timedelta(minutes=2):
            return pm_candidate
    if dt > now_dt + timedelta(minutes=2):
        dt -= timedelta(days=1)
    return dt

def classify_feed(start_dt, end_dt, learned_full_mins=4, is_overnight=False):
    dur_mins = max(1, int(round((end_dt - start_dt).total_seconds() / 60)))
    if is_overnight or start_dt.hour < 7:
        if dur_mins <= 3:
            return "Night Comfort / Snack", dur_mins
        return "Night Feed", dur_mins
    if dur_mins >= learned_full_mins:
        return "Full Feed", dur_mins
    return "Top-Off / Snack", dur_mins

# --- HUCKLEBERRY-STYLE 7:00 AM TO 6:59 AM VISUAL TIMELINE BUILDER ---
def build_huckleberry_timeline(win_start, win_end, sleep_df, feed_df, diaper_df, mood_df, active_sleep, now):
    day_end_dt = win_start + timedelta(hours=10, minutes=30)
    bg_df = pd.DataFrame([
        {
            "x0": win_start.isoformat(),
            "x1": day_end_dt.isoformat(),
            "zone": "Day Hours (7 AM – 5:30 PM)"
        },
        {
            "x0": day_end_dt.isoformat(),
            "x1": win_end.isoformat(),
            "zone": "Night Hours (5:30 PM – 7 AM)"
        }
    ])

    tracks = ["Sleep", "Feeds", "Diapers", "Moods"]
    track_bg_rows = []
    for tr in tracks:
        for _, b_row in bg_df.iterrows():
            track_bg_rows.append({
                "Track": tr,
                "x0": b_row["x0"],
                "x1": b_row["x1"],
                "Zone": b_row["zone"]
            })
    track_bg_df = pd.DataFrame(track_bg_rows)

    bar_rows = []
    point_rows = []

    if not sleep_df.empty:
        s_clip = sleep_df[(sleep_df["end_dt"] > win_start) & (sleep_df["start_dt"] < win_end)].copy()
        for _, r in s_clip.iterrows():
            s_dt = max(win_start, r["start_dt"])
            e_dt = min(win_end, r["end_dt"])
            s_kind = "Night Sleep" if r["sleep_type"] == "Night" else "Nap"
            bar_rows.append({
                "Track": "Sleep",
                "x0": s_dt.isoformat(),
                "x1": e_dt.isoformat(),
                "Category": s_kind,
                "Window": f"{r['start_dt'].strftime('%I:%M %p').lstrip('0')} – {r['end_dt'].strftime('%I:%M %p').lstrip('0')}",
                "Duration": fmt_hm(int(round(r["dur"]))),
                "By": r.get("logged_by", "")
            })

    if active_sleep and win_start <= now <= win_end:
        as_dt = datetime.fromisoformat(active_sleep["start_time"]).astimezone(TZ)
        if now > win_start and as_dt < win_end:
            s_dt = max(win_start, as_dt)
            dur_m = max(2, int(round((now - s_dt).total_seconds() / 60)))
            s_kind = "Night Sleep" if active_sleep["sleep_type"] == "Night" else "Nap"
            bar_rows.append({
                "Track": "Sleep",
                "x0": s_dt.isoformat(),
                "x1": now.isoformat(),
                "Category": s_kind,
                "Window": f"{as_dt.strftime('%I:%M %p').lstrip('0')} – Now (Active)",
                "Duration": fmt_hm(dur_m),
                "By": active_sleep.get("logged_by", "")
            })

    if not feed_df.empty:
        f_clip = feed_df[(feed_df["end_dt"] > win_start) & (feed_df["start_dt"] < win_end)].copy()
        for _, r in f_clip.iterrows():
            s_dt = max(win_start, r["start_dt"])
            e_dt = min(win_end, r["end_dt"])
            vis_end = max(e_dt, min(win_end, s_dt + timedelta(minutes=5)))
            bar_rows.append({
                "Track": "Feeds",
                "x0": s_dt.isoformat(),
                "x1": vis_end.isoformat(),
                "Category": r["feed_type"],
                "Window": f"{r['start_dt'].strftime('%I:%M %p').lstrip('0')} – {r['end_dt'].strftime('%I:%M %p').lstrip('0')}",
                "Duration": f"{int(round(r['dur']))}m",
                "By": r.get("logged_by", "")
            })

    if not diaper_df.empty:
        d_clip = diaper_df[(diaper_df["ts_dt"] >= win_start) & (diaper_df["ts_dt"] <= win_end)].copy()
        for _, r in d_clip.iterrows():
            point_rows.append({
                "Track": "Diapers",
                "x": r["ts_dt"].isoformat(),
                "Category": r["diaper_type"],
                "Time": r["ts_dt"].strftime("%I:%M %p").lstrip("0"),
                "Detail": r["diaper_type"],
                "By": r.get("logged_by", "")
            })

    if not mood_df.empty:
        m_clip = mood_df[(mood_df["ts_dt"] >= win_start) & (mood_df["ts_dt"] <= win_end)].copy()
        for _, r in m_clip.iterrows():
            point_rows.append({
                "Track": "Moods",
                "x": r["ts_dt"].isoformat(),
                "Category": r["mood_tag"],
                "Time": r["ts_dt"].strftime("%I:%M %p").lstrip("0"),
                "Detail": f"{r['mood_tag']} ({r.get('action_taken', '')})",
                "By": r.get("logged_by", "")
            })

    tick_vals = [(win_start + timedelta(hours=h)).isoformat() for h in range(0, 25, 3)]
    x_scale = alt.Scale(domain=[win_start.isoformat(), win_end.isoformat()])
    y_scale = alt.Scale(domain=tracks)

    bg_layer = (
        alt.Chart(track_bg_df)
        .mark_rect(stroke="#333a48", strokeWidth=0.6)
        .encode(
            x=alt.X(
                "x0:T",
                scale=x_scale,
                axis=alt.Axis(
                    values=tick_vals,
                    format="%-I %p",
                    title=None,
                    labelColor="#cbd5e1",
                    gridColor="#334155",
                    gridDash=[2, 2]
                )
            ),
            x2="x1:T",
            y=alt.Y(
                "Track:N",
                scale=y_scale,
                axis=alt.Axis(title=None, labelColor="#f8fafc", labelFontWeight="bold", ticks=False)
            ),
            color=alt.Color(
                "Zone:N",
                scale=alt.Scale(
                    domain=["Day Hours (7 AM – 5:30 PM)", "Night Hours (5:30 PM – 7 AM)"],
                    range=["#252b37", "#121722"]
                ),
                legend=alt.Legend(orient="bottom", title=None, labelColor="#cbd5e1", columns=2)
            )
        )
    )

    layers = [bg_layer]

    color_domain = [
        "Nap", "Night Sleep",
        "Full Feed", "Top-Off / Snack", "Night Feed", "Night Comfort / Snack",
        "Wet", "Dirty", "Wet + Dirty",
        "Fussy / Bored", "Cortisol Screech", "Wired / Fighting Sleep"
    ]
    color_range = [
        "#38bdf8", "#6366f1",
        "#fb7185", "#fda4af", "#f97316", "#fdba74",
        "#2dd4bf", "#facc15", "#eab308",
        "#e879f9", "#ef4444", "#a855f7"
    ]

    if bar_rows:
        bars_df = pd.DataFrame(bar_rows)
        bars_layer = (
            alt.Chart(bars_df)
            .mark_bar(cornerRadius=4, height=22)
            .encode(
                x=alt.X("x0:T", scale=x_scale),
                x2="x1:T",
                y=alt.Y("Track:N", scale=y_scale),
                color=alt.Color(
                    "Category:N",
                    scale=alt.Scale(domain=color_domain, range=color_range),
                    legend=alt.Legend(orient="bottom", title=None, labelColor="#cbd5e1", columns=3)
                ),
                tooltip=["Track:N", "Category:N", "Window:N", "Duration:N", "By:N"]
            )
        )
        layers.append(bars_layer)

    if point_rows:
        pts_df = pd.DataFrame(point_rows)
        pts_layer = (
            alt.Chart(pts_df)
            .mark_point(filled=True, size=115, shape="diamond", stroke="#0f172a", strokeWidth=1)
            .encode(
                x=alt.X("x:T", scale=x_scale),
                y=alt.Y("Track:N", scale=y_scale),
                color=alt.Color(
                    "Category:N",
                    scale=alt.Scale(domain=color_domain, range=color_range),
                    legend=None
                ),
                tooltip=["Track:N", "Time:N", "Detail:N", "By:N"]
            )
        )
        layers.append(pts_layer)

    if win_start <= now <= win_end:
        now_df = pd.DataFrame([{"now_x": now.isoformat(), "Label": f"Now ({now.strftime('%I:%M %p').lstrip('0')})"}])
        now_rule = (
            alt.Chart(now_df)
            .mark_rule(color="#f43f5e", strokeWidth=2)
            .encode(
                x=alt.X("now_x:T", scale=x_scale),
                tooltip=["Label:N"]
            )
        )
        layers.append(now_rule)

    chart = (
        alt.layer(*layers)
        .resolve_scale(color="independent")
        .properties(height=210)
        .configure_view(strokeWidth=0)
    )
    return chart

# --- MORNING OVERNIGHT DEBRIEF (5:30 PM – 7:00 AM) & TODAY'S GAME PLAN ---
def build_morning_overnight_debrief(
    now, sleep_df, feed_df, diaper_df, mood_df, active_sleep,
    slot_targets, sleep_debt_trim, best_calm_act, best_bored_act,
    learned_day_feed_gap, learned_diaper_gap, morning_wake_str, dev_profile, dynamic_awake_goal
):
    anchor_7am = now.replace(hour=7, minute=0, second=0, microsecond=0)
    night_start = anchor_7am - timedelta(hours=13, minutes=30)
    night_end = anchor_7am

    n_total_mins = 0
    n_longest_mins = 0
    n_wakes = 0
    n_false_start = False
    n_bed_str = "Not logged"
    n_awake_mins = 0
    n_segs_list = []

    if not sleep_df.empty:
        overlap_s = sleep_df[
            (sleep_df["end_dt"] > night_start)
            & (sleep_df["start_dt"] < night_end)
            & (~sleep_df["notes"].fillna("").str.contains("morning wake anchor"))
        ].sort_values("start_dt")

        for _, r in overlap_s.iterrows():
            s_c = max(night_start, r["start_dt"])
            e_c = min(night_end, r["end_dt"])
            dur_c = max(0, int(round((e_c - s_c).total_seconds() / 60)))
            if dur_c > 0:
                n_segs_list.append((s_c, e_c, dur_c, r["sleep_type"]))

    if active_sleep and active_sleep.get("sleep_type") == "Night":
        as_dt = datetime.fromisoformat(active_sleep["start_time"]).astimezone(TZ)
        if as_dt < night_end and now > night_start:
            s_c = max(night_start, as_dt)
            e_c = min(night_end, now)
            dur_c = max(0, int(round((e_c - s_c).total_seconds() / 60)))
            if dur_c > 0:
                n_segs_list.append((s_c, e_c, dur_c, "Night"))

    if n_segs_list:
        n_segs_list.sort(key=lambda x: x[0])
        n_bed_str = n_segs_list[0][0].strftime("%I:%M %p").lstrip("0")
        n_total_mins = sum(x[2] for x in n_segs_list)
        n_longest_mins = max(x[2] for x in n_segs_list)
        n_wakes = max(0, len(n_segs_list) - 1)
        n_false_start = bool(n_segs_list[0][2] <= 45)
        span_end = min(night_end, now) if now < night_end else night_end
        if span_end > n_segs_list[0][0]:
            total_night_span = int((span_end - n_segs_list[0][0]).total_seconds() / 60)
            n_awake_mins = max(0, total_night_span - n_total_mins)

    qual = score_overnight_quality(
        n_total_mins, n_longest_mins, n_wakes, n_awake_mins, n_false_start, dev_profile["age_months"]
    )

    n_feed_cnt = 0
    n_feed_mins = 0
    if not feed_df.empty:
        n_feeds = feed_df[(feed_df["end_dt"] > night_start) & (feed_df["start_dt"] < night_end)]
        n_feed_cnt = len(n_feeds)
        n_feed_mins = int(round(n_feeds["dur"].sum())) if not n_feeds.empty else 0

    n_diaper_str = "0💧/0💩"
    if not diaper_df.empty:
        n_diapers = diaper_df[(diaper_df["ts_dt"] >= night_start) & (diaper_df["ts_dt"] < night_end)]
        if not n_diapers.empty:
            w_c = sum("Wet" in str(t) for t in n_diapers["diaper_type"])
            d_c = sum("Dirty" in str(t) for t in n_diapers["diaper_type"])
            n_diaper_str = f"{w_c}💧/{d_c}💩"

    n_mood_cnt = 0
    if not mood_df.empty:
        n_moods = mood_df[(mood_df["ts_dt"] >= night_start) & (mood_df["ts_dt"] < night_end)]
        n_mood_cnt = len(n_moods)

    adjustments = []
    if n_total_mins > 0:
        if sleep_debt_trim > 0:
            trigger_desc = (
                f"total overnight sleep was **{fmt_hm(n_total_mins)}** (under 9h 30m)"
                if n_total_mins < 570
                else f"overnight sleep scored **{qual['score']}/100 ({qual['tier']})** ({qual['reason'].rstrip('.')})"
            )
            adjustments.append(
                f"**Recovery Trim Active (-{sleep_debt_trim}m WWs):** Although quantity was {fmt_hm(n_total_mins)}, {trigger_desc}—"
                f"so today's wake windows are trimmed by **{sleep_debt_trim}m** (targeting **~{fmt_hm(dynamic_awake_goal)}** awake) and N1/N2 are uncapped up to **120m**."
            )
        else:
            adjustments.append(
                f"**{qual['badge']} ({qual['score']}/100) — Full {dev_profile['age_label']} Windows Active:** "
                f"Overnight sleep hit **{fmt_hm(n_total_mins)}** (**{qual['efficiency']}%** efficiency, longest stretch **{fmt_hm(n_longest_mins)}**), "
                f"running full calibrated windows today (**N1 {slot_targets[1]}m → N2 {slot_targets[2]}m → N3+ {slot_targets[3]}m → Bed {slot_targets['bed']}m**) "
                f"with automatic scaled trims after any short nap (<45m)."
            )
    else:
        adjustments.append(
            f"**Baseline Pacing Active:** Running calibrated windows (**N1 {slot_targets[1]}m → N2 {slot_targets[2]}m → N3+ {slot_targets[3]}m → Bed {slot_targets['bed']}m**) "
            f"targeting **~{fmt_hm(dynamic_awake_goal)}** daily awake time."
        )

    if n_false_start:
        adjustments.append(
            "**False-Start Watch:** Last night's first stretch ended ≤45m—if Calvin logs 3+ fussy resets past 85m awake today, the app will trigger an **Early Sleep Pivot**."
        )
    else:
        adjustments.append(
            f"**WFH Reset & Cadence:** Rotate stations every 5–10m or use inward carrier on early boredom (**{best_bored_act}**); "
            f"switch to **{best_calm_act}** if overstimulated. Feeds paced at **~{learned_day_feed_gap}m** and diapers at **~{int(learned_diaper_gap * 0.85)}m**."
        )

    window_label = f"{night_start.strftime('%b %d')} 5:30 PM – {night_end.strftime('%b %d')} 7:00 AM"
    return {
        "window_label": window_label,
        "n_total_mins": n_total_mins,
        "n_longest_mins": n_longest_mins,
        "n_wakes": n_wakes,
        "n_bed_str": n_bed_str,
        "n_awake_mins": n_awake_mins,
        "n_feed_cnt": n_feed_cnt,
        "n_feed_mins": n_feed_mins,
        "n_diaper_str": n_diaper_str,
        "n_mood_cnt": n_mood_cnt,
        "morning_wake_str": morning_wake_str,
        "quality": qual,
        "adjustments": adjustments
    }

# --- EVENING DAYTIME DEBRIEF (7:00 AM – 5:30 PM) & TONIGHT'S GAME PLAN ---
def build_evening_daytime_debrief(
    now, sleep_df, feed_df, diaper_df, mood_df, active_sleep,
    slot_targets, sleep_debt_trim, best_calm_act,
    learned_day_feed_gap, learned_night_feed_gap, target_val, pace_label, day_cap
):
    day_start = now.replace(hour=7, minute=0, second=0, microsecond=0)
    if now.hour < 7:
        day_start -= timedelta(days=1)
    day_end = day_start + timedelta(hours=10, minutes=30)

    d_nap_count = 0
    d_nap_mins = 0
    d_rescued_cnt = 0
    d_longest_nap = 0

    if not sleep_df.empty:
        d_naps = sleep_df[
            (sleep_df["sleep_type"] == "Nap")
            & (sleep_df["end_dt"] > day_start)
            & (sleep_df["start_dt"] < day_end)
        ].sort_values("start_dt")
        for _, r in d_naps.iterrows():
            s_c = max(day_start, r["start_dt"])
            e_c = min(day_end, r["end_dt"])
            dur_c = max(0, int(round((e_c - s_c).total_seconds() / 60)))
            if dur_c > 0:
                d_nap_count += 1
                d_nap_mins += dur_c
                d_longest_nap = max(d_longest_nap, dur_c)
                if bool(r.get("rescued", False)):
                    d_rescued_cnt += 1

    if active_sleep and active_sleep.get("sleep_type") == "Nap":
        as_dt = datetime.fromisoformat(active_sleep["start_time"]).astimezone(TZ)
        if as_dt < day_end and now > day_start:
            s_c = max(day_start, as_dt)
            e_c = min(day_end, now)
            dur_c = max(0, int(round((e_c - s_c).total_seconds() / 60)))
            if dur_c > 0:
                d_nap_count += 1
                d_nap_mins += dur_c
                d_longest_nap = max(d_longest_nap, dur_c)
                if bool(active_sleep.get("rescued", False)):
                    d_rescued_cnt += 1

    eval_end = min(now, day_end)
    elapsed_day_mins = max(0, int((eval_end - day_start).total_seconds() / 60))
    d_awake_mins = max(0, elapsed_day_mins - d_nap_mins)

    d_feed_cnt = 0
    d_feed_mins = 0
    if not feed_df.empty:
        d_feeds = feed_df[(feed_df["end_dt"] > day_start) & (feed_df["start_dt"] < day_end)]
        d_feed_cnt = len(d_feeds)
        d_feed_mins = int(round(d_feeds["dur"].sum())) if not d_feeds.empty else 0

    d_diaper_str = "0💧/0💩"
    if not diaper_df.empty:
        d_diapers = diaper_df[(diaper_df["ts_dt"] >= day_start) & (diaper_df["ts_dt"] < day_end)]
        if not d_diapers.empty:
            w_c = sum("Wet" in str(t) for t in d_diapers["diaper_type"])
            d_c = sum("Dirty" in str(t) for t in d_diapers["diaper_type"])
            d_diaper_str = f"{w_c}💧/{d_c}💩"

    d_fussy_cnt = 0
    d_screech_cnt = 0
    d_aborted_cnt = 0
    if not mood_df.empty:
        d_moods = mood_df[(mood_df["ts_dt"] >= day_start) & (mood_df["ts_dt"] < day_end)]
        if not d_moods.empty:
            d_fussy_cnt = int((d_moods["mood_tag"] == "Fussy / Bored").sum())
            d_screech_cnt = int((d_moods["mood_tag"] == "Cortisol Screech").sum())
            d_aborted_cnt = int((d_moods["action_taken"].fillna("").str.strip() == "Aborted Crib (5m Reset)").sum())

    tonight_plan = []
    bed_display = target_val if ("Final Stretch" in pace_label or "Bedtime" in pace_label) else ("6:15 PM – 6:45 PM" if sleep_debt_trim > 0 else "6:30 PM – 7:15 PM")
    if d_aborted_cnt >= 1 and d_nap_count == 3:
        tonight_plan.append(
            f"**3-Nap Early Bedtime Pivot Active ({d_aborted_cnt}x Aborted Nap):** Skipping Nap #4 today—aim for an early bedtime around **{bed_display}** with calm, dark wind-down (**{best_calm_act}**) to prevent overtiredness."
        )
    elif d_nap_mins < 140 or d_screech_cnt >= 1:
        tonight_plan.append(
            f"**High Sleep Pressure Tonight ({fmt_hm(d_nap_mins)} day sleep / {d_screech_cnt} screeches):** Aim for an early bedtime around **{bed_display}** and keep pre-bed wind-down dark and low-stimulation (**{best_calm_act}**)."
        )
    elif d_nap_mins > day_cap:
        tonight_plan.append(
            f"**High Daytime Sleep ({fmt_hm(d_nap_mins)} / {day_cap}m cap):** Ensure a full **{slot_targets['bed']}m** final wake window before putting down (**{bed_display}**) so he has enough sleep pressure to prevent a split night."
        )
    else:
        tonight_plan.append(
            f"**Balanced Daytime Load ({fmt_hm(d_nap_mins)} across {d_nap_count} naps):** Target bedtime around **{bed_display}** (with scaled trim if final nap was <45m)."
        )

    tonight_plan.append(
        f"**Three-Tier Overnight Wake Plan (5:30 PM – 7:00 AM):** Soothe ≤45m false starts in pitch darkness only; at **100–{learned_night_feed_gap - 1}m** since last feed try 3–5m dark soothing first with nurse fallback if escalating; at **≥{learned_night_feed_gap}m** nurse immediately in the dark (unlatch around 5–6m once active swallowing slows)."
    )

    window_label = f"{day_start.strftime('%b %d')} 7:00 AM – 5:30 PM"
    return {
        "window_label": window_label,
        "d_nap_count": d_nap_count,
        "d_nap_mins": d_nap_mins,
        "d_rescued_cnt": d_rescued_cnt,
        "d_longest_nap": d_longest_nap,
        "d_awake_mins": d_awake_mins,
        "d_feed_cnt": d_feed_cnt,
        "d_feed_mins": d_feed_mins,
        "d_diaper_str": d_diaper_str,
        "d_fussy_cnt": d_fussy_cnt,
        "d_screech_cnt": d_screech_cnt,
        "d_aborted_cnt": d_aborted_cnt,
        "tonight_plan": tonight_plan
    }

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

# --- DYNAMIC AGE-ANCHORED + 7-DAY TEMPERAMENT LEARNING ENGINE ---
def analyze_intelligence(sleep_df, mood_df, feed_df, diaper_df, now, dev_profile):
    slot_targets = dict(dev_profile["slot_bases"])
    slot_deltas = {1: 0, 2: 0, 3: 0, "bed": 0}
    sample_count = 0
    best_calm_action = "Dark Room / Fan Wind-Down"
    best_boredom_action = "WFH Station Swap (5–10m)"
    action_stats = []
    overnight_insights = []
    cross_correlations = {}
    feed_nap_scatter = []

    learned_day_feed_gap = 145
    learned_night_feed_gap = 150
    learned_diaper_gap = 120
    feed_gap_learned = False
    diaper_gap_learned = False

    if not feed_df.empty and len(feed_df) >= 2:
        f_sorted = feed_df.sort_values("start_dt").reset_index(drop=True)
        day_gaps = []
        night_gaps = []
        for i in range(1, len(f_sorted)):
            prev_f = f_sorted.iloc[i - 1]
            curr_f = f_sorted.iloc[i]
            gap = (curr_f["start_dt"] - prev_f["end_dt"]).total_seconds() / 60
            if 60 <= gap <= 360:
                if prev_f["feed_type"] not in {"Night Feed", "Night Comfort / Snack"} and (7 <= prev_f["end_dt"].hour < 21):
                    if prev_f["feed_type"] == "Full Feed" or prev_f["dur"] >= 4:
                        day_gaps.append(gap)
                elif prev_f["feed_type"] == "Night Feed" or prev_f["dur"] >= 4:
                    night_gaps.append(gap)

        if len(day_gaps) >= 3:
            learned_day_feed_gap = max(110, min(195, int(pd.Series(day_gaps).median())))
            feed_gap_learned = True
        if len(night_gaps) >= 2:
            learned_night_feed_gap = max(130, min(240, int(pd.Series(night_gaps).median())))

    if not diaper_df.empty and len(diaper_df) >= 3:
        d_sorted = diaper_df.sort_values("ts_dt").reset_index(drop=True)
        d_gaps = []
        for i in range(1, len(d_sorted)):
            prev_d = d_sorted.iloc[i - 1]
            curr_d = d_sorted.iloc[i]
            gap = (curr_d["ts_dt"] - prev_d["ts_dt"]).total_seconds() / 60
            if 45 <= gap <= 240 and (7 <= prev_d["ts_dt"].hour < 21):
                d_gaps.append(gap)
        if len(d_gaps) >= 3:
            learned_diaper_gap = max(85, min(165, int(pd.Series(d_gaps).median())))
            diaper_gap_learned = True

    overtired_times = []
    meltdown_awakes = []
    screech_times = []
    aborted_7d_count = 0
    late_aborted_7d_count = 0
    wired_7d_count = 0
    screech_7d_count = 0
    natural_3nap_days_7d = 0

    if not mood_df.empty:
        overtired_df = mood_df[mood_df["mood_tag"].isin({"Cortisol Screech"} | WIRED_TAGS)]
        overtired_times = overtired_df["ts_dt"].tolist()
        screech_df = mood_df[(mood_df["mood_tag"] == "Cortisol Screech") & (mood_df["mins_awake"] >= 75)]
        if not screech_df.empty:
            meltdown_awakes = screech_df["mins_awake"].tolist()
        screech_times = mood_df[mood_df["mood_tag"] == "Cortisol Screech"]["ts_dt"].tolist()
        screech_7d_count = len(screech_times)

        wired_7d_count = int(mood_df["mood_tag"].isin(WIRED_TAGS).sum())
        aborted_df = mood_df[mood_df["action_taken"].fillna("").str.strip() == "Aborted Crib (5m Reset)"]
        aborted_7d_count = len(aborted_df)
        if not aborted_df.empty:
            late_aborted_7d_count = int((aborted_df["ts_dt"].dt.hour >= 15).sum())

    updated_sleep = False
    recent_cutoff = now - timedelta(days=3)
    today_sleep_day = (now - timedelta(hours=7)).date()
    clean_day_awake_totals = []

    if not sleep_df.empty and len(sleep_df) >= 2:
        df = sleep_df.sort_values("start_dt").reset_index(drop=True)
        df["sleep_day"] = (df["start_dt"] - timedelta(hours=7)).dt.date
        slot_samples = {1: [], 2: [], 3: [], "bed": []}
        recent_samples = {1: [], 2: [], 3: [], "bed": []}
        early_samples = {1: [], 2: [], 3: [], "bed": []}

        for day_val, day_grp in df.groupby("sleep_day"):
            day_grp = day_grp.sort_values("start_dt").reset_index(drop=True)
            nap_num = 0
            for i in range(1, len(day_grp)):
                prev_row = day_grp.iloc[i - 1]
                curr_row = day_grp.iloc[i]
                ww = (curr_row["start_dt"] - prev_row["end_dt"]).total_seconds() / 60
                if not (85 <= ww <= 240):
                    continue

                had_meltdown = any(
                    abs((curr_row["start_dt"] - m_ts).total_seconds()) <= 1800
                    for m_ts in overtired_times
                )
                if had_meltdown:
                    continue

                bucket = None
                if curr_row["sleep_type"] == "Nap":
                    nap_num += 1
                    bucket = 1 if nap_num == 1 else (2 if nap_num == 2 else 3)
                elif curr_row["sleep_type"] == "Night" and (curr_row["start_dt"].hour > 17 or (curr_row["start_dt"].hour == 17 and curr_row["start_dt"].minute >= 30)):
                    bucket = "bed"

                if bucket is not None:
                    slot_samples[bucket].append(ww)
                    if curr_row["start_dt"] >= recent_cutoff:
                        recent_samples[bucket].append(ww)
                    else:
                        early_samples[bucket].append(ww)

            day_naps = day_grp[day_grp["sleep_type"] == "Nap"]
            day_nights = day_grp[
                (day_grp["sleep_type"] == "Night")
                & (~day_grp["notes"].fillna("").str.contains("morning wake anchor"))
            ]
            if not day_nights.empty:
                if len(day_naps) == 3:
                    natural_3nap_days_7d += 1
                first_night = day_nights.iloc[0]
                last_night_seg = day_nights.iloc[-1]
                day_total = int(day_naps["dur"].sum()) if not day_naps.empty else 0
                last_ww = None
                if not day_naps.empty and first_night["start_dt"] > day_naps.iloc[-1]["end_dt"]:
                    last_ww = int((first_night["start_dt"] - day_naps.iloc[-1]["end_dt"]).total_seconds() / 60)
                false_start = bool(first_night["dur"] <= 45)
                longest_stretch = int(day_nights["dur"].max())
                total_night = int(day_nights["dur"].sum())
                wakes_cnt = max(0, len(day_nights) - 1)
                span_mins = max(total_night, int((last_night_seg["end_dt"] - first_night["start_dt"]).total_seconds() / 60))
                awake_night = max(0, span_mins - total_night)
                q_res = score_overnight_quality(
                    total_night, longest_stretch, wakes_cnt, awake_night, false_start, dev_profile["age_months"]
                )
                overnight_insights.append({
                    "day_total": day_total,
                    "last_ww": last_ww,
                    "false_start": false_start,
                    "longest_stretch": longest_stretch,
                    "total_night": total_night,
                    "quality_score": q_res["score"],
                    "efficiency": q_res["efficiency"]
                })

                if day_val < today_sleep_day and not day_naps.empty:
                    day_anchor_start = TZ.localize(datetime.combine(day_val, datetime.min.time())).replace(hour=7, minute=0)
                    morning_wakes = day_grp[(day_grp["sleep_type"] == "Night") & (day_grp["end_dt"] >= day_anchor_start - timedelta(minutes=30)) & (day_grp["end_dt"] <= day_anchor_start + timedelta(hours=3))]
                    wake_ref = morning_wakes.iloc[0]["end_dt"] if not morning_wakes.empty else (day_naps.iloc[0]["start_dt"] - timedelta(minutes=slot_targets[1]))
                    evening_nights = day_grp[(day_grp["sleep_type"] == "Night") & (day_grp["start_dt"] >= day_anchor_start + timedelta(hours=10))]
                    if not evening_nights.empty:
                        bed_ref = evening_nights.iloc[0]["start_dt"]
                        span_mins = int((bed_ref - wake_ref).total_seconds() / 60)
                        day_naps_in_span = day_naps[(day_naps["start_dt"] >= wake_ref) & (day_naps["end_dt"] <= bed_ref)]
                        nap_mins_in_span = int(day_naps_in_span["dur"].sum()) if not day_naps_in_span.empty else 0
                        clean_awake = span_mins - nap_mins_in_span
                        if 480 <= clean_awake <= 720:
                            clean_day_awake_totals.append(clean_awake)

        sample_count = sum(len(v) for v in slot_samples.values())
        bounds = dev_profile["slot_bounds"]
        for k, vals in slot_samples.items():
            if len(vals) >= 2:
                lo, hi = bounds[k]
                slot_targets[k] = max(lo, min(hi, int(pd.Series(vals).median())))
                updated_sleep = True
            if recent_samples[k] and early_samples[k]:
                slot_deltas[k] = int(round(pd.Series(recent_samples[k]).median() - pd.Series(early_samples[k]).median()))

        if wired_7d_count >= 2:
            for k in (2, 3, "bed"):
                lo, hi = bounds[k]
                slot_targets[k] = min(hi, slot_targets[k] + 10)
            updated_sleep = True

        if meltdown_awakes:
            med_meltdown = int(pd.Series(meltdown_awakes).median())
            safe_ceiling = max(bounds[3][0], med_meltdown - 5)
            if slot_targets[3] > safe_ceiling + 15:
                slot_targets[3] = safe_ceiling + 10
                updated_sleep = True
            if slot_targets["bed"] > safe_ceiling + 25:
                slot_targets["bed"] = safe_ceiling + 20
                updated_sleep = True

        unrescued_naps = df[(df["sleep_type"] == "Nap") & (df["rescued"] == False)].copy()
        if not unrescued_naps.empty:
            if not feed_df.empty:
                recent_fed_durs = []
                older_fed_durs = []
                for _, n_row in unrescued_naps.iterrows():
                    prior_feeds = feed_df[feed_df["end_dt"] <= n_row["start_dt"]]
                    if not prior_feeds.empty:
                        latest_f = prior_feeds.iloc[0]
                        gap_mins = int(round((n_row["start_dt"] - latest_f["end_dt"]).total_seconds() / 60))
                        if 0 <= gap_mins <= 240:
                            feed_nap_scatter.append({
                                "Mins Since Feed": gap_mins,
                                "Nap Duration (m)": int(round(n_row["dur"])),
                                "Feed Type": latest_f["feed_type"]
                            })
                        if gap_mins <= 45:
                            recent_fed_durs.append(n_row["dur"])
                        elif gap_mins <= 240:
                            older_fed_durs.append(n_row["dur"])
                if recent_fed_durs and older_fed_durs:
                    cross_correlations["feed_nap"] = (
                        int(pd.Series(recent_fed_durs).mean()),
                        len(recent_fed_durs),
                        int(pd.Series(older_fed_durs).mean()),
                        len(older_fed_durs)
                    )

            if not diaper_df.empty:
                fresh_diaper_durs = []
                older_diaper_durs = []
                for _, n_row in unrescued_naps.iterrows():
                    prior_diapers = diaper_df[diaper_df["ts_dt"] <= n_row["start_dt"]]
                    if not prior_diapers.empty:
                        d_gap = (n_row["start_dt"] - prior_diapers["ts_dt"].max()).total_seconds() / 60
                        if d_gap <= 90:
                            fresh_diaper_durs.append(n_row["dur"])
                        elif d_gap <= 300:
                            older_diaper_durs.append(n_row["dur"])
                if fresh_diaper_durs and older_diaper_durs:
                    cross_correlations["diaper_nap"] = (
                        int(pd.Series(fresh_diaper_durs).mean()),
                        len(fresh_diaper_durs),
                        int(pd.Series(older_diaper_durs).mean()),
                        len(older_diaper_durs)
                    )

    if not mood_df.empty:
        valid_m = mood_df[mood_df["action_taken"].fillna("").str.strip() != ""].copy()
        if not valid_m.empty:
            valid_m["norm_action"] = valid_m["action_taken"].apply(normalize_action)
            for act, grp in valid_m.groupby("norm_action"):
                uses = len(grp)
                fast_sleeps = 0
                solid_naps = 0
                calm_holds = 0
                for _, m_row in grp.iterrows():
                    had_followup_screech = any(
                        m_row["ts_dt"] < s_ts <= m_row["ts_dt"] + timedelta(minutes=30)
                        for s_ts in screech_times
                    )
                    if not had_followup_screech:
                        calm_holds += 1

                    if not sleep_df.empty:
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
                    "Calm Hold": f"{int((calm_holds / uses) * 100)}%" if uses else "0%",
                    "Asleep ≤20m": f"{int((fast_sleeps / uses) * 100)}%" if uses else "0%",
                    "Nap ≥35m": f"{int((solid_naps / uses) * 100)}%" if uses else "0%",
                    "_sleep_score": (fast_sleeps * 2 + solid_naps) / uses,
                    "_calm_score": calm_holds / uses
                })

            stats_df = pd.DataFrame(action_stats).sort_values(by=["_sleep_score", "Uses"], ascending=False)
            calm_candidates = [
                a for a in valid_m[valid_m["mood_tag"] == "Cortisol Screech"]["norm_action"].tolist()
                if a in CALMING_SOOTHE_ACTIONS
            ]
            if calm_candidates:
                best_calm_row = stats_df[stats_df["Action"].isin(calm_candidates)]
                if not best_calm_row.empty:
                    best_calm_action = best_calm_row.iloc[0]["Action"]

            bored_df = pd.DataFrame(action_stats).sort_values(by=["_calm_score", "Uses"], ascending=False)
            bored_candidates = [
                a for a in valid_m[valid_m["mood_tag"] == "Fussy / Bored"]["norm_action"].tolist()
                if a in DAYTIME_BOREDOM_ACTIONS
            ]
            if bored_candidates:
                best_bored_row = bored_df[bored_df["Action"].isin(bored_candidates)]
                if not best_bored_row.empty:
                    best_boredom_action = best_bored_row.iloc[0]["Action"]

            action_stats = stats_df.drop(columns=["_sleep_score", "_calm_score"]).to_dict("records")

    personal_awake_base = dev_profile["awake_mid"]
    if len(clean_day_awake_totals) >= 2:
        hist_med_awake = int(pd.Series(clean_day_awake_totals).median())
        personal_awake_base = int(round((dev_profile["awake_mid"] * 0.5) + (hist_med_awake * 0.5)))

    temperament_offset = 0
    if wired_7d_count >= 2:
        temperament_offset += 15
    if screech_7d_count >= 2:
        temperament_offset -= 15

    personal_awake_goal = max(
        dev_profile["awake_min"],
        min(dev_profile["awake_max"], personal_awake_base + temperament_offset)
    )

    def fmt_slot(label, key):
        d = slot_deltas.get(key, 0)
        arrow = f" (↑+{d}m)" if d >= 4 else (f" (↓{d}m)" if d <= -4 else "")
        return f"{label} {slot_targets[key]}m{arrow}"

    prefix = f"{dev_profile['age_label']} Calibrated ({sample_count} WWs)" if updated_sleep else f"{dev_profile['age_label']} baseline"
    feed_tag = f"Feed ~{learned_day_feed_gap}m" if feed_gap_learned else f"Feed {learned_day_feed_gap}m"
    diaper_tag = f"Diaper ~{learned_diaper_gap}m" if diaper_gap_learned else f"Diaper {learned_diaper_gap}m"
    calibration_note = (
        f"{prefix}: {fmt_slot('N1', 1)} → {fmt_slot('N2', 2)} → {fmt_slot('N3+', 3)} → {fmt_slot('Bed', 'bed')} • "
        f"{feed_tag} • {diaper_tag}"
    )

    transition_metrics = {
        "aborted_7d": aborted_7d_count,
        "late_aborted_7d": late_aborted_7d_count,
        "days_3nap_7d": natural_3nap_days_7d
    }

    return (
        slot_targets, calibration_note, best_calm_action, best_boredom_action,
        action_stats, overnight_insights, cross_correlations,
        learned_day_feed_gap, learned_night_feed_gap, learned_diaper_gap,
        transition_metrics, feed_nap_scatter, personal_awake_goal
    )

# --- 24-HOUR DAY & OVERNIGHT TRAJECTORY PREDICTOR (DAY-SLEEP PRESSURE BOOST) ---
def evaluate_day_trajectory(
    active_sleep, last_wake, last_end_dt, naps_today_count, last_nap_mins,
    last_nap_rescued, total_day_mins, day_awake_mins, slot_targets, now,
    is_overnight_hours, sleep_debt_trim=0, aborted_late_nap_today=False,
    aborted_current_ww=False, dev_profile=None
):
    day_cap = dev_profile["day_cap"] if dev_profile else 195
    next_nap_num = naps_today_count + 1
    bucket = 1 if next_nap_num == 1 else (2 if next_nap_num == 2 else 3)
    base_ww = slot_targets[bucket]

    midday_short_trim = 0
    if naps_today_count >= 1 and last_nap_mins > 0:
        midday_short_trim = get_short_nap_ww_trim(last_nap_mins, is_bedtime=False)
    rescue_fail_trim = -10 if aborted_current_ww else 0

    nap_floor = 95 if next_nap_num == 2 else 105
    base_ww = max(nap_floor, base_ww - sleep_debt_trim + midday_short_trim + rescue_fail_trim)

    if active_sleep:
        start_dt = datetime.fromisoformat(active_sleep["start_time"]).astimezone(TZ)
        if active_sleep["sleep_type"] == "Nap":
            rem_budget = max(20, day_cap - total_day_mins)
            if naps_today_count >= 3 or now.hour >= 16:
                max_cap = min(20 if sleep_debt_trim > 0 else 25, max(15, rem_budget))
                cap_time = start_dt + timedelta(minutes=max_cap)
                pace = f"4-Nap Bridge ({max_cap}m Cap)"
            elif naps_today_count in (0, 1):
                max_cap = min(120, rem_budget)
                cap_time = start_dt + timedelta(minutes=max_cap)
                pace = "3-Nap Pace (N1/N2 up to 120m)"
            else:
                clock_345 = now.replace(hour=15, minute=45, second=0, microsecond=0)
                dur_cap_dt = start_dt + timedelta(minutes=min(90, rem_budget))
                cap_time = min(clock_345, dur_cap_dt) if clock_345 > start_dt else dur_cap_dt
                pace = "3-Nap Final Nap (3:45 PM / 90m Cap)"
            return base_ww, "Max Cap", cap_time.strftime("%I:%M %p").lstrip("0"), pace, None
        return slot_targets["bed"], "Morning Anchor", "~7:00 AM", "Overnight Sleep", None

    if not last_end_dt:
        return base_ww, "Next Target", "Log wake time", "Awaiting Wake", None

    if is_overnight_hours:
        last_sleep_dur = 0
        if last_wake:
            ls_s = datetime.fromisoformat(last_wake["start_time"]).astimezone(TZ)
            ls_e = datetime.fromisoformat(last_wake["end_time"]).astimezone(TZ)
            last_sleep_dur = int((ls_e - ls_s).total_seconds() / 60)

        if last_wake and last_wake["sleep_type"] == "Night" and last_sleep_dur <= 45 and (now.hour > 17 or (now.hour == 17 and now.minute >= 30)):
            return 45, "Night Mode", "False Start", "Overnight Wake", None
        if 4 <= now.hour < 7:
            return 30, "Snooze Goal", "Hold till 6:45 AM", "Early Rising Zone", None
        return 60, "Night Mode", "Night Sleep", "Overnight Wake", None

    ideal_nap_dt = last_end_dt + timedelta(minutes=base_ww)
    rem_budget = max(0, day_cap - total_day_mins)

    earliest_bed_guard = now.replace(hour=18, minute=15 if sleep_debt_trim > 0 else 30, second=0, microsecond=0)
    gap_to_earliest_bed = int((earliest_bed_guard - last_end_dt).total_seconds() / 60)

    needs_bridge_nap = (
        naps_today_count in (2, 3)
        and not aborted_late_nap_today
        and gap_to_earliest_bed > 195
        and (now.hour < 16 or (now.hour == 16 and now.minute <= 15))
    )

    natural_3nap_complete = (
        naps_today_count == 3
        and not needs_bridge_nap
        and (
            total_day_mins >= 120
            or (last_end_dt.hour > 15 or (last_end_dt.hour == 15 and last_end_dt.minute >= 15))
        )
        and (last_end_dt.hour > 14 or (last_end_dt.hour == 14 and last_end_dt.minute >= 15))
    )

    allow_late_bridge = (
        naps_today_count in (2, 3)
        and not aborted_late_nap_today
        and not natural_3nap_complete
        and (day_awake_mins < 420 or needs_bridge_nap)
    )
    cutoff_dt = now.replace(hour=16, minute=35, second=0, microsecond=0) if allow_late_bridge else now.replace(hour=15, minute=45, second=0, microsecond=0)

    if (
        aborted_late_nap_today
        or natural_3nap_complete
        or ideal_nap_dt >= cutoff_dt
        or now >= cutoff_dt
        or (rem_budget < 15 and not needs_bridge_nap)
        or naps_today_count >= 4
    ):
        bed_ww = slot_targets["bed"]
        short_nap_trim = get_short_nap_ww_trim(last_nap_mins, is_bedtime=True) if naps_today_count >= 1 else 0

        day_pressure_boost = 0
        if total_day_mins >= 180:
            day_pressure_boost = 20
        elif total_day_mins >= 150:
            day_pressure_boost = 10

        if aborted_late_nap_today:
            bed_ww = max(145, bed_ww + 10 + day_pressure_boost)
        else:
            bed_ww = max(105, bed_ww + short_nap_trim + day_pressure_boost + rescue_fail_trim - sleep_debt_trim)

        proj_bed = last_end_dt + timedelta(minutes=bed_ww)
        if short_nap_trim <= -20 or aborted_late_nap_today or (natural_3nap_complete and total_day_mins < 140):
            earliest_bed = now.replace(hour=17, minute=45, second=0, microsecond=0)
        elif natural_3nap_complete:
            earliest_bed = now.replace(hour=18, minute=0, second=0, microsecond=0)
        else:
            earliest_bed = now.replace(hour=18, minute=15 if sleep_debt_trim > 0 else 30, second=0, microsecond=0)
        latest_bed = now.replace(hour=20, minute=30, second=0, microsecond=0)
        proj_bed = max(earliest_bed, min(latest_bed, proj_bed))
        effective_bed_ww = max(bed_ww, int((proj_bed - last_end_dt).total_seconds() / 60))

        adj_parts = []
        if short_nap_trim < 0 and not aborted_late_nap_today:
            adj_parts.append(f"{short_nap_trim}m short-nap")
        if day_pressure_boost > 0:
            adj_parts.append(f"+{day_pressure_boost}m day-sleep pressure")
        trim_label = f" ({', '.join(adj_parts)})" if adj_parts else ""
        pace_label = f"{naps_today_count}-Nap Day (Final Stretch{trim_label})"
        return effective_bed_ww, "Target Bedtime", proj_bed.strftime("%I:%M %p").lstrip("0"), pace_label, proj_bed

    if needs_bridge_nap:
        latest_bridge_dt = now.replace(hour=16, minute=15, second=0, microsecond=0)
        if ideal_nap_dt > latest_bridge_dt:
            ideal_nap_dt = latest_bridge_dt
            base_ww = max(95, int((ideal_nap_dt - last_end_dt).total_seconds() / 60))

    total_midday_adj = midday_short_trim + rescue_fail_trim
    adj_tag = f" ({total_midday_adj}m trim)" if total_midday_adj < 0 else ""

    if naps_today_count < 2:
        base_pace = "3-Nap Pace" if (last_nap_mins >= 45 or naps_today_count == 0) else "4-Nap Watch (Short N1)"
    elif naps_today_count == 2:
        base_pace = "3-Nap Micro-Bridge (20–25m Cap)" if needs_bridge_nap else ("3-Nap Day" if total_day_mins >= 95 else "4-Nap Bridge Day")
    else:
        base_pace = "4-Nap Micro-Bridge (15–20m Cap)" if needs_bridge_nap else "4-Nap Catnap Bridge"
    pace_label = f"{base_pace}{adj_tag}"

    return base_ww, f"Sweet Spot N{next_nap_num}", ideal_nap_dt.strftime("%I:%M %p").lstrip("0"), pace_label, ideal_nap_dt

# --- ALL-IN-ONE AUTOPILOT COMMAND ENGINE (FERBER + 5/3/3 OVERNIGHT SUPPORT) ---
def get_recommendation(
    active_sleep, last_wake, mins_awake, target_ww, total_day_mins,
    naps_today_count, last_nap_mins, day_awake_mins, now, recent_mood, best_calm,
    best_bored, pace_label, mins_since_feed, last_feed_type, mins_since_diaper,
    last_nap_rescued, hunger_threshold, learned_diaper_gap, next_feed_str,
    mins_until_feed, mins_until_diaper, feed_after_bedtime, bedtime_feed_time_str,
    bedtime_feed_done, is_overnight_hours, pre_nap_feed_time_str,
    ww_fussy_count, ww_screech_count, fatigue_override, post_feed_poop_check,
    feed_recently_refused, breather_active, aborted_late_nap_today, aborted_current_ww=False,
    aborted_time_str=None, live_night_sleep_mins=0, day_cap=195,
    ferber_enabled=False, ferber_day=1, ferber_start_dt=None, tonight_first_start_dt=None
):
    if active_sleep:
        start_dt = datetime.fromisoformat(active_sleep["start_time"]).astimezone(TZ)
        asleep_mins = max(0, int((now - start_dt).total_seconds() / 60))
        if active_sleep["sleep_type"] == "Nap":
            current_nap_num = naps_today_count + 1
            feed_after_wake = " • **Offer feed upon waking**" if (mins_until_feed is not None and mins_until_feed <= 45) else (f" • Next feed: **{next_feed_str}**" if next_feed_str != "Log feed" else "")
            if current_nap_num >= 4 and asleep_mins >= 20:
                return f"⏰ **WAKE HIM NOW (20m Bridge Cap):** End this 4th catnap now so bedtime stays locked around 6:30–7:00 PM.{feed_after_wake}"
            if current_nap_num in (1, 2) and asleep_mins >= 120:
                return f"⏰ **WAKE HIM NOW (120m Morning Cap):** Nap #{current_nap_num} hit 2 full hours. Wake gently to leave budget for afternoon sleep.{feed_after_wake}"
            if current_nap_num == 3 and (asleep_mins >= 90 or (now.hour == 15 and now.minute >= 45) or now.hour >= 16):
                return f"⏰ **WAKE HIM NOW (N3 Cutoff):** End Nap #3 now (90m / 3:45 PM cap) so bedtime stays locked in.{feed_after_wake}"
            if total_day_mins + asleep_mins >= (day_cap - 5):
                return f"🛑 **WAKE HIM NOW:** Total day sleep hit ~{fmt_hm(day_cap)}. Wake him gently now to prevent a split night.{feed_after_wake}"

            if ferber_enabled:
                cap_note = "uncapped up to 120m" if current_nap_num in (1, 2) else ("capped at 20m" if current_nap_num >= 4 else "capped at 3:45 PM / 90m")
                return f"💤 **Nap #{current_nap_num} Running ({asleep_mins}m • Ferber Mode):** Leave him undisturbed ({cap_note}). If he wakes under 45m, use the post-nap 15–20m wait timer.{feed_after_wake}"

            should_rescue = (
                ((current_nap_num <= 2) or (current_nap_num == 3 and total_day_mins < 95))
                and (total_day_mins < 135)
                and (now.hour < 15 or (now.hour == 15 and now.minute < 30))
            )
            if 18 <= asleep_mins <= 35:
                if should_rescue:
                    return (
                        f"👀 **Cycle Transition ({asleep_mins}m asleep) — RESCUE THIS NAP:** "
                        f"Pause 5m if he stirs; if he stays awake, rock/pat for up to 15m (if still awake past 15m, tap **❌ Aborted Nap** to auto-trim next WW).{feed_after_wake}"
                    )
                return (
                    f"👀 **Cycle Transition ({asleep_mins}m asleep) — DO NOT RESCUE:** "
                    f"Let him wake naturally on this late nap; bedtime will auto-trim if this nap stays under 45m.{feed_after_wake}"
                )
            cap_note = "uncapped up to 120m" if current_nap_num in (1, 2) else ("capped at 20m" if current_nap_num >= 4 else "capped at 3:45 PM / 90m")
            checkpoint_note = ""
            if asleep_mins < 18 and should_rescue:
                cp_dt = start_dt + timedelta(minutes=20)
                cp_str = cp_dt.strftime("%I:%M %p").lstrip("0")
                checkpoint_note = f" • 🎯 **Cycle checkpoint at {cp_str} (in {20 - asleep_mins}m)**"
            return f"💤 **Nap #{current_nap_num} Running ({asleep_mins}m):** Leave him undisturbed ({cap_note}).{checkpoint_note}{feed_after_wake}"
        else:
            total_hrs_asleep = round(max(asleep_mins, live_night_sleep_mins) / 60, 1)
            night_feed_note = f" • 5/3/3 feed rule active" if ferber_enabled else (f" • 100m soothe-check / {hunger_threshold}m nurse gate (**{next_feed_str}**)" if next_feed_str not in ("Log feed", "Due Now") else "")
            if 4 <= now.hour < 7:
                return f"🌅 **Morning Snooze Stretch ({total_hrs_asleep}h total night sleep):** Hold in the dark until **6:45–7:00 AM**; log wake-up at or after 6:30 AM to anchor today."
            if asleep_mins <= 45 and (now.hour > 17 or (now.hour == 17 and now.minute >= 30)):
                return f"🌙 **Night Sleep Started ({asleep_mins}m):** Watch the 35–45m mark. If he wakes, use Ferber check-ins (no feeding)."
            return f"💤 **Night Sleep Active ({total_hrs_asleep}h / {asleep_mins}m current stretch):** Hold steady—do not wake to feed.{night_feed_note}"

    # --- LIVE FERBER PUT-DOWN CHECK-IN PROMPT ---
    if ferber_enabled and ferber_start_dt:
        elapsed_f = max(0, int((now - ferber_start_dt).total_seconds() / 60))
        ci_num, ci_gap, _, mins_left = get_ferber_checkins(elapsed_f, ferber_day)
        if mins_left == 0:
            return f"🔔 **FERBER CHECK-IN #{ci_num} DUE NOW (Day {ferber_day} • {elapsed_f}m in crib):** Go in for 1–2m max, calm voice + gentle pat, **no pick-up / no feed**, then leave and reset."
        return f"⏳ **FERBER DAY {ferber_day} ACTIVE ({elapsed_f}m in crib):** Next check-in **#{ci_num}** ({ci_gap}m interval) in **{mins_left}m**. Tap **▶️ Fell Asleep Now** once he's out."

    is_hungry_due = (mins_since_feed is not None) and (mins_since_feed >= hunger_threshold) and (not feed_recently_refused)
    diaper_due_threshold = int(learned_diaper_gap * 0.85)
    diaper_fuss_threshold = int(learned_diaper_gap * 0.70)
    diaper_due = (mins_since_diaper is not None) and (mins_since_diaper >= diaper_due_threshold)
    is_final_stretch = ("Final Stretch" in pace_label)

    # --- OVERNIGHT AWAKE COMMANDS (FERBER 5/3/3 OR CLASSIC THREE-TIER) ---
    if is_overnight_hours:
        if ferber_enabled:
            mins_since_bed = int((now - tonight_first_start_dt).total_seconds() / 60) if tonight_first_start_dt else 0
            # First feed after ≥5h (300m) from bedtime; subsequent feeds ≥3h (180m) since last feed
            feed_eligible = (
                (mins_since_feed is not None and mins_since_bed >= 300 and mins_since_feed >= 180)
                or (mins_since_bed >= 300 and mins_since_feed is None)
            )
            if 4 <= now.hour < 7:
                return f"🌄 **Early Rising Lockout ({now.strftime('%I:%M %p').lstrip('0')}):** Use Ferber check-ins in pitch darkness—do not start the day until **6:45 AM**."
            if feed_eligible:
                return f"🍼 **5/3/3 FEED WINDOW OPEN ({fmt_hm(mins_since_bed)} past bedtime / {mins_since_feed}m since last feed):** Nurse in the dark, then place back down **awake** and use Ferber check-ins if needed."
            sched = FERBER_SCHEDULES.get(ferber_day, [20, 20, 20])
            return (
                f"🌙 **Ferber Night Mode — No Feed Yet ({fmt_hm(mins_since_bed)} past bedtime):** "
                f"Tap **🛌 Placed in Crib (Ferber)** to run Day {ferber_day} check-ins ({'/'.join(map(str, sched))}m). "
                f"First night feed unlocks at **5h** post-bedtime (then every **3h**)."
            )

        last_sleep_dur = 0
        if last_wake:
            ls_s = datetime.fromisoformat(last_wake["start_time"]).astimezone(TZ)
            ls_e = datetime.fromisoformat(last_wake["end_time"]).astimezone(TZ)
            last_sleep_dur = int((ls_e - ls_s).total_seconds() / 60)

        if recent_mood is not None and recent_mood["mood_tag"] in WIRED_TAGS:
            return (
                f"🦉 **Split Night Protocol ({mins_awake}m awake):** Keep lights 100% off, zero talking or eye contact, "
                f"and rock continuously until asleep. Tap **Fell Asleep Now (Night)** immediately."
            )
        if last_wake and last_wake["sleep_type"] == "Night" and last_sleep_dur <= 45 and (now.hour > 17 or (now.hour == 17 and now.minute >= 30)):
            return (
                f"⚡ **Tier 1 — False Start ({last_sleep_dur}m stretch): Dark Soothe Only:** "
                f"Rock/pat in pitch darkness until back asleep. Do not feed yet—sleep pressure is still high."
            )
        if 4 <= now.hour < 7:
            return (
                f"🌄 **Early Rising Lockout ({now.strftime('%I:%M %p').lstrip('0')}):** "
                f"Do not start the day yet. Hold, rock, or snooze-nurse in total darkness until **6:45 AM** to protect a 7:00 AM rhythm."
            )
        if mins_since_feed is None or mins_since_feed >= hunger_threshold:
            gap_disp = f"{mins_since_feed}m" if mins_since_feed is not None else "2.5h+"
            return (
                f"🍼 **Tier 3 — Night Hunger Window ({gap_disp} / {hunger_threshold}m): Feed Immediately in Dark:** "
                f"Nurse in pitch darkness now and unlatch gently around **5–6m** once active swallowing slows so he doesn't pacify to sleep."
            )
        if mins_since_feed >= 100:
            return (
                f"🩺 **Tier 2 — Diagnostic Check ({mins_since_feed}m since feed): Soothe 5m → Nurse Fallback:** "
                f"Try 3–5 minutes of dark rocking/shushing first. If he resists or escalates, take him straight to Ashley to nurse (unlatch around 5–6m once swallowing slows)."
            )
        return (
            f"🌙 **Tier 1B — Cycle Transition ({mins_since_feed}m since feed): Dark Soothe First:** "
            f"Bridge the sleep cycle in total darkness for 5–7 minutes. Offer a quick comfort nurse only if he stays wide awake and escalates past 7 minutes."
        )

    # --- DAYTIME STATUS FOOTER ---
    status_parts = []
    if next_feed_str != "Log feed":
        if fatigue_override or breather_active:
            status_parts.append("🍼 Offer feed upon waking (do not wake from nap)")
        elif feed_recently_refused:
            status_parts.append("🍼 Feed refused recently (offer upon waking)")
        elif bedtime_feed_done:
            status_parts.append(f"🍼 Bedtime feed logged ({mins_since_feed}m ago — do not wake once asleep)")
        elif feed_after_bedtime and bedtime_feed_time_str:
            status_parts.append(f"🍼 Offer bedtime feed at **{bedtime_feed_time_str}** (finish 20–30m before crib)")
        elif pre_nap_feed_time_str:
            status_parts.append(f"🍼 Offer pre-nap feed at **{pre_nap_feed_time_str}** (before wind-down)")
        elif mins_until_feed is not None and mins_until_feed > 0:
            status_parts.append(f"🍼 Next feed: **{next_feed_str}** (in {mins_until_feed}m)")
        else:
            status_parts.append("🍼 Feed: **Due Now**")

    if post_feed_poop_check:
        status_parts.append("💩 **Post-feed poop check now** (change immediately if dirty)")
    elif not is_final_stretch and not fatigue_override and not breather_active and mins_until_diaper is not None:
        if mins_until_diaper > 0:
            status_parts.append(f"🧷 Diaper check in **{mins_until_diaper}m**")
        else:
            status_parts.append("🧷 Diaper check: **Due Now**")
    status_tail = f" | {' • '.join(status_parts)}" if status_parts else ""

    if breather_active:
        sleep_target_word = "bedtime wind-down" if is_final_stretch else "nap wind-down"
        return (
            f"⏸️ **PARENT BREATHER ACTIVE ({mins_awake}m awake):** Take 3–5 minutes to catch your breath while Calvin is safe in his crib. "
            f"Right after, go straight into **{sleep_target_word}** in the dark—do not restart daytime play.{status_tail}"
        )

    if fatigue_override:
        sleep_target_word = "early bedtime routine" if is_final_stretch else "early nap wind-down"
        if feed_recently_refused:
            feed_note = " Skip feeding for now (already refused) and settle him straight into sleep."
        elif is_hungry_due or (mins_since_feed and mins_since_feed >= int(hunger_threshold * 0.75)):
            feed_note = " Offer a feed first if he wants it—if he refuses, go straight to sleep."
        else:
            feed_note = ""

        if ww_screech_count >= 1:
            return (
                f"🧯 **EARLY SLEEP PIVOT — CORTISOL SCREECH ({mins_awake}m awake):** "
                f"Stop stretching this window. Switch to **{best_calm}** in the dark and start **{sleep_target_word}** now.{feed_note}{status_tail}"
            )
        return (
            f"🛏️ **EARLY SLEEP PIVOT ({ww_fussy_count}x Fussy Resets at {mins_awake}m awake):** "
            f"Boredom resets are exhausted—stop entertaining and move straight into **{sleep_target_word}** now.{feed_note}{status_tail}"
        )

    if aborted_late_nap_today and is_final_stretch:
        if mins_awake < target_ww - 15:
            feed_cmd = f" Offer his feed now ({mins_since_feed}m / {hunger_threshold}m cycle)." if is_hungry_due else ""
            return (
                f"🛏️ **ABORTED LATE NAP — EARLY BEDTIME PIVOT ({mins_awake}m / {target_ww}m WW):** "
                f"Skip Nap #4 today. Keep play calm in low light and start bath/bedtime wind-down in **{target_ww - 15 - mins_awake}m**.{feed_cmd}{status_tail}"
            )
        needs_bed_diaper = (mins_since_diaper is not None) and (mins_since_diaper >= 45)
        diaper_cmd = " put on an overnight diaper," if needs_bed_diaper else ""
        feed_routine_cmd = "" if (bedtime_feed_done or feed_recently_refused) else " finish his bedtime feed 20m before crib,"
        return (
            f"🛏️ **START EARLY 3-NAP BEDTIME NOW ({mins_awake}m awake):** "
            f"Nap #4 was skipped—finish bath,{diaper_cmd}{feed_routine_cmd} and put him down wide awake for night sleep now.{status_tail}"
        )

    if recent_mood is not None:
        m_tag = recent_mood["mood_tag"]
        m_act = normalize_action(recent_mood.get("action_taken", ""))
        calm_to_use = m_act if m_act in CALMING_SOOTHE_ACTIONS else best_calm
        if m_tag == "Cortisol Screech":
            feed_cmd = f" Offer a feed right after he calms ({mins_since_feed}m since last feed)." if is_hungry_due else ""
            if mins_awake >= 75:
                return f"🧯 **ABORT SCHEDULE — PUT DOWN NOW ({mins_awake}m awake):** Switch to **{calm_to_use}** in the dark and settle him for sleep now.{feed_cmd}{status_tail}"
            return f"🧯 **DE-ESCALATE NOW ({mins_awake}m awake):** Switch immediately to **{calm_to_use}** with zero stimulation until his crying stops.{feed_cmd}{status_tail}"

        if m_tag in WIRED_TAGS and not aborted_current_ww:
            return (
                f"🤸 **LOW SLEEP PRESSURE — STRETCH WINDOW (+15m WW → {target_ww}m):** He's sitting up chipper because he isn't tired enough yet. "
                f"Take him out of the crib, do calm floor play, and restart wind-down at **{target_ww - 10}m** awake.{status_tail}"
            )

        if (m_tag == "Fussy / Bored" or aborted_current_ww) and mins_awake < target_ww - 15:
            if is_hungry_due:
                return f"🍼 **OFFER FEED NOW ({mins_since_feed}m / {hunger_threshold}m cycle):** Hunger may be driving this fuss—offer a feed before continuing the wake window.{status_tail}"
            if mins_since_diaper and mins_since_diaper >= diaper_fuss_threshold:
                return f"🧷 **CHANGE DIAPER & WFH STATION SWAP ({mins_awake}m / {target_ww}m WW):** Change his diaper ({mins_since_diaper}m / ~{learned_diaper_gap}m cycle), then rotate stations or use inward carrier until **{target_ww - 10}m** awake.{status_tail}"
            if aborted_current_ww or m_act == "Aborted Crib (5m Reset)":
                at_txt = f" at {aborted_time_str}" if aborted_time_str else ""
                return (
                    f"🔄 **ABORTED NAP LOGGED{at_txt} (-10M TRIM → {target_ww}M WW):** "
                    f"Keep him calmly engaged with **{best_bored}** or inward carrier; start dark wind-down at **{target_ww - 10}m** awake (in **{max(0, target_ww - 10 - mins_awake)}m**).{status_tail}"
                )
            if m_act in {"Feed / Top-Off", "Diaper Change", "Feed Offered / Refused"}:
                return (
                    f"🔄 **RESET LOGGED ({m_act}) — WFH STATION ROTATION UNTIL {target_ww - 10}M AWAKE ({mins_awake}m / {target_ww}m WW):** "
                    f"Swap stations every 5–10m (piano mat, sit-me-up, window) or wear inward-facing in the carrier while working.{status_tail}"
                )
            if m_act in ACTIVE_RESET_ACTIONS:
                return (
                    f"🔄 **HOLD ON {m_act.upper()} ({mins_awake}m / {target_ww}m WW):** "
                    f"Keep rotating stations/scenery until **{target_ww - 10}m** awake so he builds solid sleep pressure without a cortisol spike.{status_tail}"
                )
            return f"🔄 **WFH STATION SWAP / INWARD CARRIER ({mins_awake}m / {target_ww}m WW):** High-alert boredom—rotate to a new station (kick-piano mat, sit-me-up, window view) or wear inward-facing in carrier until **{target_ww - 10}m** awake.{status_tail}"

    if is_final_stretch:
        if mins_awake < target_ww - 15:
            feed_cmd = f" Offer a feed now ({mins_since_feed}m / {hunger_threshold}m cycle)." if is_hungry_due else ""
            return f"🌙 **HOLD UNTIL BEDTIME ROUTINE ({mins_awake}m / {target_ww}m WW • {pace_label}):** Start bath/wind-down in **{target_ww - 15 - mins_awake}m** (anchored for ~7:00 AM wake-up).{feed_cmd}{status_tail}"
        needs_bed_diaper = (mins_since_diaper is not None) and (mins_since_diaper >= 45)
        diaper_cmd = " put on a fresh overnight diaper," if needs_bed_diaper else ""
        feed_routine_cmd = "" if (bedtime_feed_done or feed_recently_refused) else " finish bedtime feed 20–30m before crib,"
        return f"🛏️ **START BEDTIME ROUTINE NOW ({mins_awake}m awake):** Finish bath,{diaper_cmd}{feed_routine_cmd} and put down wide awake in dark wind-down now.{status_tail}"

    if "Micro-Bridge" in pace_label or "Catnap Bridge" in pace_label:
        cap_txt = "20–25m" if "3-Nap" in pace_label else ("15–20m" if "Micro-Bridge" in pace_label else "20–25m")
        if is_hungry_due:
            return f"🍼 **OFFER FEED NOW ({mins_since_feed}m / {hunger_threshold}m cycle):** Offer a feed now before starting his {cap_txt} bridge catnap wind-down in **{max(0, target_ww - 10 - mins_awake)}m**.{status_tail}"
        if mins_awake < target_ww - 10:
            return f"🌉 **BRIDGE CATNAP ({mins_awake}m / {target_ww}m WW • {pace_label}):** Start a quick {cap_txt} bridge catnap wind-down in **{target_ww - 10 - mins_awake}m** to prevent an overtired spiral and protect a 6:30–7:00 PM bedtime.{status_tail}"
        diaper_cmd = " Change diaper first, then put" if diaper_due else " Put"
        return f"🎯 **START BRIDGE CATNAP NOW ({mins_awake}m awake):**{diaper_cmd} him down now (carrier/stroller/crib) and wake gently at **{cap_txt}** so bedtime stays anchored.{status_tail}"

    if is_hungry_due and mins_awake >= target_ww - 30:
        return (
            f"🍼 **OFFER FEED NOW ({mins_since_feed}m / {hunger_threshold}m cycle):** "
            f"Offer a feed before wind-down ({max(0, target_ww - 10 - mins_awake)}m until wind-down) so hunger does not cut this nap short.{status_tail}"
        )

    if mins_awake < 80:
        if is_hungry_due:
            return f"🍼 **OFFER FEED NOW ({mins_since_feed}m / {hunger_threshold}m cycle):** Too early for a nap ({mins_awake}m awake)—offer a feed now and let him take what he wants.{status_tail}"
        if diaper_due:
            return f"🧷 **CHANGE DIAPER NOW ({mins_since_diaper}m / ~{learned_diaper_gap}m cycle):** Change him, then rotate stations or use inward carrier ({mins_awake}m / {target_ww}m WW).{status_tail}"
        topoff_note = f" Offer a pre-nap feed around **{pre_nap_feed_time_str}** before wind-down." if (pre_nap_feed_time_str and not feed_recently_refused) else ""
        return f"🔄 **WFH STATION ROTATION / INWARD CARRIER ({mins_awake}m / {target_ww}m WW • {pace_label}):** Rotate stations every 5–10m or wear inward-facing while working; wind-down starts in **{target_ww - 10 - mins_awake}m**.{topoff_note}{status_tail}"

    if 80 <= mins_awake < target_ww - 10:
        if (is_hungry_due or pre_nap_feed_time_str) and not feed_recently_refused:
            return f"🍼 **OFFER PRE-NAP FEED NOW ({mins_since_feed}m / {hunger_threshold}m cycle):** Offer a feed now before dark wind-down in **{target_ww - 10 - mins_awake}m** so hunger doesn't cut this nap short.{status_tail}"
        return f"⚡ **LOWER STIMULATION ({mins_awake}m / {target_ww}m WW):** Transition to quiet play now. Start dark wind-down in exactly **{target_ww - 10 - mins_awake}m**.{status_tail}"

    if target_ww - 10 <= mins_awake <= target_ww + 5:
        diaper_cmd = " Change diaper first, then go" if (diaper_due or post_feed_poop_check) else " Go"
        return f"🎯 **START WIND-DOWN NOW ({mins_awake}m awake):**{diaper_cmd} straight into your 10-min dark room routine. If he sits up chipper, tap **🤸 Wired (+15m WW)** to add +15m.{status_tail}"

    return f"🚨 **OVERTIRED — SETTLE IMMEDIATELY ({mins_awake}m awake):** Past {target_ww}m window. Use **{best_calm}** or motion rocking right now.{status_tail}"

# --- EVALUATE & FIRE PROACTIVE HEADS-UP & CRITICAL PUSH NOTIFICATIONS (NTFY) ---
def evaluate_and_send_pushes(
    active_sleep, last_end_dt, mins_awake, target_ww, target_label, target_val,
    total_day_mins, naps_today_count, pace_label, is_overnight_hours,
    mins_since_feed, hunger_threshold, mins_until_feed, mins_since_diaper,
    learned_diaper_gap, mins_until_diaper, pre_nap_feed_time_str,
    bedtime_feed_time_str, bedtime_feed_done, post_feed_poop_check,
    fatigue_override, ww_screech_count, feed_recently_refused, breather_active,
    m_debrief, e_debrief, now, day_cap=195,
    ferber_enabled=False, ferber_day=1, ferber_start_dt=None,
    post_nap_wait_mins=15, post_nap_wait_active=False
):
    if not st.secrets.get("NTFY_TOPIC", "").strip():
        return

    day_key = now.strftime("%Y%m%d")

    # Live Ferber Check-In Alert
    if ferber_enabled and ferber_start_dt and not active_sleep:
        elapsed_f = max(0, int((now - ferber_start_dt).total_seconds() / 60))
        ci_num, ci_gap, _, mins_left = get_ferber_checkins(elapsed_f, ferber_day)
        if mins_left == 0:
            send_ntfy_alert(
                f"Ferber Check-In #{ci_num} Due (Day {ferber_day})",
                f"{elapsed_f}m in crib. Go in for 1–2m max (calm voice/pat, no pick-up, no feed).",
                priority="high",
                tags="bell",
                dedup_key=f"ferber_ci_{ferber_start_dt.strftime('%Y%m%d_%H%M')}_{ci_num}"
            )
        return

    # Post-Nap Short-Nap Wait Complete Alert
    if ferber_enabled and post_nap_wait_active and last_end_dt and not active_sleep:
        wait_elapsed = max(0, int((now - last_end_dt).total_seconds() / 60))
        if wait_elapsed == post_nap_wait_mins:
            send_ntfy_alert(
                f"Post-Nap {post_nap_wait_mins}m Wait Done",
                f"Calvin has been awake {post_nap_wait_mins}m after his short nap. Go in and end the nap now.",
                priority="high",
                tags="alarm_clock",
                dedup_key=f"ferber_postnap_{last_end_dt.strftime('%Y%m%d_%H%M')}_{post_nap_wait_mins}"
            )

    if now.hour == 7 and 0 <= now.minute <= 15 and m_debrief["n_total_mins"] > 0:
        q = m_debrief["quality"]
        send_ntfy_alert(
            f"Morning Debrief: {q['tier']} ({q['score']}/100)",
            f"{fmt_hm(m_debrief['n_total_mins'])} asleep ({q['efficiency']}% efficiency, longest {fmt_hm(m_debrief['n_longest_mins'])}, {m_debrief['n_wakes']} wakes). "
            f"{m_debrief['adjustments'][0].replace('**', '')}",
            priority="default",
            tags="sunrise",
            dedup_key=f"morning_debrief_{day_key}"
        )

    if now.hour == 17 and 30 <= now.minute <= 45:
        send_ntfy_alert(
            f"Evening Debrief: {fmt_hm(e_debrief['d_nap_mins'])} Day Sleep ({e_debrief['d_nap_count']}n)",
            e_debrief["tonight_plan"][0].replace("**", ""),
            priority="default",
            tags="crescent_moon",
            dedup_key=f"evening_debrief_{day_key}"
        )

    anchor_key = (
        f"sleep_{active_sleep['id']}"
        if active_sleep
        else (last_end_dt.strftime("%Y%m%d_%H%M") if last_end_dt else now.strftime("%Y%m%d_%H"))
    )

    if active_sleep and active_sleep.get("sleep_type") == "Nap":
        start_dt = datetime.fromisoformat(active_sleep["start_time"]).astimezone(TZ)
        asleep_mins = max(0, int((now - start_dt).total_seconds() / 60))
        current_nap_num = naps_today_count + 1

        if current_nap_num >= 4 and asleep_mins >= 20:
            send_ntfy_alert(
                "Wake Calvin Now (20m Bridge Cap)",
                f"Nap #{current_nap_num} hit 20m. Wake him gently now so bedtime stays anchored.",
                priority="high",
                tags="alarm_clock",
                dedup_key=f"cap_bridge_{anchor_key}"
            )
        elif current_nap_num in (1, 2) and asleep_mins >= 120:
            send_ntfy_alert(
                "Wake Calvin Now (120m Morning Cap)",
                f"Nap #{current_nap_num} hit 2 full hours. Wake gently so afternoon sleep stays balanced.",
                priority="high",
                tags="alarm_clock",
                dedup_key=f"cap_120m_{anchor_key}"
            )
        elif current_nap_num == 3 and (asleep_mins >= 90 or (now.hour == 15 and now.minute >= 45) or now.hour >= 16):
            send_ntfy_alert(
                "Wake Calvin Now (N3 Cutoff)",
                f"Nap #3 reached the 3:45 PM / 90m cutoff. Wake gently so bedtime stays on track.",
                priority="high",
                tags="alarm_clock",
                dedup_key=f"cap_n3_{anchor_key}"
            )
        elif total_day_mins + asleep_mins >= (day_cap - 5):
            send_ntfy_alert(
                "Wake Calvin Now (Daily Sleep Cap)",
                f"Total daytime sleep reached ~{fmt_hm(day_cap)}. Wake him gently now to protect tonight's sleep.",
                priority="high",
                tags="alarm_clock",
                dedup_key=f"cap_day_{anchor_key}"
            )
        return

    if active_sleep or is_overnight_hours:
        return

    if fatigue_override:
        if ww_screech_count >= 1:
            send_ntfy_alert(
                "Early Sleep Pivot — Cortisol Screech",
                f"Calvin hit a cortisol screech at {mins_awake}m awake. Switch to dark room wind-down now.",
                priority="high",
                tags="warning",
                dedup_key=f"pivot_screech_{anchor_key}"
            )
        else:
            send_ntfy_alert(
                "Early Sleep Pivot Triggered",
                f"Multiple fussy resets logged ({mins_awake}m awake). Skip more play and start dark wind-down now.",
                priority="high",
                tags="sleeping",
                dedup_key=f"pivot_fussy_{anchor_key}"
            )
        return

    is_final_stretch = ("Final Stretch" in pace_label)
    if is_final_stretch:
        mins_to_bed_routine = (target_ww - 15) - mins_awake
        if 12 <= mins_to_bed_routine <= 17:
            send_ntfy_alert(
                f"Bedtime Routine in ~15m (Target: {target_val})",
                f"Wrap up evening play—bath, feed, and wind-down start in ~{mins_to_bed_routine}m.",
                priority="default",
                tags="crescent_moon",
                dedup_key=f"bed_headsup_{anchor_key}"
            )
        elif -3 <= mins_to_bed_routine <= 3:
            send_ntfy_alert(
                "Start Bedtime Routine Now",
                f"Calvin is at {mins_awake}m awake. Start bath/feed/wind-down now for your ~{target_val} bedtime.",
                priority="high",
                tags="crescent_moon",
                dedup_key=f"bed_routine_{anchor_key}"
            )
    else:
        mins_to_winddown = (target_ww - 10) - mins_awake
        if 10 <= mins_to_winddown <= 15:
            send_ntfy_alert(
                f"Wind-Down in ~{mins_to_winddown}m ({target_label}: {target_val})",
                f"Calvin is at {mins_awake}m awake. Start lowering stimulation soon for your 10-min dark routine.",
                priority="default",
                tags="sleeping",
                dedup_key=f"winddown_soon_{anchor_key}"
            )
        elif target_ww - 5 <= mins_awake <= target_ww + 5:
            send_ntfy_alert(
                f"Put Calvin Down Now ({target_val})",
                f"Hit {mins_awake}m / {target_ww}m wake window—put him down now before overtiredness sets in.",
                priority="high",
                tags="dart",
                dedup_key=f"putdown_now_{anchor_key}"
            )

    if not feed_recently_refused and not bedtime_feed_done:
        if pre_nap_feed_time_str and (target_ww - 25 <= mins_awake <= target_ww - 15):
            send_ntfy_alert(
                "Pre-Nap Feed Window Now",
                f"Offer a feed now (~{pre_nap_feed_time_str}) before wind-down so hunger doesn't cut his nap short.",
                priority="default",
                tags="baby_bottle",
                dedup_key=f"prenap_feed_{anchor_key}"
            )
        elif bedtime_feed_time_str and is_final_stretch and (target_ww - 20 <= mins_awake <= target_ww - 12):
            send_ntfy_alert(
                "Bedtime Feed Window Now",
                f"Offer bedtime feed now (~{bedtime_feed_time_str}) as part of wind-down (finish 20–30m before crib).",
                priority="default",
                tags="baby_bottle",
                dedup_key=f"bed_feed_{anchor_key}"
            )
        elif mins_until_feed is not None and 12 <= mins_until_feed <= 17:
            send_ntfy_alert(
                f"Feed Coming Up in ~{mins_until_feed}m",
                f"Calvin is at {mins_since_feed}m since his last feed (~{hunger_threshold}m cycle).",
                priority="default",
                tags="baby_bottle",
                dedup_key=f"feed_headsup_{anchor_key}"
            )
        elif (mins_since_feed is not None) and (mins_since_feed >= hunger_threshold):
            feed_bucket = (mins_since_feed // 60)
            send_ntfy_alert(
                "Feed Due Now",
                f"It's been {mins_since_feed}m since Calvin's last feed (~{hunger_threshold}m cycle).",
                priority="default",
                tags="baby_bottle",
                dedup_key=f"feed_due_{anchor_key}_{feed_bucket}"
            )

    if post_feed_poop_check:
        send_ntfy_alert(
            "Post-Feed Poop Check",
            "Check Calvin's diaper right after his feed and change immediately if dirty.",
            priority="default",
            tags="droplet",
            dedup_key=f"poop_check_{anchor_key}_{(mins_since_feed or 0) // 30}"
        )
    elif not is_final_stretch and mins_until_diaper is not None:
        if 12 <= mins_until_diaper <= 17:
            send_ntfy_alert(
                f"Diaper Check in ~{mins_until_diaper}m",
                f"Calvin is at {mins_since_diaper}m since his last change (~{learned_diaper_gap}m cycle).",
                priority="default",
                tags="droplet",
                dedup_key=f"diaper_headsup_{anchor_key}"
            )

# --- LIVE AUTO-REFRESHING DASHBOARD FRAGMENT (60s TICK) ---
@st.fragment(run_every=60)
def render_live_war_room():
    now = datetime.now(TZ)
    dev_profile = get_age_developmental_profile(now)
    day_cap = dev_profile["day_cap"]

    # --- FERBER SESSION STATE DEFAULTS ---
    if "ferber_enabled" not in st.session_state:
        st.session_state.ferber_enabled = True
    if "ferber_day" not in st.session_state:
        st.session_state.ferber_day = 1
    if "ferber_start_iso" not in st.session_state:
        st.session_state.ferber_start_iso = None
    if "ferber_post_nap_wait_mins" not in st.session_state:
        st.session_state.ferber_post_nap_wait_mins = 15

    ferber_start_dt = (
        datetime.fromisoformat(st.session_state.ferber_start_iso).astimezone(TZ)
        if st.session_state.ferber_start_iso else None
    )

    active_res = db.table("sleep_logs").select("*").is_("end_time", "null").order("id", desc=True).limit(1).execute()
    active_sleep = active_res.data[0] if active_res.data else None

    last_wake_res = db.table("sleep_logs").select("*").not_.is_("end_time", "null").order("end_time", desc=True).limit(1).execute()
    last_wake = last_wake_res.data[0] if last_wake_res.data else None

    today_start = now.replace(hour=7, minute=0, second=0, microsecond=0)
    if now.hour < 7:
        today_start -= timedelta(days=1)

    cycle_start = today_start - timedelta(hours=13, minutes=30)
    seven_days_ago_iso = (now - timedelta(days=7)).isoformat()

    hist_sleep_res = db.table("sleep_logs").select("*").gte("start_time", seven_days_ago_iso).not_.is_("end_time", "null").order("start_time", desc=False).execute()
    hist_sleep_df = pd.DataFrame(hist_sleep_res.data)

    hist_mood_res = db.table("mood_logs").select("*").gte("timestamp", seven_days_ago_iso).order("timestamp", desc=True).execute()
    hist_mood_df = pd.DataFrame(hist_mood_res.data)

    hist_feed_res = db.table("feed_logs").select("*").gte("timestamp", seven_days_ago_iso).not_.is_("end_time", "null").order("timestamp", desc=True).execute()
    hist_feed_df = pd.DataFrame(hist_feed_res.data)

    hist_diaper_res = db.table("diaper_logs").select("*").gte("timestamp", seven_days_ago_iso).order("timestamp", desc=True).execute()
    hist_diaper_df = pd.DataFrame(hist_diaper_res.data)

    total_day_mins = 0
    total_night_mins = 0
    night_wakes_count = 0
    last_nap_mins = 0
    last_nap_rescued = False
    naps_today_count = 0
    morning_wake_str = "Not logged"
    first_wake_dt = None
    tonight_has_started = False
    tonight_first_start_dt = None
    last_night_total_mins = None
    last_night_quality = None

    if not hist_sleep_df.empty:
        hist_sleep_df["start_dt"] = pd.to_datetime(hist_sleep_df["start_time"], format="ISO8601", utc=True).dt.tz_convert(TZ)
        hist_sleep_df["end_dt"] = pd.to_datetime(hist_sleep_df["end_time"], format="ISO8601", utc=True).dt.tz_convert(TZ)
        hist_sleep_df["dur"] = (hist_sleep_df["end_dt"] - hist_sleep_df["start_dt"]).dt.total_seconds() / 60

        morning_anchor_cutoff = today_start - timedelta(minutes=30)
        night_wakes = hist_sleep_df[
            (hist_sleep_df["sleep_type"] == "Night") & (hist_sleep_df["end_dt"] >= morning_anchor_cutoff)
        ].sort_values("end_dt")
        if not night_wakes.empty:
            first_wake_dt = night_wakes.iloc[0]["end_dt"]
            morning_wake_str = first_wake_dt.strftime("%I:%M %p").lstrip("0")

        prev_night_cutoff = today_start - timedelta(hours=13, minutes=30)
        prev_night_sleeps = hist_sleep_df[
            (hist_sleep_df["sleep_type"] == "Night")
            & (hist_sleep_df["start_dt"] >= prev_night_cutoff)
            & (hist_sleep_df["end_dt"] <= today_start + timedelta(hours=2))
            & (~hist_sleep_df["notes"].fillna("").str.contains("morning wake anchor"))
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

        today_naps = hist_sleep_df[(hist_sleep_df["sleep_type"] == "Nap") & (hist_sleep_df["start_dt"] >= morning_anchor_cutoff)]
        if not today_naps.empty:
            total_day_mins = int(today_naps["dur"].sum())
            last_nap_mins = int(today_naps.iloc[-1]["dur"])
            last_nap_rescued = bool(today_naps.iloc[-1]["rescued"])
            naps_today_count = len(today_naps)

        evening_night_cutoff = today_start + timedelta(hours=10, minutes=30)
        tonight_sleeps = hist_sleep_df[(hist_sleep_df["sleep_type"] == "Night") & (hist_sleep_df["start_dt"] >= evening_night_cutoff)].sort_values("start_dt")
        if not tonight_sleeps.empty:
            tonight_has_started = True
            tonight_first_start_dt = tonight_sleeps.iloc[0]["start_dt"]
            total_night_mins = int(tonight_sleeps["dur"].sum())
            night_wakes_count = max(0, len(tonight_sleeps) - 1)

    if active_sleep and active_sleep.get("sleep_type") == "Night":
        tonight_has_started = True
        act_night_start = datetime.fromisoformat(active_sleep["start_time"]).astimezone(TZ)
        if not tonight_first_start_dt or act_night_start < tonight_first_start_dt:
            tonight_first_start_dt = act_night_start

    is_overnight_hours = tonight_has_started or (now.hour < 7)

    mins_awake = 0
    last_end_dt = None
    can_rescue_last_nap = False
    post_nap_wait_active = False
    if not active_sleep and last_wake:
        last_end_dt = datetime.fromisoformat(last_wake["end_time"]).astimezone(TZ)
        mins_awake = max(0, int((now - last_end_dt).total_seconds() / 60))
        if last_wake["sleep_type"] == "Nap" and mins_awake <= 35:
            can_rescue_last_nap = True
        if last_wake["sleep_type"] == "Nap" and 0 < last_nap_mins < 45 and mins_awake <= 25:
            post_nap_wait_active = True

    if not hist_mood_df.empty:
        hist_mood_df["ts_dt"] = pd.to_datetime(hist_mood_df["timestamp"], format="ISO8601", utc=True).dt.tz_convert(TZ)

    mins_since_feed = None
    last_feed_type = None
    last_feed_dur = 0
    last_feed_start_dt = None
    last_feed_end_dt = None
    last_feed_str = "Not logged"
    learned_full_mins = 4
    cycle_feed_count = 0
    cycle_feed_mins = 0

    if not hist_feed_df.empty:
        hist_feed_df["start_dt"] = pd.to_datetime(hist_feed_df["timestamp"], format="ISO8601", utc=True).dt.tz_convert(TZ)
        hist_feed_df["end_dt"] = pd.to_datetime(hist_feed_df["end_time"], format="ISO8601", utc=True).dt.tz_convert(TZ)
        hist_feed_df["dur"] = (hist_feed_df["end_dt"] - hist_feed_df["start_dt"]).dt.total_seconds() / 60

        latest_feed = hist_feed_df.iloc[0]
        last_feed_start_dt = latest_feed["start_dt"]
        last_feed_end_dt = latest_feed["end_dt"]
        last_feed_dur = int(round(latest_feed["dur"]))
        mins_since_feed = max(0, int((now - last_feed_end_dt).total_seconds() / 60))
        last_feed_type = "Full Feed" if (last_feed_dur >= 4 and latest_feed["feed_type"] == "Top-Off / Snack") else latest_feed["feed_type"]
        last_feed_str = f"{mins_since_feed}m ago ({last_feed_type}, {last_feed_dur}m)"

        cycle_feeds = hist_feed_df[hist_feed_df["end_dt"] >= cycle_start]
        cycle_feed_count = len(cycle_feeds)
        cycle_feed_mins = int(round(cycle_feeds["dur"].sum())) if not cycle_feeds.empty else 0

    mins_since_diaper = None
    latest_diaper_dt = None
    diaper_summary_str = "0 today"
    cycle_wet_cnt = 0
    cycle_dirty_cnt = 0
    if not hist_diaper_df.empty:
        hist_diaper_df["ts_dt"] = pd.to_datetime(hist_diaper_df["timestamp"], format="ISO8601", utc=True).dt.tz_convert(TZ)
        latest_diaper = hist_diaper_df.iloc[0]
        latest_diaper_dt = latest_diaper["ts_dt"]
        mins_since_diaper = max(0, int((now - latest_diaper_dt).total_seconds() / 60))
        today_diapers = hist_diaper_df[hist_diaper_df["ts_dt"] >= today_start]
        wet_cnt = sum("Wet" in str(t) for t in today_diapers["diaper_type"])
        dirty_cnt = sum("Dirty" in str(t) for t in today_diapers["diaper_type"])
        diaper_summary_str = f"{mins_since_diaper}m ago ({wet_cnt}💧/{dirty_cnt}💩 today)"

        cycle_diapers = hist_diaper_df[hist_diaper_df["ts_dt"] >= cycle_start]
        cycle_wet_cnt = sum("Wet" in str(t) for t in cycle_diapers["diaper_type"])
        cycle_dirty_cnt = sum("Dirty" in str(t) for t in cycle_diapers["diaper_type"])

    post_feed_poop_check = False
    if not is_overnight_hours and last_feed_start_dt and mins_since_feed is not None and mins_since_feed <= 20:
        if latest_diaper_dt is None or latest_diaper_dt < last_feed_start_dt:
            post_feed_poop_check = True

    effective_wake_dt = first_wake_dt
    if not effective_wake_dt:
        candidates = []
        if not hist_feed_df.empty:
            tf = hist_feed_df[hist_feed_df["start_dt"] >= today_start - timedelta(minutes=30)]
            if not tf.empty:
                candidates.append(tf["start_dt"].min())
        if not hist_sleep_df.empty:
            ts = hist_sleep_df[hist_sleep_df["start_dt"] >= today_start - timedelta(minutes=30)]
            if not ts.empty:
                candidates.append(ts["start_dt"].min() - timedelta(minutes=90))
        if candidates:
            effective_wake_dt = min(candidates)

    active_nap_mins = 0
    active_night_mins = 0
    if active_sleep:
        act_s_dt = datetime.fromisoformat(active_sleep["start_time"]).astimezone(TZ)
        if active_sleep["sleep_type"] == "Nap":
            active_nap_mins = max(0, int((now - act_s_dt).total_seconds() / 60))
        else:
            active_night_mins = max(0, int((now - act_s_dt).total_seconds() / 60))

    live_day_sleep_mins = total_day_mins + active_nap_mins
    live_night_sleep_mins = total_night_mins + active_night_mins

    day_awake_mins = 0
    night_awake_mins = 0
    if effective_wake_dt and now > effective_wake_dt:
        day_end_cap = tonight_first_start_dt if (tonight_first_start_dt and tonight_first_start_dt > effective_wake_dt) else now
        elapsed_day = max(0, int((day_end_cap - effective_wake_dt).total_seconds() / 60))
        day_awake_mins = max(0, elapsed_day - live_day_sleep_mins)

        if tonight_first_start_dt and now > tonight_first_start_dt:
            elapsed_night = int((now - tonight_first_start_dt).total_seconds() / 60)
            night_awake_mins = max(0, elapsed_night - live_night_sleep_mins)

    recent_mood_event = None
    ww_fussy_count = 0
    ww_screech_count = 0
    feed_recently_refused = False
    breather_active = False
    aborted_current_ww = False
    aborted_time_str = None
    aborted_late_nap_today = False

    if not active_sleep and last_end_dt and not hist_mood_df.empty:
        all_ww_moods = hist_mood_df[hist_mood_df["ts_dt"] >= last_end_dt]
        if not all_ww_moods.empty:
            ww_fussy_count = int((all_ww_moods["mood_tag"] == "Fussy / Bored").sum())
            ww_screech_count = int((all_ww_moods["mood_tag"] == "Cortisol Screech").sum())
            recent_mood_event = all_ww_moods.iloc[0]

            refused_rows = all_ww_moods[
                (all_ww_moods["action_taken"].fillna("").str.strip() == "Feed Offered / Refused")
                & (all_ww_moods["ts_dt"] >= now - timedelta(minutes=45))
            ]
            if not refused_rows.empty:
                if last_feed_end_dt is None or refused_rows.iloc[0]["ts_dt"] > last_feed_end_dt:
                    feed_recently_refused = True

            breather_rows = all_ww_moods[
                (all_ww_moods["action_taken"].fillna("").str.strip() == "Crib Pause / Parent Breather (3–5m)")
                & (all_ww_moods["ts_dt"] >= now - timedelta(minutes=10))
            ]
            if not breather_rows.empty:
                breather_active = True

            aborted_rows = all_ww_moods[
                (all_ww_moods["action_taken"].fillna("").str.strip() == "Aborted Crib (5m Reset)")
            ]
            if not aborted_rows.empty:
                aborted_current_ww = True
                aborted_time_str = aborted_rows.iloc[0]["ts_dt"].strftime("%I:%M %p").lstrip("0")
                if now.hour > 15 or (now.hour == 15 and now.minute >= 15):
                    aborted_late_nap_today = True

    (
        slot_targets, cal_note, best_calm_act, best_bored_act,
        action_leaderboard, overnight_insights, cross_correlations,
        learned_day_feed_gap, learned_night_feed_gap, learned_diaper_gap,
        transition_metrics, feed_nap_scatter, personal_awake_goal
    ) = analyze_intelligence(hist_sleep_df, hist_mood_df, hist_feed_df, hist_diaper_df, now, dev_profile)

    is_short_night = (last_night_total_mins is not None and 240 <= last_night_total_mins < 570)
    is_fragmented_night = bool(last_night_quality and last_night_quality["is_poor"] and last_night_total_mins is not None and last_night_total_mins >= 240)
    sleep_debt_trim = 10 if (is_short_night or is_fragmented_night) else 0

    target_ww, target_label, target_val, pace_label, target_dt = evaluate_day_trajectory(
        active_sleep, last_wake, last_end_dt, naps_today_count, last_nap_mins, last_nap_rescued,
        total_day_mins, day_awake_mins, slot_targets, now, is_overnight_hours, sleep_debt_trim,
        aborted_late_nap_today, aborted_current_ww, dev_profile
    )

    today_awake_goal = personal_awake_goal
    if "4-Nap" in pace_label:
        today_awake_goal = min(dev_profile["awake_max"], today_awake_goal + 20)
    elif sleep_debt_trim > 0:
        today_awake_goal = max(dev_profile["awake_min"], today_awake_goal - 15)

    target_delta = None
    fatigue_override = False
    if not active_sleep and not is_overnight_hours:
        if (ww_fussy_count >= 3 and mins_awake >= 85) or (ww_screech_count >= 1 and mins_awake >= 80) or breather_active:
            fatigue_override = True
            target_ww = max(mins_awake + 5, target_ww - 15)
            if "Sweet Spot" in target_label or "Bedtime" in target_label:
                target_val = "Now"
                target_delta = "Early sleep pivot"

    if aborted_late_nap_today and "Bedtime" in target_label and not target_delta:
        target_delta = "3-nap early pivot"
    elif aborted_current_ww and not target_delta and "Sweet Spot" in target_label:
        target_delta = f"-10m aborted ({aborted_time_str})" if aborted_time_str else "-10m aborted rescue"

    if recent_mood_event is not None and not fatigue_override and not aborted_late_nap_today and not aborted_current_ww:
        if recent_mood_event["mood_tag"] in WIRED_TAGS and not is_overnight_hours:
            target_ww += 15
            if not active_sleep and last_end_dt and "Sweet Spot" in target_label:
                target_dt = last_end_dt + timedelta(minutes=target_ww)
                target_val = target_dt.strftime("%I:%M %p").lstrip("0")
                target_delta = "+15m low-pressure stretch"
        elif recent_mood_event["mood_tag"] == "Cortisol Screech" and mins_awake >= 80 and not active_sleep:
            if "Sweet Spot" in target_label or "Bedtime" in target_label:
                target_val = "Now"
                target_delta = "Wind down now"

    if last_feed_type == "Night Comfort / Snack" or (is_overnight_hours and 0 < last_feed_dur <= 3):
        hunger_threshold = 45
    elif last_feed_type == "Top-Off / Snack" or (not is_overnight_hours and 0 < last_feed_dur <= 3):
        hunger_threshold = max(85, int(learned_day_feed_gap * 0.72))
    else:
        hunger_threshold = learned_night_feed_gap if is_overnight_hours else learned_day_feed_gap

    mins_until_feed = None
    feed_after_bedtime = False
    bedtime_feed_time_str = None
    bedtime_feed_done = False
    pre_nap_feed_time_str = None
    next_feed_delta = "5/3/3 rule" if (is_overnight_hours and st.session_state.ferber_enabled) else (f"100m check / {hunger_threshold}m feed" if is_overnight_hours else f"~{hunger_threshold}m cycle")

    if feed_recently_refused:
        next_feed_str = "Upon Waking"
        next_feed_delta = "Feed refused recently"
    elif last_feed_end_dt:
        next_feed_dt = last_feed_end_dt + timedelta(minutes=hunger_threshold)
        mins_until_feed = max(0, int(round((next_feed_dt - now).total_seconds() / 60)))
        if "Final Stretch" in pace_label and target_dt and next_feed_dt >= target_dt:
            if mins_since_feed is not None and mins_since_feed <= 45:
                bedtime_feed_done = True
                night_gate_dt = last_feed_end_dt + timedelta(minutes=learned_night_feed_gap)
                next_feed_str = night_gate_dt.strftime("%I:%M %p").lstrip("0")
                next_feed_delta = "Bedtime feed done (5/3/3)" if st.session_state.ferber_enabled else "Bedtime feed done (100m check)"
            else:
                feed_after_bedtime = True
                bedtime_feed_dt = max(now, target_dt - timedelta(minutes=25 if st.session_state.ferber_enabled else 15))
                bedtime_feed_time_str = bedtime_feed_dt.strftime("%I:%M %p").lstrip("0")
                next_feed_str = f"~{bedtime_feed_time_str}"
                next_feed_delta = "Finish 20–30m before crib" if st.session_state.ferber_enabled else "Offer bedtime feed (don't wake)"
        elif not fatigue_override and not is_overnight_hours and not active_sleep and target_dt and (target_dt - timedelta(minutes=15) <= next_feed_dt <= target_dt + timedelta(minutes=25)):
            pre_nap_dt = max(now, target_dt - timedelta(minutes=15))
            pre_nap_feed_time_str = pre_nap_dt.strftime("%I:%M %p").lstrip("0")
            next_feed_str = f"~{pre_nap_feed_time_str}"
            next_feed_delta = "Offer pre-nap feed"
        elif now >= next_feed_dt:
            next_feed_str = "Due Now"
        else:
            next_feed_str = next_feed_dt.strftime("%I:%M %p").lstrip("0")
            if fatigue_override or breather_active:
                next_feed_delta = "Offer upon waking"
    else:
        next_feed_str = "Log feed"

    mins_until_diaper = None
    if mins_since_diaper is not None:
        mins_until_diaper = max(0, int(learned_diaper_gap * 0.85) - mins_since_diaper)

    m_debrief = build_morning_overnight_debrief(
        now, hist_sleep_df, hist_feed_df, hist_diaper_df, hist_mood_df, active_sleep,
        slot_targets, sleep_debt_trim, best_calm_act, best_bored_act,
        learned_day_feed_gap, learned_diaper_gap, morning_wake_str, dev_profile, today_awake_goal
    )

    e_debrief = build_evening_daytime_debrief(
        now, hist_sleep_df, hist_feed_df, hist_diaper_df, hist_mood_df, active_sleep,
        slot_targets, sleep_debt_trim, best_calm_act,
        learned_day_feed_gap, learned_night_feed_gap, target_val, pace_label, day_cap
    )

    evaluate_and_send_pushes(
        active_sleep, last_end_dt, mins_awake, target_ww, target_label, target_val,
        total_day_mins, naps_today_count, pace_label, is_overnight_hours,
        mins_since_feed, hunger_threshold, mins_until_feed, mins_since_diaper,
        learned_diaper_gap, mins_until_diaper, pre_nap_feed_time_str,
        bedtime_feed_time_str, bedtime_feed_done, post_feed_poop_check,
        fatigue_override, ww_screech_count, feed_recently_refused, breather_active,
        m_debrief, e_debrief, now, day_cap,
        st.session_state.ferber_enabled, st.session_state.ferber_day, ferber_start_dt,
        st.session_state.ferber_post_nap_wait_mins, post_nap_wait_active
    )

    # --- TOP HEADER & QUERY-PARAM AUTO-PARENT SELECTION ---
    st.title("🍼 Calvin Sleep & Mood War Room")
    live_nap_count = naps_today_count + (1 if active_sleep and active_sleep["sleep_type"] == "Nap" else 0)
    day_sleep_caption = f"💤 Day sleep: **{fmt_hm(live_day_sleep_mins)}** ({live_nap_count}n)"
    night_sleep_caption = f"🛌 Night sleep: **{fmt_hm(live_night_sleep_mins)}**"

    if is_overnight_hours:
        sleep_awake_strip = (
            f"☀️ Day: **{fmt_hm(day_awake_mins)}** awake / **{fmt_hm(live_day_sleep_mins)}** naps ({live_nap_count}n) • "
            f"🌙 Night: **{fmt_hm(live_night_sleep_mins)}** sleep / **{night_awake_mins}m** awake"
        )
    else:
        sleep_awake_strip = (
            f"⏱️ Day awake: **{fmt_hm(day_awake_mins)} / ~{fmt_hm(today_awake_goal)}** "
            f"({fmt_hm(dev_profile['awake_min'])}–{fmt_hm(dev_profile['awake_max'])}) • "
            f"{day_sleep_caption} • {night_sleep_caption}"
        )

    st.caption(
        f"☀️ Wake: **{morning_wake_str}** • {sleep_awake_strip} • "
        f"🍼 Fed: **{last_feed_str}** • 🧷 **{diaper_summary_str}**"
    )

    qp_parent = st.query_params.get("parent", "Daniel")
    default_parent = qp_parent if qp_parent in ["Daniel", "Ashley"] else "Daniel"
    top_l, top_r = st.columns([3, 2])
    with top_l:
        parent = st.segmented_control(
            "Logging as:",
            ["Daniel", "Ashley"],
            default=default_parent,
            selection_mode="single",
            label_visibility="collapsed"
        ) or default_parent
        if st.query_params.get("parent") != parent:
            st.query_params["parent"] = parent

    # --- FERBER CONTROL BAR ---
    with st.container(border=True):
        fb_c1, fb_c2, fb_c3 = st.columns([2, 2, 2])
        st.session_state.ferber_enabled = fb_c1.toggle("🌙 Ferber Mode", value=st.session_state.ferber_enabled)
        if st.session_state.ferber_enabled:
            st.session_state.ferber_day = fb_c2.selectbox(
                "Ferber Day",
                [1, 2, 3, 4, 5, 6, 7],
                index=st.session_state.ferber_day - 1,
                format_func=lambda d: f"Day {d} ({'/'.join(map(str, FERBER_SCHEDULES[d]))}m)",
                label_visibility="collapsed"
            )
            st.session_state.ferber_post_nap_wait_mins = fb_c3.segmented_control(
                "Post-nap wait",
                [15, 20],
                default=st.session_state.ferber_post_nap_wait_mins,
                format_func=lambda m: f"{m}m wait",
                selection_mode="single",
                label_visibility="collapsed"
            ) or 15

            # Live Ferber Check-In Countdown
            if ferber_start_dt and not active_sleep:
                elapsed_f = max(0, int((now - ferber_start_dt).total_seconds() / 60))
                ci_num, ci_gap, _, mins_left = get_ferber_checkins(elapsed_f, st.session_state.ferber_day)
                st.warning(
                    f"⏱️ **In Crib: {elapsed_f}m** (since {ferber_start_dt.strftime('%I:%M %p').lstrip('0')}) • "
                    f"Check-In **#{ci_num}** ({ci_gap}m gap) in **{mins_left}m**"
                )
                fc_a, fc_b = st.columns(2)
                if fc_a.button("✅ Logged Check-In", use_container_width=True):
                    db.table("mood_logs").insert({
                        "timestamp": now.isoformat(),
                        "mood_tag": "Fussy / Bored",
                        "mins_awake": mins_awake,
                        "logged_by": parent,
                        "action_taken": "Ferber Check-In"
                    }).execute()
                    st.toast(f"Check-In #{ci_num} logged!")
                    st.rerun()
                if fc_b.button("✖️ Cancel Ferber Timer", use_container_width=True):
                    st.session_state.ferber_start_iso = None
                    st.rerun()

            # Automatic Post-Nap Wait Countdown (after short nap <45m)
            elif post_nap_wait_active and last_end_dt and not active_sleep:
                wait_goal = st.session_state.ferber_post_nap_wait_mins
                wait_rem = max(0, wait_goal - mins_awake)
                if wait_rem > 0:
                    st.info(
                        f"🕒 **Short Nap ({last_nap_mins}m) — Waiting to Resettle:** "
                        f"**{wait_rem}m remaining** of {wait_goal}m wait (ends at {(last_end_dt + timedelta(minutes=wait_goal)).strftime('%I:%M %p').lstrip('0')})"
                    )
                else:
                    st.error(
                        f"⏰ **{wait_goal}m Post-Nap Wait Complete** ({mins_awake}m since {last_end_dt.strftime('%I:%M %p').lstrip('0')} wake-up) — go in and end the nap now."
                    )

    # --- CLEAN TOP POPOVER FOR EDITING / DELETING ALREADY-SAVED LOGS ---
    with top_r:
        with st.popover("✏️ Edit / Delete Log", use_container_width=True):
            edit_target = st.segmented_control(
                "Log type",
                ["Sleep", "Feed", "Diaper", "Mood", "Aborted"],
                default="Sleep",
                selection_mode="single",
                label_visibility="collapsed"
            ) or "Sleep"

            if edit_target == "Aborted":
                if not hist_mood_df.empty:
                    recent_ab = hist_mood_df[
                        (hist_mood_df["ts_dt"] >= cycle_start)
                        & (hist_mood_df["action_taken"].fillna("").str.strip() == "Aborted Crib (5m Reset)")
                    ].copy()
                    if not recent_ab.empty:
                        ab_options = {
                            f"{row['ts_dt'].strftime('%I:%M %p').lstrip('0')} — Aborted Nap ({row['logged_by']})": row
                            for _, row in recent_ab.iterrows()
                        }
                        sel_ab_label = st.selectbox("Select aborted nap entry", list(ab_options.keys()))
                        sel_ab = ab_options[sel_ab_label]
                        new_ab_time = st.time_input("Official abort time", value=sel_ab["ts_dt"].time(), step=60, key="edit_ab_time")

                        ab1, ab2 = st.columns(2)
                        if ab1.button("💾 Update", use_container_width=True, type="primary"):
                            upd_dt = resolve_mobile_time(new_ab_time, now)
                            upd_awake = get_mins_awake_at(upd_dt, hist_sleep_df)
                            db.table("mood_logs").update({
                                "timestamp": upd_dt.isoformat(),
                                "mood_tag": "Fussy / Bored",
                                "mins_awake": upd_awake,
                                "action_taken": "Aborted Crib (5m Reset)"
                            }).eq("id", int(sel_ab["id"])).execute()
                            st.rerun()
                        if ab2.button("🗑️ Delete", use_container_width=True):
                            db.table("mood_logs").delete().eq("id", int(sel_ab["id"])).execute()
                            st.rerun()
                    else:
                        st.caption("No aborted naps in the last 24h.")
                else:
                    st.caption("No aborted naps available.")

            elif edit_target == "Mood":
                if not hist_mood_df.empty:
                    recent_m = hist_mood_df[hist_mood_df["ts_dt"] >= cycle_start].copy()
                    if not recent_m.empty:
                        m_options = {
                            f"{row['ts_dt'].strftime('%I:%M %p').lstrip('0')} — {row['mood_tag']} ({row['action_taken']})": row
                            for _, row in recent_m.iterrows()
                        }
                        selected_m_label = st.selectbox("Select mood entry", list(m_options.keys()))
                        sel_m = m_options[selected_m_label]

                        new_m_time = st.time_input("Time", value=sel_m["ts_dt"].time(), step=60, key="edit_m_time")
                        edit_mood_list = MOOD_OPTIONS if sel_m["mood_tag"] in MOOD_OPTIONS else [sel_m["mood_tag"]] + MOOD_OPTIONS
                        m_idx = edit_mood_list.index(sel_m["mood_tag"])
                        new_m_tag = st.selectbox("Mood / Event", edit_mood_list, index=m_idx, key="edit_m_tag")

                        norm_sel_act = normalize_action(sel_m["action_taken"])
                        act_list = STANDARD_ACTIONS if norm_sel_act in STANDARD_ACTIONS else [norm_sel_act] + STANDARD_ACTIONS
                        a_idx = act_list.index(norm_sel_act) if norm_sel_act in act_list else 0
                        new_m_act = st.selectbox("Action taken", act_list, index=a_idx, accept_new_options=True, key="edit_m_act")

                        eb1, eb2 = st.columns(2)
                        if eb1.button("💾 Update", use_container_width=True, type="primary"):
                            upd_dt = resolve_mobile_time(new_m_time, now)
                            upd_awake = get_mins_awake_at(upd_dt, hist_sleep_df)
                            db.table("mood_logs").update({
                                "timestamp": upd_dt.isoformat(),
                                "mood_tag": new_m_tag,
                                "mins_awake": upd_awake,
                                "action_taken": new_m_act
                            }).eq("id", int(sel_m["id"])).execute()
                            st.rerun()
                        if eb2.button("🗑️ Delete", use_container_width=True):
                            db.table("mood_logs").delete().eq("id", int(sel_m["id"])).execute()
                            st.rerun()
                    else:
                        st.caption("No mood entries in the last 24h.")
                else:
                    st.caption("No mood entries available.")

            elif edit_target == "Feed":
                if not hist_feed_df.empty:
                    recent_f = hist_feed_df[hist_feed_df["end_dt"] >= cycle_start].copy()
                    if not recent_f.empty:
                        f_options = {
                            f"{row['start_dt'].strftime('%I:%M %p').lstrip('0')} – {row['end_dt'].strftime('%I:%M %p').lstrip('0')} ({row['feed_type']}, {int(round(row['dur']))}m)": row
                            for _, row in recent_f.iterrows()
                        }
                        selected_f_label = st.selectbox("Select feed entry", list(f_options.keys()))
                        sel_f = f_options[selected_f_label]

                        fc1, fc2 = st.columns(2)
                        new_f_start = fc1.time_input("Started", value=sel_f["start_dt"].time(), step=60, key="edit_f_start")
                        new_f_end = fc2.time_input("Ended", value=sel_f["end_dt"].time(), step=60, key="edit_f_end")

                        fb1, fb2 = st.columns(2)
                        if fb1.button("💾 Update", use_container_width=True, type="primary"):
                            upd_fs = resolve_mobile_time(new_f_start, now)
                            upd_fe = resolve_mobile_time(new_f_end, now)
                            if upd_fs > upd_fe:
                                upd_fs -= timedelta(days=1)
                            upd_ftype, _ = classify_feed(upd_fs, upd_fe, learned_full_mins, is_overnight_hours)
                            db.table("feed_logs").update({
                                "timestamp": upd_fs.isoformat(),
                                "end_time": upd_fe.isoformat(),
                                "feed_type": upd_ftype
                            }).eq("id", int(sel_f["id"])).execute()
                            st.rerun()
                        if fb2.button("🗑️ Delete", use_container_width=True):
                            db.table("feed_logs").delete().eq("id", int(sel_f["id"])).execute()
                            st.rerun()
                    else:
                        st.caption("No completed feeds in the last 24h.")
                else:
                    st.caption("No feed entries available.")

            elif edit_target == "Diaper":
                if not hist_diaper_df.empty:
                    recent_d = hist_diaper_df[hist_diaper_df["ts_dt"] >= cycle_start].copy()
                    if not recent_d.empty:
                        d_options = {
                            f"{row['ts_dt'].strftime('%I:%M %p').lstrip('0')} — {row['diaper_type']} ({row['logged_by']})": row
                            for _, row in recent_d.iterrows()
                        }
                        selected_d_label = st.selectbox("Select diaper entry", list(d_options.keys()))
                        sel_d = d_options[selected_d_label]

                        new_d_time = st.time_input("Time", value=sel_d["ts_dt"].time(), step=60, key="edit_d_time")
                        d_idx = DIAPER_TYPES.index(sel_d["diaper_type"]) if sel_d["diaper_type"] in DIAPER_TYPES else 0
                        new_d_type = st.selectbox("Diaper Type", DIAPER_TYPES, index=d_idx, key="edit_d_type")

                        db1, db2 = st.columns(2)
                        if db1.button("💾 Update", use_container_width=True, type="primary"):
                            upd_d_dt = resolve_mobile_time(new_d_time, now)
                            db.table("diaper_logs").update({
                                "timestamp": upd_d_dt.isoformat(),
                                "diaper_type": new_d_type
                            }).eq("id", int(sel_d["id"])).execute()
                            st.rerun()
                        if db2.button("🗑️ Delete", use_container_width=True):
                            db.table("diaper_logs").delete().eq("id", int(sel_d["id"])).execute()
                            st.rerun()
                    else:
                        st.caption("No diapers in the last 24h.")
                else:
                    st.caption("No diaper entries available.")

            else:
                if not hist_sleep_df.empty:
                    recent_s = hist_sleep_df[hist_sleep_df["end_dt"] >= cycle_start].copy()
                    if not recent_s.empty:
                        s_options = {
                            f"{row['start_dt'].strftime('%I:%M %p').lstrip('0')} – {row['end_dt'].strftime('%I:%M %p').lstrip('0')} ({row['sleep_type']}, {int(row['dur'])}m)": row
                            for _, row in recent_s.iterrows()
                        }
                        selected_s_label = st.selectbox("Select sleep entry", list(s_options.keys()))
                        sel_s = s_options[selected_s_label]

                        sc1, sc2 = st.columns(2)
                        new_s_start = sc1.time_input("Fell asleep", value=sel_s["start_dt"].time(), step=60, key="edit_s_start")
                        new_s_end = sc2.time_input("Woke up", value=sel_s["end_dt"].time(), step=60, key="edit_s_end")
                        new_s_rescued = st.checkbox("Nap was rescued / extended", value=bool(sel_s["rescued"]), key="edit_s_rescued")

                        sb1, sb2 = st.columns(2)
                        if sb1.button("💾 Update", use_container_width=True, type="primary"):
                            upd_s_dt = resolve_mobile_time(new_s_start, now)
                            upd_e_dt = resolve_mobile_time(new_s_end, now)
                            if upd_s_dt > upd_e_dt:
                                upd_s_dt -= timedelta(days=1)
                            db.table("sleep_logs").update({
                                "start_time": upd_s_dt.isoformat(),
                                "end_time": upd_e_dt.isoformat(),
                                "rescued": new_s_rescued
                            }).eq("id", int(sel_s["id"])).execute()
                            st.rerun()
                        if sb2.button("🗑️ Delete", use_container_width=True):
                            db.table("sleep_logs").delete().eq("id", int(sel_s["id"])).execute()
                            st.rerun()
                    else:
                        st.caption("No completed sleeps in the last 24h.")
                else:
                    st.caption("No sleep entries available.")

    # --- 4-CARD METRIC STRIP ---
    if active_sleep:
        act_s_mins = active_nap_mins if active_sleep["sleep_type"] == "Nap" else active_night_mins
        state_val = "Asleep"
        state_delta = f"{act_s_mins}m asleep"
    else:
        state_val = "Awake"
        state_delta = f"{mins_awake}m awake"

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("State", state_val, delta=state_delta)
    if is_overnight_hours:
        night_hrs = round(live_night_sleep_mins / 60, 1)
        wake_word = "wake" if night_wakes_count == 1 else "wakes"
        c2.metric("Night Sleep", f"{night_hrs}h", delta=f"{night_wakes_count} {wake_word}")
    else:
        nap_word = "nap" if live_nap_count == 1 else "naps"
        c2.metric("Day Sleep", f"{live_day_sleep_mins}m / {day_cap}m", delta=f"{live_nap_count} {nap_word}")
    c3.metric(target_label, target_val, delta=target_delta)
    c4.metric("Next Feed", next_feed_str, delta=next_feed_delta)

    # --- AUTOPILOT COMMAND BANNER ---
    st.info(get_recommendation(
        active_sleep, last_wake, mins_awake, target_ww, total_day_mins, naps_today_count, last_nap_mins, day_awake_mins,
        now, recent_mood_event, best_calm_act, best_bored_act, pace_label,
        mins_since_feed, last_feed_type, mins_since_diaper, last_nap_rescued,
        hunger_threshold, learned_diaper_gap, next_feed_str,
        mins_until_feed, mins_until_diaper, feed_after_bedtime, bedtime_feed_time_str,
        bedtime_feed_done, is_overnight_hours, pre_nap_feed_time_str,
        ww_fussy_count, ww_screech_count, fatigue_override, post_feed_poop_check,
        feed_recently_refused, breather_active, aborted_late_nap_today, aborted_current_ww,
        aborted_time_str, live_night_sleep_mins, day_cap,
        st.session_state.ferber_enabled, st.session_state.ferber_day, ferber_start_dt, tonight_first_start_dt
    ))

    debt_tag = f" • Recovery -10m WW trim ({m_debrief['quality']['badge']})" if sleep_debt_trim > 0 else (f" • Last Night: {m_debrief['quality']['badge']}" if m_debrief["n_total_mins"] > 0 else "")
    ntfy_configured = bool(st.secrets.get("NTFY_TOPIC", "").strip())
    push_tag = " • 📲 Push On" if ntfy_configured else ""
    cap_col, test_col = st.columns([4, 1])
    cap_col.caption(f"🧠 {cal_note} • Full feed: ≥{learned_full_mins}m{debt_tag}{push_tag}")
    if ntfy_configured:
        if test_col.button("📲 Test Push", use_container_width=True):
            ok = send_ntfy_alert(
                "Calvin War Room Connected",
                f"Test push sent by {parent} at {now.strftime('%I:%M %p').lstrip('0')}.",
                priority="default",
                tags="white_check_mark"
            )
            if ok:
                st.toast("Test notification sent to subscribed phones!")
            else:
                st.toast("Push failed—verify NTFY_TOPIC in Streamlit Secrets.")

    # --- 1) MORNING OVERNIGHT DEBRIEF ---
    with st.expander("🌅 Morning Overnight Debrief (5:30 PM – 7 AM) & Today's Game Plan", expanded=(6 <= now.hour < 12)):
        st.caption(f"Window covered: **{m_debrief['window_label']}** • Morning wake: **{m_debrief['morning_wake_str']}** (Bed: **{m_debrief['n_bed_str']}**)")
        m1, m2, m3 = st.columns(3)
        q_info = m_debrief["quality"]
        q_val = f"{q_info['badge']} ({q_info['score']})" if q_info["score"] is not None else "—"
        q_delta = f"{q_info['efficiency']}% efficiency" if q_info["score"] is not None else "No night data"
        m1.metric("Night Quality", q_val, delta=q_delta)

        n_wake_word = "wake" if m_debrief["n_wakes"] == 1 else "wakes"
        m2.metric("Overnight Sleep", fmt_hm(m_debrief["n_total_mins"]) if m_debrief["n_total_mins"] > 0 else "—", delta=f"{m_debrief['n_wakes']} {n_wake_word} • {m_debrief['n_awake_mins']}m awake")
        m3.metric("Longest Stretch", fmt_hm(m_debrief["n_longest_mins"]) if m_debrief["n_longest_mins"] > 0 else "—", delta=f"Wake: {m_debrief['morning_wake_str']}")

        st.markdown(
            f"* **Overnight Intake & Output:** **{m_debrief['n_feed_cnt']}** feeds (**{m_debrief['n_feed_mins']}m** total) • "
            f"**{m_debrief['n_diaper_str']}** diapers • **{m_debrief['n_mood_cnt']}** mood/wake logs\n"
            f"* **Today's Adjustments:**"
        )
        for adj_line in m_debrief["adjustments"]:
            st.markdown(f"  - {adj_line}")

    # --- 2) EVENING DAYTIME DEBRIEF ---
    evening_expanded = (now.hour == 17 and now.minute >= 30) or (18 <= now.hour <= 21)
    with st.expander("🌙 Evening Daytime Debrief (7 AM – 5:30 PM) & Tonight's Game Plan", expanded=evening_expanded):
        st.caption(f"Window covered: **{e_debrief['window_label']}**")
        e1, e2, e3 = st.columns(3)
        e_nap_label = f"{e_debrief['d_nap_count']} naps ({e_debrief['d_rescued_cnt']} rescued)" if e_debrief["d_rescued_cnt"] > 0 else f"{e_debrief['d_nap_count']} naps"
        e1.metric("Day Sleep", f"{e_debrief['d_nap_mins']}m / {day_cap}m", delta=e_nap_label)
        e2.metric("Day Awake Load", fmt_hm(e_debrief["d_awake_mins"]), delta=f"Longest nap: {e_debrief['d_longest_nap']}m")
        e3.metric("Day Feeds & Output", f"{e_debrief['d_feed_cnt']} feeds", delta=f"{e_debrief['d_feed_mins']}m • {e_debrief['d_diaper_str']}")

        st.markdown(
            f"* **Daytime Moods & Resistance:** **{e_debrief['d_fussy_cnt']}** fussy resets / **{e_debrief['d_screech_cnt']}** screeches / **{e_debrief['d_aborted_cnt']}** aborted naps\n"
            f"* **Tonight's Game Plan:**"
        )
        for plan_line in e_debrief["tonight_plan"]:
            st.markdown(f"  - {plan_line}")

    if "active_drawer" not in st.session_state:
        st.session_state.active_drawer = None
    if "drawer_offset" not in st.session_state:
        st.session_state.drawer_offset = 0

    def open_drawer(drawer_cfg):
        st.session_state.active_drawer = drawer_cfg
        st.session_state.drawer_offset = 0

    # --- MAIN 2-COLUMN ACTION PANEL ---
    col_a, col_b = st.columns(2)
    with col_a:
        st.caption("**Sleep (Live + Ferber + Rescue / Abort)**")
        if not active_sleep:
            default_sleep_val = "Night" if (now.hour > 17 or (now.hour == 17 and now.minute >= 30) or now.hour < 7 or aborted_late_nap_today) else "Nap"
            sleep_kind = st.segmented_control(
                "Sleep Type",
                ["Nap", "Night"],
                default=default_sleep_val,
                selection_mode="single",
                label_visibility="collapsed"
            ) or default_sleep_val

            if st.session_state.ferber_enabled and not ferber_start_dt:
                if st.button("🛌 Placed in Crib (Start Ferber Timer)", use_container_width=True):
                    st.session_state.ferber_start_iso = now.isoformat()
                    st.rerun()

            if st.button("▶️ Fell Asleep Now", use_container_width=True, type="primary"):
                note_str = ""
                if ferber_start_dt:
                    latency = max(0, int((now - ferber_start_dt).total_seconds() / 60))
                    note_str = f"Ferber Day {st.session_state.ferber_day} latency: {latency}m"
                    st.session_state.ferber_start_iso = None
                db.table("sleep_logs").insert({
                    "sleep_type": sleep_kind,
                    "start_time": now.isoformat(),
                    "logged_by": parent,
                    "notes": note_str
                }).execute()
                st.session_state.active_drawer = None
                st.rerun()

            if can_rescue_last_nap:
                nap_start_str = datetime.fromisoformat(last_wake["start_time"]).astimezone(TZ).strftime("%I:%M %p").lstrip("0")
                r_col1, r_col2 = st.columns(2)
                if r_col1.button(f"🔄 Rescue {nap_start_str}", use_container_width=True):
                    db.table("sleep_logs").update({
                        "end_time": None,
                        "rescued": True
                    }).eq("id", last_wake["id"]).execute()
                    st.rerun()
                ab_label = f"✅ Aborted ({aborted_time_str})" if aborted_current_ww else "❌ Aborted Nap"
                if r_col2.button(ab_label, use_container_width=True, disabled=aborted_current_ww):
                    open_drawer({
                        "kind": "mood",
                        "label": "Aborted Nap",
                        "mood_tag": "Fussy / Bored",
                        "action_taken": "Aborted Crib (5m Reset)"
                    })
                    st.rerun()
            elif not is_overnight_hours and not aborted_current_ww and mins_awake >= 60:
                if st.button("❌ Aborted Nap Attempt", use_container_width=True):
                    open_drawer({
                        "kind": "mood",
                        "label": "Aborted Nap Attempt",
                        "mood_tag": "Fussy / Bored",
                        "action_taken": "Aborted Crib (5m Reset)"
                    })
                    st.rerun()

            s_sub1, s_sub2 = st.columns(2)
            if s_sub1.button("⏱️ Past Sleep", use_container_width=True):
                open_drawer({"kind": "past_sleep", "sleep_type": sleep_kind})
                st.rerun()
            if morning_wake_str == "Not logged" and 6 <= now.hour < 12:
                if s_sub2.button("☀️ Wake Anchor", use_container_width=True):
                    db.table("sleep_logs").insert({
                        "sleep_type": "Night",
                        "start_time": (now - timedelta(hours=10)).isoformat(),
                        "end_time": now.isoformat(),
                        "logged_by": parent,
                        "notes": "1-tap morning wake anchor"
                    }).execute()
                    st.rerun()
        else:
            rescued = st.checkbox("Nap was rescued / extended", value=bool(active_sleep.get("rescued", False)))
            if st.button("⏹️ Woke Up Now", use_container_width=True, type="primary"):
                db.table("sleep_logs").update({
                    "end_time": now.isoformat(),
                    "rescued": rescued
                }).eq("id", active_sleep["id"]).execute()
                st.session_state.active_drawer = None
                st.rerun()

        st.divider()
        st.caption("**Feed & Diaper (Start/End Time)**")
        if st.button("🍼 Log Feed (Start → End)", use_container_width=True):
            open_drawer({"kind": "feed"})
            st.rerun()

        d1, d2, d3 = st.columns(3)
        if d1.button("💧 Wet", use_container_width=True):
            open_drawer({"kind": "diaper", "diaper_type": "Wet"})
            st.rerun()
        if d2.button("💩 Dirty", use_container_width=True):
            open_drawer({"kind": "diaper", "diaper_type": "Dirty"})
            st.rerun()
        if d3.button("💧💩 Both", use_container_width=True):
            open_drawer({"kind": "diaper", "diaper_type": "Wet + Dirty"})
            st.rerun()

    with col_b:
        st.caption("**Calvin's Mood**")
        m_row1_l, m_row1_r = st.columns(2)
        fussy_btn_label = f"😫 Fussy / Bored ({ww_fussy_count})" if ww_fussy_count > 0 else "😫 Fussy / Bored"
        if m_row1_l.button(fussy_btn_label, use_container_width=True):
            open_drawer({
                "kind": "mood",
                "label": "Fussy / Bored",
                "mood_tag": "Fussy / Bored",
                "action_taken": best_bored_act
            })
            st.rerun()

        if m_row1_r.button("🤸 Wired (+15m WW)", use_container_width=True):
            open_drawer({
                "kind": "mood",
                "label": "Wired (+15m WW)",
                "mood_tag": "Wired / Fighting Sleep",
                "action_taken": "New Room / Toy Switch"
            })
            st.rerun()

        if st.button("🚨 Cortisol Screech", use_container_width=True):
            open_drawer({
                "kind": "mood",
                "label": "Cortisol Screech",
                "mood_tag": "Cortisol Screech",
                "action_taken": best_calm_act
            })
            st.rerun()

        st.divider()
        st.caption("**Parent Actions & Resets**")
        a_row1_l, a_row1_r = st.columns(2)
        if a_row1_l.button("⏸️ Breather (3–5m)", use_container_width=True):
            open_drawer({
                "kind": "mood",
                "label": "Parent Breather (3–5m)",
                "mood_tag": "Fussy / Bored",
                "action_taken": "Crib Pause / Parent Breather (3–5m)"
            })
            st.rerun()

        if a_row1_r.button("🚫 Feed Refused", use_container_width=True):
            open_drawer({
                "kind": "mood",
                "label": "Feed Offered / Refused",
                "mood_tag": "Fussy / Bored",
                "action_taken": "Feed Offered / Refused"
            })
            st.rerun()

        quick_resets = [
            ("🧸 WFH", "WFH Station Swap (5–10m)"),
            ("🌿 Out", "Outside / Fresh Air Reset"),
            ("🤱 Carry", "Carrier / Motion Rocking"),
            ("🌑 Dark", "Dark Room / Fan Wind-Down"),
            ("🚗 Car", "Car Ride / Errands")
        ]
        q_cols = st.columns(len(quick_resets))
        for idx, (short_lbl, full_act) in enumerate(quick_resets):
            if q_cols[idx].button(short_lbl, use_container_width=True, key=f"q_reset_{idx}"):
                open_drawer({
                    "kind": "reset",
                    "label": full_act,
                    "action_taken": full_act
                })
                st.rerun()

    drawer = st.session_state.active_drawer
    if drawer:
        with st.container(border=True):
            dkind = drawer["kind"]
            if dkind == "feed":
                st.markdown("**🍼 Log Feed Window (Start → End)**")
                fc1, fc2 = st.columns(2)
                f_start_in = fc1.time_input("Start time", value=(now - timedelta(minutes=5)).time(), step=60, key="dr_feed_s")
                f_end_in = fc2.time_input("End time", value=now.time(), step=60, key="dr_feed_e")
                fs_dt = resolve_mobile_time(f_start_in, now)
                fe_dt = resolve_mobile_time(f_end_in, now)
                if fs_dt > fe_dt:
                    fs_dt -= timedelta(days=1)
                preview_type, preview_mins = classify_feed(fs_dt, fe_dt, learned_full_mins, is_overnight_hours)
                b_save, b_cancel = st.columns([3, 1])
                if b_save.button(f"💾 Save Feed ({preview_mins}m → {preview_type})", use_container_width=True, type="primary"):
                    db.table("feed_logs").insert({
                        "timestamp": fs_dt.isoformat(),
                        "end_time": fe_dt.isoformat(),
                        "feed_type": preview_type,
                        "logged_by": parent
                    }).execute()
                    st.session_state.active_drawer = None
                    st.rerun()
                if b_cancel.button("Cancel", use_container_width=True):
                    st.session_state.active_drawer = None
                    st.rerun()

            elif dkind == "diaper":
                d_label = drawer["diaper_type"]
                st.markdown(f"**🧷 Log Diaper: {d_label}**")
                oc1, oc2, oc3, oc4 = st.columns(4)
                if oc1.button("Now", use_container_width=True, key="d_off_0"):
                    st.session_state.drawer_offset = 0
                if oc2.button("-5m", use_container_width=True, key="d_off_5"):
                    st.session_state.drawer_offset = 5
                if oc3.button("-10m", use_container_width=True, key="d_off_10"):
                    st.session_state.drawer_offset = 10
                if oc4.button("-15m", use_container_width=True, key="d_off_15"):
                    st.session_state.drawer_offset = 15

                default_d_dt = now - timedelta(minutes=st.session_state.drawer_offset)
                d_time_in = st.time_input("Diaper change time", value=default_d_dt.time(), step=60, key=f"dr_diaper_t_{st.session_state.drawer_offset}")
                b_save, b_cancel = st.columns([3, 1])
                if b_save.button(f"💾 Save {d_label} Diaper", use_container_width=True, type="primary"):
                    d_dt = resolve_mobile_time(d_time_in, now)
                    db.table("diaper_logs").insert({
                        "timestamp": d_dt.isoformat(),
                        "diaper_type": d_label,
                        "logged_by": parent
                    }).execute()
                    st.session_state.active_drawer = None
                    st.rerun()
                if b_cancel.button("Cancel", use_container_width=True):
                    st.session_state.active_drawer = None
                    st.rerun()

            elif dkind in ("mood", "reset"):
                m_lbl = drawer["label"]
                st.markdown(f"**📝 Log {m_lbl}**")
                oc1, oc2, oc3, oc4 = st.columns(4)
                if oc1.button("Now", use_container_width=True, key="m_off_0"):
                    st.session_state.drawer_offset = 0
                if oc2.button("-5m", use_container_width=True, key="m_off_5"):
                    st.session_state.drawer_offset = 5
                if oc3.button("-10m", use_container_width=True, key="m_off_10"):
                    st.session_state.drawer_offset = 10
                if oc4.button("-15m", use_container_width=True, key="m_off_15"):
                    st.session_state.drawer_offset = 15

                default_m_dt = now - timedelta(minutes=st.session_state.drawer_offset)
                m_time_in = st.time_input("Time it happened", value=default_m_dt.time(), step=60, key=f"dr_mood_t_{st.session_state.drawer_offset}")
                b_save, b_cancel = st.columns([3, 1])
                if b_save.button(f"💾 Save {m_lbl}", use_container_width=True, type="primary"):
                    ev_dt = resolve_mobile_time(m_time_in, now)
                    ev_awake = get_mins_awake_at(ev_dt, hist_sleep_df) if st.session_state.drawer_offset > 0 else mins_awake
                    act_val = drawer["action_taken"]

                    if dkind == "reset":
                        updated_recent = False
                        if not hist_mood_df.empty:
                            latest_m = hist_mood_df.iloc[0]
                            if abs((ev_dt - latest_m["ts_dt"]).total_seconds()) <= 600 and normalize_action(latest_m.get("action_taken", "")) != "Aborted Crib (5m Reset)":
                                db.table("mood_logs").update({"action_taken": act_val}).eq("id", int(latest_m["id"])).execute()
                                updated_recent = True
                        if not updated_recent:
                            db.table("mood_logs").insert({
                                "timestamp": ev_dt.isoformat(),
                                "mood_tag": "Fussy / Bored",
                                "mins_awake": ev_awake,
                                "logged_by": parent,
                                "action_taken": act_val
                            }).execute()
                    else:
                        m_tag = drawer["mood_tag"]
                        db.table("mood_logs").insert({
                            "timestamp": ev_dt.isoformat(),
                            "mood_tag": m_tag,
                            "mins_awake": ev_awake,
                            "logged_by": parent,
                            "action_taken": act_val
                        }).execute()

                        partner = "Ashley" if parent == "Daniel" else "Daniel"
                        if m_tag == "Cortisol Screech":
                            send_ntfy_alert(
                                f"Heads-Up for {partner} (Cortisol Screech)",
                                f"{parent} logged Cortisol Screech ({act_val}) at {ev_awake}m awake.",
                                priority="high",
                                tags="sos"
                            )
                        elif act_val == "Crib Pause / Parent Breather (3–5m)":
                            send_ntfy_alert(
                                f"Parent Breather ({parent})",
                                f"{parent} is taking a 3–5m crib pause at {ev_awake}m awake before wind-down.",
                                priority="high",
                                tags="sos"
                            )
                        elif act_val == "Aborted Crib (5m Reset)":
                            send_ntfy_alert(
                                f"Aborted Nap Logged ({ev_dt.strftime('%I:%M %p').lstrip('0')})",
                                f"{parent} aborted nap/rescue at {ev_awake}m awake — next wake window trimmed by 10m.",
                                priority="default",
                                tags="x"
                            )

                    st.session_state.active_drawer = None
                    st.rerun()
                if b_cancel.button("Cancel", use_container_width=True):
                    st.session_state.active_drawer = None
                    st.rerun()

            elif dkind == "past_sleep":
                st.markdown("**😴 Log Completed Past Sleep (Start → End)**")
                ps_type = st.segmented_control(
                    "Type",
                    ["Nap", "Night"],
                    default=drawer.get("sleep_type", "Nap"),
                    selection_mode="single",
                    key="dr_ps_type"
                ) or "Nap"
                sc1, sc2 = st.columns(2)
                ps_start = sc1.time_input("Fell asleep", value=(now - timedelta(minutes=40)).time(), step=60, key="dr_ps_s")
                ps_end = sc2.time_input("Woke up", value=now.time(), step=60, key="dr_ps_e")
                ps_rescued = st.checkbox("Nap was rescued / extended", key="dr_ps_rescued")
                b_save, b_cancel = st.columns([3, 1])
                if b_save.button("💾 Save Completed Sleep", use_container_width=True, type="primary"):
                    s_dt = resolve_mobile_time(ps_start, now)
                    e_dt = resolve_mobile_time(ps_end, now)
                    if s_dt > e_dt:
                        s_dt -= timedelta(days=1)
                    db.table("sleep_logs").insert({
                        "sleep_type": ps_type,
                        "start_time": s_dt.isoformat(),
                        "end_time": e_dt.isoformat(),
                        "rescued": ps_rescued,
                        "logged_by": parent
                    }).execute()
                    st.session_state.active_drawer = None
                    st.rerun()
                if b_cancel.button("Cancel", use_container_width=True):
                    st.session_state.active_drawer = None
                    st.rerun()

    st.subheader("📊 24-Hour Visual Rhythm (7:00 AM – 6:59 AM)")
    hb_anchor = now.replace(hour=7, minute=0, second=0, microsecond=0)
    if now.hour < 7:
        hb_anchor -= timedelta(days=1)

    view_day = st.segmented_control(
        "Timeline Window:",
        ["Current Cycle (7 AM – 6:59 AM)", "Previous Cycle (Yesterday)"],
        default="Current Cycle (7 AM – 6:59 AM)",
        selection_mode="single",
        label_visibility="collapsed"
    ) or "Current Cycle (7 AM – 6:59 AM)"
    win_start = hb_anchor if "Current" in view_day else (hb_anchor - timedelta(days=1))
    win_end = win_start + timedelta(hours=23, minutes=59, seconds=59)

    timeline_chart = build_huckleberry_timeline(
        win_start, win_end, hist_sleep_df, hist_feed_df, hist_diaper_df, hist_mood_df,
        active_sleep, now
    )
    st.altair_chart(timeline_chart, use_container_width=True)

    st.subheader("Last 24h Sleep, Feed, Diaper & Mood Log")

    if not hist_sleep_df.empty:
        cycle_sleep_view = hist_sleep_df[hist_sleep_df["end_dt"] >= cycle_start].sort_values("start_dt", ascending=False).copy()
        if not cycle_sleep_view.empty:
            cycle_sleep_view["Window"] = (
                cycle_sleep_view["start_dt"].dt.strftime("%I:%M %p").str.lstrip("0")
                + " – "
                + cycle_sleep_view["end_dt"].dt.strftime("%I:%M %p").str.lstrip("0")
            )
            cycle_sleep_view["Mins"] = cycle_sleep_view["dur"].astype(int)
            st.dataframe(
                cycle_sleep_view[["Window", "sleep_type", "Mins", "rescued", "logged_by", "notes"]],
                use_container_width=True,
                hide_index=True
            )

    if not hist_feed_df.empty:
        cycle_feed_view = hist_feed_df[hist_feed_df["end_dt"] >= cycle_start].copy()
        if not cycle_feed_view.empty:
            cycle_feed_view["Window"] = (
                cycle_feed_view["start_dt"].dt.strftime("%I:%M %p").str.lstrip("0")
                + " – "
                + cycle_feed_view["end_dt"].dt.strftime("%I:%M %p").str.lstrip("0")
            )
            cycle_feed_view["Mins"] = cycle_feed_view["dur"].round().astype(int)
            st.dataframe(
                cycle_feed_view[["Window", "Mins", "feed_type", "logged_by"]],
                use_container_width=True,
                hide_index=True
            )

    if not hist_diaper_df.empty:
        cycle_diaper_view = hist_diaper_df[hist_diaper_df["ts_dt"] >= cycle_start].copy()
        if not cycle_diaper_view.empty:
            cycle_diaper_view["Time"] = cycle_diaper_view["ts_dt"].dt.strftime("%I:%M %p").str.lstrip("0")
            st.dataframe(
                cycle_diaper_view[["Time", "diaper_type", "logged_by"]],
                use_container_width=True,
                hide_index=True
            )

    if not hist_mood_df.empty:
        cycle_mood_view = hist_mood_df[hist_mood_df["ts_dt"] >= cycle_start].copy()
        if not cycle_mood_view.empty:
            cycle_mood_view["Time"] = cycle_mood_view["ts_dt"].dt.strftime("%I:%M %p").str.lstrip("0")
            st.dataframe(
                cycle_mood_view[["Time", "mood_tag", "mins_awake", "logged_by", "action_taken"]],
                use_container_width=True,
                hide_index=True
            )
        else:
            st.caption("No mood events logged in the last 24h.")
    else:
        st.caption("No mood events logged in the last 24h.")

    with st.expander("🧠 7-Day Pattern, Rescue, Charts & Checkup Export"):
        total_24h_hrs = round((live_day_sleep_mins + live_night_sleep_mins) / 60, 1)
        r1, r2, r3 = st.columns(3)
        r1.metric("24h Total Sleep", f"{total_24h_hrs}h", delta=f"{fmt_hm(day_awake_mins)} day awake")
        r2.metric("24h Feeds", f"{cycle_feed_count}", delta=f"{cycle_feed_mins}m total")
        r3.metric("24h Output", f"{cycle_wet_cnt}💧 / {cycle_dirty_cnt}💩")

        st.divider()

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

        t1, t2 = st.columns(2)
        t1.metric(
            "7-Day Aborted Naps",
            f"{transition_metrics['aborted_7d']}",
            delta=f"{transition_metrics['late_aborted_7d']} late-day N4 refusals"
        )
        readiness_val = (
            "Ready / Active"
            if (transition_metrics["late_aborted_7d"] >= 2 or transition_metrics["days_3nap_7d"] >= 3)
            else "Building"
        )
        t2.metric(
            "3-Nap Transition",
            readiness_val,
            delta=f"{transition_metrics['days_3nap_7d']} 3-nap days (7d)"
        )

        if overnight_insights:
            on_df = pd.DataFrame(overnight_insights)
            fs_rate = int((on_df["false_start"].sum() / len(on_df)) * 100)
            avg_longest = round(on_df["longest_stretch"].mean() / 60, 1)
            avg_q = int(round(on_df["quality_score"].dropna().mean())) if not on_df["quality_score"].dropna().empty else 0
            avg_eff = int(round(on_df["efficiency"].dropna().mean())) if not on_df["efficiency"].dropna().empty else 0
            q_lbl = "🟢 High" if avg_q >= 78 else ("🟡 Mediocre" if avg_q >= 55 else "🔴 Low")

            o1, o2, o3 = st.columns(3)
            o1.metric("7-Day Night Quality", f"{q_lbl} ({avg_q})", delta=f"Avg {avg_eff}% efficiency")
            o2.metric("False-Start Rate", f"{fs_rate}%", delta=f"{len(on_df)} nights")
            o3.metric("Avg Longest Stretch", f"{avg_longest}h")

        if cross_correlations:
            st.markdown("**Cross-Stream Nap Drivers (7-Day Unrescued Naps):**")
            if "feed_nap" in cross_correlations:
                rf_avg, rf_n, of_avg, of_n = cross_correlations["feed_nap"]
                st.caption(
                    f"🍼 **Fed ≤45m before nap:** avg **{rf_avg}m** ({rf_n} naps) vs. "
                    f"**>45m after feed:** avg **{of_avg}m** ({of_n} naps)"
                )
            if "diaper_nap" in cross_correlations:
                fd_avg, fd_n, od_avg, od_n = cross_correlations["diaper_nap"]
                st.caption(
                    f"🧷 **Fresh diaper (≤90m before nap):** avg **{fd_avg}m** ({fd_n} naps) vs. "
                    f"**older diaper:** avg **{od_avg}m** ({od_n} naps)"
                )

        if len(feed_nap_scatter) >= 3:
            st.markdown("**Nap Length vs. Feed Timing (7-Day Unrescued Naps):**")
            scatter_df = pd.DataFrame(feed_nap_scatter)
            scatter_chart = (
                alt.Chart(scatter_df)
                .mark_circle(size=85, opacity=0.85)
                .encode(
                    x=alt.X("Mins Since Feed:Q", title="Minutes Since Last Feed Ended"),
                    y=alt.Y("Nap Duration (m):Q", title="Unrescued Nap Length (m)"),
                    color=alt.Color("Feed Type:N", legend=alt.Legend(orient="bottom", title=None)),
                    tooltip=["Mins Since Feed:Q", "Nap Duration (m):Q", "Feed Type:N"]
                )
                .properties(height=180)
            )
            st.altair_chart(scatter_chart, use_container_width=True)

        if action_leaderboard:
            st.markdown("**Intervention Effectiveness Leaderboard (7-Day Conversion):**")
            st.dataframe(pd.DataFrame(action_leaderboard), use_container_width=True, hide_index=True)

        if not hist_mood_df.empty:
            fussy_rows = hist_mood_df[hist_mood_df["mood_tag"] == "Fussy / Bored"]
            if not fussy_rows.empty:
                st.caption(f"Avg boredom/fuss onset: **{int(fussy_rows['mins_awake'].mean())}m** awake (before true sleepiness).")

        st.divider()
        export_rows = []
        if not hist_sleep_df.empty:
            for _, r in hist_sleep_df.iterrows():
                export_rows.append({
                    "Timestamp": r["start_dt"].strftime("%Y-%m-%d %H:%M"),
                    "End": r["end_dt"].strftime("%Y-%m-%d %H:%M"),
                    "Stream": "Sleep",
                    "Type": r["sleep_type"],
                    "Duration_Mins": int(round(r["dur"])),
                    "Detail": r.get("notes") or ("Rescued" if r.get("rescued") else "Unrescued"),
                    "Logged_By": r.get("logged_by", "")
                })
        if not hist_feed_df.empty:
            for _, r in hist_feed_df.iterrows():
                export_rows.append({
                    "Timestamp": r["start_dt"].strftime("%Y-%m-%d %H:%M"),
                    "End": r["end_dt"].strftime("%Y-%m-%d %H:%M"),
                    "Stream": "Feed",
                    "Type": r["feed_type"],
                    "Duration_Mins": int(round(r["dur"])),
                    "Detail": "",
                    "Logged_By": r.get("logged_by", "")
                })
        if not hist_diaper_df.empty:
            for _, r in hist_diaper_df.iterrows():
                export_rows.append({
                    "Timestamp": r["ts_dt"].strftime("%Y-%m-%d %H:%M"),
                    "End": "",
                    "Stream": "Diaper",
                    "Type": r["diaper_type"],
                    "Duration_Mins": "",
                    "Detail": "",
                    "Logged_By": r.get("logged_by", "")
                })
        if export_rows:
            export_df = pd.DataFrame(export_rows).sort_values("Timestamp", ascending=False)
            st.download_button(
                "📥 Download 7-Day Checkup Report (CSV)",
                data=export_df.to_csv(index=False).encode("utf-8"),
                file_name=f"calvin_7day_report_{now.strftime('%Y%m%d')}.csv",
                mime="text/csv",
                use_container_width=True
            )

render_live_war_room()
# END_OF_APP_PY
