# Working notes (cloud sessions)

To be folded back into the owner's `CONTEXT.md`.

## 2026-10-02: Apply now sends tailored CV bullets

### What was built

- Pressing ✅ Apply works as before: it records the decision and edits the card. Then it sends a second
  message: "📝 CV bullets for <role> at <company>", marked as a draft for review with nothing submitted.
  The message has the tailored bullets and a "How they were made" report (reworded / verified text /
  fell back and why, plus warnings and notes). It has no buttons yet.
- Only verified points from the bank in the DB are used, through the same `tailor.tailor()` and fact
  check as the CLI.
- Every attempt is logged to `events` against the job:
  - `tailored`, with `{"reworded": [...], "verified_text": [...]}` point ids
  - `tailor:skipped`, when the portal gave no JD text (the LLM is not called)
  - `tailor:failed`, when tailoring raised. The student is told, and the Apply decision stays saved.
- Ignore, Remind-later and Apply on a closed role do not tailor.
- `handle_update(..., tailor_fn=None)` takes the tailoring function as an argument, so tests use a fake
  and the Stage 1 behaviour is unchanged without it.
- `bot` mode takes `--points <file>` and imports it into the DB bank at start. It also honours
  `--count` and `--no-llm`; with `--no-llm` the bullets are verified wording ranked by JD overlap.
- `tailor.report_lines()` is shared by the CLI report and the Telegram message.
- 9 new tests; 91 pass.

### Results

- A real `claude` CLI run on fixture job S101 with the sample points gave a 954-character message:
  5 bullets, 3 reworded and 2 kept in verified wording, all passing the fact check.

### Open

1. **The bot blocks while tailoring.** The `claude -p` call takes tens of seconds, and other button
   presses wait until it finishes. The card edit and the callback answer happen first, so the press
   itself does not hang. This is fine for one student. A pilot would need a worker thread or queue.
2. **Pressing Apply again re-tailors.** Change my answer → Apply runs a fresh LLM call, and nothing
   stores the bullets. Stage 3 will need the bullets the student accepts for each job. That needs a
   table, plus a rule for bullets whose point was revised after they were made.
3. **No buttons on the bullets message yet.** Likely next ones are "Looks good", "Redo", and
   "Use verified wording for #N".
4. **Real bank in bot mode.** Use `--points data/points.json`; it stays out of the repo because
   `data/` is gitignored. Without `--points`, the bank already in `data/agent.db` is used, and the
   message says when it has no verified points.

## 2026-10-02: Stage 2a, the verified-points bank and JD tailoring (on fixtures)

### What was built

- **Points bank** (`points.py`, `points` table in `store.py`, `Point` in `models.py`).
  A point has id, section, text, optional proof, status and the coordinator's latest note.
  - Status moves: `draft → sent → verified` or `sent → refuted` (a note is required).
    `revise()` sends a point back to `draft` from any status when its text or proof changes, so a
    refuted point is corrected that way, and a reworded verified point must be verified again.
    Skipping a step (e.g. `draft → verified`) raises `TransitionError`.
  - Every change is logged to `events` as `point:<new status>` with `{"point", "from", "note"/"reason"}`
    in `detail` (`job_id` is NULL). `Store.point_events(id)` reads them back.
  - `import_points()` loads a JSON file like `fixtures/sample_points.json`. New points take the status
    written in the file. For points already in the bank the bank's status wins; a changed text or proof
    is treated as a revision and goes back to `draft`.
  - Marking a point `sent` only records it. Nothing is emailed or sent anywhere.
- **Fact check** (`factcheck.py`). `unsupported(bullet, sources)` returns the numbers in a bullet that no
  source supports, as written. Pure, no LLM.
  - It compares value, unit and qualifier. Units: `%`, `x`, `Rs`, `$`, `hr`, `min`, `sec`, `ms`, `day`,
    `week`, `month`, `year`, `pp`, `LPA`. `35` does not match `35%`.
  - Values are normalised: `1,200`, `1,20,000`, `15K`, `4.5 lakh`, `2M`, `1.2 Cr`, `8.50` = `8.5`,
    number words (`three`), and `doubled`/`twice` = `2x`.
  - Ranges (`77% to 98%`, `77-98%`, `Rs 5-10K`, `~2 to 3 hrs`) apply the unit, scale, currency and `~`
    to both ends, and each end is checked.
  - Qualifiers: a draft may weaken a number but not strengthen it. Adding `~` and dropping `+` are
    allowed. Dropping `~` (`~35%` → `35%`) or adding `+` (`1,200` → `1,200+`) is rejected.
  - Letter-digit tokens (`Q3`, `B2B`, `GPT4`) must appear as written.
  - Dropping a number is allowed.
- **Tailoring** (`tailor.py`, `llm.py`).
  - Only `verified` points are put in the prompt, and only they can be shipped. If the LLM names
    another id, that pick is ignored and the report says so.
  - One `claude -p` call picks up to N points (default 5) and rewords each into one line in
    Context → Action → Result form.
  - Each draft is checked against its own point only: the fact check plus a 124-character limit.
    A failing draft gets one targeted retry (the prompt names the problem). If the retry also fails,
    the bullet falls back to the verified text.
  - If the LLM is missing, errors, or returns unreadable JSON, points are ranked by word overlap with
    the JD and shipped in their verified wording. `--no-llm` does the same on purpose.
  - The report lists, for each bullet, whether it was reworded, reworded on retry, or fell back and
    why. It also warns when a verified text is itself over 124 characters.
  - `llm.py` now holds the single `claude -p` call. `summarize.py` uses it too, with the same
    fallback behaviour as before.
- **CLI**: `python -m placement_agent tailor --jd <file> --points <file> [--no-llm] [--count N] [--db F]`.
  Without `--db` it uses a throwaway in-memory bank, so fixture points never land in `data/agent.db`.
- **Fixtures**: `fixtures/sample_points.json` has 8 made-up points (5 verified, 1 draft, 1 sent,
  1 refuted). `fixtures/sample_jd.txt` is a made-up APM JD.
- **Tests**: 82 pass (19 before). They cover a draft that invents a number (rejected), a draft that drops
  a number (allowed), only-verified, the retry and fallback paths, the 124-character limit (124 passes,
  125 fails), LLM failure, status moves and event logging, and the CLI.

### Results

- On the fixtures, `tailor --no-llm` ships 5 verified texts. Two of them (P1, W1) are over 124 characters,
  so they get the "shorten and re-verify" warning.
- One live run with the real `claude` CLI on the fixtures reworded 4 of 5 bullets, all under 124
  characters and all passing the fact check on the first try. P2 came back unchanged.

### Open questions and known limits

1. **Only numbers are checked.** A reworded bullet could still add a non-numeric claim, like a tool name
   ("Tableau"), a company, "led" instead of "helped", or an outcome word. Rule 3 says every claim must trace
   to a verified point. Options: an allowlist check on capitalised words and tool names against the
   source, or a second LLM "entailment" pass. The second option would itself need a deterministic
   backstop.
2. **Qualifier words other than `~`, `about`, `around`, `roughly`, `nearly`, `almost` are not
   understood.** For example, "over 500" against a source "500" passes. Direction words also pass:
   "reduced 35%" against "increased 35%".
3. **Unitless numbers match by value only.** "4 teams" would match a source "4 regions". This only
   matters if the source has the same number in another sense.
4. **Should a JSON import be able to mark a point `verified`?** Right now it can, for new ids only.
   That is convenient for the fixtures and for points the student already had verified offline. In
   real use it may be better to require the `sent → verified` path with a recorded proof. The owner
   should decide.
5. **Long verified points.** Two sample points are over 124 characters, so their fallback is too long
   for one line. The agent warns but still ships the verified text, because it never ships unverified
   wording. The real fix is to keep master points short, or to store a verified short form.
6. **Verification requests are not built** (Stage 2b). This needs the Telegram approval step, the
   message or email format the coordinator expects, and how their reply is captured. Recording `sent`,
   `verified` and `refuted` already works, so the request flow only needs to call `points.mark_*`.
7. **Which points to tailor per section, and how many**, is left to the LLM (default 5 overall). The
   CV template (Stage 3) will probably need per-section counts.
