"""Coordinator behaviour for scoped, never-fail reviews (slides convergent review)."""

from __future__ import annotations

import pytest

from app.services.agentic import (
    AgentExecutionResult,
    AgentTaskPayload,
    DeterministicValidationError,
    ReviewFinding,
    ReviewFindingStatus,
    ReviewOutcome,
    ReviewSeverity,
    WorkflowRegistry,
    WorkflowStatus,
)
from app.services.agentic.service import execute_workflow

from .test_framework import ModernReviewAdapter


def finding(key, *, status="open", finding_id=None, slide=1):
    return ReviewFinding(
        finding_id=finding_id,
        status=ReviewFindingStatus(status),
        severity=ReviewSeverity.BLOCKING,
        category="factual",
        issue_key=key,
        locations=(f"slide:{slide}",),
        description=key,
        correction=key,
    )


class ScriptedReviewRunner:
    name = "fake"
    timeout_seconds = 10

    def __init__(self, reviews):
        self.reviews = list(reviews)
        self.requests = []

    async def run(self, request, *, progress_callback=None):
        self.requests.append(request)
        if request.node_id == "reviewer":
            outcome = self.reviews.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return AgentExecutionResult(provider_run_id="p", response="{}", output=outcome)
        return AgentExecutionResult(provider_run_id="p", response=f"author-{request.attempt}")


class NeverFailAdapter(ModernReviewAdapter):
    name = "never-fail"
    max_author_attempts = 3
    review_stagnation_limit = 2
    review_mode = "scoped"
    publish_with_open_findings = True

    def __init__(self, *, invalid_attempts=()):
        self.invalid_attempts = set(invalid_attempts)
        self.attempt_seen = []
        self.kept = []
        self.restored = []
        self.quality = []
        self.feedbacks = []
        self.after_review_calls = []
        self.dropped = 0

    def validate_generated(self, value, workspace):
        self.attempt_seen.append(len(self.attempt_seen) + 1)
        if len(self.attempt_seen) in self.invalid_attempts:
            raise DeterministicValidationError("bad deck")

    def keep_candidate(self, value, workspace, attempt):
        self.kept.append(attempt)

    def restore_candidate(self, value, workspace, attempt):
        self.restored.append(attempt)
        return True

    def revision_feedback(self, value, review, result):
        self.feedbacks.append([item.finding_id for item in review.findings])
        return "fix it"

    def after_review(self, value, workspace, review, *, author_attempt, reviewer_attempt, stuck_ids):
        self.after_review_calls.append((author_attempt, reviewer_attempt, set(stuck_ids)))

    def scope_review(self, value, workspace, outcome, previous):
        return outcome, self.dropped

    def record_publication(self, value, workspace, *, review_status, review, published_attempt):
        self.quality.append((review_status, [item.finding_id for item in (review.findings if review else [])], published_attempt))

    def build_review_prompt(self, value, workspace, audit, context, previous_review=None):
        return "review"

    reopened = None

    def check_attempt(self, value, workspace, attempt):
        if attempt == 2 and self.reopened:
            return {"reopened_slides": self.reopened}
        return None


async def run(adapter, runner, tmp_path, events=None):
    return await execute_workflow(
        AgentTaskPayload(job_id="never-fail", workflow=adapter.name, input={}),
        registry=WorkflowRegistry({adapter.name: adapter}),
        runner=runner,
        workspace_root=tmp_path,
        event_callback=events.append if events is not None else None,
    )


@pytest.mark.asyncio
async def test_max_attempts_with_open_findings_publishes_instead_of_failing(tmp_path):
    adapter = NeverFailAdapter()
    adapter.max_author_attempts = 2
    runner = ScriptedReviewRunner(
        [
            ReviewOutcome(summary="s", findings=[finding("a")]),
            ReviewOutcome(summary="s", findings=[finding("a", finding_id="review-1-finding-1")]),
        ]
    )
    result = await run(adapter, runner, tmp_path)

    assert result.status is WorkflowStatus.COMPLETED
    assert adapter.quality == [("open_findings", ["review-1-finding-1"], 2)]


@pytest.mark.asyncio
async def test_clean_review_reports_passed(tmp_path):
    adapter = NeverFailAdapter()
    runner = ScriptedReviewRunner([ReviewOutcome(summary="clean", findings=[])])
    result = await run(adapter, runner, tmp_path)

    assert result.status is WorkflowStatus.COMPLETED
    assert adapter.quality == [("passed", [], 1)]


@pytest.mark.asyncio
async def test_final_validation_failure_restores_the_last_good_candidate(tmp_path):
    adapter = NeverFailAdapter(invalid_attempts={2})
    adapter.max_author_attempts = 2
    runner = ScriptedReviewRunner([ReviewOutcome(summary="s", findings=[finding("a")])])
    events = []
    result = await run(adapter, runner, tmp_path, events)

    assert result.status is WorkflowStatus.COMPLETED
    assert adapter.restored == [1]
    assert adapter.quality == [("open_findings", ["review-1-finding-1"], 1)]
    assert [request.node_id for request in runner.requests] == ["author", "reviewer", "author"]


@pytest.mark.asyncio
async def test_no_valid_attempt_still_fails(tmp_path):
    adapter = NeverFailAdapter(invalid_attempts={1, 2})
    adapter.max_author_attempts = 2
    runner = ScriptedReviewRunner([])
    result = await run(adapter, runner, tmp_path)

    assert result.status is WorkflowStatus.FAILED
    assert adapter.restored == []


@pytest.mark.asyncio
async def test_reviewer_contract_violation_is_retried_once_with_the_error(tmp_path):
    adapter = NeverFailAdapter()
    runner = ScriptedReviewRunner(
        [
            ReviewOutcome(summary="s", findings=[finding("a"), finding("a")]),
            ReviewOutcome(summary="clean", findings=[]),
        ]
    )
    result = await run(adapter, runner, tmp_path)

    assert result.status is WorkflowStatus.COMPLETED
    reviewer_prompts = [request.prompt for request in runner.requests if request.node_id == "reviewer"]
    assert len(reviewer_prompts) == 2
    assert "Your previous response was rejected" in reviewer_prompts[1]
    assert "duplicate finding identities" in reviewer_prompts[1]
    assert adapter.quality == [("passed", [], 1)]


@pytest.mark.asyncio
async def test_reviewer_contract_violation_twice_publishes_review_incomplete(tmp_path):
    adapter = NeverFailAdapter()
    duplicate = ReviewOutcome(summary="s", findings=[finding("a"), finding("a")])
    runner = ScriptedReviewRunner([duplicate, duplicate])
    result = await run(adapter, runner, tmp_path)

    assert result.status is WorkflowStatus.COMPLETED
    assert adapter.quality == [("review_incomplete", [], 1)]


@pytest.mark.asyncio
async def test_stuck_finding_leaves_the_author_feedback_and_ends_the_loop_with_open_findings(tmp_path):
    adapter = NeverFailAdapter()
    adapter.max_author_attempts = 5
    a, b, c = "review-1-finding-1", "review-1-finding-2", "review-2-finding-3"
    runner = ScriptedReviewRunner(
        [
            ReviewOutcome(summary="s", findings=[finding("a"), finding("b", slide=2)]),
            ReviewOutcome(
                summary="s",
                findings=[finding("a", finding_id=a), finding("b", finding_id=b, slide=2), finding("c", slide=3)],
            ),
            ReviewOutcome(
                summary="s",
                findings=[finding("a", finding_id=a), finding("b", finding_id=b, slide=2), finding("c", finding_id=c, slide=3)],
            ),
            # The reviewer is never shown the stuck findings; they must be carried over.
            ReviewOutcome(summary="s", findings=[finding("c", status="resolved", finding_id=c, slide=3)]),
        ]
    )
    events = []
    result = await run(adapter, runner, tmp_path, events)

    assert result.status is WorkflowStatus.COMPLETED
    assert adapter.feedbacks == [[a, b], [a, b, c], [c]]
    assert adapter.quality[0][0] == "open_findings"
    assert set(adapter.quality[0][1]) == {a, b, c}
    assert adapter.after_review_calls[-1][2] == {a, b}
    reviewer_events = [event for event in events if event["event_type"] == "node_completed" and event["node_id"] == "reviewer"]
    assert reviewer_events[2]["metadata"]["stuck_count"] == 2


@pytest.mark.asyncio
async def test_continuity_is_enforced_in_scoped_rounds(tmp_path):
    """A round-2 review that drops an earlier blocker is a contract violation."""

    adapter = NeverFailAdapter()
    runner = ScriptedReviewRunner(
        [
            ReviewOutcome(summary="s", findings=[finding("a")]),
            ReviewOutcome(summary="s", findings=[]),
            ReviewOutcome(summary="s", findings=[]),
        ]
    )
    result = await run(adapter, runner, tmp_path)

    assert result.status is WorkflowStatus.COMPLETED
    # Round 2 omitted the earlier blocker twice, so the review is incomplete.
    assert adapter.quality[-1][0] == "review_incomplete"


@pytest.mark.asyncio
async def test_dropped_out_of_scope_findings_are_counted_in_reviewer_metadata(tmp_path):
    adapter = NeverFailAdapter()
    adapter.dropped = 2
    runner = ScriptedReviewRunner(
        [
            ReviewOutcome(summary="s", findings=[finding("a")]),
            ReviewOutcome(summary="s", findings=[finding("a", status="resolved", finding_id="review-1-finding-1")]),
        ]
    )
    events = []
    result = await run(adapter, runner, tmp_path, events)

    assert result.status is WorkflowStatus.COMPLETED
    reviewer_events = [event for event in events if event["event_type"] == "node_completed" and event["node_id"] == "reviewer"]
    assert reviewer_events[1]["metadata"]["dropped_out_of_scope"] == 2


@pytest.mark.asyncio
async def test_reopened_locked_slide_does_not_cost_the_attempt_and_is_reported(tmp_path):
    adapter = NeverFailAdapter()
    adapter.reopened = [3, 5]
    runner = ScriptedReviewRunner(
        [
            ReviewOutcome(summary="s", findings=[finding("a")]),
            ReviewOutcome(summary="s", findings=[finding("a", status="resolved", finding_id="review-1-finding-1")]),
        ]
    )
    events = []
    result = await run(adapter, runner, tmp_path, events)

    assert result.status is WorkflowStatus.COMPLETED
    assert [request.node_id for request in runner.requests] == ["author", "reviewer", "author", "reviewer"]
    passed = [e for e in events if e["event_type"] == "node_completed" and e["node_id"] == "validator" and e["attempt"] == 2]
    assert passed[0]["metadata"]["reopened_slides"] == "3,5"
    assert passed[0]["metadata"]["reopened_count"] == 2


@pytest.mark.asyncio
async def test_correctable_validation_failure_reports_the_codes(tmp_path):
    class CodedAdapter(NeverFailAdapter):
        def validate_generated(self, value, workspace):
            self.attempt_seen.append(len(self.attempt_seen) + 1)
            if len(self.attempt_seen) == 1:
                raise DeterministicValidationError("bad", diagnostic_codes=("text_overflow", "citation_missing"))

    adapter = CodedAdapter()
    runner = ScriptedReviewRunner([ReviewOutcome(summary="clean", findings=[])])
    events = []
    result = await run(adapter, runner, tmp_path, events)

    assert result.status is WorkflowStatus.COMPLETED
    failed = [e for e in events if e["node_id"] == "validator" and "correctable" in (e.get("message") or "")]
    assert failed[0]["message"] == "Deterministic validation returned correctable findings: text_overflow, citation_missing."
    assert failed[0]["metadata"]["error_code"] == "text_overflow,citation_missing"


class CrashingRunner(ScriptedReviewRunner):
    def __init__(self, reviews, *, crash_author_attempt=None, crash_reviewer_attempt=None):
        super().__init__(reviews)
        self.crash_author_attempt = crash_author_attempt
        self.crash_reviewer_attempt = crash_reviewer_attempt

    async def run(self, request, *, progress_callback=None):
        if request.node_id == "author" and request.attempt == self.crash_author_attempt:
            self.requests.append(request)
            raise RuntimeError("author crashed")
        if request.node_id == "reviewer" and request.attempt == self.crash_reviewer_attempt:
            self.requests.append(request)
            raise RuntimeError("reviewer crashed")
        return await super().run(request, progress_callback=progress_callback)


@pytest.mark.asyncio
async def test_author_crash_after_a_validated_attempt_restores_it(tmp_path):
    adapter = NeverFailAdapter()
    runner = CrashingRunner([ReviewOutcome(summary="s", findings=[finding("a")])], crash_author_attempt=2)
    result = await run(adapter, runner, tmp_path)

    assert result.status is WorkflowStatus.COMPLETED
    assert adapter.restored == [1]
    assert adapter.quality == [("open_findings", ["review-1-finding-1"], 1)]


@pytest.mark.asyncio
async def test_reviewer_crash_publishes_the_validated_candidate_as_review_incomplete(tmp_path):
    adapter = NeverFailAdapter()
    runner = CrashingRunner([ReviewOutcome(summary="s", findings=[finding("a")])], crash_reviewer_attempt=2)
    result = await run(adapter, runner, tmp_path)

    assert result.status is WorkflowStatus.COMPLETED
    assert adapter.restored == []
    assert adapter.quality == [("review_incomplete", [], 2)]


@pytest.mark.asyncio
async def test_author_crash_with_nothing_validated_still_fails(tmp_path):
    adapter = NeverFailAdapter()
    runner = CrashingRunner([], crash_author_attempt=1)
    result = await run(adapter, runner, tmp_path)

    assert result.status is WorkflowStatus.FAILED
    assert adapter.quality == []
