"""Slide ledger: which slides are locked, open or stuck between review rounds.

The ledger is backend-owned state (``work/intermediate/slide_ledger.json``).  The
author and reviewer never receive it as a file; their prompts state what they
need from it.  Everything here is pure data manipulation plus small JSON/file
helpers so the adapter hooks stay thin and later phases (per-slide write grants)
can read the same ledger.

Content slides are numbered ``1..N``; the final ``參考資料`` slide (``N + 1``) is
deck furniture rewritten by the backend and is never tracked.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from app.services.agentic.contracts import (
    ReviewFinding,
    ReviewFindingStatus,
    ReviewOutcome,
    ReviewSeverity,
)

INTERMEDIATE = Path("work") / "intermediate"
LEDGER_NAME = "slide_ledger.json"
SNAPSHOT_NAME = "deck_snapshot.json"
QUALITY_NAME = "publication_quality.json"

LOCKED = "locked"
OPEN = "open"
STUCK = "stuck"

# Files that make up one publishable candidate, relative to the workspace.
CANDIDATE_FILES = (
    Path("output") / "presentation.pptx",
    INTERMEDIATE / SNAPSHOT_NAME,
    INTERMEDIATE / "content_check.json",
    INTERMEDIATE / "citation_writer.json",
    Path("work") / "slide_citations.json",
    Path("work") / "outline_mapping.json",
)

# The backend writes ``[n] 資料來源：...`` footers; ``n`` is numbered across the
# whole deck, so editing one slide's sources renumbers later footers.
_FOOTER_NUMBER = re.compile(r"^\[\d+\](?=\s*資料來源：)", re.MULTILINE)
_SLIDE_LOCATION = re.compile(r"^slide:(\d+)$")


def attempts_dir(workspace: Path) -> Path:
    return workspace / INTERMEDIATE / "attempts"


def attempt_dir(workspace: Path, attempt: int) -> Path:
    return attempts_dir(workspace) / f"attempt-{attempt}"


def ledger_path(workspace: Path) -> Path:
    return workspace / INTERMEDIATE / LEDGER_NAME


def quality_path(workspace: Path) -> Path:
    return workspace / INTERMEDIATE / QUALITY_NAME


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return None


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


# --------------------------------------------------------------------------
# Fingerprints
# --------------------------------------------------------------------------


def normalize_footer(text: str) -> str:
    """Replace citation-footer numbers so deck-wide renumbering is not an edit."""

    return _FOOTER_NUMBER.sub("[#]", text)


def _stable_slide_content(slide: Mapping[str, Any]) -> dict[str, Any]:
    texts = [
        normalize_footer(str(item.get("text", "")) if isinstance(item, Mapping) else str(item))
        for item in (slide.get("text") or ())
    ]
    charts = []
    for chart in slide.get("charts") or ():
        if isinstance(chart, Mapping):
            # Part names and relationship ids are renumbered by the package
            # writer when another slide gains or loses a chart.
            charts.append({k: v for k, v in chart.items() if k not in {"part", "relationship_id"}})
    images = []
    for image in slide.get("images") or ():
        if isinstance(image, Mapping):
            images.append({"sha256": image.get("sha256"), "external": bool(image.get("external"))})
    return {
        "text": texts,
        "tables": list(slide.get("tables") or ()),
        "charts": charts,
        "images": images,
    }


def slide_fingerprint(slide: Mapping[str, Any]) -> str:
    """SHA-256 over the canonical content of one slide, footers normalised."""

    canonical = json.dumps(_stable_slide_content(slide), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def snapshot_fingerprints(snapshot: Mapping[str, Any] | None) -> dict[int, str]:
    """Fingerprints of the content slides (everything but the references slide)."""

    slides = [item for item in ((snapshot or {}).get("slides") or ()) if isinstance(item, Mapping)]
    content = slides[:-1] if slides else []
    result: dict[int, str] = {}
    for index, slide in enumerate(content, start=1):
        number = slide.get("slide_number")
        result[number if type(number) is int else index] = slide_fingerprint(slide)
    return result


def changed_slides(previous: Mapping[str, Any] | None, current: Mapping[str, Any] | None) -> list[int]:
    """Content slide numbers whose fingerprint differs from the previous snapshot."""

    before = snapshot_fingerprints(previous)
    after = snapshot_fingerprints(current)
    return sorted(number for number, digest in after.items() if before.get(number) != digest)


# --------------------------------------------------------------------------
# Findings -> slides
# --------------------------------------------------------------------------


def finding_slides(finding: ReviewFinding) -> list[int]:
    numbers: set[int] = set()
    if finding.slide_number is not None:
        numbers.add(finding.slide_number)
    for location in finding.locations:
        match = _SLIDE_LOCATION.match(location.strip())
        if match:
            numbers.add(int(match.group(1)))
    return sorted(numbers)


def is_open_blocker(finding: ReviewFinding) -> bool:
    return finding.status is ReviewFindingStatus.OPEN and finding.severity is ReviewSeverity.BLOCKING


# --------------------------------------------------------------------------
# Ledger state
# --------------------------------------------------------------------------


def empty_ledger(content_slide_count: int = 0) -> dict[str, Any]:
    return {"content_slide_count": content_slide_count, "slides": {}}


def read_ledger(workspace: Path) -> dict[str, Any] | None:
    loaded = _read_json(ledger_path(workspace))
    return loaded if isinstance(loaded, dict) and isinstance(loaded.get("slides"), dict) else None


def write_ledger(workspace: Path, ledger: Mapping[str, Any]) -> None:
    _write_json(ledger_path(workspace), ledger)


def _slides_with(ledger: Mapping[str, Any] | None, statuses: Iterable[str]) -> list[int]:
    wanted = set(statuses)
    return sorted(
        int(number)
        for number, entry in ((ledger or {}).get("slides") or {}).items()
        if isinstance(entry, Mapping) and entry.get("status") in wanted
    )


def open_slides(ledger: Mapping[str, Any] | None) -> list[int]:
    """Slides the author may edit and the reviewer re-checks."""

    return _slides_with(ledger, {OPEN})


def locked_slides(ledger: Mapping[str, Any] | None) -> list[int]:
    """Slides the author must not change (passed review, or stuck)."""

    return _slides_with(ledger, {LOCKED, STUCK})


def stuck_finding_ids(ledger: Mapping[str, Any] | None) -> set[str]:
    return {
        str(finding_id)
        for entry in ((ledger or {}).get("slides") or {}).values()
        if isinstance(entry, Mapping)
        for finding_id in entry.get("stuck_findings") or ()
    }


def apply_review(
    ledger: Mapping[str, Any] | None,
    review: ReviewOutcome,
    *,
    fingerprints: Mapping[int, str],
    review_round: int,
    author_attempt: int,
    changed: Sequence[int] = (),
    stuck_ids: Iterable[str] = (),
    citations: Mapping[int, str] | None = None,
) -> dict[str, Any]:
    """Return the ledger after one normalised review.

    * a slide named by an open blocking finding becomes ``open`` (or ``stuck``
      when every such finding is stuck);
    * every other slide the reviewer looked at becomes ``locked``;
    * slides outside this round's scope keep their state, unless a cross-slide
      finding that touched the scope names them, which reopens them.
    """

    previous = dict((ledger or {}).get("slides") or {})
    scope: set[int] | None = set(open_slides(ledger)) if ledger and previous else None
    stuck = set(stuck_ids)
    count = len(fingerprints)

    open_by_slide: dict[int, list[str]] = {}
    stuck_by_slide: dict[int, list[str]] = {}
    for finding in review.findings:
        if not is_open_blocker(finding) or not finding.finding_id:
            continue
        slides = [number for number in finding_slides(finding) if 1 <= number <= count]
        # Cross-slide reopen applies only while the finding touches this round's scope.
        if scope is not None and finding.finding_id not in stuck and not (set(slides) & scope):
            continue
        target = stuck_by_slide if finding.finding_id in stuck else open_by_slide
        for number in slides:
            target.setdefault(number, []).append(finding.finding_id)

    slides_out: dict[str, Any] = {}
    for number in range(1, count + 1):
        key = str(number)
        old = previous.get(key) if isinstance(previous.get(key), Mapping) else {}
        entry: dict[str, Any] = dict(old)
        entry["fingerprint"] = fingerprints[number]
        if citations is not None:
            entry["citations_fingerprint"] = citations[number]
        in_scope = scope is None or number in scope
        if in_scope:
            # A reopened slide is judged again this round; the marker has done its job.
            entry.pop("reopened_reason", None)
            entry.pop("reopened_at_attempt", None)
        targeted = int(old.get("attempts_targeted", 0) or 0)
        if old.get("status") == OPEN and author_attempt >= 2:
            targeted += 1
        entry["attempts_targeted"] = targeted
        if number in changed:
            entry["last_changed_attempt"] = author_attempt
        if number in open_by_slide:
            entry.update(status=OPEN, open_findings=sorted(set(open_by_slide[number])), stuck_findings=sorted(set(stuck_by_slide.get(number, ()))))
            entry.pop("locked_at_review", None)
        elif number in stuck_by_slide:
            entry.update(status=STUCK, open_findings=[], stuck_findings=sorted(set(stuck_by_slide[number])))
        elif in_scope:
            was_locked = old.get("status") == LOCKED
            entry.update(status=LOCKED, open_findings=[], stuck_findings=[])
            if not was_locked:
                entry["locked_at_review"] = review_round
        else:
            # Out of scope and untouched: keep the old state and its fingerprint.
            entry = dict(old) if old else entry
            entry.setdefault("status", LOCKED)
            entry.setdefault("open_findings", [])
            entry.setdefault("stuck_findings", [])
        slides_out[key] = entry
    return {"content_slide_count": count, "slides": slides_out}


def locked_slide_violations(
    ledger: Mapping[str, Any] | None,
    fingerprints: Mapping[int, str],
    citations: Mapping[int, str] | None = None,
) -> list[int]:
    """Locked or stuck slides whose content or declared citations differ from the ledger."""

    slides = (ledger or {}).get("slides") or {}
    changed: list[int] = []
    for number in locked_slides(ledger):
        entry = slides.get(str(number)) or {}
        recorded = entry.get("fingerprint")
        recorded_citations = entry.get("citations_fingerprint")
        if recorded and fingerprints.get(number) != recorded:
            changed.append(number)
        elif citations is not None and recorded_citations and citations.get(number) != recorded_citations:
            changed.append(number)
    return changed


def reopen_changed_locked(
    ledger: Mapping[str, Any],
    numbers: Sequence[int],
    fingerprints: Mapping[int, str],
    citations: Mapping[int, str] | None,
    *,
    attempt: int,
) -> dict[str, Any]:
    """Return the ledger with locked slides that changed set back to ``open``.

    They carry no findings, so continuity is unaffected; the scoped reviewer
    simply sees them again because scope is the set of open slides.
    """

    slides = dict(ledger.get("slides") or {})
    for number in numbers:
        key = str(number)
        entry = dict(slides.get(key) or {})
        entry.update(
            status=OPEN,
            open_findings=[],
            stuck_findings=[],
            reopened_reason="changed_while_locked",
            reopened_at_attempt=attempt,
        )
        if number in fingerprints:
            entry["fingerprint"] = fingerprints[number]
        if citations is not None and number in citations:
            entry["citations_fingerprint"] = citations[number]
        entry.pop("locked_at_review", None)
        slides[key] = entry
    return {**ledger, "slides": slides}


def reopened_slides(ledger: Mapping[str, Any] | None) -> list[int]:
    return sorted(
        int(number)
        for number, entry in ((ledger or {}).get("slides") or {}).items()
        if isinstance(entry, Mapping) and entry.get("status") == OPEN and entry.get("reopened_reason")
    )


# --------------------------------------------------------------------------
# Per-slide citations and the per-slide build layout
# --------------------------------------------------------------------------

AUTHOR_SRC = Path("work") / "author_src"
CITATIONS_NAME = Path("work") / "slide_citations.json"


def slide_module(number: int) -> Path:
    """Workspace-relative path of one slide's module (two-digit zero padding)."""

    return AUTHOR_SRC / "slides" / f"slide-{number:02d}.js"


def citation_fingerprints(workspace: Path, count: int) -> dict[int, str]:
    """Hash of each content slide's declared evidence IDs in ``slide_citations.json``."""

    declared = (_read_json(workspace / CITATIONS_NAME) or {}).get("slides")
    declared = declared if isinstance(declared, dict) else {}
    result: dict[int, str] = {}
    for number in range(1, count + 1):
        entry = declared.get(str(number))
        canonical = json.dumps(entry if entry is not None else [], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        result[number] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return result


def missing_layout_files(workspace: Path, count: int) -> list[str]:
    """Parts of the per-slide build layout that are absent (empty means it exists)."""

    missing: list[str] = []
    if not (workspace / AUTHOR_SRC / "build.js").is_file():
        missing.append((AUTHOR_SRC / "build.js").as_posix())
    lib = workspace / AUTHOR_SRC / "lib"
    if not lib.is_dir() or not any(lib.glob("*.js")):
        missing.append((AUTHOR_SRC / "lib").as_posix())
    missing.extend(slide_module(n).as_posix() for n in range(1, count + 1) if not (workspace / slide_module(n)).is_file())
    return missing


def layout_in_use(workspace: Path, ledger: Mapping[str, Any] | None) -> bool:
    """True when rounds 2+ should restrict the author to per-slide modules."""

    if not ledger or ledger.get("layout_missing"):
        return False
    count = int(ledger.get("content_slide_count") or 0)
    return count > 0 and not missing_layout_files(workspace, count)


def format_slide_list(numbers: Sequence[int]) -> str:
    return "、".join(str(number) for number in numbers)


# --------------------------------------------------------------------------
# Attempt snapshots and the last good candidate
# --------------------------------------------------------------------------


def read_snapshot(path: Path) -> dict[str, Any] | None:
    loaded = _read_json(path)
    return loaded if isinstance(loaded, dict) else None


def archive_snapshot(workspace: Path, attempt: int) -> None:
    source = workspace / INTERMEDIATE / SNAPSHOT_NAME
    if source.is_file():
        target = attempt_dir(workspace, attempt) / SNAPSHOT_NAME
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def previous_snapshot(workspace: Path, attempt: int) -> dict[str, Any] | None:
    """The newest archived snapshot from an attempt earlier than ``attempt``."""

    for earlier in range(attempt - 1, 0, -1):
        snapshot = read_snapshot(attempt_dir(workspace, earlier) / SNAPSHOT_NAME)
        if snapshot is not None:
            return snapshot
    return None


def save_candidate(workspace: Path, attempt: int) -> None:
    """Copy everything the publish step reads for a candidate that passed validation."""

    target_root = attempt_dir(workspace, attempt)
    for relative in CANDIDATE_FILES:
        source = workspace / relative
        if source.is_file():
            target = target_root / relative.name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)


def restore_candidate(workspace: Path, attempt: int) -> bool:
    """Put a saved candidate back in place; False when it is not on disk."""

    source_root = attempt_dir(workspace, attempt)
    if not (source_root / "presentation.pptx").is_file():
        return False
    for relative in CANDIDATE_FILES:
        source = source_root / relative.name
        if source.is_file():
            target = workspace / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    return True


# --------------------------------------------------------------------------
# Publication quality
# --------------------------------------------------------------------------


def open_finding_summaries(review: ReviewOutcome | None) -> list[dict[str, Any]]:
    """Open blocking findings in the shape the job page shows."""

    summaries: list[dict[str, Any]] = []
    if review is None:
        return summaries
    for finding in review.findings:
        if not is_open_blocker(finding):
            continue
        slides = finding_slides(finding)
        summaries.append(
            {
                "slide_number": slides[0] if slides else None,
                "slides": slides,
                "category": finding.category,
                "claim": finding.claim or finding.description,
                "correction": finding.correction,
            }
        )
    return summaries


def write_quality(workspace: Path, quality: Mapping[str, Any]) -> None:
    _write_json(quality_path(workspace), dict(quality))


def read_quality(workspace: Path) -> dict[str, Any] | None:
    loaded = _read_json(quality_path(workspace))
    return loaded if isinstance(loaded, dict) else None
