# Slides: a correction loop that converges

Status: design brief, 2026-12-07. Phases 1–3 are ready to build; phase 4 is large and should get its own Codex run. Open decisions are listed at the end, with the defaults this brief assumes.

## Why

The author → validator → reviewer loop is supposed to shrink the list of problems each round until the deck is clean. It doesn't. Job `95a34937` (2026-12-06) used all 5 attempts and still failed:

| Round | Blocking | Slides flagged |
|---|---|---|
| 1 | 8 | 1, 2, 4, 5, 7, 8, 9, 10 |
| 2 | 2 | 9, 10, with different issues from round 1 |
| 3 | 3 | 7, 8, 9: all new |
| 4 | 1 | 4: new |
| 5 | 3 | 2, 4, 10: slides earlier rounds had passed |

Almost no finding was ever confirmed fixed. Each round found a different set.

### Root causes

1. **The reviewer has no memory, so its target keeps moving.** The slides adapter sets `independent_semantic_review = True` (`backend/app/services/slides/adapter.py`). Every round is a "fresh semantic-only review" of the whole deck (`build_review_prompt` throws away `previous_review`), and the coordinator passes `continuity=None` (`_execute_bounded_agents` in `backend/app/services/agentic/service.py`). 11 of the 17 blockers in that job were judgement calls (`material_omission`, `misleading_synthesis`), so each fresh pass picks out a different handful. The count can't steadily fall even if every fix is perfect.
2. **The author can edit the whole deck.** "Do not redesign or rewrite unaffected slides" is only a request in the corrective prompt (`SlidesWorkflowAdapter.build_prompt`). The author can write to all of `work/author_src/build.js`, a single script (773 lines in that job) whose shared helpers (`addHeader`, `addContentSlide`, `addFooter`) draw every slide. Fixing one helper can quietly change every slide.
3. **No way to tell a regression from a new reviewer pick.** Only the latest `work/intermediate/deck_snapshot.json` is kept. When slide 2 is flagged again in round 5, we can't tell whether the author changed it or the reviewer just noticed something new.

## Goal

After round 1, the set of open blocking findings can only shrink, except for problems the author introduces on slides it was allowed to edit. Those are real regressions, and each one points to the edit that caused it.

Non-goals: changing the first draft (it stays whole-deck, so the deck reads as one story), changing the deterministic validator's rules, and the legislative-QA workflow.

## Core idea: lock passed slides, narrow each round

- **Round 1 (unchanged):** the author builds the whole deck and the reviewer checks the whole deck.
- **After every review:** each content slide without an open blocking finding becomes **locked**. A slide with an open blocking finding is **open**.
- **Rounds 2+, author:** may change only open slides. Phase 2 checks this; phase 4 makes it impossible.
- **Rounds 2+, reviewer:** re-checks only the slides that changed. It reports on each earlier finding for them (resolved or still open) and may raise new findings only on those slides. Findings on locked slides are dropped.
- **Problems that span slides:** a finding may list several slides in `locations`. Each listed slide is reopened for the next author round, as long as at least one listed slide was in this round's scope.

The final `參考資料` slide (content count + 1) is deck furniture: it's never locked and never in scope, since the backend rewrites it.

## Phase 1: Measure (small)

Make each round's effect visible before changing behaviour.

1. After `validate_generated` succeeds for author attempt *n*, copy `work/intermediate/deck_snapshot.json` to `work/intermediate/attempts/attempt-{n}/deck_snapshot.json`. Keep the existing path as "latest".
2. Add `slide_fingerprint(slide: dict) -> str` in a new `backend/app/services/slides/ledger.py`: a SHA-256 over a canonical JSON of the slide's `text`, `tables`, `charts` and `images` (sorted keys). **Normalise out the backend-written citation footer first.** Check `citation_writer.py`: if citation numbers run across the whole deck, editing one slide's sources renumbers every later footer, and that must not count as a change. Strip the footer markers, or replace the numbers with the cited evidence ids.
3. Compute `changed_slides` (content slide numbers whose fingerprint differs from attempt *n − 1*) and add it to the validator's `node_completed` event metadata. Show it in the dev telemetry node card: 「本次變更：第 2、4 張」.
4. Tests: identical snapshots give no changes; a footer-only renumbering gives no changes; a text change on slide 3 gives `[3]`.

## Phase 2: Slide ledger and locked-slide check (small to medium)

### Ledger

`work/intermediate/slide_ledger.json`, written only by the backend. The author and reviewer never get it as a file; the prompts state what they need from it:

```json
{
  "content_slide_count": 10,
  "slides": {
    "1": {"status": "locked", "fingerprint": "…", "locked_at_review": 1, "open_findings": []},
    "4": {"status": "open", "fingerprint": "…", "open_findings": ["review-1-finding-3"],
          "last_changed_attempt": 2, "attempts_targeted": 1}
  }
}
```

Transitions, applied in `ledger.py` after each normalised review:

- Every slide with an open blocking finding (via `ReviewFinding.slide_number` or `locations` `slide:N`) → `open`, with the finding id in `open_findings`.
- Every other content slide reviewed this round → `locked`, recording the fingerprint of the deck the reviewer saw.
- A locked slide stays locked unless a cross-slide finding (rule above) reopens it.

Wire it in through an optional adapter hook, e.g. `adapter.after_review(value, workspace, review, attempt)`, called next to `_persist_review_history`, so the generic coordinator stays domain-free.

### Locked-slide check

> Update 2026-12-07: a locked-slide change no longer rejects the attempt. The slide is reopened (`reopened_reason: changed_while_locked`) and re-reviewed next round, because job 65aaf3bd lost four attempts to this check.

After `validate_generated` for author attempt *n ≥ 2*, compare every locked slide's fingerprint with the ledger. If any differ, raise `DeterministicValidationError` with a finding such as `{"code": "locked_slide_changed", "slides": [2, 7], "message": "第 2、7 張已通過審查並鎖定，請還原這些投影片的內容，只修改第 4、9 張。"}`.

That reuses the existing correctable-validation path: the author gets the feedback and one attempt is used. Reverting automatically isn't possible yet, because the deck is produced by a script; phase 4 removes the need.

### Author prompt for rounds 2+

In `build_prompt` (corrective branch), read the ledger and state the scope explicitly:

- 「本輪只能修改：第 4、9 張」 and 「已鎖定（不得變更內容）：第 1、2、3、5、6、7、8、10 張」.
- When changing a shared helper would change a locked slide's output, add a new helper instead of editing the shared one.
- Keep the existing "earlier blocking findings whose fixes must be preserved" section, but only for open slides.

Tests: ledger transitions (lock, open, reopen through a cross-slide finding), the check passes when only open slides changed, and the check fails naming the slide when a locked slide changed.

## Phase 3: Scoped re-review with memory (medium)

### Coordinator

Replace the boolean `independent_semantic_review` with a review mode on the adapter: `review_mode = "independent" | "continuity" | "scoped"`. Slides moves to `"scoped"`; everything else keeps its current behaviour.

In `"scoped"` mode, `_execute_bounded_agents`:

- passes the previous normalised review as `continuity` to `normalize_review_outcome`. Its existing checks then apply: every earlier blocker is returned exactly once, with the same identity and severity, and ids stay stable.
- drops, before normalisation, any **new** finding whose locations are all locked slides, and logs how many were dropped (`dropped_out_of_scope`) in the reviewer event metadata.
- re-enables stagnation per finding (see below) instead of the current `stagnation_limit=10**9`.

Keep the `previous is None` handling from commit `9102285a` (ids the model makes up in round 1 are ignored).

### Reviewer prompt, round 2+

`build_review_prompt` gets the ledger and the previous review. In addition to today's rules:

- 「本輪審查範圍：第 4、9 張」. Other slides are context only, and no findings may be raised on them.
- The earlier open findings for these slides, each with its `finding_id`, `category`, `issue_key` and `severity`. For each one, return it with the same `finding_id`, `category`, `issue_key` and `severity`, and `status` `resolved` or `open`.
- New findings only on in-scope slides. If a fix requires a change on another slide, list both slides in `locations`.

Review inputs: the full `deck_snapshot.json` (needed for cross-slide context) and only the in-scope slides' final PNG renders.

### Stagnation and stopping

- Each attempt that targets an open finding increments `attempts_targeted` on its slide. When one finding id stays open after `review_stagnation_limit` targeted attempts (config already has `review_stagnation_limit: 2`), stop sending it to the author and mark it `stuck`.
- The loop ends when no blockers remain open and not stuck (publish), or `max_author_attempts` is reached. What happens to stuck or remaining findings is decision D1.

Tests: in round 2 an earlier blocker comes back resolved → the ledger locks the slide. A new finding only on locked slides is dropped and counted. A cross-slide finding reopens the other slide. A stuck finding is no longer in the author's feedback. Update any existing test that expects slides reviews to run without continuity.

## Phase 4: Per-slide build files (large, own Codex run)

This turns the phase-2 check into "can't happen".

### Layout, set up by the first draft

```
work/author_src/
  build.js              # orchestrator: loads lib, requires slides in order, writes output/presentation.pptx
  lib/theme.js          # colours, fonts, layout constants
  lib/helpers.js        # txt, rect, addHeader, addFooter, addChart …
  slides/slide-01.js    # module.exports = function build(pptx, ctx) { … }
  …
  slides/slide-10.js
```

- Update the first-draft instructions in `backend/app/services/slides/runtime.py` (the section that describes `work/author_src/build.js`) and the `pptx-nhi-tw` skill (`backend/.agents/skills/pptx-nhi-tw`) so the author always writes this layout. Add a small example under the skill's `examples/`.
- Citations: if the author also declares sources in the deck-wide `work/slide_citations.json`, either split it per slide (`slides/slide-04.citations.json`) or keep it writable and extend the locked-slide check to cover locked slides' entries. Prefer the split.
- Preview rendering (`renderAuthorPreview` currently lives inside `build.js`) moves to `lib/preview.js`.

### Write permissions by round

`SlidesWorkflowAdapter.stage_writable_paths("author", workspace)` reads the ledger:

- Round 1, or no ledger: today's grants.
- Rounds 2+: only `work/author_src/slides/slide-NN.js` (plus the per-slide citations file) for open slides, plus `output/`, the preview directories and `work/images`. `build.js` and `lib/` become read-only.

`stage_writable_paths` is already evaluated for every author attempt inside the loop, so reading the ledger there needs no coordinator change. Every granted path must exist, because grants are strict (see `stage_read_only_paths` for `outline.json`).

**Fallback:** if the first draft didn't produce the layout, log `layout_missing` and fall back to today's grants plus the phase-2 check.

Tests: grants for round 2 contain only the open slides' files; a missing slide file isn't granted; with no layout, the grants match today's.

## Optional: final full-deck review

After the loop publishes, run one fresh full-deck review whose findings are attached to the result as advisory and never trigger another round. This covers a slide the round-1 reviewer under-reviewed and then locked. It costs one extra reviewer run per job (decision D3).

## Acceptance

- Unit tests listed per phase, plus the full backend suite: `export NVM_DIR="$HOME/.nvm"; . "$NVM_DIR/nvm.sh"; cd backend && .venv/bin/python -m pytest tests -q`.
- Manual run in docker compose, 3 slides jobs with 工作規劃 on:
  - Telemetry shows `changed_slides` for each attempt, and only open slides change in rounds 2+.
  - Open blocking findings never increase between rounds, except new findings on slides changed that round.
  - No finding ever appears on a slide locked in an earlier round, unless a cross-slide finding reopened it.

## Settled 2026-12-07: a job must not fail just because review didn't converge

The user's top priority: users must always get a deck. D1 is settled as **publish with the open findings attached**, and all phases are to be built. This adds a "never fail on quality" layer, built alongside phases 1–3:

1. **Keep the last good candidate.** Whenever deterministic validation passes for attempt *n*, also copy `output/presentation.pptx` (plus the citation and snapshot files the publish step reads) to `work/intermediate/attempts/attempt-{n}/`.
2. **Out of attempts with findings still open, or findings stuck:** publish the current candidate (if it passed validation) with its open findings attached, instead of raising `SemanticReviewRejected`.
3. **The last attempt fails deterministic validation, or changes a locked slide:** restore the most recent good candidate and publish that, with its open findings. Fail only when no attempt ever passed validation.
4. **Reviewer output breaks the contract** (for example, it drops an earlier blocker or changes an id's identity, so `normalize_review_outcome` raises): retry the reviewer once with the error appended to its prompt. If it still fails, publish the current good candidate and mark the review as incomplete.
5. **Infrastructure failures** (sandbox, provider outage, missing evidence) still fail the job, as today.
6. **Result and UI:** `SlidesTaskResult` gains a quality summary, e.g. `review_status: "passed" | "open_findings" | "review_incomplete"` plus the open findings (slide number, category, claim, correction) and which attempt was published. Persist it on the job row with a migration. The slides job page shows the download as usual, plus a clearly marked 「尚有 N 項審查意見未解決」 panel listing them by slide. This is a completed job with warnings, not a failure.

## Decisions for the user (defaults assumed above; D1 settled, see the section above)

| # | Question | Default in this brief |
|---|---|---|
| D1 | When attempts run out or findings are stuck: fail the job, or publish with the open findings attached and shown on the job page? | Fail, as today. |
| D2 | When the author changes a locked slide: send it back as a correctable finding (costs an attempt), or fail that attempt outright? | Correctable finding. **Superseded 2026-12-07:** the slide is reopened for re-review instead of costing an attempt (job 65aaf3bd lost four attempts this way). |
| D3 | Run the final advisory full-deck review? | No, add later if locked slides turn out to hide problems. |
| D4 | Count `material_omission` as advisory unless it changes a number's meaning (period, denominator, population)? It's the most subjective category. | Unchanged (blocking). |
| D5 | Build order | Phases 1 → 2 → 3, then 4 as its own Codex run. |
