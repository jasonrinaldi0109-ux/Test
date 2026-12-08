# Summer Lock-In points bot: daily runbook

Runs Thursday and Sunday at 7:41pm (Adelaide time) from a scheduled task. It rescores the whole
lock-in from 7 Dec 2026 each run, so it is safe to run twice and picks up late
Activity log rows and WHOOP updates. Rules live in `rules.json`, scoring in
`score.py`. The doc is "Summer Lock-In 2026–27":
https://claude.ai/artifact/UDgbfc6KR3TKnziDoJeGFs (doc id in `rules.json`).

Stop after 31 Jan 2027 + 1 day (final run on 1 Feb scores 31 Jan, then tell
Jason the lock-in is over and that the scheduled task can be deleted).

## Steps

Work dir: `D=/tmp/lockin-$(date +%Y%m%d)`; save every input there as JSON.
TODAY = today's date in Australia/Adelaide.

1. **WHOOP (Jason only)**, athletedata connector:
   - `whoop_get_workouts` from 2026-12-07 to TODAY, in 14-day windows
     (limit 100 each); merge all `records` into `whoop_workouts.json` as
     `{"records":[...]}`.
   - `whoop_get_recovery` from 2026-12-01 (HRV 7-day average needs a week
     before the start) to TODAY, in 14-day windows → `whoop_recovery.json`.
   - `whoop_get_sleep` from 2026-12-07 to TODAY with `detail: "full"`,
     following `next_cursor` → `whoop_sleep.json`.
   Keep only the fields the scorer reads if a result is large: workouts
   `start, end, sport_name, score_state, score.strain, score.average_heart_rate`;
   recovery `wake_date, score.recovery_score, score.hrv_rmssd_milli`;
   sleep `wake_date, start, end, nap, score.sleep_performance_percentage,
   score.stage_summary.total_in_bed_time_milli / total_awake_time_milli`.
2. **Manual entries**: copy `lockin/log.json` to `$D/manual.json` and
   `lockin/dismissed.json` to `$D/dismissed.json`. Jason sends Holly's points,
   meals out, drinks and corrections (his own sessions all come from WHOOP) to Claude in chat; Claude adds
   them to `log.json` (rows `{date, who, what, drinks, points, note}`, date as
   YYYY-MM-DD) and pushes. Dismissed "to check" items go in `dismissed.json`.
3. **PocketSmith** (user id 967298): `list_transactions` type debit,
   2026-12-07 to TODAY, per_page 100, every page. Save
   `[{date, amount, payee, category:{title}}]` to `transactions.json`.
   These only raise "to check" flags; nothing is charged from them.
4. Run `python3 lockin/score.py $D` (it uses Adelaide's date). It prints
   SCORESHEET and REPORT and writes `report.md` / `report.json`.
5. **Update the scores page** "Summer Lock-In Scores"
   (https://claude.ai/artifact/JKA7jBnqjV55yQu5B7oAz5, slug
   8c345cee-0eb4-46b1-a63e-ed83cadbaf02). The scorer wrote five files to
   `$D/page/`: summary.json, weeks.json, days.json, goals.json, checks.json.
   - `upload_asset` (claude-artifacts) all five to that slug in one call.
   - `db_get` each of `datasets/summary`, `datasets/weeks`, `datasets/days`,
     `datasets/goals`, `datasets/checks` for its version and old `source.url`.
   - One `db_write` with five `update` ops (ifVersion from the reads):
     `{"source": {"url": "<new /_blob/... url>"}, "updated": {"at": "<now, ISO
     UTC with Z>", "by": "Lock-in bot (Claude)"}}`. Touch nothing else on the page.
   - Then `delete_asset` the five old blobs, if that tool exists.
   If the artifact tools aren't available, skip this and say so in the
   final message: Claude updates the page next time Jason chats.
   Never edit the lock-in doc: it holds only the rules now.
   Also save `$D/report.md` to `lockin/reports/latest.md` and
   `lockin/reports/<TODAY>.md`, commit ("Lock-in scores <TODAY>") and push
   to `claude/zen-bell-l9m8ci` (fetch + merge first if the push is refused).
6. **Late entries**: Jason often logs WHOOP activities 2–4 days late. The
   rescore from 7 Dec picks them up; compare each day's points with the previous
   `lockin/reports/latest.md` (read it BEFORE overwriting it in step 5) and list
   any earlier day whose points changed ("Sat 12 Dec: +3, gym added late").
7. **Report** in the session's final message (it goes to Jason's phone):
   one or two lines: yesterday's points for each person, balances, how many
   points each still needs this week, and any "to check" items. On Monday
   runs, lead with last week's result: who hit the minimum and, if someone
   missed it, that they pay for the next date night.

## What is scored automatically vs logged

- Automatic for Jason from WHOOP: gym (weightlifting), basketball (only when
  strain ≥ 8 or average HR ≥ 100; lower looks like coaching and is flagged),
  racquet sports and boxing, other active sessions (runs flagged as maybe
  sprints, walks only if ≥ 45 min), pilates/yoga, recovery ≥ 67% (green) and
  sleep performance ≥ 85%, both credited to the wake date.
- Sent by Jason in chat, kept in `log.json`: all of Holly's points (her WHOOP is not
  connected), meals out, drinking days, corrections (Adjust).
- Every session counts, including the same activity twice in a day (two
  basketball sessions = 6, gym + basketball = 6). WHOOP green and sleep 85%+
  count once a day. Jason logs only sessions WHOOP missed, so nothing doubles.
- Meal out = 10 each; a drinking day = 15, first 2 drinks free (1–2 drinks
  cost 0). Free days (18–19 Dec, 24–25 Dec, 30 Dec–2 Jan) cost nothing.
- Weekly minimum earned: weeks 1–2: 20, 3–5: 24, 6–8: 28. Unspent points
  carry over; a balance below zero is flagged.
