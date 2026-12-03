from __future__ import annotations

import json
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.api.routes.chat import (
    QaDocumentsConfirm,
    QaOutlineUpdate,
    QaQuestionsUpdate,
    confirm_all_qa_outlines,
    confirm_qa_documents,
    confirm_qa_outline,
    create_chat_session,
    delete_chat_session,
    get_chat_session,
    get_qa_workspace,
    send_chat_message,
    set_chat_session_skill,
    update_qa_outline,
    update_qa_questions,
)
from app.models.chat import (
    ChatMessageCreate,
    ChatSessionCreate,
    ChatSessionSkillUpdate,
    UserFile,
)
from app.services.chat.engine import ChatEvent
from app.services.chat.repository import InMemoryChatRepository
from app.services.chat.skills import legislative_qa as qa
from pydantic import ValidationError


async def _session(repository):
    created = await create_chat_session(ChatSessionCreate(), repository)
    return created.id


async def _attach_file(repository, session_id, name="資料甲.txt") -> UserFile:
    file = await repository.create_file(UserFile(
        display_name=name, mime_type="text/plain", kind="document", size_bytes=1, storage_key="k", text_chars=5,
    ))
    await repository.link_file(session_id, file.id)
    return file


@pytest.mark.asyncio
async def test_set_and_clear_skill_is_sticky_and_shown_in_the_session():
    repository = InMemoryChatRepository()
    session_id = await _session(repository)
    assert (await get_chat_session(session_id, repository)).skill is None

    summary = await set_chat_session_skill(session_id, ChatSessionSkillUpdate(skill="legislative_qa"), repository)
    assert summary.skill == "legislative_qa"
    assert (await get_chat_session(session_id, repository)).skill == "legislative_qa"

    cleared = await set_chat_session_skill(session_id, ChatSessionSkillUpdate(skill=None), repository)
    assert cleared.skill is None

    with pytest.raises(ValidationError):
        ChatSessionSkillUpdate(skill="other")
    with pytest.raises(HTTPException) as missing:
        await set_chat_session_skill(uuid4(), ChatSessionSkillUpdate(skill=None), repository)
    assert missing.value.status_code == 404


@pytest.mark.asyncio
async def test_card_actions_walk_the_stage_and_leaving_the_skill_keeps_the_workspace():
    repository = InMemoryChatRepository()
    session_id = await _session(repository)
    empty = await get_qa_workspace(session_id, repository)
    assert empty.stage == "questions" and empty.questions == {"items": [], "confirmed": False}
    assert empty.versions == [] and empty.documents == {"confirmed": False, "used": []}

    workspace = await update_qa_questions(
        session_id,
        QaQuestionsUpdate(questions=[qa.QuestionEdit(text="甲題"), qa.QuestionEdit(text="乙題", note="n")]),
        repository,
    )
    assert workspace.stage == "documents" and workspace.questions["confirmed"] is True

    with pytest.raises(HTTPException) as unattached:
        await confirm_qa_documents(session_id, QaDocumentsConfirm(attachment_ids=[uuid4()]), repository)
    assert unattached.value.status_code == 422
    assert unattached.value.detail["code"] == "qa_document_not_attached"

    file = await _attach_file(repository, session_id)
    workspace = await confirm_qa_documents(session_id, QaDocumentsConfirm(attachment_ids=[file.id]), repository)
    assert workspace.stage == "evidence"
    assert workspace.documents == {
        "confirmed": True, "used": [{"id": str(file.id), "name": "資料甲.txt", "source": "upload"}],
    }

    with pytest.raises(HTTPException) as early:
        await confirm_all_qa_outlines(session_id, repository)
    assert early.value.status_code == 409

    outline = QaOutlineUpdate(short=["重點"])
    workspace = await update_qa_outline(session_id, 1, outline, repository)
    assert workspace.stage == "outline" and workspace.outline["1"]["confirmed"] is False
    assert [s["title"] for s in workspace.outline["1"]["detail"]] == ["背景說明", "目前辦理情形", "未來工作重點"]
    workspace = await confirm_qa_outline(session_id, 1, repository)
    assert workspace.outline["1"]["confirmed"] is True and workspace.stage == "outline"
    with pytest.raises(HTTPException) as no_outline:
        await confirm_qa_outline(session_id, 2, repository)
    assert no_outline.value.status_code == 409
    with pytest.raises(HTTPException) as unknown:
        await update_qa_outline(session_id, 9, outline, repository)
    assert unknown.value.detail["code"] == "qa_question_not_found"
    with pytest.raises(HTTPException) as dispute:
        await update_qa_outline(
            session_id, 2, QaOutlineUpdate(short=["x"], detail=[qa.DetailSection(title="爭議點", points=[])]), repository,
        )
    assert dispute.value.detail["code"] == "qa_outline_dispute"

    # Editing an outline un-confirms it; confirm=true confirms in the same step.
    workspace = await update_qa_outline(session_id, 2, QaOutlineUpdate(short=["乙"], confirm=True), repository)
    assert workspace.outline["2"]["confirmed"] is True
    workspace = await confirm_all_qa_outlines(session_id, repository)
    assert workspace.stage == "ready"

    # Leaving the mode keeps the data; changing a question steps the flow back.
    await set_chat_session_skill(session_id, ChatSessionSkillUpdate(skill="legislative_qa"), repository)
    await set_chat_session_skill(session_id, ChatSessionSkillUpdate(skill=None), repository)
    assert (await get_qa_workspace(session_id, repository)).stage == "ready"
    workspace = await update_qa_questions(
        session_id,
        QaQuestionsUpdate(questions=[qa.QuestionEdit(no=1, text="甲題"), qa.QuestionEdit(no=2, text="乙題改")]),
        repository,
    )
    # A reworded question reopens 資料 (selection kept); the other question keeps its outline.
    assert workspace.stage == "documents" and "2" not in workspace.outline and workspace.documents["used"]

    with pytest.raises(HTTPException) as gone:
        await get_qa_workspace(uuid4(), repository)
    assert gone.value.status_code == 404


@pytest.mark.asyncio
async def test_deleting_the_session_deletes_its_workspace():
    repository = InMemoryChatRepository()
    session_id = await _session(repository)
    await update_qa_questions(session_id, QaQuestionsUpdate(questions=[qa.QuestionEdit(text="甲")]), repository)
    await delete_chat_session(session_id, repository)
    assert repository.qa_workspaces == {}


class CardEngine:
    def __init__(self):
        self.calls: list[dict] = []

    async def summarize(self, **kwargs):
        raise AssertionError

    async def generate_title(self, **kwargs):
        raise RuntimeError("no title")

    async def run_turn(self, *, history, user_message, attachments, model, reasoning_effort="medium", summary=None, skill=None):
        self.calls.append({"skill": skill})
        yield ChatEvent("text_delta", {"text": "已整理"})
        if skill is not None:
            yield ChatEvent("skill_card", {"kind": "questions", "data": {"items": [{"no": 1, "text": "甲", "note": ""}], "confirmed": False}})
        yield ChatEvent("sources", {"sources": []})


@pytest.mark.asyncio
async def test_skill_cards_stream_and_persist_with_the_assistant_message():
    repository = InMemoryChatRepository()
    session_id = await _session(repository)
    engine = CardEngine()

    async def send(text):
        response = await send_chat_message(session_id, ChatMessageCreate(content=text, model="gpt-6.2-astra"), repository, engine)
        chunks = [chunk async for chunk in response.body_iterator]
        return [json.loads(c[len("data: "):]) for c in chunks if c.startswith("data: ")]

    plain = await send("一般")
    assert engine.calls[-1]["skill"] is None
    assert all(e["type"] != "skill_card" for e in plain)

    await set_chat_session_skill(session_id, ChatSessionSkillUpdate(skill="legislative_qa"), repository)
    events = await send("貼上題目")
    runtime = engine.calls[-1]["skill"]
    assert runtime.skill == "legislative_qa" and runtime.session_id == session_id
    card = {"kind": "questions", "data": {"items": [{"no": 1, "text": "甲", "note": ""}], "confirmed": False}}
    assert [e for e in events if e["type"] == "skill_card"] == [{"type": "skill_card", **card}]

    detail = await get_chat_session(session_id, repository)
    assistants = [m for m in detail.messages if m.role == "assistant"]
    assert assistants[0].cards == [] and assistants[1].cards == [card]


@pytest.mark.asyncio
async def test_create_qa_document_stores_the_file_and_records_the_version(tmp_path):
    from app.api.routes.chat import QaDocumentRequest, create_qa_document
    from app.services.artifacts import ArtifactStorage, InMemoryArtifactRepository

    repository = InMemoryChatRepository()
    artifacts = InMemoryArtifactRepository()
    storage = ArtifactStorage(tmp_path)
    session_id = await _session(repository)
    await update_qa_questions(session_id, QaQuestionsUpdate(questions=[qa.QuestionEdit(text="甲題")]), repository)

    with pytest.raises(HTTPException) as early:
        await create_qa_document(session_id, QaDocumentRequest(), repository, artifacts, storage)
    assert early.value.status_code == 409

    file = await _attach_file(repository, session_id)
    await confirm_qa_documents(session_id, QaDocumentsConfirm(attachment_ids=[file.id]), repository)
    stored = await repository.get_qa_workspace(session_id)
    work = qa.clone(stored)
    qa.apply_outline(work, 1, qa.OutlineInput(short=["要點【資料甲.txt】"]), confirmed=True)
    await repository.save_qa_workspace(work)

    result = await create_qa_document(session_id, QaDocumentRequest(session_label="11-5"), repository, artifacts, storage)
    assert result.title == "11-5 立法院QA（1 題）" and result.kind == "report"
    assert result.download_url == f"/api/v1/artifacts/{result.id}/download"
    path = storage.resolve(f"artifacts/{result.id}.docx")
    assert path.stat().st_size == result.size_bytes
    assert (tmp_path / "artifacts" / f"{result.id}.json").exists()
    assert (await artifacts.get(result.id)).session_id == session_id

    again = await create_qa_document(session_id, QaDocumentRequest(), repository, artifacts, storage)
    versions = (await get_qa_workspace(session_id, repository)).versions
    assert [v["artifact_id"] for v in versions] == [str(again.id), str(result.id)]
    storage.delete(f"artifacts/{result.id}.docx")
    assert not (tmp_path / "artifacts" / f"{result.id}.json").exists()


# ── Stage rewind endpoint and uploads after confirm ─────────────────────────


@pytest.mark.asyncio
async def test_rewind_endpoint_posts_a_synthetic_message_with_fresh_cards_and_respects_the_lock():
    from app.api.routes.chat import QaRewindRequest, rewind_qa_stage

    repository = InMemoryChatRepository()
    session_id = await _session(repository)
    with pytest.raises(HTTPException) as early:
        await rewind_qa_stage(session_id, QaRewindRequest(stage="questions"), repository)
    assert early.value.status_code == 409

    await update_qa_questions(session_id, QaQuestionsUpdate(questions=[qa.QuestionEdit(text="甲題")]), repository)
    file = await _attach_file(repository, session_id)
    await confirm_qa_documents(session_id, QaDocumentsConfirm(attachment_ids=[file.id]), repository)
    await update_qa_outline(session_id, 1, QaOutlineUpdate(short=["x"], confirm=True), repository)

    result = await rewind_qa_stage(session_id, QaRewindRequest(stage="documents"), repository)
    assert result.workspace.stage == "documents" and result.workspace.documents["confirmed"] is False
    assert result.message.role == "assistant" and result.message.content == "↩ 已回到「資料」"
    assert [card["kind"] for card in result.message.cards] == ["documents"]
    stored = await repository.list_messages(session_id)
    assert [m.id for m in stored] == [result.message.id] and result.workspace.outline["1"]["confirmed"] is True

    result = await rewind_qa_stage(session_id, QaRewindRequest(stage="outline", question_nos=[1]), repository)
    assert result.message.content == "↩ 已回到「架構」" and result.message.cards[0]["kind"] == "outline"
    assert result.workspace.outline["1"]["confirmed"] is False

    workspace = await repository.get_qa_workspace(session_id)
    workspace.generation = {"job_id": str(uuid4())}
    await repository.save_qa_workspace(workspace)
    with pytest.raises(HTTPException) as locked:
        await rewind_qa_stage(session_id, QaRewindRequest(stage="questions"), repository)
    assert locked.value.status_code == 409 and locked.value.detail["code"] == "qa_generation_running"
    with pytest.raises(HTTPException) as edit:
        await update_qa_outline(session_id, 1, QaOutlineUpdate(short=["y"]), repository)
    assert edit.value.detail["code"] == "qa_generation_running"
    assert len(await repository.list_messages(session_id)) == 2


@pytest.mark.asyncio
async def test_upload_after_documents_are_confirmed_is_usable_for_evidence():
    from app.api.routes.chat import _auto_use_documents
    from app.models.chat import as_chat_attachment_view

    repository = InMemoryChatRepository()
    session_id = await _session(repository)
    await update_qa_questions(session_id, QaQuestionsUpdate(questions=[qa.QuestionEdit(text="甲題")]), repository)
    first = await _attach_file(repository, session_id)
    await confirm_qa_documents(session_id, QaDocumentsConfirm(attachment_ids=[first.id]), repository)

    late = await _attach_file(repository, session_id, name="後來上傳.txt")
    views = [as_chat_attachment_view(f, session_id) for f in await repository.list_session_files(session_id)]
    await _auto_use_documents(session_id, repository, [v for v in views if v.id == late.id])
    workspace = await repository.get_qa_workspace(session_id)
    assert [item["name"] for item in workspace.documents["used"]] == ["資料甲.txt", "後來上傳.txt"]

    # record_evidence citing the new upload succeeds (it was rejected before).
    qa.apply_evidence(
        workspace, 1, [qa.EvidenceItemInput(field="aim", text="目的", source_name="後來上傳.txt", quote="目的")], views,
    )
    assert workspace.evidence["1"]["aim"][0]["source"]["name"] == "後來上傳.txt"
