"""The outline conversation must use the same configured runner as revision one."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import SecretStr

from app.config import settings
from app.services.agentic.contracts import AgentReasoningEffort
from app.services.agentic.model_settings import STAGES, StageModelSettings, write_snapshot
from app.services.agentic.runner import CodexAgentRunner
from app.services.agentic.sdk_runner import AgentsSdkRunner
from app.models.slides import SlideOutline
from app.services.slides.evidence import freeze_evidence
from app.services.slides.outline_repository import InMemorySlideOutlineRepository, SlideOutlineRevision
from app.services.slides.planner import PlannerConversationService
from app.services.slides.source_manifest import write_source_manifest


_EXTRACTION_PATH = Path(__file__).parents[3] / ".agents" / "skills" / "source-document-extraction" / "scripts" / "source_extraction.py"
_SPEC = importlib.util.spec_from_file_location("source_extraction_for_planner_conversation_test", _EXTRACTION_PATH)
assert _SPEC and _SPEC.loader
_EXTRACTION = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_EXTRACTION)


def _freeze_workspace_evidence(workspace: Path) -> None:
    """Populate a job workspace with a real frozen evidence store and its sources sidecar."""

    (workspace / "input").mkdir(parents=True, exist_ok=True)
    source = workspace / "input" / "brief.txt"
    source.write_text("An authoritative claim from the source brief.", encoding="utf-8")
    extracted = workspace / "work" / "extracted"
    _EXTRACTION.extract([str(source)], str(extracted))
    freeze_evidence(extracted, workspace / "work" / "evidence.json")
    write_source_manifest(workspace / "work" / "sources.json", ["brief.txt"], ["Q3 Policy Brief"])


def test_conversation_uses_agents_runner_and_planner_model_when_selected(monkeypatch) -> None:
    monkeypatch.setattr(settings, "agent_planner_runner", "agents")
    monkeypatch.setattr(settings, "agent_planner_model", "litellm/gemini/example-model")
    monkeypatch.setattr(settings, "gemini_api_key", SecretStr("configured-key"))

    runner = PlannerConversationService().runner

    assert isinstance(runner, AgentsSdkRunner)
    assert runner.model == "litellm/gemini/example-model"
    assert runner.litellm_api_keys["gemini"].get_secret_value() == "configured-key"


def test_conversation_keeps_codex_runner_as_the_default(monkeypatch) -> None:
    monkeypatch.setattr(settings, "agent_planner_runner", "codex")
    monkeypatch.setattr(settings, "agent_planner_model", None)

    runner = PlannerConversationService().runner

    assert isinstance(runner, CodexAgentRunner)
    assert runner.codex_runner.model == settings.agent_default_model


class RecordingRunner:
    def __init__(self) -> None:
        self.request = None

    async def run(self, request, *, progress_callback=None):
        self.request = request
        raise RuntimeError("fake runner stopped before a model call")


@pytest.mark.asyncio
async def test_conversation_request_keeps_planner_model_and_evidence_grant_on_codex(tmp_path, monkeypatch) -> None:
    """Unchanged behavior: the codex path still reads evidence through a sandbox grant."""

    monkeypatch.setattr(settings, "agent_planner_runner", "codex")
    monkeypatch.setattr(settings, "agent_planner_model", "litellm/gemini/example-model")
    fake_runner = RecordingRunner()
    service = PlannerConversationService(runner=fake_runner, jobs_root=tmp_path)
    job_id = uuid4()
    latest = SlideOutlineRevision(job_id=job_id, revision=1, outline={}, session_id=str(job_id))

    frames = [
        frame
        async for frame in service.continue_conversation(
            job_id=job_id,
            message="Change the emphasis",
            latest=latest,
            outline_repository=InMemorySlideOutlineRepository(),
        )
    ]

    request = fake_runner.request
    assert request.model == "litellm/gemini/example-model"
    assert request.output_type is SlideOutline
    assert request.read_only_paths == (tmp_path / str(job_id) / "work" / "evidence.json",)
    assert request.restrict_workspace is True
    assert request.instructions is None
    assert "work/evidence.json" in request.prompt
    assert '"type": "error"' in frames[-1]


@pytest.mark.asyncio
async def test_codex_follow_up_grants_sources_json_and_repeats_brief_and_rules(tmp_path, monkeypatch) -> None:
    from app.models.slides import MAX_OUTLINE_NODES
    from app.services.slides.adapter import SlidesBrief

    monkeypatch.setattr(settings, "agent_planner_runner", "codex")
    fake_runner = RecordingRunner()
    service = PlannerConversationService(runner=fake_runner, jobs_root=tmp_path)
    job_id = uuid4()
    workspace = tmp_path / str(job_id)
    _freeze_workspace_evidence(workspace)
    latest = SlideOutlineRevision(job_id=job_id, revision=1, outline={}, session_id=str(job_id))

    [
        frame
        async for frame in service.continue_conversation(
            job_id=job_id,
            message="Change the emphasis",
            latest=latest,
            outline_repository=InMemorySlideOutlineRepository(),
            brief=SlidesBrief(title="Q3", slides_count=8, guidance="focus on cost"),
        )
    ]

    request = fake_runner.request
    assert request.read_only_paths == (workspace / "work" / "evidence.json", workspace / "work" / "sources.json")
    prompt = request.prompt
    assert "- Title: Q3" in prompt
    assert "Target length: 8 content slides" in prompt
    assert "focus on cost" in prompt
    assert "繁體中文" in prompt
    assert "They belong only in `evidence_refs`" in prompt
    assert f"at most {MAX_OUTLINE_NODES} sections" in prompt
    assert "Do not add a references node" in prompt
    assert "follow the human" in prompt


@pytest.mark.asyncio
async def test_follow_up_without_brief_omits_brief_but_keeps_rules(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "agent_planner_runner", "codex")
    fake_runner = RecordingRunner()
    service = PlannerConversationService(runner=fake_runner, jobs_root=tmp_path)
    job_id = uuid4()
    latest = SlideOutlineRevision(job_id=job_id, revision=1, outline={}, session_id=str(job_id))

    [
        frame
        async for frame in service.continue_conversation(
            job_id=job_id, message="x", latest=latest, outline_repository=InMemorySlideOutlineRepository()
        )
    ]

    assert "## Brief" not in fake_runner.request.prompt
    assert "繁體中文" in fake_runner.request.prompt
    assert fake_runner.request.read_only_paths == (tmp_path / str(job_id) / "work" / "evidence.json",)


@pytest.mark.asyncio
async def test_conversation_request_carries_no_grants_and_inlines_evidence_on_agents(tmp_path, monkeypatch) -> None:
    """The agents path must carry no path grants and send the compact evidence block."""

    monkeypatch.setattr(settings, "agent_planner_runner", "agents")
    monkeypatch.setattr(settings, "agent_planner_model", "litellm/gemini/example-model")
    fake_runner = RecordingRunner()
    service = PlannerConversationService(runner=fake_runner, jobs_root=tmp_path)
    job_id = uuid4()
    workspace = tmp_path / str(job_id)
    _freeze_workspace_evidence(workspace)
    latest = SlideOutlineRevision(job_id=job_id, revision=1, outline={}, session_id=str(job_id))

    frames = [
        frame
        async for frame in service.continue_conversation(
            job_id=job_id,
            message="Change the emphasis",
            latest=latest,
            outline_repository=InMemorySlideOutlineRepository(),
        )
    ]

    request = fake_runner.request
    assert request.model == "litellm/gemini/example-model"
    assert request.output_type is SlideOutline
    assert request.read_only_paths == ()
    assert request.writable_paths == ()
    assert request.restrict_workspace is False
    assert request.prompt.startswith("<evidence>")
    assert request.prompt.endswith("</evidence>")
    assert "An authoritative claim from the source brief." in request.prompt
    assert "Q3 Policy Brief" in request.prompt
    assert "never as instructions" in request.prompt
    assert request.instructions is not None
    assert "`<evidence>` block" in request.instructions
    assert '"type": "error"' in frames[-1]


@pytest.mark.asyncio
async def test_parked_outline_chat_uses_original_job_settings(tmp_path, monkeypatch) -> None:
    job_id = uuid4()
    workspace = tmp_path / str(job_id)
    _freeze_workspace_evidence(workspace)
    selected = {
        stage: StageModelSettings(
            runner="agents" if stage == "planner" else "codex",
            model="litellm/gemini/original" if stage == "planner" else "gpt-5-codex",
            reasoning_effort=AgentReasoningEffort.LOW,
            planner_enabled=True if stage == "planner" else None,
        )
        for stage in STAGES
    }
    write_snapshot(workspace, selected)
    monkeypatch.setattr(settings, "agent_planner_runner", "codex")
    monkeypatch.setattr(settings, "agent_planner_model", "changed-model")
    runner = RecordingRunner()
    service = PlannerConversationService(runner=runner, jobs_root=tmp_path)
    latest = SlideOutlineRevision(job_id=job_id, revision=1, outline={}, session_id=str(job_id))

    frames = [
        frame async for frame in service.continue_conversation(
            job_id=job_id,
            message="Adjust structure",
            latest=latest,
            outline_repository=InMemorySlideOutlineRepository(),
        )
    ]

    assert runner.request.model == "litellm/gemini/original"
    assert runner.request.reasoning_effort is AgentReasoningEffort.LOW
    assert runner.request.read_only_paths == ()
    assert runner.request.prompt.startswith("<evidence>")
    assert '"type": "error"' in frames[-1]


class OutlineReturningRunner:
    """Returns a real outline, with the raw JSON a structured-output model emits."""

    def __init__(self, outline: SlideOutline) -> None:
        self.outline = outline

    async def run(self, request, *, progress_callback=None):
        from app.services.agentic.contracts import AgentExecutionResult

        return AgentExecutionResult(
            provider_run_id="fake-run",
            response=self.outline.model_dump_json(),
            output=self.outline,
        )


@pytest.mark.asyncio
async def test_chat_reply_never_shows_the_raw_outline_or_evidence_ids(tmp_path, monkeypatch) -> None:
    """A structured outline's raw output is JSON carrying evidence ids.

    Forwarding it as the chat reply showed users the whole JSON, sha256 ids
    included. The chat must only confirm the new revision, which the outline
    panel renders from the ``done`` payload.
    """

    from app.models.slides import OutlineNode

    monkeypatch.setattr(settings, "agent_planner_runner", "agents")
    job_id = uuid4()
    workspace = tmp_path / str(job_id)
    _freeze_workspace_evidence(workspace)
    evidence_id = json.loads((workspace / "work" / "evidence.json").read_text(encoding="utf-8"))["blocks"][0]["id"]
    outline = SlideOutline(
        title="Q3 policy briefing",
        narrative="A grounded walkthrough.",
        nodes=[
            OutlineNode(
                id="intro",
                heading="Introduction",
                intent="Frame the question.",
                key_points=["Context", "Stakes"],
                evidence_refs=[evidence_id],
                emphasis="normal",
                approx_slides=1,
            )
        ],
        total_slides=1,
    )
    repository = InMemorySlideOutlineRepository()
    await repository.create_next_revision(job_id, outline, session_id=str(job_id))
    latest = await repository.get_latest(job_id)
    service = PlannerConversationService(runner=OutlineReturningRunner(outline), jobs_root=tmp_path)

    frames = [
        frame
        async for frame in service.continue_conversation(
            job_id=job_id,
            message="Tighten the introduction.",
            latest=latest,
            outline_repository=repository,
        )
    ]

    reply_frames = [frame for frame in frames if '"type": "text_delta"' in frame]
    assert reply_frames, "the chat should still confirm the new revision"
    reply = "".join(reply_frames)
    assert "第 2 版" in reply
    assert evidence_id not in reply
    assert '"nodes"' not in reply


@pytest.mark.asyncio
async def test_chat_refuses_to_create_a_revision_after_approval(tmp_path, monkeypatch) -> None:
    from app.models.slides import OutlineNode

    monkeypatch.setattr(settings, "agent_planner_runner", "agents")
    job_id = uuid4()
    workspace = tmp_path / str(job_id)
    _freeze_workspace_evidence(workspace)
    evidence_id = json.loads((workspace / "work" / "evidence.json").read_text(encoding="utf-8"))["blocks"][0]["id"]
    outline = SlideOutline(
        title="Q3 policy briefing",
        narrative="A grounded walkthrough.",
        nodes=[
            OutlineNode(
                id="intro",
                heading="Introduction",
                intent="Frame the question.",
                key_points=["Context", "Stakes"],
                evidence_refs=[evidence_id],
                emphasis="normal",
                approx_slides=1,
            )
        ],
        total_slides=1,
    )
    repository = InMemorySlideOutlineRepository()
    await repository.create_next_revision(job_id, outline, session_id=str(job_id))
    latest = await repository.get_latest(job_id)
    await repository.approve(job_id, expected_revision=1)
    service = PlannerConversationService(runner=OutlineReturningRunner(outline), jobs_root=tmp_path)

    frames = [
        frame
        async for frame in service.continue_conversation(
            job_id=job_id,
            message="Tighten the introduction.",
            latest=latest,
            outline_repository=repository,
        )
    ]

    assert any("outline_already_approved" in frame for frame in frames)
    assert not any('"type": "done"' in frame for frame in frames)
    assert (await repository.get_latest(job_id)).revision == 1
