"use client";

import { useEffect, useRef, useState } from "react";
import { appZoneParts, parseServerTime, serverTimeMs } from "../../../lib/datetime";
import type { ReactNode } from "react";
import { Check, ChevronDown, CircleAlert, Download, FileText, Loader2, Plus, Trash2, Upload } from "lucide-react";
import { ApiError } from "../../../lib/api/client";
import { cn } from "../../../lib/utils";
import { artifactDownloadUrl } from "../../../lib/api/artifacts";
import { QA_EVIDENCE_GROUPS } from "../../../lib/api/qa";
import type {
    QaCard,
    QaDocumentsCardData,
    QaIssue,
    QaIssueKind,
    QaEvidenceCardData,
    QaEvidenceGroup,
    QaOutline,
    QaOutlineCardData,
    QaQuestion,
    QaQuestionsCardData,
    QaVersion,
    QaWorkspace,
} from "../../../lib/api/qa";
import type { useQaSkill } from "../../../lib/hooks/useQaSkill";
import { Badge } from "../../ui/badge";
import { Button } from "../../ui/button";
import { Checkbox } from "../../ui/checkbox";
import { Input } from "../../ui/input";
import { Textarea } from "../../ui/textarea";

export type QaController = ReturnType<typeof useQaSkill>;

const GROUP_LABELS: Record<QaEvidenceGroup, string> = {
    figures: "數據",
    aim: "政策目的",
    status: "辦理現況",
    dispute: "爭議",
    next_steps: "後續工作",
};

const TITLES: Record<QaCard["kind"], string> = {
    questions: "題目清單",
    documents: "參考資料",
    evidence: "資訊整理",
    outline: "答題架構",
};

/** Runs a card action, keeping its busy flag and the server's inline error message. */
export function useRun() {
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const run = async (action: () => Promise<unknown>) => {
        setBusy(true);
        setError(null);
        try {
            await action();
            return true;
        } catch (caught) {
            setError(caught instanceof ApiError ? caught.message : "操作失敗，請稍後再試。");
            return false;
        } finally {
            setBusy(false);
        }
    };
    return { busy, error, run };
}

export function ErrorLine({ message }: { message: string | null }) {
    if (!message) return null;
    return (
        <div role="alert" className="flex items-center gap-1.5 text-xs text-destructive">
            <CircleAlert size={13} aria-hidden="true" />{message}
        </div>
    );
}

function ConfirmedBadge() {
    return <Badge variant="secondary" className="shrink-0"><Check size={11} aria-hidden="true" />已確認</Badge>;
}

/** Older snapshots collapse to one line; the newest card of a kind is open and actionable. */
function CardShell({ kind, readOnly, badge, children }: {
    kind: QaCard["kind"];
    readOnly: boolean;
    badge?: ReactNode;
    children: ReactNode;
}) {
    const title = TITLES[kind];
    if (readOnly) {
        return (
            <details data-qa-card={kind} data-qa-readonly="true" className="group mt-3 rounded-xl border border-border/60 bg-muted/30 px-3 py-2 text-sm">
                <summary className="flex cursor-pointer list-none items-center gap-1.5 text-xs text-muted-foreground [&::-webkit-details-marker]:hidden">
                    <ChevronDown size={13} className="transition-transform group-open:rotate-180" aria-hidden="true" />
                    {title}（較早版本）
                </summary>
                <div className="mt-2 flex flex-col gap-2">{children}</div>
            </details>
        );
    }
    return (
        <section data-qa-card={kind} aria-label={title} className="mt-3 flex min-w-0 scroll-mt-14 flex-col gap-3 rounded-2xl border border-border bg-card p-3 text-sm sm:p-4">
            <div className="flex items-center justify-between gap-2">
                <h3 className="text-sm font-semibold">{title}</h3>
                {badge}
            </div>
            {children}
        </section>
    );
}

// ---------------------------------------------------------------- questions

function QuestionsCard({ data, live, readOnly, qa }: {
    data: QaQuestionsCardData; live: QaWorkspace | null; readOnly: boolean; qa: QaController;
}) {
    const source = !readOnly && live ? live.questions : data;
    const confirmed = Boolean(source.confirmed);
    const items = source.items ?? [];
    const [editing, setEditing] = useState<QaQuestion[] | null>(null);
    const { busy, error, run } = useRun();
    const payload = (rows: QaQuestion[]) => rows.map((row) => ({ no: row.no, text: row.text, note: row.note }));
    const update = (index: number, patch: Partial<QaQuestion>) =>
        setEditing((rows) => rows?.map((row, i) => (i === index ? { ...row, ...patch } : row)) ?? rows);

    return (
        <CardShell kind="questions" readOnly={readOnly} badge={confirmed ? <ConfirmedBadge /> : undefined}>
            {editing ? (
                <div className="flex flex-col gap-2">
                    {editing.map((row, index) => (
                        <div key={index} className="flex flex-col gap-1.5 rounded-lg border border-border/60 p-2">
                            <div className="flex items-center gap-2">
                                <span className="shrink-0 text-xs text-muted-foreground">第 {index + 1} 題</span>
                                <Input aria-label={`第 ${index + 1} 題題目`} value={row.text}
                                    onChange={(event) => update(index, { text: event.target.value })} />
                                <Button type="button" variant="ghost" size="icon-sm" aria-label={`刪除第 ${index + 1} 題`}
                                    onClick={() => setEditing((rows) => rows?.filter((_, i) => i !== index) ?? rows)}>
                                    <Trash2 />
                                </Button>
                            </div>
                            <Input aria-label={`第 ${index + 1} 題備註`} placeholder="備註（選填）" value={row.note ?? ""}
                                onChange={(event) => update(index, { note: event.target.value })} />
                        </div>
                    ))}
                    <div className="flex flex-wrap gap-2">
                        <Button type="button" variant="outline" size="sm"
                            onClick={() => setEditing((rows) => [...(rows ?? []), { no: 0, text: "", note: "" }])}>
                            <Plus /> 新增題目
                        </Button>
                        <Button type="button" size="sm" disabled={busy || !editing.some((row) => row.text.trim())}
                            onClick={async () => {
                                const rows = editing.filter((row) => row.text.trim());
                                const ok = await run(() => qa.saveQuestions(rows.map((row) => ({
                                    no: row.no || undefined, text: row.text.trim(), note: row.note?.trim() || undefined,
                                })), false));
                                if (ok) setEditing(null);
                            }}>
                            儲存
                        </Button>
                        <Button type="button" variant="ghost" size="sm" onClick={() => setEditing(null)}>取消</Button>
                    </div>
                </div>
            ) : (
                <ol className="flex list-none flex-col gap-2">
                    {items.map((item) => (
                        <li key={item.no} className="flex gap-2">
                            <span className="shrink-0 font-medium tabular-nums text-muted-foreground">{item.no}.</span>
                            <div className="min-w-0 break-words">
                                <div>{item.text}</div>
                                {item.note && <div className="text-xs text-muted-foreground">{item.note}</div>}
                            </div>
                        </li>
                    ))}
                </ol>
            )}
            {!readOnly && !editing && !confirmed && (
                <div className="flex flex-wrap gap-2">
                    <Button type="button" size="sm" disabled={busy || !items.length}
                        onClick={() => void run(() => qa.saveQuestions(payload(items), true))}>
                        確認
                    </Button>
                    <Button type="button" variant="outline" size="sm" disabled={busy}
                        onClick={() => setEditing(items.map((item) => ({ ...item })))}>
                        編輯
                    </Button>
                </div>
            )}
            <ErrorLine message={error} />
        </CardShell>
    );
}

// ---------------------------------------------------------------- documents

/** Name, shared-question note, the model's reason, and the raw snippet (behind a toggle once a reason exists). */
function CandidateText({ candidate, otherQuestions }: {
    candidate: QaDocumentsCardData["items"][number]["candidates"][number]; otherQuestions: number[];
}) {
    const snippet = !candidate.snippet ? null : candidate.reason ? (
        <details className="text-xs text-muted-foreground">
            <summary className="cursor-pointer">原文片段</summary>
            <span className="block break-words">{candidate.snippet}</span>
        </details>
    ) : (
        <span className="line-clamp-2 break-words text-xs text-muted-foreground">{candidate.snippet}</span>
    );
    return (
        <span className="min-w-0">
            <span className="block break-words font-medium">{candidate.name}</span>
            {otherQuestions.length > 0 && (
                <span data-shared-document="true" className="block text-xs text-muted-foreground">
                    同一份資料，也出現在第 {otherQuestions.join("、")} 題（勾選會同時套用）
                </span>
            )}
            {candidate.reason && (
                <span data-document-reason="true" className="block break-words text-sm text-muted-foreground">{candidate.reason}</span>
            )}
            {snippet}
        </span>
    );
}

function DocumentsCard({ data, live, readOnly, qa, onUploadFiles }: {
    data: QaDocumentsCardData; live: QaWorkspace | null; readOnly: boolean; qa: QaController;
    onUploadFiles?: (files: File[]) => Promise<unknown> | void;
}) {
    const confirmed = !readOnly && live ? live.documents.confirmed : Boolean(data.confirmed);
    const attached = new Set(qa.sessionAttachments.map((item) => item.id));
    const fileInput = useRef<HTMLInputElement>(null);
    const { busy, error, run } = useRun();
    const candidateIds = new Set(data.items.flatMap((item) => item.candidates.map((c) => c.id)));
    const questionsOf = new Map<string, number[]>();
    data.items.forEach((item) => item.candidates.forEach((c) =>
        questionsOf.set(c.id, [...(questionsOf.get(c.id) ?? []), item.question_no])));
    const uploads = qa.sessionAttachments.filter((item) => !candidateIds.has(item.id));

    return (
        <CardShell kind="documents" readOnly={readOnly} badge={confirmed ? <ConfirmedBadge /> : undefined}>
            {data.items.map((item) => (
                <div key={item.question_no} className="flex flex-col gap-1.5">
                    <div className="text-xs font-medium text-muted-foreground">第 {item.question_no} 題　{item.question_text}</div>
                    {item.candidates.length === 0 && <div className="text-xs text-muted-foreground">沒有找到相關資料。</div>}
                    {item.candidates.map((candidate) => {
                        const checked = readOnly ? candidate.attached : attached.has(candidate.id);
                        return (
                            <div key={candidate.id} className="flex items-start gap-2 rounded-lg border border-border/60 p-2">
                                <Checkbox aria-label={candidate.name} checked={checked}
                                    disabled={readOnly || confirmed || busy}
                                    onCheckedChange={(next) => void run(() => qa.toggleDocument(candidate.id, Boolean(next)))}
                                    className="mt-0.5" />
                                <CandidateText candidate={candidate}
                                    otherQuestions={(questionsOf.get(candidate.id) ?? []).filter((no) => no !== item.question_no)} />
                            </div>
                        );
                    })}
                </div>
            ))}
            {!readOnly && uploads.length > 0 && (
                <div className="flex flex-wrap gap-1.5" aria-label="已加入的檔案">
                    {uploads.map((item) => (
                        <span key={item.id} className="inline-flex max-w-full items-center gap-1 rounded-lg border border-border px-2 py-1 text-xs">
                            <FileText size={13} className="shrink-0 text-muted-foreground" aria-hidden="true" />
                            <span className="truncate">{item.display_name}</span>
                        </span>
                    ))}
                </div>
            )}
            {!readOnly && !confirmed && (
                <div className="flex flex-wrap gap-2">
                    <Button type="button" variant="outline" size="sm" disabled={busy || !onUploadFiles}
                        onClick={() => fileInput.current?.click()}>
                        <Upload /> 上傳檔案
                    </Button>
                    <input ref={fileInput} type="file" multiple hidden accept=".pdf,.docx,.txt,.md"
                        data-testid="qa-upload-input"
                        onChange={(event) => {
                            const files = Array.from(event.target.files || []);
                            if (files.length) void run(async () => { await onUploadFiles?.(files); });
                            event.target.value = "";
                        }} />
                    <Button type="button" size="sm" disabled={busy || qa.sessionAttachments.length === 0}
                        onClick={() => void run(() => qa.confirmDocuments())}>
                        確認使用這些資料
                    </Button>
                </div>
            )}
            <ErrorLine message={error} />
        </CardShell>
    );
}

// ---------------------------------------------------------------- evidence

function EvidenceCard({ data, readOnly, live, qa, showConfirm }: {
    data: QaEvidenceCardData; readOnly: boolean; live: QaWorkspace | null; qa: QaController; showConfirm: boolean;
}) {
    // The last 整理 card carries the go-ahead for 架構, while every question still waits at 整理.
    const canConfirm = showConfirm && !readOnly && (live?.stage === "evidence" || live?.stage === "outline")
        && live.questions.items.every((q) => live.evidence?.[String(q.no)]);
    return (
        <CardShell kind="evidence" readOnly={readOnly}>
            <details open={!readOnly} className="group">
                <summary className="flex cursor-pointer list-none items-center gap-1.5 font-medium [&::-webkit-details-marker]:hidden">
                    <ChevronDown size={14} className="shrink-0 transition-transform group-open:rotate-180" aria-hidden="true" />
                    <span className="min-w-0 break-words">第 {data.question_no} 題　{data.question_text}</span>
                </summary>
                <div className="mt-2 flex flex-col gap-3">
                    {QA_EVIDENCE_GROUPS.map((group) => {
                        const entries = data.evidence?.[group] ?? [];
                        return (
                            <div key={group} className="flex flex-col gap-1.5">
                                <div className="text-xs font-semibold text-muted-foreground">{GROUP_LABELS[group]}</div>
                                {entries.length === 0 && <div className="text-xs text-muted-foreground">無</div>}
                                {entries.map((entry, index) => (
                                    <div key={index} className="flex flex-col gap-1 rounded-lg bg-muted/40 p-2">
                                        <div className="break-words">{entry.text}</div>
                                        <div className="flex min-w-0 flex-col gap-1">
                                            <span className="inline-flex max-w-full items-center gap-1 self-start rounded-md border border-border bg-card px-1.5 py-0.5 text-xs">
                                                <FileText size={12} className="shrink-0 text-muted-foreground" aria-hidden="true" />
                                                <span className="truncate">{entry.source.name}</span>
                                            </span>
                                            {entry.quote && (
                                                <details className="text-xs text-muted-foreground">
                                                    <summary className="cursor-pointer">查看原文</summary>
                                                    <p className="mt-1 break-words">{entry.quote}</p>
                                                </details>
                                            )}
                                        </div>
                                    </div>
                                ))}
                            </div>
                        );
                    })}
                </div>
            </details>
            {canConfirm && (
                <Button type="button" size="sm" className="self-start" onClick={qa.confirmEvidence}>
                    確認整理，開始擬定架構
                </Button>
            )}
        </CardShell>
    );
}

// ---------------------------------------------------------------- outline

function OutlineView({ outline }: { outline: QaOutline }) {
    return (
        <div className="flex flex-col gap-3">
            <div>
                <div className="mb-1 text-xs font-semibold text-muted-foreground">簡答要點</div>
                <ul className="list-disc space-y-1 pl-5">
                    {outline.short.map((point, index) => <li key={index} className="break-words">{point}</li>)}
                </ul>
            </div>
            <div>
                <div className="mb-1 text-xs font-semibold text-muted-foreground">詳答</div>
                <div className="flex flex-col gap-2">
                    {outline.detail.map((section, index) => (
                        <div key={index}>
                            <div className="font-medium">{section.title}</div>
                            <ul className="list-disc space-y-0.5 pl-5">
                                {section.points.map((point, i) => <li key={i} className="break-words">{point}</li>)}
                            </ul>
                        </div>
                    ))}
                </div>
            </div>
            {outline.notes && outline.notes.length > 0 && (
                <div className="rounded-lg bg-muted/50 p-3">
                    <div className="mb-1 text-xs text-muted-foreground">備註／待補（不會放入答詢內容）</div>
                    <ul className="list-disc space-y-0.5 pl-5 text-sm text-muted-foreground">
                        {outline.notes.map((note, index) => <li key={index} className="break-words">{note}</li>)}
                    </ul>
                </div>
            )}
        </div>
    );
}

const lines = (text: string) => text.split("\n").map((line) => line.trim()).filter(Boolean);

function OutlineEditor({ no, outline, qa, onDone }: {
    no: number; outline: QaOutline; qa: QaController; onDone: () => void;
}) {
    const [short, setShort] = useState(outline.short.join("\n"));
    const [notes, setNotes] = useState((outline.notes ?? []).join("\n"));
    const [dispute, setDispute] = useState(outline.dispute_requested);
    const [sections, setSections] = useState(outline.detail.map((s) => ({ title: s.title, points: s.points.join("\n") })));
    const { busy, error, run } = useRun();
    const patch = (index: number, value: Partial<{ title: string; points: string }>) =>
        setSections((rows) => rows.map((row, i) => (i === index ? { ...row, ...value } : row)));
    return (
        <div className="flex flex-col gap-2">
            <label className="flex flex-col gap-1 text-xs font-semibold text-muted-foreground">
                簡答要點（一行一點）
                <Textarea value={short} rows={4} onChange={(event) => setShort(event.target.value)}
                    className="text-sm font-normal text-foreground" />
            </label>
            <label className="flex flex-col gap-1 text-xs font-semibold text-muted-foreground">
                備註／待補（一行一點，不會放入答詢內容）
                <Textarea value={notes} rows={2} onChange={(event) => setNotes(event.target.value)}
                    className="text-sm font-normal text-foreground" />
            </label>
            <div className="flex items-center gap-2 text-sm">
                <Checkbox aria-label="加入爭議點" checked={dispute} onCheckedChange={(next) => setDispute(Boolean(next))} />
                <span aria-hidden="true" onClick={() => setDispute((value) => !value)} className="cursor-pointer">加入爭議點</span>
            </div>
            {sections.map((section, index) => (
                <div key={index} className="flex flex-col gap-1.5 rounded-lg border border-border/60 p-2">
                    <div className="flex items-center gap-2">
                        <Input aria-label={`詳答段落 ${index + 1} 標題`} value={section.title}
                            onChange={(event) => patch(index, { title: event.target.value })} />
                        <Button type="button" variant="ghost" size="icon-sm" aria-label={`刪除段落 ${index + 1}`}
                            onClick={() => setSections((rows) => rows.filter((_, i) => i !== index))}>
                            <Trash2 />
                        </Button>
                    </div>
                    <Textarea aria-label={`詳答段落 ${index + 1} 要點`} value={section.points} rows={3}
                        onChange={(event) => patch(index, { points: event.target.value })} className="text-sm" />
                </div>
            ))}
            <div className="flex flex-wrap gap-2">
                <Button type="button" variant="outline" size="sm"
                    onClick={() => setSections((rows) => [...rows, { title: "", points: "" }])}>
                    <Plus /> 新增段落
                </Button>
                <Button type="button" size="sm" disabled={busy || lines(short).length === 0}
                    onClick={async () => {
                        const ok = await run(() => qa.saveOutline(no, {
                            short: lines(short),
                            detail: sections.filter((s) => s.title.trim()).map((s) => ({ title: s.title.trim(), points: lines(s.points) })),
                            dispute_requested: dispute,
                            notes: lines(notes),
                            confirm: false,
                        }));
                        if (ok) onDone();
                    }}>
                    儲存
                </Button>
                <Button type="button" variant="ghost" size="sm" onClick={onDone}>取消</Button>
            </div>
            <ErrorLine message={error} />
        </div>
    );
}

export const ISSUE_KIND_LABELS: Record<QaIssueKind, string> = {
    numeric: "數字與原文不符",
    inconsistent: "簡答與詳答不一致",
    unsupported: "資料中沒有依據",
    off_question: "偏離題目",
    outline: "與大綱不符",
    style: "格式或語氣",
};

const GENERATION_STEPS = ["準備資料", "AI 撰寫", "AI 檢核", "產生 Word"];
const PHASE_STEP: Record<string, number> = {
    queued: 0, preparing: 0, drafting: 1, validating: 1, reviewing: 2, revising: 2, publishing: 3,
};

function elapsedText(ms: number): string {
    const seconds = Math.max(0, Math.floor(ms / 1000));
    return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

/** Step track + elapsed clock of the running AI-writing job (a first draft, or a revision when `revision`). */
export function GenerationStatus({ phase, startedAt, revision = false }: {
    phase: string | null; startedAt?: string | null; revision?: boolean;
}) {
    const [fallback] = useState(() => Date.now());
    const [now, setNow] = useState(() => Date.now());
    useEffect(() => {
        const timer = setInterval(() => setNow(Date.now()), 1000);
        return () => clearInterval(timer);
    }, []);
    const parsed = serverTimeMs(startedAt);
    const started = Number.isNaN(parsed) ? fallback : parsed;
    const current = PHASE_STEP[phase ?? "queued"] ?? 0;
    return (
        <div role="status" className="flex flex-col gap-2 rounded-xl border border-border bg-muted/30 p-3 text-xs">
            <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5">
                <span className="font-medium">{revision ? "AI 修訂中" : "AI 撰寫文件中"}</span>
                <span className="tabular-nums text-muted-foreground">已進行 {elapsedText(now - started)}</span>
            </div>
            <ol aria-label="進度" className="flex flex-wrap gap-x-3 gap-y-1">
                {GENERATION_STEPS.map((label, index) => {
                    const text = index === 2 && phase === "revising" ? "依檢核修訂" : label;
                    return (
                        <li key={label} aria-current={index === current ? "step" : undefined}
                            className={cn("inline-flex items-center gap-1",
                                index < current && "text-primary", index === current && "font-semibold text-foreground",
                                index > current && "text-muted-foreground")}>
                            {index < current && <Check className="size-3.5" aria-hidden="true" />}
                            {index === current && <Loader2 className="size-3.5 motion-safe:animate-spin" aria-hidden="true" />}
                            {text}
                        </li>
                    );
                })}
            </ol>
            <p className="text-muted-foreground">約需幾分鐘，可以先離開這個頁面</p>
        </div>
    );
}

function groupIssues(issues: QaIssue[]): { question_no: number; part: "short" | "detail"; issues: QaIssue[] }[] {
    const groups = new Map<string, { question_no: number; part: "short" | "detail"; issues: QaIssue[] }>();
    for (const issue of issues) {
        const key = `${issue.question_no}:${issue.part}`;
        const group = groups.get(key) ?? { question_no: issue.question_no, part: issue.part, issues: [] };
        group.issues.push(issue);
        groups.set(key, group);
    }
    return [...groups.values()];
}

const INSTRUCTION_LIMIT = 500;

/** "請修正檢核發現的問題" plus the messages, cut at whole lines to fit the request's instruction limit. */
function fixInstruction(issues: QaIssue[], withLabel: boolean): string {
    let text = "請修正檢核發現的問題：";
    for (const issue of issues) {
        const line = `\n- ${withLabel ? `第 ${issue.question_no} 題${issue.part === "short" ? "簡答" : "詳答"}：` : ""}${issue.message.replace(/\s+/g, " ")}`;
        if (text.length + line.length > INSTRUCTION_LIMIT) {
            const room = INSTRUCTION_LIMIT - text.length - 1;
            if (text.length === "請修正檢核發現的問題：".length && room > 8) text += `${line.slice(0, room)}…`;
            break;
        }
        text += line;
    }
    return text;
}

function IssueList({ issues, version, qa }: { issues: QaIssue[]; version: QaVersion; qa: QaController }) {
    const { busy, error, run } = useRun();
    const groups = groupIssues(issues);
    const disabled = busy || qa.generation.running;
    const fix = (targets: { question_no: number; part: "short" | "detail" }[], list: QaIssue[], withLabel: boolean) => {
        const instruction = fixInstruction(list, withLabel);
        const body = targets.length === 1
            ? { ...targets[0], instruction, base_artifact_id: version.artifact_id }
            : { targets, instruction, base_artifact_id: version.artifact_id };
        void run(() => qa.reviseVersion(body));
    };
    return (
        <div className="flex flex-col gap-1.5">
            {groups.length > 1 && (
                <Button type="button" variant="outline" size="sm" className="self-start" disabled={disabled}
                    onClick={() => fix(groups.map(({ question_no, part }) => ({ question_no, part })), issues, true)}>
                    全部請 AI 修正
                </Button>
            )}
            <ul className="flex flex-col gap-1 rounded-lg bg-muted/40 p-2 text-xs">
                {groups.map((group) => (
                    <li key={`${group.question_no}:${group.part}`} className="flex flex-col gap-1">
                        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                            <span className="font-medium">第 {group.question_no} 題　{group.part === "short" ? "簡答" : "詳答"}</span>
                            <Button type="button" variant="ghost" size="sm" className="h-6 px-2 text-xs" disabled={disabled}
                                aria-label={`請 AI 修正第 ${group.question_no} 題${group.part === "short" ? "簡答" : "詳答"}`}
                                onClick={() => fix([{ question_no: group.question_no, part: group.part }], group.issues, false)}>
                                請 AI 修正
                            </Button>
                        </div>
                        {group.issues.map((issue, index) => (
                            <div key={index} className="flex flex-wrap items-baseline gap-x-1.5 break-words pl-2">
                                <Badge variant="outline">{ISSUE_KIND_LABELS[issue.kind] ?? issue.kind}</Badge>
                                <span className="text-muted-foreground">{issue.message}</span>
                            </div>
                        ))}
                    </li>
                ))}
            </ul>
            <ErrorLine message={error} />
        </div>
    );
}

export function versionTime(createdAt: string): string {
    const date = parseServerTime(createdAt);
    if (!date) return "";
    const { month, day, hour, minute } = appZoneParts(date);
    const pad = (value: number) => String(value).padStart(2, "0");
    return `${month}/${day} ${pad(hour)}:${pad(minute)}`;
}

/** Verification result of an AI version: the open issues toggle, or a quiet pass. Outline versions show nothing. */
function VerificationBadge({ version, open, onToggle }: { version: QaVersion; open: boolean; onToggle: () => void }) {
    if (version.kind !== "ai" || !version.checked) return null;
    const count = version.issues?.length ?? 0;
    if (count === 0) {
        return (
            <span className="inline-flex shrink-0 items-center gap-1 text-xs text-muted-foreground">
                <Check size={13} aria-hidden="true" />檢核通過
            </span>
        );
    }
    return (
        <button type="button" aria-expanded={open} onClick={onToggle}
            className="inline-flex shrink-0 items-center gap-1 rounded-md text-xs font-medium text-destructive hover:underline">
            ⚠ {count} 項待確認
            <ChevronDown size={13} aria-hidden="true" className={open ? "rotate-180" : undefined} />
        </button>
    );
}

function RevisionNote({ version, baseTime }: { version: QaVersion; baseTime: string | null }) {
    if (!version.revised_from) return null;
    return (
        <p className="break-words text-xs text-muted-foreground">
            修訂自 {baseTime || "較早版本"}{version.revision_note ? `：${version.revision_note}` : ""}
        </p>
    );
}

function VersionRow({ version, latest, baseTime, onOpen, active, qa }: {
    version: QaVersion; latest: boolean; baseTime: string | null; onOpen: () => void; active: boolean; qa: QaController;
}) {
    const [open, setOpen] = useState(false);
    const time = versionTime(version.created_at);
    return (
        <li className={cn("flex flex-col gap-2 px-3 py-2.5", active && "bg-muted/50")}>
            <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
                <FileText size={15} aria-hidden="true" className="shrink-0 text-muted-foreground" />
                <Badge variant={version.kind === "ai" ? "secondary" : "outline"}>{version.kind === "ai" ? "AI 撰寫" : "大綱版"}</Badge>
                <button type="button" onClick={onOpen} aria-label={`預覽 ${version.title}`} aria-pressed={active}
                    className="min-w-0 flex-1 truncate rounded-md text-left font-medium hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
                    {version.title}
                </button>
                {latest && <span className="text-xs text-primary">最新</span>}
                {time && <span className="text-xs tabular-nums text-muted-foreground">{time}</span>}
                <VerificationBadge version={version} open={open} onToggle={() => setOpen((value) => !value)} />
                <a href={artifactDownloadUrl(version.artifact_id)} download aria-label={`下載 ${version.title}`}
                    className="inline-flex shrink-0 items-center gap-1 rounded-md px-2 py-1 text-xs font-medium hover:bg-muted">
                    <Download size={13} aria-hidden="true" />下載
                </a>
            </div>
            <RevisionNote version={version} baseTime={baseTime} />
            {open && <IssueList issues={version.issues ?? []} version={version} qa={qa} />}
        </li>
    );
}

function DocumentExport({ versions, qa }: { versions: QaVersion[]; qa: QaController }) {
    const [label, setLabel] = useState("");
    const { busy, error, run } = useRun();
    const { running, phase, error: failure, startedAt, revision } = qa.generation;
    return (
        <section data-qa-card="document" aria-label="Word 文件"
            className="-mt-7 flex min-w-0 flex-col gap-3 rounded-2xl border border-border bg-card p-3 text-sm sm:p-4">
            <div className="flex flex-col gap-0.5">
                <h3 className="font-medium">Word 文件</h3>
                <p className="text-xs text-muted-foreground">依已確認的答題架構撰寫簡答與詳答，並由第二個模型檢核數字與內容。</p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
                <Input aria-label="會期" className="h-8 w-44" placeholder="會期（例如 11-5）" value={label}
                    onChange={(event) => setLabel(event.target.value)} />
                <Button type="button" size="sm" disabled={busy || running} onClick={() => void run(() => qa.startGeneration(label))}>
                    {failure && !running ? "重新產生 Word 文件" : "產生 Word 文件"}
                </Button>
                <Button type="button" variant="ghost" size="sm" disabled={busy || running}
                    onClick={() => void run(() => qa.createOutlineDocument(label))}>
                    僅輸出大綱版
                </Button>
            </div>
            {running && <GenerationStatus phase={phase} startedAt={startedAt} revision={revision} />}
            {failure && !running && <ErrorLine message={`AI 撰寫失敗：${failure}`} />}
            {versions.length > 0 && (
                <ul aria-label="已產生的版本" className="flex flex-col divide-y divide-border/60 rounded-xl border border-border/60">
                    {versions.map((version, index) => (
                        <VersionRow key={version.artifact_id} version={version} latest={index === 0 && versions.length > 1}
                            baseTime={versionTime(versions.find((item) => item.artifact_id === version.revised_from)?.created_at ?? "")}
                            active={qa.previewId === version.artifact_id} qa={qa} onOpen={() => qa.openPreview(version.artifact_id)} />
                    ))}
                </ul>
            )}
            <ErrorLine message={error} />
        </section>
    );
}

/**
 * The Word export card, shown once every outline is confirmed (and while the AI writer runs).
 * The message list draws it after the last message, so it sits below the reply that points to it.
 */
export function ExportSlot({ live, qa }: { live: QaWorkspace | null; qa: QaController }) {
    if (live?.stage !== "ready" && live?.stage !== "generating") return null;
    return <DocumentExport versions={live.versions ?? []} qa={qa} />;
}

function OutlineCard({ data, live, readOnly, qa, showConfirmAll }: {
    data: QaOutlineCardData; live: QaWorkspace | null; readOnly: boolean; qa: QaController; showConfirmAll: boolean;
}) {
    const no = data.question_no;
    const outline = (!readOnly && live?.outline?.[String(no)]) || data.outline;
    const [editing, setEditing] = useState(false);
    const { busy, error, run } = useRun();
    const allHave = Boolean(live) && live!.questions.items.length > 0
        && live!.questions.items.every((q) => live!.outline?.[String(q.no)]);
    const allConfirmed = allHave && live!.questions.items.every((q) => live!.outline[String(q.no)].confirmed);
    return (
        <CardShell kind="outline" readOnly={readOnly} badge={outline.confirmed ? <ConfirmedBadge /> : undefined}>
            <div className="break-words text-xs font-medium text-muted-foreground">第 {no} 題　{data.question_text}</div>
            {editing ? (
                <OutlineEditor no={no} outline={outline} qa={qa} onDone={() => setEditing(false)} />
            ) : (
                <OutlineView outline={outline} />
            )}
            {!readOnly && !editing && (
                <div className="flex flex-wrap gap-2">
                    {!outline.confirmed && (
                        <Button type="button" size="sm" disabled={busy}
                            onClick={() => void run(() => qa.confirmOutline(no))}>
                            確認
                        </Button>
                    )}
                    <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => setEditing(true)}>修改</Button>
                    {showConfirmAll && allHave && !allConfirmed && (
                        <Button type="button" variant="secondary" size="sm" disabled={busy}
                            onClick={() => void run(() => qa.confirmAllOutlines())}>
                            全部確認
                        </Button>
                    )}
                </div>
            )}
            <ErrorLine message={error} />
        </CardShell>
    );
}

// ---------------------------------------------------------------- dispatch

export function QaCardView({ card, live, readOnly, showConfirmAll, qa, onUploadFiles }: {
    card: QaCard;
    live: QaWorkspace | null;
    readOnly: boolean;
    showConfirmAll: boolean;
    qa: QaController;
    onUploadFiles?: (files: File[]) => Promise<unknown> | void;
}) {
    switch (card.kind) {
        case "questions":
            return <QuestionsCard data={card.data as unknown as QaQuestionsCardData} live={live} readOnly={readOnly} qa={qa} />;
        case "documents":
            return <DocumentsCard data={card.data as unknown as QaDocumentsCardData} live={live} readOnly={readOnly} qa={qa} onUploadFiles={onUploadFiles} />;
        case "evidence":
            return <EvidenceCard data={card.data as unknown as QaEvidenceCardData} readOnly={readOnly} live={live} qa={qa} showConfirm={showConfirmAll} />;
        case "outline":
            return <OutlineCard data={card.data as unknown as QaOutlineCardData} live={live} readOnly={readOnly} qa={qa} showConfirmAll={showConfirmAll} />;
    }
}

/** Key identifying "the same card" across turns: kind, plus the question for per-question cards. */
export function qaCardKey(card: QaCard): string {
    const no = card.kind === "evidence" || card.kind === "outline" ? String(card.data.question_no ?? "") : "";
    return `${card.kind}:${no}`;
}
