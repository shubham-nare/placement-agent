# Placement Agent

A personal agent for one IIT Hyderabad student. It watches the campus placement portal and runs his
application workflow over Telegram: notify about eligible roles, draft CV points for the JD, get them
verified by a placement coordinator, build the role-specific CV, apply. The student approves every step that
matters on Telegram.

## Rules that do not change

1. **Nothing irreversible without the student's approval on Telegram.** The agent never submits an
   application and never emails a coordinator on its own.
2. **Facts come from their source, wording from the LLM.** Pay, deadline, location and eligibility are shown
   exactly as the portal gives them. If a field is missing, say so ("Not stated on the portal"). The LLM
   only summarises or rewords text.
3. **Verify a fact once, reword freely.** Each CV fact is verified one time with its proof. A tailored
   bullet may reword verified points, but every number and every claim in it must trace to a verified
   point. A rewrite that changes a fact goes back for verification. If a draft fails this check, fall back
   to the verified wording; never ship an unverified bullet.
4. **Never invent a metric, result or detail.** If something is unknown, leave a visible blank (`___`) or
   ask.
5. **No passwords in code, config or the repo.** The live portal reader will reuse the student's own
   logged-in browser session. Secrets live in `.env` (gitignored).
6. **No real personal data in the repo.** Real CV points, portal data and the SQLite database stay in
   `data/` (gitignored). Tests and demos use the made-up files in `fixtures/`.

## Stages

| Stage | What | Status |
|---|---|---|
| 1 | Read-only watcher: Telegram card per eligible open role, with Apply / Ignore / Remind-later | Notification core built and tested on fixtures. Live portal reader and real Telegram send are not done. |
| 2 | Verified-points bank, JD tailoring with the fact check, verification requests (approval-gated) | Built and tested on fixtures: points bank, fact check (numbers, names, claims), tailoring, Apply → bullets on Telegram, `/verify` requests the student sends themself, verdicts recorded on Telegram. Not yet run against the real bot. |
| 3 | Assemble the role-specific CV and apply (approval-gated) | Not started |
| 4 | Pilot with 10-20 students, if the placement office agrees | Not started |

## Layout

- `placement_agent/models.py`: `Job`, IST helpers.
- `placement_agent/store.py`: SQLite state (jobs, decisions, events, meta). Every notification and button
  press is logged to `events`; usage numbers must come from there.
- `placement_agent/telegram.py`: Bot API client on plain `requests`.
- `placement_agent/cards.py`: message text and buttons. Callback data is `<action>:<job_id>[:<arg>]`, or
  `<action>:<request_id>` / `<action>:<point_id>` for verification; max 64 bytes, so point ids are capped at 40.
- `placement_agent/agent.py`: `check_portal()` (sync, notify, reminders, last-call nudge) and
  `handle_update()` (button presses). Apply also sends tailored CV bullets for review when given a `tailor_fn`.
- `placement_agent/portal.py`: `FixtureReader`; `PortalReader` is a stub.
- `placement_agent/summarize.py`: JD brief via the local `claude -p` CLI, with a plain-text fallback.
- `placement_agent/llm.py`: `ask_claude()`, the one `claude -p` call; raises `LLMError` so callers fall back.
- `placement_agent/points.py`: points bank status rules (draft → sent → verified / refuted → draft). Status changes logged to `events` as `point:<status>`.
- `placement_agent/factcheck.py`: what a bullet states that its verified point does not. `unsupported()` checks numbers; `unsupported_claims()` checks names, tools and claim words (leadership, sole credit, awards, superlatives, direction). Pure, no LLM.
- `placement_agent/verify.py`: verification requests. `/verify` drafts one from draft points with a proof; the
  student sends it and presses "I've sent it" (points → `sent`); verdicts are recorded with buttons, a refutation
  with the note typed next. Also handles `/points`, `/cancel`, `/help`.
- `placement_agent/tailor.py`: picks and rewords verified points for a JD; fact check, 124-char limit, one retry, fallback to verified text.
- `placement_agent/__main__.py`: CLI (`check`, `bot`, `preview`, `tailor`).
- `tests/`: pytest, using a fake Telegram client and an injected clock. No network.

## Commands

```
python -m pytest -q
python -m placement_agent preview --fixture fixtures/sample_jobs.json --no-llm
python -m placement_agent check   --fixture fixtures/sample_jobs.json     # sends to Telegram, needs .env
python -m placement_agent bot     --fixture fixtures/sample_jobs.json [--points fixtures/sample_points.json]
python -m placement_agent tailor  --jd fixtures/sample_jd.txt --points fixtures/sample_points.json [--no-llm]
python -m placement_agent verify  --points fixtures/sample_points.json     # prints the request; records nothing
```

## Conventions

- Python 3.11+, standard library plus `requests`. Add a dependency only when it clearly earns its place.
- Pass `now` into functions instead of reading the clock inside them, so behaviour is testable.
- Anything that talks to the outside (Telegram, portal, LLM, email) sits behind a small object or function
  that tests replace with a fake.
- Every new behaviour gets a test. Run the suite before committing.
- Times are stored in UTC and shown in IST (fixed +5:30).

## What cannot be done from a cloud session

- **The live portal reader.** It needs the student's logged-in browser on his own machine, and the portal
  has not been mapped yet. Do not guess its structure.
- **Sending to the real Telegram bot**, unless the token is provided as an environment variable.
- **Anything that needs placement-office permission**: applying, or emailing coordinators.

## Working notes

`CONTEXT.md` is the owner's private log and is not in the repo. In a cloud session, record decisions,
results and open questions in `NOTES.md` (commit it) so they can be folded back into that log.

## Next task (Stage 2a): the verified-points bank and JD tailoring, on fixtures

**Status: done (2026-10-02). What was built and what is still open is in `NOTES.md`.**

Build the offline core of Stage 2. No portal access, no email sending, no application submission.

1. **Points bank** (`placement_agent/points.py` + store tables): a master CV point has an id, section
   (e.g. work experience / project / position), the verified text, an optional proof reference, and a
   status: `draft` → `sent` → `verified` or `refuted` (with the coordinator's note) → back to `draft` when
   corrected. Load made-up points from `fixtures/sample_points.json`. Log every status change to `events`.
2. **Fact check** (`placement_agent/factcheck.py`): given a tailored bullet and the verified point(s) it was
   built from, extract every number (with its unit or sign: `%`, `+`, `x`, `Rs`, `hr`, `K`, `M`) and check
   each appears in the sources. Return the unsupported ones. Pure function, no LLM. Cover ranges
   ("77% to 98%"), approximations ("~35%") and thousands separators.
3. **Tailoring** (`placement_agent/tailor.py`): given a JD and the verified points, ask the LLM (same
   `claude -p` approach as `summarize.py`, injected so tests use a fake) to pick the most relevant points
   and reword each into one line of at most 124 characters in Context → Action → Result form. Run the fact
   check on each. If a bullet fails the check or the length limit, retry once, then fall back to the
   verified text. Report which bullets were reworded, which fell back, and why.
4. **CLI**: `python -m placement_agent tailor --jd <file> --points <file>` prints the tailored bullets and
   that report.
5. **Tests** for all of the above, including: a draft that invents a number is rejected; a draft that drops
   a number is allowed; only `verified` points are ever used; the fallback path; the 124-character limit.
6. Update the stage table above and write what was built, and anything left open, to `NOTES.md`.
