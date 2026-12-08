#!/usr/bin/env python3
"""Summer Lock-In points scorer.

Rescores the whole lock-in from the start date every run, so late log entries
and WHOOP updates are always picked up.

Usage: python3 lockin/score.py <data_dir> [--today YYYY-MM-DD]

<data_dir> holds (any may be missing):
  whoop_workouts.json   raw whoop_get_workouts result ({"records": [...]})
  whoop_recovery.json   raw whoop_get_recovery result
  whoop_sleep.json      raw whoop_get_sleep result (detail "full" or compact)
  manual.json           rows of the doc's Activity log:
                        [{"date","who","what","drinks","points","note"}]
  transactions.json     PocketSmith debit transactions (list)
  dismissed.json        "To check" lines someone ticked in the doc (list of strings,
                        text after the checkbox); matching flags are not shown again

Writes <data_dir>/report.json and <data_dir>/report.md.
"""
import json
import re
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
R = json.loads((HERE / "rules.json").read_text())
TZ = timezone(timedelta(hours=R["utc_offset_hours"]))
START = date.fromisoformat(R["start"])
END = date.fromisoformat(R["end"])
FREE = {date.fromisoformat(d) for d in R["free_days"]}
EARN = R["earn"]
LABEL = {
    "gym": "Gym", "sprints": "Sprints", "pole": "Pole", "basketball": "Basketball",
    "racquet_boxing": "Racquet/boxing", "other_active": "Other active",
    "pilates_yoga": "Pilates/yoga/mobility", "whoop_green": "WHOOP green",
    "sleep_85": "Sleep 85%+", "meal_out": "Meal out", "alcohol": "Alcohol",
    "adjust": "Adjust",
}
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def load(d, name, default):
    p = Path(d) / name
    if not p.exists():
        return default
    v = json.loads(p.read_text())
    if isinstance(v, dict) and "records" in v:
        return v["records"]
    return v


def parse_date(s):
    """Accepts 2026-12-08, 8/12, 8/12/26, 8 Dec, Tue 8 Dec 2026."""
    if not s:
        return None
    s = str(s).strip().lower()
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return date(int(m[1]), int(m[2]), int(m[3]))
    m = re.search(r"(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?", s)
    if m:
        d, mo = int(m[1]), int(m[2])
        y = int(m[3]) if m[3] else (2026 if mo == 12 else 2027)
        y = y + 2000 if y < 100 else y
        return date(y, mo, d)
    m = re.search(r"(\d{1,2})\s*([a-z]{3})[a-z]*\.?(?:\s+(\d{4}))?", s)
    if m and m[2] in MONTHS:
        mo = MONTHS[m[2]]
        y = int(m[3]) if m[3] else (2026 if mo == 12 else 2027)
        return date(y, mo, int(m[1]))
    return None


def norm_what(s):
    s = (s or "").strip().lower()
    table = [
        ("adjust", "adjust"), ("meal", "meal_out"), ("eat", "meal_out"),
        ("alcohol", "alcohol"), ("drink", "alcohol"), ("gym", "gym"),
        ("sprint", "sprints"), ("pole", "pole"), ("basket", "basketball"),
        ("racquet", "racquet_boxing"), ("box", "racquet_boxing"),
        ("padel", "racquet_boxing"), ("tennis", "racquet_boxing"),
        ("pickle", "racquet_boxing"), ("pilates", "pilates_yoga"),
        ("yoga", "pilates_yoga"), ("mobility", "pilates_yoga"),
        ("green", "whoop_green"), ("recovery", "whoop_green"),
        ("sleep", "sleep_85"), ("other", "other_active"), ("walk", "other_active"),
        ("hike", "other_active"), ("boulder", "other_active"), ("golf", "other_active"),
        ("volley", "other_active"),
    ]
    for k, v in table:
        if k in s:
            return v
    return None


def local(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(TZ)


def classify_workout(w):
    sport = (w.get("sport_name") or "").lower()
    sc = w.get("score") or {}
    mins = (local(w["end"]) - local(w["start"])).total_seconds() / 60
    for cat, names in R["whoop_sports"].items():
        if sport in names:
            if cat == "basketball":
                t = R["basketball_play_min"]
                if (sc.get("strain") or 0) < t["strain"] and (sc.get("average_heart_rate") or 0) < t["avg_hr"]:
                    return None, (f"Basketball {mins:.0f} min, avg HR {sc.get('average_heart_rate')} bpm, "
                                  f"strain {sc.get('strain', 0):.1f}: looks like coaching, not counted. "
                                  "If you played, tell Claude.")
            if cat == "running":
                return "other_active", (f"Run {mins:.0f} min counted as Other active (2). "
                                        "If it was a sprint session, tell Claude.")
            if cat == "walking":
                if mins >= R["long_walk_min_minutes"]:
                    return "other_active", None
                return None, None
            return cat, None
    return None, f"WHOOP activity '{sport}' ({mins:.0f} min) isn't in the rules; tell Claude if it should count."


def minimum_for(week):
    for a, b, m in R["weekly_minimum"]:
        if a <= week <= b:
            return m
    return R["weekly_minimum"][-1][2]


def week_of(d):
    return (d - START).days // 7 + 1


def main():
    args = sys.argv[1:]
    data_dir = args[0]
    today = datetime.now(TZ).date()
    if "--today" in args:
        today = date.fromisoformat(args[args.index("--today") + 1])
    # Score every day up to and including yesterday; today is shown as "so far".
    last = min(today, END)

    workouts = load(data_dir, "whoop_workouts.json", [])
    recovery = load(data_dir, "whoop_recovery.json", [])
    sleep = load(data_dir, "whoop_sleep.json", [])
    manual = load(data_dir, "manual.json", [])
    txs = load(data_dir, "transactions.json", [])
    dismissed = [x.strip()[:60] for x in load(data_dir, "dismissed.json", [])]

    earned = defaultdict(lambda: defaultdict(list))   # who -> date -> [(cat, pts, source)]; every session counts
    spent = defaultdict(lambda: defaultdict(list))    # who -> date -> [(cat, pts, note)]
    flags = []
    ONCE_A_DAY = {"whoop_green", "sleep_85"}  # one reading per day, so one point at most

    def add_once(who, d, cat, src):
        if not any(c == cat for c, _, _ in earned[who][d]):
            earned[who][d].append((cat, EARN[cat], src))
    exercise_min = defaultdict(float)

    # --- Jason: WHOOP workouts
    for w in workouts:
        if w.get("score_state") != "SCORED":
            continue
        d = local(w["start"]).date()
        if not (START <= d <= last):
            continue
        mins = (local(w["end"]) - local(w["start"])).total_seconds() / 60
        cat, note = classify_workout(w)
        if cat or (w.get("sport_name") != "basketball"):
            exercise_min[d] += mins
        if note:
            flags.append({"date": d.isoformat(), "who": "Jason", "flag": note})
        if cat:
            earned["Jason"][d].append((cat, EARN[cat], "WHOOP"))

    # --- Jason: recovery + sleep (credited to the wake date)
    rec_by = {}
    for r in recovery:
        d = date.fromisoformat(r["wake_date"])
        sc = r.get("score") or {}
        rec_by[d] = sc
        if START <= d <= last and (sc.get("recovery_score") or 0) >= R["whoop_green_min"]:
            add_once("Jason", d, "whoop_green", "WHOOP")
    sleep_by = {}
    for s in sleep:
        if s.get("nap"):
            continue
        d = date.fromisoformat(s["wake_date"])
        sleep_by[d] = s
        perf = (s.get("score") or {}).get("sleep_performance_percentage")
        if perf is None:
            perf = s.get("performance_pct") or s.get("sleep_performance")
        if START <= d <= last and (perf or 0) >= R["sleep_perf_min"]:
            add_once("Jason", d, "sleep_85", "WHOOP")

    # --- Activity log (both people)
    logged_spend_days = defaultdict(set)
    for row in manual:
        d = parse_date(row.get("date"))
        who = (row.get("who") or "").strip().title()
        cat = norm_what(row.get("what"))
        if not d or who not in R["people"] or not cat:
            if any((row.get(k) or "").strip() for k in ("date", "who", "what")):
                flags.append({"date": str(row.get("date")), "who": row.get("who") or "?",
                              "flag": f"Couldn't read log row {row}: needs a date, Jason/Holly and an activity."})
            continue
        if not (START <= d <= END):
            continue
        note = (row.get("note") or "").strip()
        if cat == "adjust":
            try:
                pts = float(str(row.get("points") or "0").replace("+", ""))
            except ValueError:
                flags.append({"date": d.isoformat(), "who": who, "flag": f"Adjust row has no number in Points: {row}"})
                continue
            if pts >= 0:
                earned[who][d].append(("adjust", pts, "log: " + (note or "adjust")))
            else:
                spent[who][d].append(("adjust", -pts, note or "adjust"))
            continue
        if cat == "meal_out":
            logged_spend_days[who].add(d)
            cost = 0 if d in FREE else R["spend"]["meal_out"]
            spent[who][d].append(("meal_out", cost, ("free day" if d in FREE else note)))
            continue
        if cat == "alcohol":
            logged_spend_days[who].add(d)
            raw = str(row.get("drinks") or "").strip()
            n = int(re.sub(r"\D", "", raw)) if re.search(r"\d", raw) else None
            if d in FREE:
                cost, why = 0, "free day"
            elif n is not None and n <= R["spend"]["free_drinks_per_day"]:
                cost, why = 0, f"{n} drinks, first {R['spend']['free_drinks_per_day']} free"
            else:
                cost, why = R["spend"]["alcohol"], (f"{n} drinks" if n is not None else "drinks not given")
                if n is None:
                    flags.append({"date": d.isoformat(), "who": who,
                                  "flag": "Alcohol logged without a drink count: charged 15. Add the count if it was 1-2."})
            # one alcohol charge per day
            if not any(c == "alcohol" and p > 0 for c, p, _ in spent[who][d]) or cost == 0:
                spent[who][d].append(("alcohol", cost, why))
            continue
        if cat in ONCE_A_DAY:
            add_once(who, d, cat, "log")
        else:
            earned[who][d].append((cat, EARN[cat], "log"))

    # --- PocketSmith: possible meals out / drinks to confirm (never charged)
    drink_re = re.compile(r"hotel|brew|bar\b|winery|wine|cellar|liquor|bottle|bws|dan murphy|tavern|pub\b|distill|rabbit ho|fall from grace", re.I)
    by_day = defaultdict(list)
    for t in txs:
        try:
            d = date.fromisoformat(t["date"])
        except Exception:
            continue
        if not (START <= d <= last) or d in FREE:
            continue
        amt = abs(float(t.get("amount") or 0))
        payee = (t.get("payee") or t.get("original_payee") or "").strip()
        cat = ((t.get("category") or {}).get("title") or "")
        kind = None
        if drink_re.search(payee):
            kind = "drinks?"
        elif cat == "Eating Out" and amt >= 15:
            kind = "meal out?"
        if kind:
            by_day[d].append(f"{payee[:32]} ${amt:.2f} ({kind})")
    for d, items in sorted(by_day.items()):
        if d not in logged_spend_days["Jason"]:
            flags.append({"date": d.isoformat(), "who": "Jason",
                          "flag": "Card spend that may be a meal out or drinks, not logged: " + "; ".join(items)
                                  + ". If it was, tell Claude."})

    # --- Daily ledger and weeks
    days = []
    d = START
    while d <= last:
        days.append(d)
        d += timedelta(days=1)

    people = {}
    for who in R["people"]:
        bal = 0.0
        daily, weeks = [], {}
        for d in days:
            e = sum(p for _, p, _ in earned[who][d])
            s = sum(p for _, p, _ in spent[who][d])
            bal += e - s
            if bal < 0:
                flags.append({"date": d.isoformat(), "who": who,
                              "flag": f"Balance went below zero ({bal:g}): points spent before they were earned."})
            daily.append({
                "date": d.isoformat(), "week": week_of(d), "free_day": d in FREE,
                "earned": e, "earned_items": [f"{LABEL.get(c, c)} {p:g}"
                                              + (" (log)" if src.startswith("log") else "")
                                              for c, p, src in earned[who][d]],
                "spent": s, "spent_items": [f"{LABEL[c]} {p:g}" + (f" ({n})" if n else "") for c, p, n in spent[who][d]],
                "balance": bal,
            })
            w = weeks.setdefault(week_of(d), {"week": week_of(d), "earned": 0.0, "spent": 0.0,
                                               "minimum": minimum_for(week_of(d)), "days": 0})
            w["earned"] += e
            w["spent"] += s
            w["days"] += 1
        for w in weeks.values():
            w["complete"] = w["days"] == 7
            w["hit_minimum"] = w["earned"] >= w["minimum"]
            w["to_go"] = max(0, w["minimum"] - w["earned"])
        people[who] = {"daily": daily, "weeks": weeks, "balance": bal}

    # --- Jason's goals, current week
    cw = week_of(last)
    wk_start = START + timedelta(days=7 * (cw - 1))
    wk_days = [x for x in days if wk_start <= x <= last]
    cats = defaultdict(int)
    for x in wk_days:
        for c, _, _ in earned["Jason"][x]:
            cats[c] += 1
    sl = [sleep_by[x] for x in wk_days if x in sleep_by]

    def asleep_h(s):
        st = (s.get("score") or {}).get("stage_summary") or {}
        if st:
            return (st["total_in_bed_time_milli"] - st["total_awake_time_milli"]) / 3.6e6
        return (s.get("asleep_min") or 0) / 60

    g = R["jason_goals"]
    hh, mm = map(int, g["asleep_by"].split(":"))
    uh, um = map(int, g["up_by"].split(":"))
    def before_bedtime(t):  # an evening start no later than the goal; after midnight never counts
        return t.hour >= 12 and (t.hour, t.minute) <= (hh, mm)
    by11 = sum(1 for s in sl if "start" in s and before_bedtime(local(s["start"])))
    upby = sum(1 for s in sl if "end" in s and (local(s["end"]).hour, local(s["end"]).minute) <= (uh, um))
    hrv_days = [rec_by[last - timedelta(days=i)].get("hrv_rmssd_milli") for i in range(7)
                if (last - timedelta(days=i)) in rec_by]
    hrv_days = [h for h in hrv_days if h]
    goals = {
        "week": cw,
        "gym": f"{cats['gym']}/{g['gym_per_week']}",
        "sprints": f"{cats['sprints']}/{g['sprints_per_week']}",
        "basketball": f"{cats['basketball']}/{g['basketball_per_week']}",
        "racquet_boxing": f"{cats['racquet_boxing']}/{g['racquet_boxing_per_week']}",
        "days_30min_exercise": f"{sum(1 for x in wk_days if exercise_min[x] >= g['daily_exercise_minutes'])}/{len(wk_days)}",
        "sleep_avg_h": round(sum(asleep_h(s) for s in sl) / len(sl), 2) if sl else None,
        "asleep_by_11": f"{by11}/{len(sl)} nights (goal {g['asleep_by_nights']} a week)",
        "up_by_730": f"{upby}/{len(sl)} mornings",
        "hrv_7d_avg": round(sum(hrv_days) / len(hrv_days), 1) if hrv_days else None,
    }

    flags = [f for f in flags if f"{f['date']} {f['who']}: {f['flag']}"[:60] not in dismissed]
    report = {"generated_for": last.isoformat(), "people": people, "flags": flags, "jason_goals": goals}
    Path(data_dir, "report.json").write_text(json.dumps(report, indent=1, default=str))
    Path(data_dir, "report.md").write_text(render(report, last))
    export_page_data(report, last, Path(data_dir, "page"))
    print(render(report, last))


def export_page_data(rep, last, out):
    """Five plain-row JSON files for the Summer Lock-In Scores page."""
    out.mkdir(parents=True, exist_ok=True)
    P = rep["people"]
    cw = week_of(last)
    now = datetime.now(TZ).isoformat(timespec="minutes")
    summary = []
    for who in R["people"]:
        w = P[who]["weeks"].get(cw, {"earned": 0, "spent": 0, "minimum": minimum_for(cw)})
        summary.append({
            "who": who, "balance": P[who]["balance"], "week": cw,
            "week_earned": w["earned"], "week_spent": w["spent"], "week_minimum": w["minimum"],
            "week_to_go": max(0, w["minimum"] - w["earned"]),
            "total_earned": sum(d["earned"] for d in P[who]["daily"]),
            "total_spent": sum(d["spent"] for d in P[who]["daily"]),
            "scored_to": last.isoformat(), "updated": now,
        })
    weeks = []
    for wk in range(1, 9):
        start = START + timedelta(days=7 * (wk - 1))
        J, H = P["Jason"]["weeks"].get(wk), P["Holly"]["weeks"].get(wk)

        def hit(w):
            if not w:
                return ""
            if w["hit_minimum"]:
                return "Yes"
            return "No" if w["complete"] else f"{fmt(w['to_go'])} to go"
        weeks.append({
            "week": wk, "starts": start.isoformat(), "minimum": minimum_for(wk),
            "jason_earned": J["earned"] if J else None, "jason_spent": J["spent"] if J else None,
            "holly_earned": H["earned"] if H else None, "holly_spent": H["spent"] if H else None,
            "jason_hit": hit(J), "holly_hit": hit(H),
            "status": "" if not J else ("Done" if J["complete"] else "In progress"),
        })
    days = []
    for who in R["people"]:
        for d in P[who]["daily"]:
            days.append({
                "key": f"{d['date']} {who}", "date": d["date"], "who": who, "week": d["week"],
                "earned": d["earned"], "earned_detail": ", ".join(d["earned_items"]),
                "spent": d["spent"], "spent_detail": ", ".join(d["spent_items"]),
                "balance": d["balance"], "free_day": d["free_day"],
            })
    days.sort(key=lambda r: (r["date"], r["who"]), reverse=True)
    g = rep["jason_goals"]
    jg = R["jason_goals"]
    goals = [
        {"goal": "Gym sessions", "this_week": g["gym"].split("/")[0], "target": f"{jg['gym_per_week']} a week"},
        {"goal": "Sprint sessions", "this_week": g["sprints"].split("/")[0], "target": f"{jg['sprints_per_week']} a week"},
        {"goal": "Basketball sessions", "this_week": g["basketball"].split("/")[0], "target": f"about {jg['basketball_per_week']} a week"},
        {"goal": "Racquet or boxing", "this_week": g["racquet_boxing"].split("/")[0], "target": f"{jg['racquet_boxing_per_week']} a week"},
        {"goal": "Days with 30+ min exercise", "this_week": g["days_30min_exercise"], "target": "every day"},
        {"goal": "Average sleep", "this_week": hm(g["sleep_avg_h"]) if g["sleep_avg_h"] else "", "target": "7h 30m or more"},
        {"goal": "Asleep by 11pm", "this_week": g["asleep_by_11"].split(" nights")[0], "target": f"{jg['asleep_by_nights']} nights a week"},
        {"goal": "Up by 7:30am", "this_week": g["up_by_730"].split(" mornings")[0], "target": "every day"},
        {"goal": "HRV, 7-day average", "this_week": f"{g['hrv_7d_avg']} ms" if g["hrv_7d_avg"] else "", "target": "80 ms or more"},
    ]
    seen, checks = set(), []
    for f in sorted(rep["flags"], key=lambda f: f["date"], reverse=True):
        k = (f["date"], f["who"], f["flag"])
        if k not in seen:
            seen.add(k)
            checks.append({"date": f["date"], "who": f["who"], "item": f["flag"]})
    for name, rows in [("summary", summary), ("weeks", weeks), ("days", days), ("goals", goals), ("checks", checks)]:
        (out / f"{name}.json").write_text(json.dumps(rows, indent=1))


def fmt(x):
    return f"{x:g}"


def hm(h):
    return f"{int(h)}h {round((h - int(h)) * 60):02d}m"


def render(rep, last):
    P = rep["people"]
    out = []
    # Scoresheet (same columns as the doc's table)
    out.append("SCORESHEET")
    out.append("| Week | Starts | Jason earned | Jason spent | Holly earned | Holly spent | Hit minimum? |")
    out.append("| --- | --- | --- | --- | --- | --- | --- |")
    for wk in range(1, 9):
        start = START + timedelta(days=7 * (wk - 1))
        J = P["Jason"]["weeks"].get(wk)
        H = P["Holly"]["weeks"].get(wk)
        if not J:
            out.append(f"| {wk} | {start.day} {start.strftime('%b')} |  |  |  |  |  |")
            continue

        def hit(w):
            if w["hit_minimum"]:
                return "yes"
            return "no" if w["complete"] else f"{fmt(w['to_go'])} to go"
        mn = J["minimum"]
        out.append(f"| {wk} | {start.day} {start.strftime('%b')} | {fmt(J['earned'])} | {fmt(J['spent'])} | "
                   f"{fmt(H['earned'])} | {fmt(H['spent'])} | Jason {hit(J)}, Holly {hit(H)} (min {mn}) |")
    out.append("")
    out.append("REPORT")
    out.append(f"Balances after {last.day} {last.strftime('%b')}: Jason {fmt(P['Jason']['balance'])}, "
               f"Holly {fmt(P['Holly']['balance'])}.")
    out.append("")
    out.append("| Date | Who | Earned | Spent | Balance |")
    out.append("| --- | --- | --- | --- | --- |")
    rows = []
    for who in ("Jason", "Holly"):
        for d in P[who]["daily"]:
            rows.append((d["date"], who, d))
    rows.sort(key=lambda r: (r[0], r[1]), reverse=True)
    for ds, who, d in rows[:28]:
        dd = date.fromisoformat(ds)
        e = f"{fmt(d['earned'])}" + (f": {', '.join(d['earned_items'])}" if d["earned_items"] else "")
        s = f"{fmt(d['spent'])}" + (f": {', '.join(d['spent_items'])}" if d["spent_items"] else "")
        tag = " (free day)" if d["free_day"] else ""
        out.append(f"| {dd.strftime('%a')} {dd.day} {dd.strftime('%b')}{tag} | {who} | {e} | {s} | {fmt(d['balance'])} |")
    g = rep["jason_goals"]
    out.append("")
    out.append(f"Jason's goals, week {g['week']} so far: gym {g['gym']}, sprints {g['sprints']}, "
               f"basketball {g['basketball']}, racquet/boxing {g['racquet_boxing']}, "
               f"30+ min exercise {g['days_30min_exercise']} days, "
               f"sleep average {hm(g['sleep_avg_h']) if g['sleep_avg_h'] else 'n/a'} (goal 7h 30m), "
               f"asleep by 11pm {g['asleep_by_11']}, up by 7:30 {g['up_by_730']}, "
               f"HRV 7-day average {g['hrv_7d_avg']} ms (goal 80).")
    if rep["flags"]:
        out.append("")
        out.append("To check:")
        seen = set()
        for f in sorted(rep["flags"], key=lambda f: f["date"], reverse=True):
            k = (f["date"], f["who"], f["flag"])
            if k in seen:
                continue
            seen.add(k)
            out.append(f"- [ ] {f['date']} {f['who']}: {f['flag']}")
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    main()
