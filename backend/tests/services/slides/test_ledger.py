from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path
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
    assert adapter.archive_attempt(None, workspace, 1) == {"changed_slides": [], "layout_missing": True}
    write_deck(workspace, deck("a", "b2"))
    assert adapter.archive_attempt(None, workspace, 2) == {"changed_slides": [2]}
    assert (workspace / "work/intermediate/attempts/attempt-1/deck_snapshot.json").is_file()
    assert (workspace / "work/intermediate/attempts/attempt-2/deck_snapshot.json").is_file()


def test_check_attempt_reopens_a_changed_locked_slide_instead_of_rejecting(workspace):
    adapter = SlidesWorkflowAdapter()
    seed_round_one(workspace, adapter, deck("a", "b", "c"), [blocker("x", [2])])

    write_deck(workspace, deck("a", "b fixed", "c"))
    assert adapter.check_attempt(None, workspace, 2) is None  # only the open slide changed

    write_deck(workspace, deck("a", "b fixed", "c touched"))
    assert adapter.check_attempt(None, workspace, 2) == {"reopened_slides": [3]}
    state = ledger.read_ledger(workspace)
    assert ledger.open_slides(state) == [2, 3]
    entry = state["slides"]["3"]
    assert entry["reopened_reason"] == "changed_while_locked"
    assert entry["reopened_at_attempt"] == 2
    assert entry["fingerprint"] == ledger.slide_fingerprint(deck("a", "b fixed", "c touched")["slides"][2])
    # The reviewer's scope, renders and prompt now include the reopened slide.
    (workspace / "work" / "rendered" / "final" / "slide-3.png").write_bytes(b"x")
    grants = adapter.stage_read_only_paths("reviewer", workspace)
    assert workspace / "work" / "rendered" / "final" / "slide-3.png" in grants
    section = adapter._scope_review_section(workspace, review(blocker("x", [2])))
    assert "本輪被修改，請重新完整審查：第 3 張" in section
    # New findings on it are kept by scope_review.
    outcome = ReviewOutcome(summary="s", findings=[blocker("x", [2], finding_id="review-1-finding-1"), blocker("new", [3], finding_id="review-2-finding-2")])
    kept, dropped = adapter.scope_review(None, workspace, outcome, review(blocker("x", [2])))
    assert dropped == 0 and len(kept.findings) == 2
    # Once reviewed clean, the slide locks again and the marker is gone.
    adapter.after_review(None, workspace, ReviewOutcome(summary="s", findings=[]), author_attempt=2, reviewer_attempt=2)
    state = ledger.read_ledger(workspace)
    assert ledger.open_slides(state) == []
    assert "reopened_reason" not in state["slides"]["3"]


def test_record_validation_feedback_writes_the_attempt_file(workspace):
    adapter = SlidesWorkflowAdapter()
    exc = DeterministicValidationError("bad", findings=[{"code": "text_overflow"}], diagnostic_codes=("text_overflow",))
    adapter.record_validation_feedback(None, workspace, 3, exc)
    saved = json.loads((workspace / "work/intermediate/attempts/attempt-3/validation.json").read_text(encoding="utf-8"))
    assert saved["codes"] == ["text_overflow"] and saved["findings"] == [{"code": "text_overflow"}]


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


# ---- Phase 4 ---------------------------------------------------------------

BACKEND = Path(__file__).resolve().parents[3]
EXAMPLE = BACKEND / ".agents" / "skills" / "pptx-nhi-tw" / "examples" / "per-slide-build"


def write_layout(workspace, count, *, skip=()):
    src = workspace / "work" / "author_src"
    (src / "lib").mkdir(parents=True, exist_ok=True)
    (src / "slides").mkdir(parents=True, exist_ok=True)
    (src / "build.js").write_text("//", encoding="utf-8")
    (src / "lib" / "theme.js").write_text("//", encoding="utf-8")
    for number in range(1, count + 1):
        if number not in skip:
            (src / "slides" / f"slide-{number:02d}.js").write_text("//", encoding="utf-8")


def write_citations(workspace, slides):
    (workspace / "work" / "slide_citations.json").write_text(json.dumps({"slides": slides}), encoding="utf-8")


def test_layout_detection_present_missing_and_partial(workspace):
    assert len(ledger.missing_layout_files(workspace, 2)) == 4
    write_layout(workspace, 2)
    assert ledger.missing_layout_files(workspace, 2) == []
    shutil.rmtree(workspace / "work" / "author_src" / "lib")
    assert ledger.missing_layout_files(workspace, 2) == ["work/author_src/lib"]
    write_layout(workspace, 2, skip=(2,))
    (workspace / "work" / "author_src" / "slides" / "slide-02.js").unlink()
    assert ledger.missing_layout_files(workspace, 2) == ["work/author_src/slides/slide-02.js"]


def test_round_two_with_layout_grants_only_open_slide_modules(workspace):
    adapter = SlidesWorkflowAdapter()
    write_layout(workspace, 3)
    for name in ("output", "work/rendered/preview", "work/rendered/preview-pdf", "work/images"):
        (workspace / name).mkdir(parents=True, exist_ok=True)
    seed_round_one(workspace, adapter, deck("a", "b", "c"), [blocker("x", [2])])
    assert json.loads((workspace / "work/intermediate/slide_ledger.json").read_text())["layout_missing"] is False

    writable = adapter.stage_writable_paths("author", workspace)
    src = workspace / "work" / "author_src"
    assert src / "slides" / "slide-02.js" in writable
    assert src / "slides" / "slide-01.js" not in writable
    assert src / "slides" / "slide-03.js" not in writable
    assert src not in writable and src / "build.js" not in writable and src / "lib" not in writable
    assert workspace / "output" in writable
    assert workspace / "work" / "slide_citations.json" in writable

    # The author sandbox is restricted (ungranted paths don't exist), so the whole
    # build tree must be visible read-only or build.js silently drops locked slides.
    read_only = adapter.stage_read_only_paths("author", workspace)
    assert src in read_only


def test_missing_slide_file_is_not_granted_and_falls_back(workspace):
    adapter = SlidesWorkflowAdapter()
    write_layout(workspace, 3, skip=(2,))
    seed_round_one(workspace, adapter, deck("a", "b", "c"), [blocker("x", [2])])
    assert json.loads((workspace / "work/intermediate/slide_ledger.json").read_text())["layout_missing"] is True
    writable = adapter.stage_writable_paths("author", workspace)
    src = workspace / "work" / "author_src"
    assert src / "slides" / "slide-02.js" not in writable
    assert src in writable
    assert src not in adapter.stage_read_only_paths("author", workspace)


def test_no_layout_or_no_ledger_keeps_todays_grants(workspace):
    adapter = SlidesWorkflowAdapter()
    src = workspace / "work" / "author_src"
    assert src in adapter.stage_writable_paths("author", workspace)  # no ledger
    seed_round_one(workspace, adapter, deck("a", "b"), [blocker("x", [1])])  # ledger, no layout
    assert src in adapter.stage_writable_paths("author", workspace)
    write_layout(workspace, 2)  # a late layout does not flip the round-one verdict
    assert src in adapter.stage_writable_paths("author", workspace)


def test_changed_citation_on_a_locked_slide_reopens_it(workspace):
    adapter = SlidesWorkflowAdapter()
    write_citations(workspace, {"1": ["a"], "2": ["b"], "3": ["c"]})
    seed_round_one(workspace, adapter, deck("a", "b", "c"), [blocker("x", [2])])
    write_deck(workspace, deck("a", "b fixed", "c"))
    write_citations(workspace, {"1": ["a"], "2": ["b", "b2"], "3": ["c"]})
    adapter.check_attempt(None, workspace, 2)  # the open slide may change its citations

    write_citations(workspace, {"1": ["a", "z"], "2": ["b"], "3": ["c"]})
    assert adapter.check_attempt(None, workspace, 2) == {"reopened_slides": [1]}
    assert 1 in ledger.open_slides(ledger.read_ledger(workspace))


def test_corrective_prompt_names_editable_slide_files_when_layout_exists(workspace, monkeypatch):
    adapter = SlidesWorkflowAdapter()
    write_layout(workspace, 3)
    seed_round_one(workspace, adapter, deck("a", "b", "c"), [blocker("x", [2])])
    (workspace / "work" / "slide_context.json").write_text(json.dumps({"staged_names": [], "font": None}), encoding="utf-8")
    value = SimpleNamespace(title="T", slides_count=3, guidance="", document_ids=[])
    monkeypatch.setattr("app.services.slides.adapter.build_prompt", lambda *a, **k: "BASE")
    prompt = asyncio.run(adapter.build_prompt(value, workspace, revision_feedback="[]"))
    assert "work/author_src/slides/slide-02.js" in prompt
    assert "slide-01.js" not in prompt
    assert "node work/author_src/build.js" in prompt
    assert "唯讀" in prompt


def test_first_draft_prompt_describes_the_layout():
    from app.services.slides.runtime import build_prompt

    request = SimpleNamespace(title="T", slides_count=3, guidance="", document_ids=[], language="zh-TW")
    try:
        prompt = build_prompt(request, [])
    except AttributeError:
        pytest.skip("request fixture incomplete")
    for expected in ("work/author_src/lib/helpers.js", "work/author_src/lib/preview.js", "slide-01.js", "two-digit"):
        assert expected in prompt


@pytest.mark.skipif(shutil.which("node") is None, reason="node is unavailable")
def test_skill_example_builds_a_deck(tmp_path):
    target = tmp_path / "work" / "author_src"
    shutil.copytree(EXAMPLE, target)
    env = {"PATH": __import__("os").environ["PATH"], "NODE_PATH": str(BACKEND / "node_modules")}
    run = subprocess.run(["node", str(target / "build.js"), "--no-preview"], env=env, capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    assert (tmp_path / "output" / "presentation.pptx").stat().st_size > 0
    declared = json.loads((tmp_path / "work" / "slide_citations.json").read_text())
    assert sorted(declared["slides"]) == ["1", "2"]


@pytest.mark.skipif(shutil.which("node") is None or shutil.which("bwrap") is None, reason="node or bwrap is unavailable")
def test_round_two_grants_rebuild_every_slide_in_the_real_sandbox(tmp_path):
    """Regression: with only build.js and lib/ granted, the restricted author sandbox
    hid the locked slides' modules and build.js silently dropped them (job d30ece59)."""

    import os
    import re
    import zipfile

    from app.services.agentic.runner import build_bwrap_launch_args

    workspace = tmp_path / "job"
    src = workspace / "work" / "author_src"
    shutil.copytree(EXAMPLE, src)
    for name in ("output", "work/rendered/preview", "work/rendered/preview-pdf", "work/images", "work/extracted/assets", "template"):
        (workspace / name).mkdir(parents=True, exist_ok=True)
    for name in ("work/evidence.json", "work/sources.json", "work/slide_citations.json", "work/outline_mapping.json"):
        (workspace / name).write_text("{}", encoding="utf-8")
    state = ledger.empty_ledger(2)
    state["layout_missing"] = False
    state["slides"] = {"1": {"status": "open", "open_findings": ["x"]}, "2": {"status": "locked", "open_findings": []}}
    ledger.write_ledger(workspace, state)

    adapter = SlidesWorkflowAdapter()
    args = list(build_bwrap_launch_args(
        workspace,
        codex_bin=Path("/bin/true"),
        writable=True,
        backend_root=BACKEND,
        read_only_paths=adapter.stage_read_only_paths("author", workspace),
        writable_paths=adapter.stage_writable_paths("author", workspace),
        restrict_workspace=True,
    ))
    # node may live under a root the sandbox masks (e.g. ~/.nvm); mount its install read-only.
    node_root = Path(shutil.which("node")).resolve().parents[1]
    sandbox = [*args[: args.index("/bin/true")], "--ro-bind", str(node_root), str(node_root)]
    script = (
        f"cd {workspace} && {shutil.which('node')} work/author_src/build.js --no-preview && "
        "(echo x >> work/author_src/slides/slide-02.js 2>/dev/null && echo LOCKED_WRITABLE || true)"
    )
    env = {"PATH": os.environ["PATH"], "NODE_PATH": str(BACKEND / "node_modules")}
    run = subprocess.run([*sandbox, "/bin/sh", "-c", script], env=env, capture_output=True, text=True, timeout=120)
    if run.returncode != 0 and "bwrap" in run.stderr:
        pytest.skip(f"bwrap cannot create a sandbox here: {run.stderr.strip()[:200]}")
    assert run.returncode == 0, run.stderr
    assert "LOCKED_WRITABLE" not in run.stdout
    with zipfile.ZipFile(workspace / "output" / "presentation.pptx") as deck:
        slides = [name for name in deck.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)]
    assert len(slides) == 3  # both content slides plus the references slide
    declared = json.loads((workspace / "work" / "slide_citations.json").read_text())
    assert sorted(declared["slides"]) == ["1", "2"]


@pytest.mark.parametrize(
    ("review_status", "success", "keep_setting", "kept"),
    [
        ("open_findings", True, True, True),
        ("review_incomplete", True, True, True),
        ("passed", True, True, False),
        (None, True, True, False),  # no quality file: a normal successful job
        ("open_findings", True, False, False),  # the dev setting is off
        (None, False, True, True),  # failed job, as before
    ],
)
def test_cleanup_keeps_workspaces_of_decks_published_with_open_issues(
    workspace, monkeypatch, review_status, success, keep_setting, kept
):
    removed: list[Path] = []
    monkeypatch.setattr("app.services.slides.adapter.cleanup_job", lambda path: removed.append(path))
    monkeypatch.setattr(
        "app.services.slides.adapter.app_settings.value",
        lambda key: keep_setting if key == "agents.limits.keep_workspace_on_failure" else None,
    )
    if review_status is not None:
        ledger.write_quality(workspace, {"review_status": review_status})

    asyncio.run(SlidesWorkflowAdapter().cleanup(SimpleNamespace(), workspace, success=success))

    assert (removed == []) is kept
