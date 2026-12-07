from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.services.agentic.contracts import (
    DeterministicValidationError,
    ReviewFinding,
    ReviewFindingStatus,
    ReviewOutcome,
    ReviewSeverity,
)
from app.services.slides import ledger
from app.services.slides.adapter import SlidesWorkflowAdapter


def slide(number, text, *, footer=None):
    texts = [{"shape_index": 1, "text": text}]
    if footer:
        texts.append({"shape_index": 2, "text": footer})
    return {"slide_number": number, "part": f"ppt/slides/slide{number}.xml", "text": texts, "tables": [], "charts": [], "images": [], "notes": []}


def deck(*bodies, footers=None):
    slides = [slide(i, body, footer=(footers or {}).get(i)) for i, body in enumerate(bodies, start=1)]
    slides.append(slide(len(bodies) + 1, "參考資料"))
    return {"slides": slides, "slide_count": len(slides)}


def blocker(key, slides, *, finding_id=None, status="open", severity="blocking"):
    return ReviewFinding(
        finding_id=finding_id,
        status=ReviewFindingStatus(status),
        severity=ReviewSeverity(severity),
        category="factual",
        issue_key=key,
        locations=tuple(f"slide:{n}" for n in slides),
        description=key,
        correction="fix",
        claim=key,
    )


def review(*findings):
    items = [
        item if item.finding_id else item.model_copy(update={"finding_id": f"review-1-finding-{i}"})
        for i, item in enumerate(findings, start=1)
    ]
    return ReviewOutcome(summary="s", findings=items)


# ---- Phase 1 ---------------------------------------------------------------


def test_identical_snapshots_have_no_changes():
    assert ledger.changed_slides(deck("a", "b"), deck("a", "b")) == []


def test_footer_renumbering_is_not_a_change():
    before = deck("a", "b", footers={1: "[1] 資料來源：甲", 2: "[2] 資料來源：乙"})
    after = deck("a", "b", footers={1: "[2] 資料來源：甲", 2: "[3] 資料來源：乙"})
    assert ledger.changed_slides(before, after) == []


def test_text_change_is_reported_by_content_slide_number():
    assert ledger.changed_slides(deck("a", "b", "c"), deck("a", "b", "changed")) == [3]


def test_references_slide_is_never_a_content_change():
    before, after = deck("a", "b"), deck("a", "b")
    after["slides"][-1]["text"][0]["text"] = "參考資料 changed"
    assert ledger.changed_slides(before, after) == []


# ---- Phase 2: ledger transitions ------------------------------------------


def fingerprints(snapshot):
    return ledger.snapshot_fingerprints(snapshot)


def test_first_review_locks_clean_slides_and_opens_flagged_ones():
    snapshot = deck("a", "b", "c")
    result = ledger.apply_review(None, review(blocker("x", [2])), fingerprints=fingerprints(snapshot), review_round=1, author_attempt=1)

    assert ledger.open_slides(result) == [2]
    assert ledger.locked_slides(result) == [1, 3]
    assert result["slides"]["2"]["open_findings"] == ["review-1-finding-1"]
    assert result["slides"]["1"]["locked_at_review"] == 1


def test_resolved_blocker_locks_the_slide_in_round_two():
    snapshot = deck("a", "b", "c")
    first = ledger.apply_review(None, review(blocker("x", [2])), fingerprints=fingerprints(snapshot), review_round=1, author_attempt=1)
    fixed = deck("a", "b fixed", "c")
    second = ledger.apply_review(
        first,
        review(blocker("x", [2], finding_id="review-1-finding-1", status="resolved")),
        fingerprints=fingerprints(fixed),
        review_round=2,
        author_attempt=2,
        changed=[2],
    )

    assert ledger.open_slides(second) == []
    assert ledger.locked_slides(second) == [1, 2, 3]
    assert second["slides"]["2"]["fingerprint"] == fingerprints(fixed)[2]
    assert second["slides"]["2"]["attempts_targeted"] == 1
    assert second["slides"]["2"]["last_changed_attempt"] == 2


def test_cross_slide_finding_reopens_a_locked_slide_when_one_listed_slide_is_in_scope():
    snapshot = deck("a", "b", "c")
    first = ledger.apply_review(None, review(blocker("x", [2])), fingerprints=fingerprints(snapshot), review_round=1, author_attempt=1)
    second = ledger.apply_review(
        first,
        review(blocker("x", [2, 3], finding_id="review-1-finding-1")),
        fingerprints=fingerprints(snapshot),
        review_round=2,
        author_attempt=2,
    )

    assert ledger.open_slides(second) == [2, 3]
    assert ledger.locked_slides(second) == [1]


def test_stuck_finding_keeps_its_slide_out_of_author_scope():
    snapshot = deck("a", "b")
    first = ledger.apply_review(None, review(blocker("x", [1])), fingerprints=fingerprints(snapshot), review_round=1, author_attempt=1)
    second = ledger.apply_review(
        first,
        review(blocker("x", [1], finding_id="review-1-finding-1")),
        fingerprints=fingerprints(snapshot),
        review_round=2,
        author_attempt=2,
        stuck_ids={"review-1-finding-1"},
    )

    assert ledger.open_slides(second) == []
    assert ledger.locked_slides(second) == [1, 2]
    assert ledger.stuck_finding_ids(second) == {"review-1-finding-1"}


def test_locked_check_passes_when_only_open_slides_changed_and_names_locked_changes():
    snapshot = deck("a", "b", "c")
    state = ledger.apply_review(None, review(blocker("x", [2])), fingerprints=fingerprints(snapshot), review_round=1, author_attempt=1)

    assert ledger.locked_slide_violations(state, fingerprints(deck("a", "b new", "c"))) == []
    assert ledger.locked_slide_violations(state, fingerprints(deck("a new", "b", "c new"))) == [1, 3]


# ---- Phase 2/3: adapter hooks ----------------------------------------------


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "work" / "intermediate").mkdir(parents=True)
    (tmp_path / "work" / "rendered" / "final").mkdir(parents=True)
    return tmp_path


def write_deck(workspace, snapshot):
    (workspace / "work" / "intermediate" / "deck_snapshot.json").write_text(json.dumps(snapshot), encoding="utf-8")


def seed_round_one(workspace, adapter, snapshot, findings):
    write_deck(workspace, snapshot)
    adapter.archive_attempt(None, workspace, 1)
    adapter.after_review(None, workspace, review(*findings), author_attempt=1, reviewer_attempt=1)


def test_archive_attempt_reports_changed_slides_against_the_previous_attempt(workspace):
    adapter = SlidesWorkflowAdapter()
    write_deck(workspace, deck("a", "b"))
    assert adapter.archive_attempt(None, workspace, 1) == {"changed_slides": []}
    write_deck(workspace, deck("a", "b2"))
    assert adapter.archive_attempt(None, workspace, 2) == {"changed_slides": [2]}
    assert (workspace / "work/intermediate/attempts/attempt-1/deck_snapshot.json").is_file()
    assert (workspace / "work/intermediate/attempts/attempt-2/deck_snapshot.json").is_file()


def test_check_attempt_rejects_a_locked_slide_change_naming_the_slides(workspace):
    adapter = SlidesWorkflowAdapter()
    seed_round_one(workspace, adapter, deck("a", "b", "c"), [blocker("x", [2])])

    write_deck(workspace, deck("a", "b fixed", "c"))
    adapter.check_attempt(None, workspace, 2)  # only the open slide changed

    write_deck(workspace, deck("a", "b fixed", "c touched"))
    with pytest.raises(DeterministicValidationError) as raised:
        adapter.check_attempt(None, workspace, 2)
    payload = json.loads(str(raised.value).split("deterministic validation failed: ", 1)[1])
    assert payload["findings"][0]["code"] == "locked_slide_changed"
    assert payload["findings"][0]["slides"] == [3]
    assert "第 3 張" in payload["findings"][0]["message"]
    assert "只修改第 2 張" in payload["findings"][0]["message"]


def test_check_attempt_is_skipped_for_the_first_attempt(workspace):
    adapter = SlidesWorkflowAdapter()
    write_deck(workspace, deck("a"))
    adapter.check_attempt(None, workspace, 1)


def test_new_findings_only_on_locked_slides_are_dropped_and_counted(workspace):
    adapter = SlidesWorkflowAdapter()
    seed_round_one(workspace, adapter, deck("a", "b", "c"), [blocker("x", [2])])
    previous = review(blocker("x", [2]))
    outcome = ReviewOutcome(
        summary="s",
        findings=[
            blocker("x", [2], finding_id="review-1-finding-1"),
            blocker("new on locked", [1]),
            blocker("new on open", [2]),
            blocker("cross slide", [1, 2]),
        ],
    )
    kept, dropped = adapter.scope_review(None, workspace, outcome, previous)

    assert dropped == 1
    assert [item.issue_key for item in kept.findings] == ["x", "new on open", "cross slide"]


def test_reviewer_grants_only_in_scope_renders_after_round_one(workspace):
    adapter = SlidesWorkflowAdapter()
    final = workspace / "work" / "rendered" / "final"
    for number in (1, 2, 3, 4):
        (final / f"slide-{number}.png").write_bytes(b"png")
    assert final in adapter.stage_read_only_paths("reviewer", workspace)

    seed_round_one(workspace, adapter, deck("a", "b", "c"), [blocker("x", [2])])
    paths = adapter.stage_read_only_paths("reviewer", workspace)
    assert final / "slide-2.png" in paths
    assert final not in paths
    assert final / "slide-1.png" not in paths


def test_review_prompt_states_scope_and_earlier_findings_in_round_two(workspace):
    adapter = SlidesWorkflowAdapter()
    seed_round_one(workspace, adapter, deck("a", "b", "c"), [blocker("x", [2])])
    prompt = adapter.build_review_prompt(
        SimpleNamespace(title="T"),
        workspace,
        None,
        {},
        review(blocker("x", [2])),
    )
    assert "本輪審查範圍：第 2 張" in prompt
    assert "review-1-finding-1" in prompt
    assert "slide-2.png" in prompt


def test_review_prompt_in_round_one_has_no_scope_section(workspace):
    adapter = SlidesWorkflowAdapter()
    prompt = adapter.build_review_prompt(SimpleNamespace(title="T"), workspace, None, {}, None)
    assert "本輪審查範圍" not in prompt


def test_corrective_author_prompt_lists_editable_and_locked_slides(workspace, monkeypatch):
    adapter = SlidesWorkflowAdapter()
    seed_round_one(workspace, adapter, deck("a", "b", "c"), [blocker("x", [2])])
    (workspace / "work" / "slide_context.json").write_text(json.dumps({"staged_names": [], "font": None}), encoding="utf-8")
    value = SimpleNamespace(title="T", slides_count=3, guidance="", document_ids=[])
    monkeypatch.setattr("app.services.slides.adapter.build_prompt", lambda *a, **k: "BASE")
    prompt = asyncio.run(adapter.build_prompt(value, workspace, revision_feedback="[]", prior_revision_feedback=("old",)))
    assert "本輪只能修改：第 2 張" in prompt
    assert "已鎖定（不得變更內容）：第 1、3 張" in prompt


def test_candidate_save_and_restore_round_trip(workspace):
    adapter = SlidesWorkflowAdapter()
    (workspace / "output").mkdir()
    (workspace / "output" / "presentation.pptx").write_bytes(b"good")
    (workspace / "work" / "slide_citations.json").write_text("{}", encoding="utf-8")
    adapter.keep_candidate(None, workspace, 1)
    (workspace / "output" / "presentation.pptx").write_bytes(b"bad")

    assert adapter.restore_candidate(None, workspace, 1) is True
    assert (workspace / "output" / "presentation.pptx").read_bytes() == b"good"
    assert adapter.restore_candidate(None, workspace, 9) is False


def test_publication_quality_lists_open_findings_by_slide(workspace):
    adapter = SlidesWorkflowAdapter()
    adapter.record_publication(
        None,
        workspace,
        review_status="open_findings",
        review=review(blocker("x", [4]), blocker("done", [1], status="resolved")),
        published_attempt=3,
    )
    quality = ledger.read_quality(workspace)
    assert quality["review_status"] == "open_findings"
    assert quality["published_attempt"] == 3
    assert [(item["slide_number"], item["category"], item["correction"]) for item in quality["open_findings"]] == [(4, "factual", "fix")]
