"""Large-source planning: evidence index plus lookup tools (docs/12_8_large_source_planner_plan.md)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from uuid import uuid4

import pytest
from agents.tool_context import ToolContext

from app.models.slides import OutlineNode, SlideOutline, SlidesTaskPayload
from app.services.agentic.contracts import AgentExecutionResult
from app.services.slides.adapter import SlidesWorkflowAdapter
from app.services.slides.contracts import JobError
from app.services.slides.evidence import (
    EvidenceError,
    build_planner_evidence,
    build_planner_evidence_block,
    freeze_evidence,
)
from app.services.slides.source_manifest import write_source_manifest

_EXTRACTION_PATH = Path(__file__).parents[3] / ".agents" / "skills" / "source-document-extraction" / "scripts" / "source_extraction.py"
_SPEC = importlib.util.spec_from_file_location("source_extraction_for_lookup_test", _EXTRACTION_PATH)
assert _SPEC and _SPEC.loader
_EXTRACTION = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_EXTRACTION)

_FILLER = "補充說明" * 120
_TEXTS = {
    "a.txt": f"健康存摺 使用人數 突破 百萬 {_FILLER}\n\n健康存摺 與 雲端藥歷 整合 {_FILLER}",
    "b.txt": f"醫療 費用 點值 調整 {_FILLER}",
}


def _freeze(workspace: Path) -> list[dict]:
    workspace.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, text in _TEXTS.items():
        (workspace / name).write_text(text, encoding="utf-8")
        paths.append(str(workspace / name))
    extracted = workspace / "work" / "extracted"
    _EXTRACTION.extract(paths, str(extracted))
    freeze_evidence(extracted, workspace / "work" / "evidence.json")
    write_source_manifest(workspace / "work" / "sources.json", list(_TEXTS), ["Source A", "Source B"])
    return json.loads((workspace / "work" / "evidence.json").read_text(encoding="utf-8"))["blocks"]


def _tool(evidence, name):
    return next(tool for tool in evidence.tools if tool.name == name)


def _tool_context(name: str, arguments: dict) -> ToolContext:
    return ToolContext(context=None, tool_name=name, tool_call_id=f"call-{name}", tool_arguments=json.dumps(arguments))


async def _call(tool, **arguments) -> str:
    return await tool.on_invoke_tool(_tool_context(tool.name, arguments), json.dumps(arguments))


def _outline(*refs: str) -> SlideOutline:
    return SlideOutline(
        title="T",
        narrative="N",
        nodes=[
            OutlineNode(
                id="n1", heading="H", intent="I", key_points=["a", "b"],
                evidence_refs=list(refs), emphasis="normal", approx_slides=1,
            )
        ],
        total_slides=1,
    )


def test_under_the_limit_is_inline_identical_to_the_legacy_block_and_has_no_tools(tmp_path):
    _freeze(tmp_path)

    evidence = build_planner_evidence(tmp_path, max_chars=10_000)

    assert evidence.mode == "inline"
    assert evidence.tools == ()
    assert evidence.instructions_addendum == ""
    assert evidence.prompt_block == build_planner_evidence_block(tmp_path, max_chars=10_000)


def test_over_the_limit_is_lookup_with_an_index_of_every_block_and_two_tools(tmp_path):
    blocks = _freeze(tmp_path)
    total = sum(len(block["text"]) for block in blocks)

    evidence = build_planner_evidence(tmp_path, max_chars=total - 1)

    assert evidence.mode == "lookup"
    assert evidence.prompt_block.startswith("<evidence_index>")
    assert all(block["id"] in evidence.prompt_block for block in blocks)
    assert "[來源: Source A]" in evidence.prompt_block
    assert sorted(tool.name for tool in evidence.tools) == ["read_evidence", "search_evidence"]
    assert "read_evidence" in evidence.instructions_addendum


def test_an_index_over_the_cap_still_raises(tmp_path):
    _freeze(tmp_path)

    with pytest.raises(EvidenceError, match="evidence index"):
        build_planner_evidence(tmp_path, max_chars=300)


@pytest.mark.asyncio
async def test_search_ranks_by_term_hits_and_returns_ids(tmp_path):
    blocks = _freeze(tmp_path)
    evidence = build_planner_evidence(tmp_path, max_chars=sum(len(b["text"]) for b in blocks) - 1)

    result = await _call(_tool(evidence, "search_evidence"), query="健康存摺 雲端藥歷")

    lines = result.splitlines()[1:]
    assert len(lines) == 2
    assert "雲端藥歷" in lines[0]  # two terms beat one
    assert "點值" not in result
    assert "沒有找到" in await _call(_tool(evidence, "search_evidence"), query="不存在")


@pytest.mark.asyncio
async def test_read_returns_full_text_records_read_ids_and_reports_unknown_ids(tmp_path):
    blocks = _freeze(tmp_path)
    evidence = build_planner_evidence(tmp_path, max_chars=sum(len(b["text"]) for b in blocks) - 1)
    target = blocks[-1]

    result = await _call(_tool(evidence, "read_evidence"), ids=[target["id"], "sha256:missing"])

    assert target["text"] in result
    assert "找不到證據區塊 id=sha256:missing" in result
    assert evidence.read_ids == {target["id"]}


@pytest.mark.asyncio
async def test_post_planning_rejects_unread_citations_only_in_lookup_mode(tmp_path, monkeypatch):
    blocks = _freeze(tmp_path)
    from app.config import settings

    adapter = SlidesWorkflowAdapter()
    value = SlidesTaskPayload(job_id=uuid4(), title="T", document_ids=[uuid4()], slides_count=8, guidance="g")
    monkeypatch.setattr(settings, "agent_planner_max_evidence_chars", sum(len(b["text"]) for b in blocks) - 1)
    evidence = await adapter.build_planning_evidence(value, tmp_path)
    assert evidence.mode == "lookup"

    result = AgentExecutionResult(provider_run_id="r", output=_outline(blocks[0]["id"]))
    with pytest.raises(JobError, match="never read"):
        await adapter.post_planning(value, result, tmp_path)

    # Inline mode never tracks reads, so the same outline is not rejected for that reason.
    monkeypatch.setattr(settings, "agent_planner_max_evidence_chars", 10_000)
    inline = await adapter.build_planning_evidence(value, tmp_path)
    assert inline.mode == "inline"
    assert adapter._planner_evidence[value.job_id].mode == "inline"


class _OutlineRunner:
    def __init__(self, outline, read_first=None):
        self.outline, self.read_first, self.request = outline, read_first, None

    async def run(self, request, *, progress_callback=None):
        self.request = request
        if self.read_first is not None:
            read = next(tool for tool in request.tools if tool.name == "read_evidence")
            await _call(read, ids=[self.read_first])
        return AgentExecutionResult(provider_run_id="r", response="", output=self.outline)


@pytest.mark.asyncio
@pytest.mark.parametrize("read_cited", [False, True])
async def test_revision_chat_uses_lookup_mode_and_enforces_read_before_cite(tmp_path, monkeypatch, read_cited):
    from app.config import settings
    from app.services.slides.outline_repository import InMemorySlideOutlineRepository, SlideOutlineRevision
    from app.services.slides.planner import PlannerConversationService

    job_id = uuid4()
    blocks = _freeze(tmp_path / str(job_id))
    monkeypatch.setattr(settings, "agent_planner_runner", "agents")
    monkeypatch.setattr(settings, "agent_planner_max_evidence_chars", sum(len(b["text"]) for b in blocks) - 1)
    cited = blocks[0]["id"]
    runner = _OutlineRunner(_outline(cited), read_first=cited if read_cited else None)
    service = PlannerConversationService(runner=runner, jobs_root=tmp_path)
    latest = SlideOutlineRevision(job_id=job_id, revision=1, outline={}, session_id=str(job_id))

    frames = [
        frame
        async for frame in service.continue_conversation(
            job_id=job_id, message="更新", latest=latest, outline_repository=InMemorySlideOutlineRepository()
        )
    ]

    assert runner.request.prompt.startswith("<evidence_index>")
    assert "planner_evidence_unavailable" not in "".join(frames)
    if read_cited:
        assert '"type": "done"' in frames[-1]
    else:
        assert "planner_invalid_evidence" in frames[-1]
