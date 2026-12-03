from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from agents import Usage
from agents.tool_context import ToolContext
from sqlmodel import Session, SQLModel, create_engine, select
from sqlmodel.pool import StaticPool

from app.models.chat import (
    ChatAttachmentKind,
    ChatAttachmentStatus,
    ChatAttachmentView,
    ChatMessage,
    ChatMessageRole,
    ChatQaWorkspace,
    ChatSession,
    utcnow,
)
from app.services.chat.attachments import ChatAttachmentStorage
from app.services.chat.engine import (
    BASE_INSTRUCTIONS,
    TURN_CONTEXT_OPEN,
    AgentsSdkChatEngine,
)
from app.services.chat.repository import InMemoryChatRepository, SQLModelChatRepository
from app.services.chat.skills import legislative_qa as qa
from app.services.documents.repository import InMemoryDocumentRepository


def _attachment(name: str, *, source: str = "knowledge_base", status: str = "ready") -> ChatAttachmentView:
    return ChatAttachmentView(
        id=uuid4(), session_id=uuid4(), display_name=name, mime_type="text/plain",
        kind=ChatAttachmentKind.DOCUMENT.value, size_bytes=1, storage_key="x", status=status,
        error=None, text_chars=10, created_at=utcnow(), source=source,
    )


def _ctx(name: str, arguments: dict) -> ToolContext:
    return ToolContext(
        context=None, tool_name=name, tool_call_id=f"call-{name}", tool_arguments=json.dumps(arguments),
    )


class Harness:
    def __init__(self, attachments=(), hits=(), hits_by_query=None):
        self.hits_by_query = hits_by_query
        self.repository = InMemoryChatRepository()
        self.session_id = uuid4()
        self.attachments = list(attachments)
        self.cards: list[tuple[str, dict]] = []
        self.labels: dict[str, str] = {}
        self.queries: list[str] = []
        self.hits = list(hits)

        async def search(query, max_results):
            self.queries.append(query)
            if self.hits_by_query is not None:
                return self.hits_by_query.get(query, [])
            return self.hits

        self.revisions: list[tuple] = []
        self.revise_error: Exception | None = None

        async def revise(*args):
            if self.revise_error is not None:
                raise self.revise_error
            self.revisions.append(args)

        runtime = qa.SkillRuntime(skill=qa.SKILL_ID, session_id=self.session_id, repository=self.repository, revise=revise)
        self.finalizers: list = []
        tools = qa.build_tools(
            runtime, self.attachments, search, lambda kind, data: self.cards.append((kind, data)), self.labels,
            self.finalizers,
        )
        self.tools = {tool.name: tool for tool in tools}

    async def call(self, name: str, arguments: dict) -> str:
        return await self.tools[name].on_invoke_tool(_ctx(name, arguments), json.dumps(arguments))

    async def workspace(self) -> ChatQaWorkspace:
        return await self.repository.get_qa_workspace(self.session_id)


QUESTIONS = {"questions": [{"text": "113年醫療給付改善方案成效？", "note": ""}, {"text": "藥價調整進度？", "note": "含爭議"}]}


async def _confirmed(harness: Harness, *, docs=True) -> None:
    await harness.call("set_questions", QUESTIONS)
    workspace = await harness.workspace()
    workspace.questions_confirmed = True
    if docs:
        qa.confirm_documents(workspace, harness.attachments, [a.id for a in harness.attachments])
    await harness.repository.save_qa_workspace(workspace)


@pytest.mark.asyncio
async def test_set_questions_records_numbers_emits_a_card_and_awaits_confirmation():
    harness = Harness()
    result = await harness.call("set_questions", QUESTIONS)

    workspace = await harness.workspace()
    assert [(q["no"], q["note"]) for q in workspace.questions] == [(1, ""), (2, "含爭議")]
    assert workspace.questions_confirmed is False and workspace.stage == "questions"
    assert harness.cards == [("questions", {"items": workspace.questions, "confirmed": False})]
    assert "2 題" in result and str(harness.session_id) not in result


@pytest.mark.asyncio
async def test_set_questions_rejects_blank_text():
    harness = Harness()
    result = await harness.call("set_questions", {"questions": [{"text": "  ", "note": ""}]})
    assert "不可空白" in result and harness.cards == [] and await harness.workspace() is None


@pytest.mark.asyncio
async def test_suggest_documents_needs_confirmed_questions_and_never_attaches():
    kb = _attachment("已附加文件")
    new_id = uuid4()
    hits = [
        {"document_id": new_id, "name": "新文件", "snippet": "內容" * 200},
        {"document_id": kb.id, "name": "已附加文件", "snippet": "x"},
        {"document_id": new_id, "name": "新文件", "snippet": "重複"},
    ]
    harness = Harness([kb], hits)
    await harness.call("set_questions", QUESTIONS)
    assert "還沒有被使用者確認" in await harness.call("suggest_documents", {"question_nos": []})
    assert harness.queries == []

    workspace = await harness.workspace()
    workspace.questions_confirmed = True
    await harness.repository.save_qa_workspace(workspace)
    harness.cards.clear()
    result = await harness.call("suggest_documents", {"question_nos": [2]})
    assert harness.cards == []
    for finalize in harness.finalizers:
        finalize()

    assert harness.queries == ["藥價調整進度？"]
    kind, data = harness.cards[0]
    assert kind == "documents"
    candidates = data["items"][0]["candidates"]
    assert [(c["name"], c["attached"]) for c in candidates] == [("新文件", False), ("已附加文件", True)]
    assert candidates[0]["id"] == str(new_id) and len(candidates[0]["snippet"]) == 200
    assert str(new_id) not in result and "【新文件】" in result and "D1" in result
    assert "reason" not in candidates[0]
    for finalize in harness.finalizers:
        finalize()
    assert len(harness.cards) == 1
    assert harness.repository.document_links == {}


@pytest.mark.asyncio
async def test_describe_documents_attaches_reasons_and_emits_one_card():
    new_id = uuid4()
    harness = Harness(hits=[{"document_id": new_id, "name": "新文件", "snippet": "970,172,731"}])
    await _confirmed(harness, docs=False)
    harness.cards.clear()
    suggested = await harness.call("suggest_documents", {"question_nos": []})
    assert str(new_id) not in suggested and "D1【新文件】970,172,731" in suggested and harness.cards == []
    result = await harness.call("describe_documents", {"items": [
        {"ref": "d1", "reason": "  " + "點值表" * 30}, {"ref": "D9", "reason": "不存在"},
    ]})
    assert str(new_id) not in result
    assert len(harness.cards) == 1 and harness.cards[0][0] == "documents"
    for item in harness.cards[0][1]["items"]:
        assert item["candidates"][0]["reason"] == ("點值表" * 30)[:60]
    for finalize in harness.finalizers:
        finalize()
    assert len(harness.cards) == 1


@pytest.mark.asyncio
async def test_pending_documents_card_is_emitted_once_without_reasons_at_end_of_run():
    harness = Harness(hits=[{"document_id": uuid4(), "name": "新文件", "snippet": "內容"}])
    await _confirmed(harness, docs=False)
    harness.cards.clear()
    await harness.call("suggest_documents", {"question_nos": [1]})
    await harness.call("suggest_documents", {"question_nos": [2]})  # earlier pending card goes out first
    assert len(harness.cards) == 1
    for finalize in harness.finalizers:
        finalize()
        finalize()
    assert len(harness.cards) == 2
    assert all("reason" not in c for _, d in harness.cards for i in d["items"] for c in i["candidates"])


def test_clean_snippet_strips_contact_details():
    text = "請洽承辦人：王小明 電話：02-2706-5866分機123 手機 0912-345-678 其餘內容 (02)2321 4567 照舊"
    cleaned = qa.clean_snippet(text)
    assert "承辦" not in cleaned and "電話" not in cleaned and "手機" not in cleaned
    assert "5866" not in cleaned and "345" not in cleaned and "4567" not in cleaned
    assert "其餘內容" in cleaned and "照舊" in cleaned
    assert qa.clean_snippet("113年預算 100 億元，點值 0.95") == "113年預算 100 億元，點值 0.95"
    assert len(qa.clean_snippet("字" * 500)) == 200


def test_merge_hits_ranks_by_best_score_then_count_and_caps():
    hit = lambda doc, score=None: {"document_id": doc, "name": str(doc), "snippet": f"s{doc}{score}", "score": score}
    merged = qa.merge_hits([[hit("a", 0.5), hit("b", 0.9)], [hit("a", 0.5), hit("c", 0.5)], [hit("a", 0.7)]], cap=3)
    assert [h["document_id"] for h in merged] == ["b", "a", "c"]
    # best-scoring passage is the one shown for a document
    assert [h["snippet"] for h in merged if h["document_id"] == "a"] == ["sa0.7"]
    assert [h["document_id"] for h in qa.merge_hits([[hit("a", 0.5), hit("b", 0.9)]], cap=1)] == ["b"]


@pytest.mark.asyncio
async def test_suggest_documents_runs_every_query_merges_and_caps():
    docs = [uuid4() for _ in range(8)]
    hit = lambda i, score: {"document_id": docs[i], "name": f"文件{i}", "snippet": "內容 電話：02-1234-5678", "score": score}
    harness = Harness(hits_by_query={
        "q1": [hit(0, 0.9), hit(1, 0.8), hit(2, 0.7), hit(3, 0.6)],
        "q2": [hit(1, 0.85), hit(4, 0.5), hit(5, 0.4), hit(6, 0.3), hit(7, 0.2)],
    })
    await harness.call("set_questions", QUESTIONS)
    workspace = await harness.workspace()
    workspace.questions_confirmed = True
    await harness.repository.save_qa_workspace(workspace)
    harness.cards.clear()
    await harness.call("suggest_documents", {
        "question_nos": [2], "queries": [{"question_no": 2, "queries": ["q1", " q2 ", "q1", ""]}],
    })
    for finalize in harness.finalizers:
        finalize()
    assert sorted(harness.queries) == ["q1", "q2"]
    candidates = harness.cards[0][1]["items"][0]["candidates"]
    assert [c["name"] for c in candidates] == ["文件0", "文件1", "文件2", "文件3", "文件4", "文件5"]
    assert "5678" not in candidates[0]["snippet"]


@pytest.mark.asyncio
async def test_suggest_documents_falls_back_to_question_text_without_queries():
    harness = Harness(hits_by_query={})
    await harness.call("set_questions", QUESTIONS)
    workspace = await harness.workspace()
    workspace.questions_confirmed = True
    await harness.repository.save_qa_workspace(workspace)
    await harness.call("suggest_documents", {"question_nos": [2], "queries": [{"question_no": 2, "queries": ["  "]}]})
    assert harness.queries == ["藥價調整進度？"]


@pytest.mark.asyncio
async def test_record_evidence_requires_attached_sources_and_is_all_or_nothing():
    attached = _attachment("衛福部年報")
    harness = Harness([attached])
    await _confirmed(harness)
    good = {"field": "figures", "text": "113年預算 100 億元", "source_name": "衛福部年報", "quote": "預算為100億元"}
    bad = {"field": "aim", "text": "目的", "source_name": "網路新聞", "quote": "原文"}

    rejected = await harness.call("record_evidence", {"question_no": 1, "items": [good, bad]})
    assert "網路新聞" in rejected and "整批未記錄" in rejected
    assert (await harness.workspace()).evidence == {} and harness.cards[-1][0] == "questions"

    accepted = await harness.call("record_evidence", {"question_no": 1, "items": [good]})
    workspace = await harness.workspace()
    entry = workspace.evidence["1"]
    assert entry["figures"] == [{
        "text": "113年預算 100 億元", "source": {"id": str(attached.id), "name": "衛福部年報"}, "quote": "預算為100億元",
    }]
    assert entry["aim"] == [] and str(attached.id) not in accepted
    kind, data = harness.cards[-1]
    assert kind == "evidence" and data["question_no"] == 1 and data["evidence"] == entry

    # Re-recording a field replaces it and keeps the other fields.
    status = {"field": "status", "text": "已完成", "source_name": "衛福部年報", "quote": "已完成"}
    await harness.call("record_evidence", {"question_no": 1, "items": [status]})
    entry = (await harness.workspace()).evidence["1"]
    assert entry["figures"] and entry["status"][0]["text"] == "已完成"

    assert "沒有第 9 題" in await harness.call("record_evidence", {"question_no": 9, "items": [good]})


@pytest.mark.asyncio
async def test_record_evidence_only_cites_confirmed_documents_and_rejects_empty_quotes():
    one, two = _attachment("文件甲"), _attachment("文件乙")
    harness = Harness([one, two])
    await _confirmed(harness, docs=False)
    workspace = await harness.workspace()
    qa.confirm_documents(workspace, harness.attachments, [one.id])
    await harness.repository.save_qa_workspace(workspace)

    item = {"field": "aim", "text": "目的", "source_name": "文件乙", "quote": "原文"}
    assert "不是這個對話中可用的資料" in await harness.call("record_evidence", {"question_no": 1, "items": [item]})
    blank = {**item, "source_name": "文件甲", "quote": " "}
    assert "出處原文" in await harness.call("record_evidence", {"question_no": 1, "items": [blank]})


@pytest.mark.asyncio
async def test_propose_outline_defaults_dispute_rule_and_moves_the_stage():
    harness = Harness([_attachment("文件甲")])
    await _confirmed(harness)
    await harness.call("propose_outline", {"question_no": 1, "short": ["重點一"], "detail": [], "dispute_requested": False})

    workspace = await harness.workspace()
    assert [s["title"] for s in workspace.outline["1"]["detail"]] == ["背景說明", "目前辦理情形", "未來工作重點"]
    assert workspace.outline["1"]["confirmed"] is False and workspace.stage == "outline"
    kind, data = harness.cards[-1]
    assert kind == "outline" and data["outline"] == workspace.outline["1"]
    assert workspace.outline["1"]["notes"] == []

    await harness.call("propose_outline", {
        "question_no": 1, "short": ["重點一"], "detail": [], "dispute_requested": False, "notes": [" 請補全年資料 ", " "],
    })
    assert (await harness.workspace()).outline["1"]["notes"] == ["請補全年資料"]
    assert "備註" in qa.render_context(await harness.workspace())

    sneaky = {"question_no": 2, "short": ["a"], "detail": [{"title": "爭議點", "points": []}], "dispute_requested": False}
    assert "爭議點" in await harness.call("propose_outline", sneaky)
    await harness.call("propose_outline", {"question_no": 2, "short": ["a"], "detail": [], "dispute_requested": True})
    assert (await harness.workspace()).outline["2"]["detail"][-1]["title"] == "爭議點"
    assert "簡答至少" in await harness.call(
        "propose_outline", {"question_no": 1, "short": [" "], "detail": [], "dispute_requested": False},
    )


def test_stage_is_derived_and_editing_questions_invalidates_dependents():
    attached = _attachment("文件甲")
    workspace = qa.new_workspace(uuid4())
    assert qa.recompute_stage(workspace) == "questions"
    qa.apply_questions(
        workspace, [qa.QuestionEdit(text="甲"), qa.QuestionEdit(text="乙")], confirmed=True,
    )
    assert qa.recompute_stage(workspace) == "documents"
    qa.confirm_documents(workspace, [attached], [attached.id])
    assert qa.recompute_stage(workspace) == "evidence"
    for no in (1, 2):
        qa.apply_outline(workspace, no, qa.OutlineInput(short=["x"]))
    qa.confirm_outline(workspace, 1)
    assert qa.recompute_stage(workspace) == "outline"
    qa.confirm_all_outlines(workspace)
    assert qa.recompute_stage(workspace) == "ready"

    # Reword question 2, keep 1 and add 3: only 2's outline goes; the question list needs re-confirming.
    qa.apply_questions(
        workspace,
        [qa.QuestionEdit(no=1, text="甲"), qa.QuestionEdit(no=2, text="乙改"), qa.QuestionEdit(text="丙")],
        confirmed=False,
    )
    assert sorted(workspace.outline) == ["1"] and workspace.questions[2]["no"] == 3
    assert qa.recompute_stage(workspace) == "questions"


def test_confirm_documents_rejects_unattached_or_failed_documents():
    ok, failed = _attachment("好"), _attachment("壞", status=ChatAttachmentStatus.FAILED.value)
    workspace = qa.new_workspace(uuid4())
    for ids in ([uuid4()], [failed.id], []):
        with pytest.raises(qa.QaError):
            qa.confirm_documents(workspace, [ok, failed], ids)
    qa.confirm_documents(workspace, [ok, failed], [ok.id])
    assert workspace.documents["used"] == [{"id": str(ok.id), "name": "好", "source": "knowledge_base"}]


def test_render_context_is_compact_and_has_no_ids():
    workspace = qa.new_workspace(uuid4())
    attached = _attachment("文件甲")
    qa.apply_questions(workspace, [qa.QuestionEdit(text="甲題", note="備")], confirmed=True)
    qa.confirm_documents(workspace, [attached], [attached.id])
    qa.apply_evidence(
        workspace, 1, [qa.EvidenceItemInput(field="figures", text="100億", source_name="文件甲", quote="共100億元")], [attached],
    )
    qa.apply_outline(workspace, 1, qa.OutlineInput(short=["要點"]))
    text = qa.render_context(workspace)
    assert "資料輸入" not in text and "答題架構" in text
    assert "1. 甲題（備註：備）" in text and "【文件甲】" in text and "數據：100億" in text and "簡答：要點" in text
    assert str(attached.id) not in text and str(workspace.session_id) not in text
    assert "尚未設定" in qa.render_context(None)


# ── Engine wiring ───────────────────────────────────────────────────────────


class _StreamResult:
    def __init__(self, on_stream):
        self._on_stream = on_stream
        self.context_wrapper = SimpleNamespace(usage=Usage(requests=1, input_tokens=1, output_tokens=1, total_tokens=2))

    async def stream_events(self):
        if self._on_stream:
            await self._on_stream()
        return
        yield


class _Runner:
    def __init__(self, drive=None):
        self.calls = []
        self.drive = drive

    def run_streamed(self, agent, input, **kwargs):
        self.calls.append((agent, input))
        return _StreamResult(self.drive(agent) if self.drive else None)


def _engine(runner) -> AgentsSdkChatEngine:
    return AgentsSdkChatEngine(
        document_repository=InMemoryDocumentRepository(), vector_store_id_provider=lambda: None,
        attachment_storage=ChatAttachmentStorage("/tmp"), client=SimpleNamespace(), runner_factory=runner,
    )


def _message(session_id) -> ChatMessage:
    return ChatMessage(session_id=session_id, role=ChatMessageRole.USER.value, content="開始")


@pytest.mark.asyncio
async def test_skill_tools_instructions_and_workspace_context_only_in_skill_mode():
    runner = _Runner()
    engine = _engine(runner)
    repository = InMemoryChatRepository()
    session_id = uuid4()
    workspace = qa.new_workspace(session_id)
    qa.apply_questions(workspace, [qa.QuestionEdit(text="獨特題目")], confirmed=False)
    await repository.save_qa_workspace(workspace)
    runtime = qa.SkillRuntime(skill=qa.SKILL_ID, session_id=session_id, repository=repository)

    [e async for e in engine.run_turn(history=[], user_message=_message(session_id), attachments=[], model="gpt-6-luna")]
    plain_agent, plain_items = runner.calls[-1]
    assert {t.name for t in plain_agent.tools} == {"search_knowledge_base", "read_attachment", "find_in_attachment"}
    assert plain_agent.instructions == BASE_INSTRUCTIONS and plain_items[-1]["content"] == "開始"

    [e async for e in engine.run_turn(
        history=[], user_message=_message(session_id), attachments=[], model="gpt-6-luna", skill=runtime,
    )]
    agent, items = runner.calls[-1]
    assert {t.name for t in agent.tools} == {
        "search_knowledge_base", "read_attachment", "find_in_attachment", "set_questions", "suggest_documents", "describe_documents",
        "record_evidence", "propose_outline", "revise_document", "rewind_stage",
    }
    assert agent.instructions.startswith(BASE_INSTRUCTIONS) and "立院QA" in agent.instructions
    assert "民國年" in agent.instructions
    context = items[-1]["content"][-1]["text"]
    assert context.startswith(TURN_CONTEXT_OPEN) and "1. 獨特題目" in context and "尚未確認" in context


@pytest.mark.asyncio
async def test_run_turn_yields_a_skill_card_event_after_a_tool_runs():
    repository = InMemoryChatRepository()
    session_id = uuid4()

    def drive(agent):
        async def run():
            tool = next(t for t in agent.tools if t.name == "set_questions")
            args = json.dumps(QUESTIONS)
            await tool.on_invoke_tool(_ctx("set_questions", QUESTIONS), args)
        return run

    engine = _engine(_Runner(drive))
    runtime = qa.SkillRuntime(skill=qa.SKILL_ID, session_id=session_id, repository=repository)
    events = [e async for e in engine.run_turn(
        history=[], user_message=_message(session_id), attachments=[], model="gpt-6-luna", skill=runtime,
    )]
    assert [e.type for e in events] == ["skill_card", "sources", "usage"]
    assert events[0].data["kind"] == "questions" and len(events[0].data["data"]["items"]) == 2


# ── Persistence ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_sql_repository_round_trips_the_workspace_and_cascades_on_session_delete():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as db:
        repository = SQLModelChatRepository(db)
        session = await repository.create_session(ChatSession(skill="legislative_qa"))
        workspace = qa.new_workspace(session.id)
        qa.apply_questions(workspace, [qa.QuestionEdit(text="甲")], confirmed=True)
        await repository.save_qa_workspace(workspace)
        # A second save updates the same row.
        again = qa.clone(await repository.get_qa_workspace(session.id))
        qa.apply_outline(again, 1, qa.OutlineInput(short=["x"]))
        await repository.save_qa_workspace(again)
        await repository.create_message(ChatMessage(
            session_id=session.id, role="assistant", content="", cards=[{"kind": "questions", "data": {"items": []}}],
        ))

        stored = await repository.get_qa_workspace(session.id)
        assert stored.questions[0]["text"] == "甲" and "1" in stored.outline and stored.versions == []
        assert (await repository.list_messages(session.id))[0].cards[0]["kind"] == "questions"

        await repository.delete_session(session.id)
        assert db.exec(select(ChatQaWorkspace)).all() == []


@pytest.mark.asyncio
async def test_in_memory_delete_removes_the_workspace_but_clearing_the_skill_keeps_it():
    repository = InMemoryChatRepository()
    session = await repository.create_session(ChatSession(skill="legislative_qa"))
    await repository.save_qa_workspace(qa.new_workspace(session.id))
    session.skill = None
    await repository.update_session(session)
    assert await repository.get_qa_workspace(session.id) is not None
    await repository.delete_session(session.id)
    assert await repository.get_qa_workspace(session.id) is None


def test_clean_snippet_strips_names_and_spaced_labels_but_keeps_figures() -> None:
    from app.services.chat.skills.legislative_qa import clean_snippet

    raw = "司 署：中央健康保險署 承辦人：杜安琇科長 電 話：2706-5866#1554 手 機：0919349858(二) 點值 0.9523，預算 250,000,000"
    cleaned = clean_snippet(raw)
    assert "杜安琇" not in cleaned and "2706" not in cleaned and "0919" not in cleaned and "二)" not in cleaned
    assert "0.9523" in cleaned and "250,000,000" in cleaned


@pytest.mark.asyncio
async def test_revise_document_starts_a_scoped_revision_with_a_zero_based_section():
    harness = Harness()
    result = await harness.call("revise_document", {"question_no": 3, "part": "short", "instruction": "改得肯定一點，但不能說有編列預算"})
    assert harness.revisions == [(3, "short", None, "改得肯定一點，但不能說有編列預算")]
    assert "新版本" in result and harness.labels
    await harness.call("revise_document", {"question_no": 2, "part": "detail", "section": 2, "instruction": "精簡"})
    assert harness.revisions[1] == (2, "detail", 1, "精簡")


@pytest.mark.asyncio
async def test_revise_document_reports_why_it_could_not_start():
    from fastapi import HTTPException

    harness = Harness()
    harness.revise_error = qa.QaError("qa_version_not_found", "還沒有 AI 撰寫的版本可以修訂。")
    assert "還沒有 AI" in await harness.call("revise_document", {"question_no": 1, "part": "both", "instruction": "x"})
    harness.revise_error = HTTPException(409, detail={"code": "qa_generation_running", "message": "已經有一份文件正在撰寫中。"})
    assert "正在撰寫" in await harness.call("revise_document", {"question_no": 1, "part": "both", "instruction": "x"})


def test_context_mentions_ai_versions_so_the_model_can_offer_revisions():
    workspace = qa.new_workspace(UUID(int=1))
    assert "revise_document" not in qa.render_context(workspace)
    workspace.versions = [{"kind": "ai", "artifact_id": "a"}, {"kind": "outline", "artifact_id": "b"}]
    assert "1 個 AI 撰寫的版本" in qa.render_context(workspace) and "revise_document" in qa.render_context(workspace)


# ── Numbers must come from the quote ────────────────────────────────────────


def _evidence_workspace():
    attached = _attachment("文件甲")
    workspace = qa.new_workspace(uuid4())
    qa.apply_questions(workspace, [qa.QuestionEdit(text="急診加成？")], confirmed=True)
    qa.confirm_documents(workspace, [attached], [attached.id])
    return workspace, attached


def _item(text, quote):
    return qa.EvidenceItemInput(field="figures", text=text, source_name="文件甲", quote=quote)


def test_evidence_rejects_numbers_missing_from_its_quote_and_records_nothing():
    workspace, attached = _evidence_workspace()
    with pytest.raises(qa.QaError) as error:
        qa.apply_evidence(
            workspace, 1, [_item("加計10%至50%", "依急救責任醫院分級加計..."), _item("100億", "預算100億元")], [attached]
        )
    assert error.value.code == "qa_evidence_numbers"
    assert "第 1 項摘要中的數字 10、50 沒有出現在該項的原文引述中" in error.value.message
    assert "第 2 項" not in error.value.message and workspace.evidence == {}


def test_evidence_accepts_numbers_in_quote_including_fullwidth_and_scaled_units():
    workspace, attached = _evidence_workspace()
    qa.apply_evidence(
        workspace, 1, [_item("加計10%至50%", "重度級加計５０％、一般級加計１０％"), _item("預算約1億元", "編列約 1 億元")], [attached]
    )
    assert len(workspace.evidence["1"]["figures"]) == 2


def test_outline_rejects_numbers_not_in_any_recorded_quote():
    workspace, attached = _evidence_workspace()
    qa.apply_evidence(workspace, 1, [_item("加計50%", "重度級加計50%")], [attached])
    with pytest.raises(qa.QaError) as error:
        qa.apply_outline(workspace, 1, qa.OutlineInput(short=["加計10%至50%"]), check_numbers=True)
    assert error.value.code == "qa_outline_numbers" and "10" in error.value.message and "50" not in error.value.message.split("數字")[1].split("沒有")[0]
    assert workspace.outline == {}
    qa.apply_outline(workspace, 1, qa.OutlineInput(short=["重度級加計50%"]), check_numbers=True)
    assert "1" in workspace.outline


def test_a_person_editing_the_outline_is_not_blocked_by_the_number_check():
    workspace, attached = _evidence_workspace()
    qa.apply_evidence(workspace, 1, [_item("加計50%", "重度級加計50%")], [attached])
    qa.apply_outline(workspace, 1, qa.OutlineInput(short=["加計10%至50%"]), confirmed=True)
    assert workspace.outline["1"]["confirmed"] is True


# ── Stage rewind (docs/12_3_qa_stage_rewind_plan.md) ───────────────────────


def _ready_workspace(extra_docs=()):
    """Two questions, 資料 confirmed on 甲 (+ extras), evidence from 甲 on both, both outlines confirmed."""

    doc = _attachment("文件甲")
    docs = [doc, *extra_docs]
    workspace = qa.new_workspace(uuid4())
    qa.apply_questions(workspace, [qa.QuestionEdit(text="甲"), qa.QuestionEdit(text="乙")], confirmed=True)
    qa.confirm_documents(workspace, docs, [item.id for item in docs])
    for no in (1, 2):
        qa.apply_evidence(workspace, no, [_item("急診加成", "急診加成")], docs)
        qa.apply_outline(workspace, no, qa.OutlineInput(short=["x"]))
    qa.confirm_all_outlines(workspace)
    return workspace, docs


def test_rewind_questions_unconfirms_only_the_questions_and_keeps_everything():
    workspace, docs = _ready_workspace()
    outcome = qa.rewind(workspace, "questions", None, docs)
    assert qa.recompute_stage(workspace) == "questions" and outcome.cards[0]["kind"] == "questions"
    assert sorted(workspace.outline) == ["1", "2"] and sorted(workspace.evidence) == ["1", "2"]
    assert workspace.documents["confirmed"] is True
    # Unchanged questions re-confirm without touching anything; a new one reopens 資料 (selection kept).
    edits = [qa.QuestionEdit(no=1, text="甲"), qa.QuestionEdit(no=2, text="乙")]
    qa.apply_questions(workspace, edits, confirmed=True)
    assert workspace.documents["confirmed"] is True and qa.recompute_stage(workspace) == "ready"
    qa.rewind(workspace, "questions", None, docs)
    qa.apply_questions(workspace, [*edits, qa.QuestionEdit(text="丙")], confirmed=True)
    assert workspace.documents["confirmed"] is False and len(workspace.documents["used"]) == 1
    assert qa.recompute_stage(workspace) == "documents" and sorted(workspace.outline) == ["1", "2"]


def test_reconfirming_a_reworded_question_reopens_documents_and_drops_its_content():
    workspace, docs = _ready_workspace()
    qa.rewind(workspace, "questions", None, docs)
    qa.apply_questions(
        workspace, [qa.QuestionEdit(no=1, text="甲"), qa.QuestionEdit(no=2, text="乙改")], confirmed=True,
    )
    assert workspace.documents["confirmed"] is False
    assert sorted(workspace.outline) == ["1"] and sorted(workspace.evidence) == ["1"]


def test_rewind_documents_keeps_used_and_content_and_stage_is_documents():
    workspace, docs = _ready_workspace()
    outcome = qa.rewind(workspace, "documents", None, docs)
    card = outcome.cards[0]
    assert card["kind"] == "documents" and card["data"]["confirmed"] is False
    assert card["data"]["used"] == [str(docs[0].id)]
    assert [c["id"] for c in card["data"]["items"][0]["candidates"]] == [str(docs[0].id)]  # attachment fallback
    assert workspace.documents["confirmed"] is False and len(workspace.documents["used"]) == 1
    assert qa.recompute_stage(workspace) == "documents"
    assert sorted(workspace.evidence) == ["1", "2"] and workspace.outline["1"]["confirmed"] is True


def test_documents_card_is_rebuilt_from_stored_candidates():
    workspace, docs = _ready_workspace()
    stored = [{"question_no": 1, "question_text": "甲", "candidates": [
        {"id": str(docs[0].id), "name": "文件甲", "snippet": "s", "attached": False, "reason": "r"},
        {"id": str(uuid4()), "name": "文件乙", "snippet": "", "attached": True},
    ]}]
    workspace.documents = {**workspace.documents, "candidates": stored}
    card = qa.documents_card(workspace, docs)
    flags = [c["attached"] for c in card["data"]["items"][0]["candidates"]]
    assert flags == [True, False] and card["data"]["items"][0]["candidates"][0]["reason"] == "r"
    assert qa.to_read(workspace)["documents"]["candidates"] == stored


def test_reconfirming_documents_drops_evidence_of_removed_ones_and_marks_stale_only_those():
    other = _attachment("文件乙")
    workspace, docs = _ready_workspace(extra_docs=[other])
    qa.apply_evidence(workspace, 2, [qa.EvidenceItemInput(field="aim", text="目的", source_name="文件乙", quote="目的")], docs)
    qa.confirm_all_outlines(workspace)
    qa.rewind(workspace, "documents", None, docs)
    qa.confirm_documents(workspace, docs, [docs[0].id])  # 乙 removed
    assert workspace.evidence["2"]["aim"] == [] and workspace.evidence["2"]["figures"]
    assert workspace.outline["2"]["confirmed"] is False and workspace.outline["2"]["stale_reason"] == "documents"
    assert workspace.outline["1"]["confirmed"] is True and workspace.outline["1"]["stale_reason"] is None

    # Dropping the only document of a question's evidence deletes its entry.
    workspace.documents = {**workspace.documents, "confirmed": False}
    qa.confirm_documents(workspace, docs, [docs[0].id])  # nothing removed: no change
    assert sorted(workspace.evidence) == ["1", "2"]


def test_added_documents_change_nothing_on_reconfirm():
    workspace, docs = _ready_workspace()
    extra = _attachment("文件丙")
    qa.rewind(workspace, "documents", None, [*docs, extra])
    qa.confirm_documents(workspace, [*docs, extra], [docs[0].id, extra.id])
    assert all(entry["confirmed"] and entry["stale_reason"] is None for entry in workspace.outline.values())
    assert sorted(workspace.evidence) == ["1", "2"] and qa.recompute_stage(workspace) == "ready"


def test_rewind_evidence_marks_the_chosen_outlines_stale_and_keeps_evidence():
    workspace, docs = _ready_workspace()
    outcome = qa.rewind(workspace, "evidence", [2], docs)
    assert [c["data"]["question_no"] for c in outcome.cards] == [2]
    assert workspace.outline["2"]["confirmed"] is False and workspace.outline["2"]["stale_reason"] == "evidence"
    assert workspace.outline["1"]["confirmed"] is True and sorted(workspace.evidence) == ["1", "2"]
    assert qa.recompute_stage(workspace) == "outline"
    qa.rewind(workspace, "evidence", None, docs)
    assert all(not e["confirmed"] and e["stale_reason"] == "evidence" for e in workspace.outline.values())
    with pytest.raises(qa.QaError):
        qa.rewind(workspace, "evidence", [9], docs)


def test_rewind_outline_unconfirms_without_a_stale_mark_and_confirm_clears_staleness():
    workspace, docs = _ready_workspace()
    outcome = qa.rewind(workspace, "outline", None, docs)
    assert len(outcome.cards) == 2 and all(e["confirmed"] is False for e in workspace.outline.values())
    assert all(e["stale_reason"] is None for e in workspace.outline.values())
    qa.rewind(workspace, "evidence", [1], docs)
    assert qa.outline_card(workspace, 1)["data"]["outline"]["stale_reason"] == "evidence"
    qa.confirm_outline(workspace, 1)
    assert workspace.outline["1"]["stale_reason"] is None
    qa.rewind(workspace, "evidence", [1], docs)
    qa.apply_outline(workspace, 1, qa.OutlineInput(short=["改"]))  # a user edit clears it too
    assert workspace.outline["1"]["stale_reason"] is None


def test_rewind_rejects_unknown_stage_unconfirmed_questions_and_missing_outlines():
    workspace = qa.new_workspace(uuid4())
    with pytest.raises(qa.QaError) as early:
        qa.rewind(workspace, "documents")
    assert early.value.code == "qa_steps_unconfirmed"
    with pytest.raises(qa.QaError) as bad:
        qa.rewind(workspace, "ready")
    assert bad.value.code == "qa_rewind_stage"
    qa.apply_questions(workspace, [qa.QuestionEdit(text="甲")], confirmed=True)
    with pytest.raises(qa.QaError) as none:
        qa.rewind(workspace, "outline")
    assert none.value.code == "qa_outline_missing"


def test_recording_evidence_unconfirms_an_existing_outline_as_stale():
    workspace, docs = _ready_workspace()
    qa.apply_evidence(workspace, 1, [_item("加成", "加成")], docs)
    assert workspace.outline["1"]["confirmed"] is False and workspace.outline["1"]["stale_reason"] == "evidence"
    assert workspace.outline["2"]["confirmed"] is True
    qa.apply_outline(workspace, 1, qa.OutlineInput(short=["x"]), check_numbers=True)  # a new proposal clears it
    assert workspace.outline["1"]["stale_reason"] is None


def test_generation_lock_blocks_every_mutation_and_rewind():
    workspace, docs = _ready_workspace()
    workspace.generation = {"job_id": str(uuid4())}
    calls = [
        lambda: qa.apply_questions(workspace, [qa.QuestionEdit(text="甲")], confirmed=True),
        lambda: qa.confirm_documents(workspace, docs, [docs[0].id]),
        lambda: qa.apply_evidence(workspace, 1, [_item("加成", "加成")], docs),
        lambda: qa.apply_outline(workspace, 1, qa.OutlineInput(short=["x"])),
        lambda: qa.confirm_outline(workspace, 1),
        lambda: qa.confirm_all_outlines(workspace),
        lambda: qa.rewind(workspace, "outline"),
    ]
    for call in calls:
        with pytest.raises(qa.QaError) as locked:
            call()
        assert locked.value.code == "qa_generation_running"
    assert sorted(workspace.outline) == ["1", "2"] and workspace.outline["1"]["confirmed"] is True


def test_render_context_shows_reselecting_documents_and_stale_outlines():
    workspace, docs = _ready_workspace()
    qa.rewind(workspace, "evidence", [1], docs)
    assert "（大綱待重新確認：整理已更新）" in qa.render_context(workspace)
    qa.rewind(workspace, "documents", None, docs)
    text = qa.render_context(workspace)
    assert "尚未確認，使用者正在重新選擇" in text and "【文件甲】" in text


def test_add_used_document_only_after_confirmation_and_without_duplicates():
    workspace, docs = _ready_workspace()
    late = _attachment("新上傳", source="upload")
    assert qa.add_used_document(workspace, late) is True and qa.add_used_document(workspace, late) is False
    assert [item["name"] for item in workspace.documents["used"]] == ["文件甲", "新上傳"]
    failed = _attachment("壞", status=ChatAttachmentStatus.FAILED.value)
    assert qa.add_used_document(workspace, failed) is False
    fresh = qa.new_workspace(uuid4())
    assert qa.add_used_document(fresh, late) is False


@pytest.mark.asyncio
async def test_rewind_stage_tool_emits_cards_and_tells_the_model_what_to_do():
    doc = _attachment("文件甲")
    harness = Harness(attachments=[doc])
    await _confirmed(harness)
    workspace = await harness.workspace()
    qa.apply_outline(workspace, 1, qa.OutlineInput(short=["x"]), confirmed=True)
    await harness.repository.save_qa_workspace(workspace)
    harness.cards.clear()

    result = await harness.call("rewind_stage", {"stage": "outline", "question_nos": [1]})
    assert "第 1 題" in result and [kind for kind, _ in harness.cards] == ["outline"]
    assert (await harness.workspace()).outline["1"]["confirmed"] is False

    result = await harness.call("rewind_stage", {"stage": "documents"})
    assert harness.cards[-1][0] == "documents" and "重新勾選" in result
    saved = await harness.workspace()
    assert saved.stage == "documents" and saved.documents["used"]

    saved.generation = {"job_id": str(uuid4())}
    await harness.repository.save_qa_workspace(saved)
    assert "正在撰寫" in await harness.call("rewind_stage", {"stage": "questions"})
    assert "正在撰寫" in await harness.call("set_questions", QUESTIONS)


@pytest.mark.asyncio
async def test_suggested_candidates_are_stored_for_the_documents_card():
    hit = {"document_id": uuid4(), "name": "文件甲", "snippet": "內容", "score": 1.0}
    harness = Harness(hits=[hit])
    await _confirmed(harness, docs=False)
    await harness.call("suggest_documents", {"question_nos": [1]})
    await harness.call("describe_documents", {"items": [{"ref": "D1", "reason": "很有用"}]})
    candidates = (await harness.workspace()).documents["candidates"]
    assert candidates[0]["candidates"][0]["reason"] == "很有用"


def test_a_question_reworded_by_the_model_reopens_documents_before_the_user_confirms():
    workspace = qa.new_workspace(uuid4())
    qa.apply_questions(workspace, [qa.QuestionEdit(text="113年點值")], confirmed=True)
    workspace.documents = {"confirmed": True, "used": [{"id": "d1", "name": "a.pdf", "source": "upload"}]}
    qa.apply_questions(workspace, [qa.QuestionEdit(text="113年點值與112年比較")], confirmed=False)
    assert workspace.documents["confirmed"] is False and len(workspace.documents["used"]) == 1
    qa.apply_questions(workspace, [qa.QuestionEdit(text="113年點值與112年比較")], confirmed=True)
    assert qa.recompute_stage(workspace) == "documents"
