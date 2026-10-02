# Placement Agent

An agent that manages a student's campus placement applications and asks for a decision on Telegram at
each step that matters.

**Status: early.** The Telegram notification flow, CV tailoring and verification requests work on sample
data. It is not yet connected to a live placement portal, and the CV-building and apply steps are not built.

## The workflow it is meant to cover

1. Watch the placement portal for roles the student is eligible for.
2. For each new role, send a Telegram card: company, role, pay, deadline, a short summary of the JD, and
   three buttons: **Apply**, **Ignore**, **Remind me later**.
3. Draft CV points for that JD from a bank of the student's verified facts.
4. Send points for verification by a placement coordinator, and correct anything refuted.
5. Build the role-specific CV and apply, after the student approves.

## Design rules

- **Nothing irreversible happens without approval.** The agent never applies or emails anyone on its own.
- **Facts from the source, wording from the LLM.** Pay, deadlines and eligibility are shown exactly as the
  portal gives them. The LLM only summarises and rewords.
- **Verify a fact once, reword it freely.** Every number in a tailored CV point must trace back to a
  verified fact.

## What works today

- One card per eligible, open role, sent once.
- Apply / Ignore / Remind me later (in 3 hours, tonight 9 PM, tomorrow 9 AM).
- Reminders are pulled forward if they would land too close to the deadline.
- One last-call card 6 hours before the deadline for roles still undecided.
- "Change my answer" on every answered card.
- Only the owner's Telegram chat can press the buttons.
- Every notification and button press is logged to SQLite.
- A bank of CV points, each verified once by a coordinator (draft → sent → verified / refuted).
- CV bullets tailored to a JD from verified points only, with a fact check: every number in a reworded
  bullet must appear in its verified point, and it may not add a name, a tool, or a bigger claim ("helped"
  becoming "led"). Otherwise the bullet falls back to the verified wording.
- Pressing Apply sends those tailored bullets on Telegram for review, with how each one was made. You can
  accept them for the role, redo them, or put any bullet back to its verified wording.
- If you later correct a point that accepted bullets were built from, the bot tells you once and offers a redo.
- `/verify` on Telegram drafts a request asking a placement coordinator to verify your draft points, with the
  proof for each. You send it yourself; the agent never contacts a coordinator. Press "I've sent it", then
  record each verdict with ✅ / ❌ (❌ asks for the coordinator's note). `/points` shows the bank.

## Run it

```
pip install -r requirements.txt
python -m pytest -q
python -m placement_agent preview --fixture fixtures/sample_jobs.json --no-llm
python -m placement_agent tailor --jd fixtures/sample_jd.txt --points fixtures/sample_points.json --no-llm
```

To send to Telegram, create a bot with @BotFather, copy `.env.example` to `.env`, fill it in, send your bot
any message, then check the setup (it sends nothing unless you add `--send-test`) and start the bot:

```
python -m placement_agent doctor --points data/points.json
python -m placement_agent bot --fixture fixtures/sample_jobs.json --points fixtures/sample_points.json
```

`fixtures/sample_jobs.json` is made-up test data. The JD summary uses the local `claude` CLI if it is
installed, and falls back to the opening of the JD otherwise.
