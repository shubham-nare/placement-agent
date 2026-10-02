# Working notes (cloud sessions)

To be folded back into the owner's `CONTEXT.md`.

## 2026-10-02: Alert when accepted bullets go stale

- `bullets.alert_stale()` runs at the end of every `check_portal()` cycle. In bot mode that is right
  after the points file is re-read. For each accepted set that has gone stale, it sends one message: a
  "⚠️ out of date" heading, the accepted bullets, which points changed, and a 🔁 Redo button.
- It alerts once per set and set of changed points (stored in `meta` as `stale_alert:<set id>`). It
  alerts again only if a further point changes.
- Roles that are closed, past their deadline, or no longer marked Apply are skipped.
- `check_portal()` now returns a `stale` count alongside `new`, `reminders` and `nudges`. The event is
  `bullets:stale_alert` with `{"set", "points"}`.
- 5 new tests; 175 pass.

## 2026-10-02: `doctor` setup check, plus two fixes it surfaced

### What was built

`python -m placement_agent doctor --points data/points.json [--no-llm] [--send-test]` checks the setup
before the bot runs. It exits 1 if anything would stop the bot from working. Output is plain ASCII
(`[ok]` / `[warn]` / `[FAIL]`) so it prints on a Windows console.

- **`.env`:**
  - the file exists;
  - the token is set and looks like `<digits>:<letters>`;
  - the chat id is set and numeric;
  - `STUDENT_NAME` is set (warns if not, since requests would be signed `___`).
- **Telegram, read-only:**
  - `getMe` proves the token works and shows the bot's username;
  - `getChat` proves the bot can reach the owner's chat. This fails until the owner has messaged the
    bot once, and the message says so.
  - A group chat gets a warning, because anyone in it could press the buttons.
  - Telegram isn't contacted at all if `.env` is broken.
- **`--send-test`** sends exactly one message. Nothing is sent without it.
- **The `claude` CLI** is asked for "OK". If it doesn't answer, that's a warning: the bot falls back to
  JD openings and verified wording.
- **The points file:**
  - it loads, or fails with the reason (bad JSON, missing field, unknown status, duplicate id, id over
    40 bytes, not a list);
  - counts by status, with a warning if nothing is verified;
  - lists points over 124 characters and drafts without a proof;
  - warns if the file sits in the repo but outside `data/` (rule 6).

### Fixes

- **The bot token could leak into logs.** `Telegram._post` logged network exceptions as they came, and
  `requests` puts the full URL, which includes the token, into those messages. The token is now replaced
  with `<token>`. Running `doctor` with a fake token here shows exactly this case, now redacted:
  `url: /bot<token>/getMe`.
- **Duplicate point ids were accepted.** A repeated id in the points file would have flipped that point
  between two texts on every re-import, resetting it to draft each cycle. `load_points_file` now
  rejects duplicates, and also a file that is not a JSON list.
- 26 new tests; 170 pass.

### Results here

- `doctor` on the fixtures, with no `.env`: 2 FAILs (token and chat id not set), the `claude` CLI
  answers, and the expected warnings (W1 and P1 are over 124 characters, P3 has no proof).
- **This cloud environment's proxy blocks `api.telegram.org`** (403 on the tunnel). A cloud session
  can't test the real bot unless that host is added to the environment's allowed domains.
  On the owner's machine this doesn't apply.

## 2026-10-02: Accepted bullets per role (Stage 3a)

### What was built

- **Each tailoring run is stored** as a *bullet set* for the job, in the `bullet_sets` table. A set is
  `proposed`, `accepted` or `replaced`. Each bullet keeps its point id, section, text, whether it was
  reworded, `source` (the verified text it was checked against) and its "how it was made" lines.
- **The bullets message after Apply** now has buttons:
  - **✅ Looks good** accepts the set for the role. Any set accepted earlier for that role is replaced.
  - **🔁 Redo** tailors again. A proposed draft is replaced by the new one, whose message gets
    "Replaced by a newer draft" and loses its buttons. An accepted set stays accepted until a new one is
    accepted.
  - **#N: verified wording** puts one reworded bullet back to its verified text. It's only offered for
    bullets that were reworded.
- **Stale sets.** A set is stale when one of its points is no longer verified with the same text as
  `source`.
  - A stale draft can't be accepted. The message says which point changed and offers Redo.
  - An accepted set that later goes stale is flagged whenever it's shown, and `accepted_for()` returns
    the stale point ids.
- **Pressing Apply again** shows the accepted set for that role if there is one, so there's no new LLM
  call. If nothing has been accepted yet, it drafts afresh.
- **For Stage 3:** `bullets.accepted_for(store, job_id)` returns the accepted bullets plus a list of
  stale points.
- **Events, all against the job:** `tailored` (now with the set id), `bullets:accepted`,
  `bullets:redo`, `bullets:verified_wording`, `bullets:shown`.
- **Moves and fixes:** `agent.send_bullets` moved to `bullets.propose`. `tailor.describe()` gives one
  bullet's report lines. `CLAUDE.md` now lists `verify` in the CLI commands, and its "Next task" section
  is current.
- 14 new tests; 144 pass.

### Open

1. ~~**Nothing warns when an accepted set goes stale.**~~ Done, see "Alert when accepted bullets go
   stale" above. Stage 3 should still refuse to build a CV from a stale set.
2. **You can't reorder bullets, drop one, or edit the wording yourself.** Editing your own wording would
   need the fact check run on your text, plus a rule for what to do when it fails.
3. **The verified-wording buttons stay on a stale draft.** That's harmless, since a stale draft still
   can't be accepted, but it's noise.

## 2026-10-02: Verification requests (Stage 2b), approval-gated, on fixtures

### What was built

The agent never contacts a coordinator. It drafts the request, the student sends it, and the student
records the verdicts.

1. **`/verify`** (typed to the bot) drafts a request from the `draft` points that have a proof reference.
   - The request has a subject, the coordinator greeting, and per point: id, section, text and proof.
     It is signed with `STUDENT_NAME` from `.env`, or a visible `___` if that is unset.
   - The bot shows it in a `<pre>` block, so it can be copied in one tap, with two buttons:
     **📤 I've sent it** and **Not now**.
   - Drafts without a proof are held back and named, because a fact is verified with its proof.
   - Drafting records the request (`verify_requests` table, with a snapshot of exactly what was shown)
     and logs `verify:drafted`. No point changes status yet.
2. **I've sent it** marks the points `sent`, but only those still in `draft` with the same text and proof
   as in the snapshot. Any point that changed after drafting is skipped and named. The request is
   then closed (`verify:sent`), and a second press does nothing.
   **Not now** closes the request (`verify:dismissed`) and leaves the points in draft.
3. **Verdict panel.** After sending, and on every `/verify`, the bot lists every `sent` point with
   ✅ verified / ❌ refuted buttons. The panel message refreshes after each verdict.
   - ✅ records `verified`.
   - ❌ asks for the coordinator's note. The next typed message within 30 minutes is recorded as the
     note and the point becomes `refuted`. `/cancel` stops waiting.
   - A verdict for a point that is no longer `sent` (e.g. it was corrected meanwhile) is refused.
     While a point stays `sent` its text cannot change, so a verdict always applies to the wording
     the coordinator saw.
4. **Corrections happen in the points file.** In bot mode the file given with `--points` is now
   re-imported on every portal-check cycle, not just at startup. A changed text goes back to
   `draft` and joins the next `/verify`. I kept the file as the only place text is edited, so
   Telegram edits can't be overwritten by the next import.
5. **Other commands:** `/points` shows counts by status, refuted points with their notes, and drafts
   held back for lack of proof. `/help`, or any other text, lists the commands. Messages from other
   chats are ignored, as button presses already were.
6. **CLI:** `python -m placement_agent verify --points <file>` prints the request `/verify` would draft.
   It records and sends nothing.
7. **Limits:**
   - Up to 10 points per request and per panel, and each message is trimmed to stay under Telegram's
     limit. The rest go in the next request or panel.
   - Point ids are capped at 40 bytes so callback data stays under 64; the file loader enforces this.
8. **Fixture and tests:** added made-up draft point P5 with a proof to `fixtures/sample_points.json`,
   for the demo. 20 new tests; 130 pass.

### Decision taken without the owner (easy to change)

A points file may still bring in a **new** point as `verified`, as before. That event is logged as
`point:verified` with `reason: imported`, so these can be told apart from coordinator verdicts. If you
want every fact to go through `/verify`, make `import_points` ignore `verified` in the file. That is a
one-line change, plus updating the fixture tests.

### Open

1. **Not run against the real bot yet.** That needs `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.
   Worth checking on a phone: one-tap copy of the `<pre>` block, and the request text pasted into
   email or WhatsApp.
2. **The request format is a guess.** The placement office may want a form, a spreadsheet, or one
   email per point. Ask before the first real request.
3. **Coordinator details aren't stored.** There's no name or address for who the request went to,
   and no "sent N days ago" reminder.
4. **Refuted points are corrected by editing the file.** There's no Telegram flow to edit text.
5. **The verify buttons don't check which request they came from.** "I've sent it" on an old request
   still works if its points are unchanged and still `draft`. I think that's harmless.

## 2026-10-02: The fact check now covers names and claims, not just numbers

### What was built

`factcheck.unsupported_claims(bullet, sources)` is a pure function with no LLM. `tailor.check_draft()`
runs it after the number check. A draft that fails gets the usual one retry, which is told what was
wrong, and then falls back to verified wording.

- **Names and tools.** These words must appear in the source point. Case is ignored and a plural "s"
  is allowed either way. A word counts as a name if it is:
  - capitalised mid-sentence (Tableau, Flipkart);
  - all caps or mixed case anywhere (SQL, PowerBI, A/B);
  - a known tool in any case or position (`python`, "Python automation: ..."). There is a list of
    about 120 tools in `TOOLS`.

  A capitalised word at the start of a sentence (also after `:` `;` `—` `(`) is treated as an ordinary
  word, so "Streamlined ..." passes.
- **Bigger claims.** There are four word classes: leadership (led, headed, managed, founded,
  mentored, ...), sole credit (single-handedly, independently, ...), award or rank (won, award, ranked,
  ...) and superlative (first, only, best, top, largest, ...). A draft may use a word from a class only
  if the source uses some word from that class. So "helped" → "led" fails, and
  "Sponsorship head" → "Led sponsorship" passes.
- **Direction.** "reduced" is flagged when the point only says things went up, and the reverse.
  A point that moves things both ways ("lifted precision and cut spend") can't be checked this way,
  so nothing is flagged.
- The JD is never a source. A JD asking for Tableau doesn't let a bullet mention Tableau.
- The pick and retry prompts now say the same thing explicitly.
- 19 new tests; 110 pass.

### Results

- No false alarms. The 8 sample points pass against themselves, and so do all 6 real LLM drafts from
  earlier runs.
- Two live `claude` runs: one on the sample JD, and one on a made-up JD that asks for Tableau, Power BI,
  team leadership and "award-winning" analysts. In both, 3-4 of 5 bullets were reworded and none were
  flagged. With the stricter prompt the model didn't take the bait, so the check didn't need to catch
  anything live. The tests cover the catching.

### Open

1. **A new ordinary word at the start of a sentence is not checked.** "Fintech intern: built ..." passes
   even if the point never says "fintech". Catching it would need a dictionary or a list of allowed
   verbs, and that would reject a lot of harmless rewording.
2. **Lowercase domain words aren't checked**, e.g. "for a B2C app" when the point says "app". Only
   names, tools and the four claim classes are.
3. **Some qualifiers aren't caught.** "over 500" still passes against "500", and direction is only
   caught as a plain contradiction.
4. **`TOOLS` and the claim classes are hand-made lists.** Add to them when a real slip gets through.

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
- **Fixtures**: `fixtures/sample_points.json` has 9 made-up points (5 verified, 2 draft, 1 sent,
  1 refuted; P5 was added later for the verification demo). `fixtures/sample_jd.txt` is a made-up APM JD.
- **Tests**: 82 pass (19 before). They cover a draft that invents a number (rejected), a draft that drops
  a number (allowed), only-verified, the retry and fallback paths, the 124-character limit (124 passes,
  125 fails), LLM failure, status moves and event logging, and the CLI.

### Results

- On the fixtures, `tailor --no-llm` ships 5 verified texts. Two of them (P1, W1) are over 124 characters,
  so they get the "shorten and re-verify" warning.
- One live run with the real `claude` CLI on the fixtures reworded 4 of 5 bullets, all under 124
  characters and all passing the fact check on the first try. P2 came back unchanged.

### Open questions and known limits

1. ~~**Only numbers are checked.**~~ Done: `unsupported_claims()` now checks names, tools and claim
   classes (see the entry above).
2. **Qualifier words other than `~`, `about`, `around`, `roughly`, `nearly`, `almost` are not
   understood.** For example, "over 500" against a source "500" passes. Direction words also passed:
   "reduced 35%" against "increased 35%". The plain contradiction case is now caught (see above).
3. **Unitless numbers match by value only.** "4 teams" would match a source "4 regions". This only
   matters if the source has the same number in another sense.
4. **Should a JSON import be able to mark a point `verified`?** Right now it can, for new ids only.
   That is convenient for the fixtures and for points the student already had verified offline. In
   real use it may be better to require the `sent → verified` path with a recorded proof. The owner
   should decide.
5. **Long verified points.** Two sample points are over 124 characters, so their fallback is too long
   for one line. The agent warns but still ships the verified text, because it never ships unverified
   wording. The real fix is to keep master points short, or to store a verified short form.
6. ~~**Verification requests are not built**~~ Done, see the Stage 2b entry above. Original note: This needs the Telegram approval step, the
   message or email format the coordinator expects, and how their reply is captured. Recording `sent`,
   `verified` and `refuted` already works, so the request flow only needs to call `points.mark_*`.
7. **Which points to tailor per section, and how many**, is left to the LLM (default 5 overall). The
   CV template (Stage 3) will probably need per-section counts.
