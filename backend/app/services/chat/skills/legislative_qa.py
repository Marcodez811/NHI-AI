"""立院QA skill, Phase 1: workspace rules, turn context, cards and the model's tools.

Everything that changes the workspace lives here as plain functions, so the
model's tools (``build_tools``) and the card-action routes share one set of
rules (docs/10_6_legislative_qa_skill_plan.md sections 2-3). The workspace
``stage`` is *derived* from its content by ``recompute_stage`` on every save,
so editing an earlier step moves the flow back and nothing can drift.
"""

from __future__ import annotations

import asyncio
import copy
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from agents.tool import FunctionTool, function_tool
from agents.tool_context import ToolContext
from pydantic import BaseModel, ConfigDict

from app.models.chat import (
    ChatAttachmentKind,
    ChatAttachmentStatus,
    ChatAttachmentView,
    ChatQaWorkspace,
)

SKILL_ID = "legislative_qa"
INSTRUCTIONS_PATH = Path(__file__).resolve().parents[4] / "chat_skills" / "legislative_qa" / "SKILL.md"

STAGES = ("questions", "documents", "evidence", "outline", "ready", "generating")
STAGE_LABELS = {
    "questions": "需求解析（確認題目）",
    "documents": "資料輸入（挑選資料）",
    "evidence": "資訊整理（數據、目的、現況、爭議、後續；整理完等使用者按「確認整理，開始擬定架構」或回覆「繼續」，才用 propose_outline 提出大綱）",
    "outline": "答題架構（確認大綱）",
    "ready": "大綱已全部確認（使用者可按「產生 Word 文件」下載）",
    "generating": "AI 正在撰寫 Word 文件（請稍候，不要再修改大綱）",
}
EVIDENCE_FIELDS = ("figures", "aim", "status", "dispute", "next_steps")
EVIDENCE_LABELS = {
    "figures": "數據",
    "aim": "政策目的",
    "status": "辦理現況",
    "dispute": "爭議",
    "next_steps": "後續工作",
}
DEFAULT_DETAIL_TITLES = ("背景說明", "目前辦理情形", "未來工作重點")
DISPUTE_TITLE = "爭議點"
MAX_QUESTIONS = 50
MAX_CANDIDATES_PER_QUESTION = 6
MAX_QUERIES_PER_QUESTION = 4
SEARCH_HITS_PER_QUERY = 10
MAX_REASON_CHARS = 60

TOOL_SET_QUESTIONS = "set_questions"
TOOL_SUGGEST_DOCUMENTS = "suggest_documents"
TOOL_DESCRIBE_DOCUMENTS = "describe_documents"
TOOL_RECORD_EVIDENCE = "record_evidence"
TOOL_PROPOSE_OUTLINE = "propose_outline"
TOOL_REVISE_DOCUMENT = "revise_document"
TOOL_REWIND_STAGE = "rewind_stage"
SKILL_TOOL_LABELS = {
    TOOL_SET_QUESTIONS: "整理題目清單",
    TOOL_SUGGEST_DOCUMENTS: "尋找可能有用的資料",
    TOOL_DESCRIBE_DOCUMENTS: "整理資料說明",
    TOOL_RECORD_EVIDENCE: "記錄整理結果",
    TOOL_PROPOSE_OUTLINE: "擬定答題大綱",
    TOOL_REVISE_DOCUMENT: "修改文件的一段",
    TOOL_REWIND_STAGE: "回到前面的階段",
}
REWIND_STAGES = ("questions", "documents", "evidence", "outline")
REWIND_LABELS = {"questions": "題目", "documents": "資料", "evidence": "整理", "outline": "架構"}
STALE_LABELS = {"documents": "資料已變更", "evidence": "整理已更新", "questions": "題目已修改"}
SKILL_TOOL_NAMES = tuple(SKILL_TOOL_LABELS)


class QaError(ValueError):
    """A rule violation; ``code`` is stable for the API, ``message`` is shown to the user/model."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class SkillRuntime:
    """What the engine needs to run a skill turn: the skill id and where its state lives."""

    skill: str
    session_id: UUID
    repository: Any  # ChatRepository (kept loose to avoid an import cycle)
    # Starts a scoped revision job: ``async (question_no, part, section, instruction) -> job status``; None when unavailable.
    revise: Callable[[int, str, int | None, str], Awaitable[Any]] | None = None


SearchFn = Callable[[str, int], Awaitable[list[dict[str, Any]]]]
EmitFn = Callable[[str, dict[str, Any]], None]


# ── Inputs (shared by the model's tools and the card-action routes) ─────────


class QuestionEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    no: int | None = None
    text: str
    note: str = ""


class ToolQuestion(BaseModel):
    text: str
    note: str


class QuestionQueries(BaseModel):
    question_no: int
    queries: list[str]


class DocumentReason(BaseModel):
    ref: str
    reason: str


_CONTACT_PERSON = re.compile(r"(?:承\s*辦\s*人|聯\s*絡\s*人)\s*[:：]\s*[^\s，,。；;：:]{1,10}")
_CONTACT_FRAGMENT = re.compile(
    r"(?:承\s*辦\s*人?|聯\s*絡\s*人?|電\s*話|手\s*機|分\s*機|TEL|Tel|tel)\s*[:：]?\s*[\d()（）\-－#＃ ,、，轉分機及]*"
    r"(?:[一二三四五六七八九十][)）])?"
)
_PHONE_NUMBER = re.compile(r"(?<!\d)(?:\(?0\d{1,2}\)?[\s\-－]?\d{3,4}[\s\-－]?\d{3,4}(?:\s*(?:#|轉|分機)\s*\d+)?|09\d{2}[\s\-－]?\d{3}[\s\-－]?\d{3})(?!\d)")


def clean_snippet(text: str, limit: int = 200) -> str:
    """Display-only snippet: phone/mobile numbers and 承辦人/電話/手機/分機 fragments removed."""

    text = _CONTACT_PERSON.sub("", text)
    text = _CONTACT_FRAGMENT.sub("", text)
    text = _PHONE_NUMBER.sub("", text)
    return re.sub(r"\s+", " ", text).strip()[:limit]


def merge_hits(hit_lists: Sequence[Sequence[dict[str, Any]]], cap: int) -> list[dict[str, Any]]:
    """Merge per-query hits by document; rank by best score, then hit count, then first appearance."""

    merged: dict[Any, dict[str, Any]] = {}
    for hits in hit_lists:
        for rank, hit in enumerate(hits):
            score = hit.get("score")
            score = float(score) if score is not None else 1.0 - rank / (len(hits) + 1)
            entry = merged.get(hit["document_id"])
            if entry is None:
                merged[hit["document_id"]] = {"hit": hit, "best": score, "count": 1, "order": len(merged)}
                continue
            entry["count"] += 1
            if score > entry["best"]:
                entry["best"], entry["hit"] = score, hit
    ranked = sorted(merged.values(), key=lambda e: (-e["best"], -e["count"], e["order"]))
    return [entry["hit"] for entry in ranked[:cap]]


class EvidenceItemInput(BaseModel):
    field: Literal["figures", "aim", "status", "dispute", "next_steps"]
    text: str
    source_name: str
    quote: str


class DetailSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    points: list[str]


class OutlineInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    short: list[str]
    detail: list[DetailSection] = []
    dispute_requested: bool = False
    notes: list[str] = []


# ── Workspace rules ─────────────────────────────────────────────────────────


def new_workspace(session_id: UUID) -> ChatQaWorkspace:
    return ChatQaWorkspace(session_id=session_id, documents={"confirmed": False, "used": []})


def clone(workspace: ChatQaWorkspace) -> ChatQaWorkspace:
    """A detached copy; JSON columns are replaced, never mutated in place."""

    return ChatQaWorkspace(
        session_id=workspace.session_id,
        stage=workspace.stage,
        questions=copy.deepcopy(workspace.questions),
        questions_confirmed=workspace.questions_confirmed,
        documents=copy.deepcopy(workspace.documents) or {"confirmed": False, "used": []},
        evidence=copy.deepcopy(workspace.evidence),
        outline=copy.deepcopy(workspace.outline),
        versions=copy.deepcopy(workspace.versions),
        generation=copy.deepcopy(workspace.generation),
        base_version_id=workspace.base_version_id,
        updated_at=workspace.updated_at,
    )


def _question(workspace: ChatQaWorkspace, no: int) -> dict[str, Any]:
    for item in workspace.questions:
        if item["no"] == no:
            return item
    raise QaError("qa_question_not_found", f"沒有第 {no} 題。")


def _ensure_idle(workspace: ChatQaWorkspace) -> None:
    if (workspace.generation or {}).get("job_id"):
        raise QaError("qa_generation_running", "AI 正在撰寫 Word 文件，完成後才能修改。")


def _mark_stale(workspace: ChatQaWorkspace, keys: Sequence[str], reason: str) -> None:
    for key in keys:
        entry = workspace.outline.get(str(key))
        if entry is not None:
            entry["confirmed"] = False
            entry["stale_reason"] = reason


def recompute_stage(workspace: ChatQaWorkspace) -> str:
    nos = [str(item["no"]) for item in workspace.questions]
    if (workspace.generation or {}).get("job_id"):
        stage = "generating"
    elif not workspace.questions or not workspace.questions_confirmed:
        stage = "questions"
    elif not (workspace.documents or {}).get("confirmed"):
        stage = "documents"
    elif not any(no in workspace.outline for no in nos):
        stage = "evidence"
    elif all(workspace.outline.get(no, {}).get("confirmed") for no in nos):
        stage = "ready"
    else:
        stage = "outline"
    workspace.stage = stage
    return stage


def apply_questions(
    workspace: ChatQaWorkspace, edits: Sequence[QuestionEdit], *, confirmed: bool
) -> ChatQaWorkspace:
    _ensure_idle(workspace)
    if not edits:
        raise QaError("qa_questions_empty", "題目清單不可為空。")
    if len(edits) > MAX_QUESTIONS:
        raise QaError("qa_too_many_questions", f"題目最多 {MAX_QUESTIONS} 題。")
    if any(not edit.text.strip() for edit in edits):
        raise QaError("qa_question_blank", "題目內容不可空白。")
    given = [edit.no for edit in edits if edit.no is not None]
    if len(given) != len(set(given)) or any(no < 1 for no in given):
        raise QaError("qa_question_numbers", "題號必須是不重複的正整數。")
    next_no = max(given, default=0) + 1
    items: list[dict[str, Any]] = []
    for index, edit in enumerate(edits):
        if not given:
            no = index + 1
        elif edit.no is not None:
            no = edit.no
        else:
            no, next_no = next_no, next_no + 1
        items.append({"no": no, "text": edit.text.strip(), "note": edit.note.strip()})
    old_text = {item["no"]: item["text"] for item in workspace.questions}
    new_text = {item["no"]: item["text"] for item in items}
    # Evidence and outlines belong to a question's wording: drop them when it is removed or reworded.
    for bucket in (workspace.evidence, workspace.outline):
        for key in list(bucket):
            no = int(key)
            if no not in new_text or old_text.get(no) != new_text[no]:
                del bucket[key]
    workspace.questions = items
    workspace.questions_confirmed = confirmed
    if any(old_text.get(no) != text for no, text in new_text.items()):
        # A new or reworded question may need more material: reopen 資料 (the selection is kept).
        # Checked on every change, not only on confirm: the model usually rewords first, the user confirms later.
        workspace.documents = {**(workspace.documents or {}), "confirmed": False}
    return workspace


def usable_attachments(attachments: Sequence[ChatAttachmentView]) -> list[ChatAttachmentView]:
    return [
        item
        for item in attachments
        if item.kind == ChatAttachmentKind.DOCUMENT.value and item.status == ChatAttachmentStatus.READY.value
    ]


def confirm_documents(
    workspace: ChatQaWorkspace, attachments: Sequence[ChatAttachmentView], ids: Sequence[UUID]
) -> ChatQaWorkspace:
    _ensure_idle(workspace)
    by_id = {item.id: item for item in usable_attachments(attachments)}
    if not ids:
        raise QaError("qa_documents_empty", "請至少選一份資料。")
    unknown = [item for item in ids if item not in by_id]
    if unknown:
        raise QaError("qa_document_not_attached", "所選資料不在這個對話中，或尚無法使用。")
    old = workspace.documents or {}
    used = [
        {"id": str(by_id[item].id), "name": by_id[item].display_name, "source": by_id[item].source}
        for item in dict.fromkeys(ids)
    ]
    removed = {item["id"] for item in old.get("used", [])} - {item["id"] for item in used}
    workspace.documents = {"confirmed": True, "used": used}
    if old.get("candidates"):
        workspace.documents["candidates"] = old["candidates"]
    _mark_stale(workspace, _drop_removed_evidence(workspace, removed), "documents")
    return workspace


def _drop_removed_evidence(workspace: ChatQaWorkspace, removed: set[str]) -> list[str]:
    """Delete evidence citing a removed document; returns the question keys that lost something."""

    hit: list[str] = []
    for key, entry in list(workspace.evidence.items()):
        kept = {f: [i for i in entry.get(f, []) if i["source"]["id"] not in removed] for f in EVIDENCE_FIELDS}
        if all(len(kept[f]) == len(entry.get(f, [])) for f in EVIDENCE_FIELDS):
            continue
        hit.append(key)
        if any(kept.values()):
            workspace.evidence[key] = kept
        else:
            del workspace.evidence[key]
    return hit


def add_used_document(workspace: ChatQaWorkspace, attachment: ChatAttachmentView) -> bool:
    """Bug 1: a document added after 資料 was confirmed is usable at once; True when it was added."""

    docs = workspace.documents or {}
    if not docs.get("confirmed") or attachment not in usable_attachments([attachment]):
        return False
    used = list(docs.get("used", []))
    if any(item["id"] == str(attachment.id) for item in used):
        return False
    used.append({"id": str(attachment.id), "name": attachment.display_name, "source": attachment.source})
    workspace.documents = {**docs, "used": used}
    return True


def allowed_sources(
    workspace: ChatQaWorkspace, attachments: Sequence[ChatAttachmentView]
) -> dict[str, ChatAttachmentView]:
    """Display name -> attachment that evidence may cite: confirmed documents, else any attached one."""

    candidates = usable_attachments(attachments)
    docs = workspace.documents or {}
    if docs.get("confirmed") and docs.get("used"):
        used = {item["id"] for item in docs["used"]}
        candidates = [item for item in candidates if str(item.id) in used]
    return {item.display_name: item for item in candidates}


def _numeric():
    from app.services.legislative_qa import numeric  # lazy: numeric -> document imports this module

    return numeric


def _question_calendar(workspace: ChatQaWorkspace, question_no: int, extra: list[str] | None = None) -> set[tuple[Any, str | None]]:
    """Years, months and days the question (and its outline) states, so they need no quote."""

    texts = [str(_question(workspace, question_no)["text"]), *(extra or [])]
    return _numeric().context_calendar_values(texts)


def _outline_lines(outline: dict[str, Any]) -> list[str]:
    lines = list(outline["short"])
    for section in outline["detail"]:
        lines += [section["title"], *section["points"]]
    return lines


def apply_evidence(
    workspace: ChatQaWorkspace,
    question_no: int,
    items: Sequence[EvidenceItemInput],
    attachments: Sequence[ChatAttachmentView],
) -> ChatQaWorkspace:
    _ensure_idle(workspace)
    _question(workspace, question_no)
    if not items:
        raise QaError("qa_evidence_empty", "沒有可記錄的內容。")
    sources = allowed_sources(workspace, attachments)
    problems: list[str] = []
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        text, quote = item.text.strip(), item.quote.strip()
        source = sources.get(item.source_name.strip())
        if source is None:
            problems.append(f"來源「{item.source_name}」不是這個對話中可用的資料")
        elif not text or not quote:
            problems.append("每一項都必須有內容與出處原文")
        else:
            grouped.setdefault(item.field, []).append(
                {"text": text, "source": {"id": str(source.id), "name": source.display_name}, "quote": quote}
            )
    if problems:
        raise QaError("qa_evidence_rejected", "；".join(dict.fromkeys(problems)) + "。整批未記錄。")
    allowed = _question_calendar(workspace, question_no, _outline_lines(workspace.outline.get(str(question_no)) or {"short": [], "detail": []}))
    numeric = _numeric()
    bare = []
    for number, item in enumerate(items, 1):
        missing = numeric.unsupported_numbers(item.text.strip(), numeric.evidence_values([item.quote.strip()]) | allowed)
        if missing:
            bare.append(f"第 {number} 項摘要中的數字 {'、'.join(missing[:6])}")
    if bare:
        raise QaError(
            "qa_evidence_numbers",
            "；".join(bare) + " 沒有出現在該項的原文引述中。請把含有這些數字的原文段落完整放進 quote（不要用…省略），"
            "或從摘要刪除這些數字後再記錄。整批未記錄。",
        )
    entry = {field: [] for field in EVIDENCE_FIELDS}
    entry.update(workspace.evidence.get(str(question_no), {}))
    entry.update(grouped)  # fields present in this call are replaced, the rest are kept
    workspace.evidence[str(question_no)] = entry
    _mark_stale(workspace, [str(question_no)], "evidence")  # an outline built on older evidence needs re-proposing
    return workspace


def _clean_outline(workspace: ChatQaWorkspace, outline: OutlineInput) -> dict[str, Any]:
    short = [point.strip() for point in outline.short if point.strip()]
    if not short:
        raise QaError("qa_outline_short_empty", "簡答至少要有一個要點。")
    detail = [
        {"title": section.title.strip(), "points": [p.strip() for p in section.points if p.strip()]}
        for section in outline.detail
        if section.title.strip()
    ] or [{"title": title, "points": []} for title in DEFAULT_DETAIL_TITLES]
    has_dispute = any(section["title"] == DISPUTE_TITLE for section in detail)
    if has_dispute and not outline.dispute_requested:
        raise QaError("qa_outline_dispute", "使用者沒有要求時，詳答不放「爭議點」。")
    if outline.dispute_requested and not has_dispute:
        detail.append({"title": DISPUTE_TITLE, "points": []})
    notes = [note.strip() for note in outline.notes if note.strip()]
    return {
        "short": short,
        "detail": detail,
        "dispute_requested": outline.dispute_requested,
        "notes": notes,
        "confirmed": False,
        "stale_reason": None,
    }


def apply_outline(
    workspace: ChatQaWorkspace, question_no: int, outline: OutlineInput, *, confirmed: bool = False,
    check_numbers: bool = False,
) -> ChatQaWorkspace:
    """``check_numbers`` is for the model's proposals only; a person editing the outline is not second-guessed."""

    _ensure_idle(workspace)
    _question(workspace, question_no)
    entry = _clean_outline(workspace, outline)
    bare: list[str] = []
    if check_numbers:
        lines = _outline_lines(entry)
        quotes = [item["quote"] for items in workspace.evidence.get(str(question_no), {}).values() for item in items]
        numeric = _numeric()
        supported = numeric.evidence_values(quotes) | _question_calendar(workspace, question_no, lines)
        bare = [f"「{line[:30]}」的數字 {'、'.join(missing[:6])}" for line in lines if (missing := numeric.unsupported_numbers(line, supported))]
    if bare:
        raise QaError(
            "qa_outline_numbers",
            "大綱中" + "；".join(bare[:5]) + " 沒有出現在這一題已記錄資料的原文引述中。"
            "請先用 record_evidence 記錄 quote 含有這些數字的資料，或把這些數字從大綱刪除。大綱未記錄。",
        )
    entry["confirmed"] = confirmed
    workspace.outline[str(question_no)] = entry
    return workspace


def confirm_outline(workspace: ChatQaWorkspace, question_no: int) -> ChatQaWorkspace:
    _ensure_idle(workspace)
    _question(workspace, question_no)
    entry = workspace.outline.get(str(question_no))
    if entry is None:
        raise QaError("qa_outline_missing", f"第 {question_no} 題還沒有大綱。")
    entry["confirmed"] = True
    entry["stale_reason"] = None
    return workspace


def confirm_all_outlines(workspace: ChatQaWorkspace) -> ChatQaWorkspace:
    _ensure_idle(workspace)
    if not workspace.questions_confirmed or not (workspace.documents or {}).get("confirmed"):
        raise QaError("qa_steps_unconfirmed", "請先確認題目與資料。")
    missing = [item["no"] for item in workspace.questions if str(item["no"]) not in workspace.outline]
    if missing:
        raise QaError("qa_outline_missing", "第 " + "、".join(map(str, missing)) + " 題還沒有大綱。")
    for entry in workspace.outline.values():
        entry["confirmed"] = True
        entry["stale_reason"] = None
    return workspace


# ── Going back to an earlier stage ──────────────────────────────────────────


@dataclass
class RewindOutcome:
    stage: str
    nos: list[int]  # the questions the rewind is about
    cards: list[dict[str, Any]]

    @property
    def label(self) -> str:
        return REWIND_LABELS[self.stage]


def _rewind_targets(workspace: ChatQaWorkspace, question_nos: Sequence[int] | None) -> list[int]:
    nos = list(dict.fromkeys(question_nos)) if question_nos else [item["no"] for item in workspace.questions]
    for no in nos:
        _question(workspace, no)
    return nos


def rewind(
    workspace: ChatQaWorkspace, stage: str, question_nos: Sequence[int] | None = None,
    attachments: Sequence[ChatAttachmentView] = (),
) -> RewindOutcome:
    """Reopen ``stage`` without deleting anything: later stages are un-confirmed and marked stale."""

    _ensure_idle(workspace)
    if stage not in REWIND_STAGES:
        raise QaError("qa_rewind_stage", "只能回到題目、資料、整理或架構。")
    if not workspace.questions_confirmed:
        raise QaError("qa_steps_unconfirmed", "題目還沒有確認，不需要回到前面的階段。")
    nos = _rewind_targets(workspace, question_nos)
    if stage == "questions":
        workspace.questions_confirmed = False
    elif stage == "documents":
        workspace.documents = {**(workspace.documents or {}), "confirmed": False}
    elif stage == "evidence":
        _mark_stale(workspace, [str(no) for no in nos], "evidence")
    else:
        nos = [no for no in nos if str(no) in workspace.outline]
        if not nos:
            raise QaError("qa_outline_missing", "還沒有大綱可以重新確認。")
        for no in nos:
            workspace.outline[str(no)]["confirmed"] = False
    return RewindOutcome(stage, nos, _rewind_cards(workspace, stage, nos, attachments))


def _rewind_cards(
    workspace: ChatQaWorkspace, stage: str, nos: Sequence[int], attachments: Sequence[ChatAttachmentView]
) -> list[dict[str, Any]]:
    if stage == "questions":
        return [questions_card(workspace)]
    if stage == "documents":
        return [documents_card(workspace, attachments)]
    return [outline_card(workspace, no) for no in nos if str(no) in workspace.outline]


def documents_card(workspace: ChatQaWorkspace, attachments: Sequence[ChatAttachmentView]) -> dict[str, Any]:
    """The 資料 card rebuilt from the last suggestions, else from what is attached."""

    docs = workspace.documents or {}
    usable = usable_attachments(attachments)
    attached = {str(item.id) for item in usable}
    items = copy.deepcopy(docs.get("candidates") or [])
    for item in items:
        for candidate in item["candidates"]:
            candidate["attached"] = candidate["id"] in attached
    if not items:
        files = [{"id": str(a.id), "name": a.display_name, "snippet": "", "attached": True} for a in usable]
        items = [
            {"question_no": q["no"], "question_text": q["text"], "candidates": copy.deepcopy(files)}
            for q in workspace.questions
        ]
    return {
        "kind": "documents",
        "data": {"items": items, "confirmed": False, "used": [item["id"] for item in docs.get("used", [])]},
    }


def rewind_guidance(outcome: RewindOutcome) -> str:
    nos = "、".join(map(str, outcome.nos))
    head = f"已回到「{outcome.label}」，後面階段的內容保留但需要重新確認。"
    if outcome.stage == "questions":
        return head + "題目清單卡片已重新開放修改，請使用者修改並確認；不要自己確認。"
    if outcome.stage == "documents":
        return head + "資料挑選卡片已重新顯示，請使用者重新勾選、上傳並確認；確認前不要整理資料。"
    if outcome.stage == "evidence":
        return head + (
            f"請重新讀取資料並整理第 {nos} 題（record_evidence），整理完就結束這一回合，"
            "請使用者檢視後按「確認整理，開始擬定架構」或回覆「繼續」；使用者確認前不要呼叫 propose_outline。"
        )
    return head + f"第 {nos} 題的大綱已改為待確認並顯示卡片；請依使用者的意見用 propose_outline 調整，或請使用者在卡片上確認。"


# ── Read model and cards ────────────────────────────────────────────────────


def _documents_read(docs: dict[str, Any]) -> dict[str, Any]:
    read = {"confirmed": bool(docs.get("confirmed")), "used": copy.deepcopy(docs.get("used", []))}
    if docs.get("candidates"):
        read["candidates"] = copy.deepcopy(docs["candidates"])
    return read


def to_read(workspace: ChatQaWorkspace) -> dict[str, Any]:
    docs = workspace.documents or {}
    return {
        "stage": workspace.stage,
        "questions": {"items": copy.deepcopy(workspace.questions), "confirmed": workspace.questions_confirmed},
        "documents": _documents_read(docs),
        "evidence": copy.deepcopy(workspace.evidence),
        "outline": {k: {"stale_reason": None, **copy.deepcopy(v)} for k, v in workspace.outline.items()},
        "versions": copy.deepcopy(workspace.versions),
        "generation": copy.deepcopy(workspace.generation or {}),
        "base_version_id": workspace.base_version_id,
        "updated_at": workspace.updated_at,
    }


def questions_card(workspace: ChatQaWorkspace) -> dict[str, Any]:
    return {
        "kind": "questions",
        "data": {"items": copy.deepcopy(workspace.questions), "confirmed": workspace.questions_confirmed},
    }


def evidence_card(workspace: ChatQaWorkspace, question_no: int) -> dict[str, Any]:
    question = _question(workspace, question_no)
    return {
        "kind": "evidence",
        "data": {
            "question_no": question_no,
            "question_text": question["text"],
            "evidence": copy.deepcopy(workspace.evidence.get(str(question_no), {})),
        },
    }


def outline_card(workspace: ChatQaWorkspace, question_no: int) -> dict[str, Any]:
    question = _question(workspace, question_no)
    outline = copy.deepcopy(workspace.outline[str(question_no)])
    outline.setdefault("stale_reason", None)
    return {
        "kind": "outline",
        "data": {"question_no": question_no, "question_text": question["text"], "outline": outline},
    }


# ── Instructions and turn context ───────────────────────────────────────────


def load_instructions() -> str:
    return INSTRUCTIONS_PATH.read_text(encoding="utf-8").strip()


def render_context(workspace: ChatQaWorkspace | None) -> str:
    """The workspace for the model, compact and free of identifiers."""

    workspace = workspace or new_workspace(UUID(int=0))
    stage = recompute_stage(clone(workspace))
    lines = [f"【立院QA 工作區】目前階段：{STAGE_LABELS[stage]}"]
    if not workspace.questions:
        lines.append("題目：尚未設定。")
    else:
        state = "已確認" if workspace.questions_confirmed else "尚未確認（等使用者在卡片上確認）"
        lines.append(f"題目（{state}）：")
        for item in workspace.questions:
            note = f"（備註：{item['note']}）" if item.get("note") else ""
            lines.append(f"{item['no']}. {item['text']}{note}")
    docs = workspace.documents or {}
    names = "、".join(f"【{item['name']}】" for item in docs.get("used", []))
    if docs.get("confirmed"):
        lines.append("資料：已確認使用 " + names)
    elif docs.get("used"):
        lines.append(f"資料（尚未確認，使用者正在重新選擇）：原本選用 {names}；等使用者在卡片上確認。")
    else:
        lines.append("資料：使用者尚未確認要用哪些資料。")
    ai_versions = [item for item in workspace.versions if item.get("kind") == "ai"]
    if ai_versions:
        lines.append(
            f"Word 文件：已有 {len(ai_versions)} 個 AI 撰寫的版本（可用 revise_document 修改某一題的簡答或詳答）。"
        )
    for item in workspace.questions:
        entry = workspace.evidence.get(str(item["no"]))
        if entry:
            lines.append(f"第 {item['no']} 題整理：")
            for field in EVIDENCE_FIELDS:
                for evidence in entry.get(field, []):
                    lines.append(f"- {EVIDENCE_LABELS[field]}：{evidence['text']}（【{evidence['source']['name']}】）")
        outline = workspace.outline.get(str(item["no"]))
        if outline:
            stale = STALE_LABELS.get(outline.get("stale_reason") or "")
            note = f"（大綱待重新確認：{stale}）" if stale else ""
            lines.append(f"第 {item['no']} 題大綱（{'已確認' if outline['confirmed'] else '待確認'}）{note}：")
            lines.append("簡答：" + "；".join(outline["short"]))
            for section in outline["detail"]:
                lines.append(f"詳答／{section['title']}：" + "；".join(section["points"]))
            if outline.get("notes"):
                lines.append("備註（不放入答詢內容）：" + "；".join(outline["notes"]))
    return "\n".join(lines)


# ── The model's tools ───────────────────────────────────────────────────────


def build_tools(
    runtime: SkillRuntime,
    attachments: Sequence[ChatAttachmentView],
    search: SearchFn,
    emit: EmitFn,
    tool_labels: dict[str, str],
    finalizers: list[Callable[[], None]] | None = None,
) -> list[FunctionTool]:
    repository = runtime.repository
    session_id = runtime.session_id
    # Suggested documents wait here until the model describes them (or the run ends).
    pending: dict[str, Any] = {}

    def flush_documents() -> None:
        card = pending.pop("card", None)
        if card is not None:
            emit("documents", card)

    if finalizers is not None:
        finalizers.append(flush_documents)

    async def load() -> ChatQaWorkspace:
        stored = await repository.get_qa_workspace(session_id)
        return clone(stored) if stored is not None else new_workspace(session_id)

    async def save(workspace: ChatQaWorkspace) -> None:
        recompute_stage(workspace)
        await repository.save_qa_workspace(workspace)

    async def set_questions(ctx: ToolContext, questions: list[ToolQuestion]) -> str:
        """Record the list of questions the user may be asked, replacing the previous list.

        Args:
            questions: Every question in order, each with its text and an optional note
                (empty string when none). Numbers are assigned automatically.
        """

        try:
            workspace = apply_questions(
                await load(), [QuestionEdit(text=q.text, note=q.note) for q in questions], confirmed=False
            )
        except QaError as error:
            tool_labels[ctx.tool_call_id] = error.message
            return error.message
        await save(workspace)
        emit("questions", questions_card(workspace)["data"])
        tool_labels[ctx.tool_call_id] = f"整理出 {len(workspace.questions)} 題"
        return f"已列出 {len(workspace.questions)} 題，題目清單卡片已顯示；請使用者確認或修改後再往下。"

    async def suggest_documents(
        ctx: ToolContext, question_nos: list[int], queries: list[QuestionQueries] | None = None
    ) -> str:
        """Find knowledge-base documents that may help answer the questions. Does not attach anything.

        Args:
            question_nos: The question numbers to search for; empty means every question.
            queries: For each question, 2-4 distinct search queries (question number plus query strings).
                Questions without queries are searched with their own text.
        """

        workspace = await load()
        if not workspace.questions_confirmed:
            tool_labels[ctx.tool_call_id] = "題目尚未確認"
            return "題目還沒有被使用者確認，請先請使用者確認題目清單。"
        wanted = [q for q in workspace.questions if not question_nos or q["no"] in question_nos]
        if not wanted:
            tool_labels[ctx.tool_call_id] = "找不到指定的題目"
            return "沒有符合的題號。"
        by_question: dict[int, list[str]] = {}
        for entry in queries or []:
            cleaned = [item.strip() for item in entry.queries if item.strip()]
            by_question.setdefault(entry.question_no, []).extend(cleaned)
        attached_ids = {item.id for item in attachments}
        flush_documents()
        card_items: list[dict[str, Any]] = []
        lines: list[str] = []
        refs: dict[str, str] = {}
        by_ref: dict[str, list[dict[str, Any]]] = {}
        for question in wanted:
            terms = list(dict.fromkeys(by_question.get(question["no"], [])))[:MAX_QUERIES_PER_QUESTION]
            terms = terms or [question["text"]]
            hit_lists = await asyncio.gather(*(search(term, SEARCH_HITS_PER_QUERY) for term in terms))
            candidates = [
                {
                    "id": str(hit["document_id"]),
                    "name": hit["name"],
                    "snippet": clean_snippet(hit["snippet"]),
                    "attached": hit["document_id"] in attached_ids,
                }
                for hit in merge_hits(hit_lists, MAX_CANDIDATES_PER_QUESTION)
            ]
            card_items.append(
                {"question_no": question["no"], "question_text": question["text"], "candidates": candidates}
            )
            entries = []
            for candidate in candidates:
                ref = refs.setdefault(candidate["id"], f"D{len(refs) + 1}")
                by_ref.setdefault(ref, []).append(candidate)
                entries.append(f"  {ref}【{candidate['name']}】{candidate['snippet']}")
            lines.append(f"第 {question['no']} 題：" + ("\n" + "\n".join(entries) if entries else "（沒有找到相關資料）"))
        pending["card"] = {"items": card_items, "confirmed": bool((workspace.documents or {}).get("confirmed"))}
        workspace.documents = {**(workspace.documents or {}), "candidates": copy.deepcopy(card_items)}
        await save(workspace)
        pending["by_ref"] = by_ref
        tool_labels[ctx.tool_call_id] = f"為 {len(wanted)} 題找資料"
        return "\n".join(lines) + "\n資料挑選卡片尚未顯示；請接著呼叫 describe_documents，用編號（如 D1）為每份資料寫一句說明。"

    async def describe_documents(ctx: ToolContext, items: list[DocumentReason]) -> str:
        """Attach a one-line plain-language reason to each suggested document and show the selection card.

        Args:
            items: One entry per document: ref is its short code from suggest_documents (such as D1);
                reason says what the document is and why it helps the question, based only on its name
                and snippet (no invented numbers), within about 60 characters.
        """

        by_ref: dict[str, list[dict[str, Any]]] = pending.get("by_ref", {})
        described = 0
        for item in items:
            reason = item.reason.strip()[:MAX_REASON_CHARS]
            targets = by_ref.get(item.ref.strip().upper())
            if not reason or not targets:
                continue
            for candidate in targets:
                candidate["reason"] = reason
            described += 1
        if "card" not in pending:
            tool_labels[ctx.tool_call_id] = "沒有待說明的資料"
            return "目前沒有待說明的資料，請先呼叫 suggest_documents。"
        card_items = copy.deepcopy(pending["card"]["items"])
        flush_documents()
        pending.pop("by_ref", None)
        workspace = await load()
        workspace.documents = {**(workspace.documents or {}), "candidates": card_items}
        await save(workspace)
        tool_labels[ctx.tool_call_id] = f"說明 {described} 份資料"
        return "資料挑選卡片已顯示；請使用者勾選、上傳並確認。"

    async def record_evidence(ctx: ToolContext, question_no: int, items: list[EvidenceItemInput]) -> str:
        """Record organised evidence for one question. Every item needs its source and the supporting quote.

        Args:
            question_no: The question number.
            items: Evidence items. field is one of figures (數據), aim (政策目的),
                status (辦理現況), dispute (爭議), next_steps (後續工作). source_name must be
                the exact name of a document attached to this conversation; quote is the
                supporting text copied from that document. Fields included here replace
                what was recorded before for those fields.
        """

        workspace = await load()
        try:
            apply_evidence(workspace, question_no, items, attachments)
        except QaError as error:
            tool_labels[ctx.tool_call_id] = (
                "資料數字未附原文，重新整理" if error.code == "qa_evidence_numbers" else "未記錄：" + error.message[:40]
            )
            return error.message
        await save(workspace)
        emit("evidence", evidence_card(workspace, question_no)["data"])
        tool_labels[ctx.tool_call_id] = f"記錄第 {question_no} 題整理"
        return (
            f"第 {question_no} 題的整理已記錄（{len(items)} 項），卡片會在這一回合結束後顯示。"
            "每一題都記錄完後就結束這一回合，請使用者檢視後按「確認整理，開始擬定架構」或回覆「繼續」；"
            "使用者確認前不要呼叫 propose_outline。"
        )

    async def propose_outline(
        ctx: ToolContext,
        question_no: int,
        short: list[str],
        detail: list[DetailSection],
        dispute_requested: bool,
        notes: list[str] | None = None,
    ) -> str:
        """Propose the answer outline for one question; the user confirms it on the card.

        Args:
            question_no: The question number.
            short: 簡答 points (short answer), the key points in order.
            detail: 詳答 sections with their points; pass an empty list to use the defaults
                背景說明 / 目前辦理情形 / 未來工作重點.
            dispute_requested: True only if the user asked for a 爭議點 section.
            notes: 備註／待補, for the user/drafter only: verification steps, caveats, data still
                needed, writing instructions. short/detail must contain only answer text addressed
                to the committee in 本署 voice: no instructions about how to write, no verification
                steps, no requests to the user. Put all of those here instead.
        """

        workspace = await load()
        try:
            apply_outline(
                workspace,
                question_no,
                OutlineInput(short=short, detail=detail, dispute_requested=dispute_requested, notes=notes or []),
                check_numbers=True,
            )
        except QaError as error:
            tool_labels[ctx.tool_call_id] = (
                "大綱數字缺原文，重新調整" if error.code == "qa_outline_numbers" else "未記錄：" + error.message[:40]
            )
            return error.message
        await save(workspace)
        emit("outline", outline_card(workspace, question_no)["data"])
        tool_labels[ctx.tool_call_id] = f"第 {question_no} 題大綱"
        return f"第 {question_no} 題大綱已提出，等使用者確認；目前還不會開始產製。"

    async def revise_document(
        ctx: ToolContext, question_no: int, part: Literal["short", "detail", "both"], instruction: str,
        section: int | None = None,
    ) -> str:
        """Start a scoped revision of the latest AI-written Word version: one question's 簡答 and/or 詳答.

        Args:
            question_no: The question number to revise.
            part: short (簡答), detail (詳答) or both.
            instruction: The user's wording preference in their own words (tone, emphasis, what to drop),
                for example 改得肯定一點，但不能說有編列預算. Pass the user's constraints along verbatim.
            section: Optional 1-based section number inside that part when the user points at one section
                (only with part short or detail); omit to revise the whole part.
        """

        if runtime.revise is None:
            tool_labels[ctx.tool_call_id] = "目前無法修改文件"
            return "目前無法啟動文件修改。"
        try:
            await runtime.revise(question_no, part, None if section is None else section - 1, instruction)
        except QaError as error:
            tool_labels[ctx.tool_call_id] = "未修改：" + error.message[:40]
            return error.message
        except Exception as error:
            detail = getattr(error, "detail", None)
            message = detail.get("message") if isinstance(detail, dict) else None
            tool_labels[ctx.tool_call_id] = "未修改：" + (message or "暫時無法使用")[:40]
            return message or "文件修改暫時無法使用，請稍後再試。"
        tool_labels[ctx.tool_call_id] = f"修改第 {question_no} 題"
        return "已開始修改，完成後會成為 Word 文件卡片中的新版本；請告訴使用者稍候，不要重複啟動，也不要自己撰寫答案。"

    async def rewind_stage(
        ctx: ToolContext, stage: Literal["questions", "documents", "evidence", "outline"],
        question_nos: list[int] | None = None,
    ) -> str:
        """Go back to an earlier stage when the user wants to redo it. Nothing is deleted.

        Args:
            stage: questions (題目), documents (資料), evidence (整理) or outline (架構).
            question_nos: For evidence or outline, only these questions; omit for every question.
        """

        workspace = await load()
        try:
            outcome = rewind(workspace, stage, question_nos, attachments)
        except QaError as error:
            tool_labels[ctx.tool_call_id] = "未回到前一階段：" + error.message[:40]
            return error.message
        await save(workspace)
        flush_documents()
        for card in outcome.cards:
            emit(card["kind"], card["data"])
        tool_labels[ctx.tool_call_id] = f"回到「{outcome.label}」"
        return rewind_guidance(outcome)

    descriptions = {
        TOOL_SET_QUESTIONS: ("set_questions", set_questions, "把使用者要準備的題目整理成清單（會取代舊清單），並顯示題目清單卡片。"),
        TOOL_SUGGEST_DOCUMENTS: ("suggest_documents", suggest_documents, "針對每一題搜尋知識庫，列出可能有用的資料供使用者勾選；不會自動附加。"),
        TOOL_DESCRIBE_DOCUMENTS: (
            "describe_documents", describe_documents,
            "為 suggest_documents 列出的每份資料寫一句白話說明（是什麼資料、為何對該題有幫助），並顯示資料挑選卡片。",
        ),
        TOOL_RECORD_EVIDENCE: ("record_evidence", record_evidence, "記錄某一題整理出的數據、政策目的、辦理現況、爭議與後續工作，每項都要附來源文件與原文。"),
        TOOL_PROPOSE_OUTLINE: ("propose_outline", propose_outline, "提出某一題的簡答與詳答大綱，讓使用者確認。"),
        TOOL_REVISE_DOCUMENT: (
            "revise_document", revise_document,
            "文件已有 AI 版本後，依使用者的意見只修改某一題的簡答或詳答（可指定段落）；會產生新版本，不會改動其他部分。",
        ),
        TOOL_REWIND_STAGE: (
            "rewind_stage", rewind_stage,
            "使用者想重做前面的階段（改題目、換資料、重新整理、調整大綱）時使用；內容保留，後面的階段改為待確認，並顯示新的卡片。",
        ),
    }
    return [
        function_tool(fn, name_override=name, description_override=description, strict_mode=False)
        for name, fn, description in (
            (tool_name, entry[1], entry[2]) for tool_name, entry in descriptions.items()
        )
    ]


__all__ = [name for name in dir() if not name.startswith("_") and name.isupper()] + [
    "QaError", "SkillRuntime", "QuestionEdit", "EvidenceItemInput", "DetailSection", "OutlineInput",
    "apply_questions", "confirm_documents", "rewind", "rewind_guidance", "documents_card", "add_used_document", "RewindOutcome",
    "REWIND_STAGES", "apply_evidence", "apply_outline", "confirm_outline",
    "confirm_all_outlines", "recompute_stage", "to_read", "render_context", "build_tools",
    "new_workspace", "clone", "clean_snippet", "merge_hits", "QuestionQueries", "DocumentReason", "load_instructions", "usable_attachments",
]
