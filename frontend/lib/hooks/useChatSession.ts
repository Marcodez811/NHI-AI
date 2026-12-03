"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useRouter } from "next/navigation";
import {
    createChatSession,
    fetchChatSession,
} from "../api/chat";
import type { ChatAttachment, ChatReasoningEffort, ChatSessionDetail } from "../api/chat";
import { parseQaCards } from "../api/qa";
import { NEW_SESSION_KEY, createChatRuntimeStore } from "./chatRuntimeStore";
import type { ChatRuntime, ChatRuntimeStore, ChatTurn, ComposerAttachment } from "./chatRuntimeStore";
import { errorText, streamTurn, syncCompaction } from "./chatTurnRunner";
import { useQaSkill } from "./useQaSkill";
import type { QaContinuation } from "./useQaSkill";
import { useChatSessions } from "./useChatSessions";
import { newLocalId, useChatAttachments } from "./useChatAttachments";

export type { ChatTurn, ComposerAttachment, ToolStep, TraceItem } from "./chatRuntimeStore";

type TurnInput = { content: string; attachmentIds: string[]; displayText: string | null };

/**
 * What a turn sends, or null when it can't start. A continuation (automatic
 * follow-up after a card confirm) ignores the composer and pending uploads.
 */
function turnInput(
    continuation: QaContinuation | undefined,
    draft: string,
    attachments: ComposerAttachment[],
    blockers: { busy: boolean; uploadsPending: boolean },
): TurnInput | null {
    // A streaming turn has already queued it (see `queueIfStreaming`), and `busy` may be stale on replay.
    if (continuation) return continuationInput(continuation);
    if (blockers.busy) return null;
    const content = draft.trim();
    if (!content || blockers.uploadsPending) return null;
    return { content, attachmentIds: readyAttachmentIds(attachments), displayText: null };
}

function continuationInput(continuation: QaContinuation): TurnInput {
    return { content: continuation.instruction, attachmentIds: [], displayText: continuation.label };
}

function messageRequest(input: TurnInput, model: string | null | undefined, reasoningEffort: ChatReasoningEffort) {
    return {
        content: input.content,
        attachment_ids: input.attachmentIds,
        model: model ?? "",
        reasoning_effort: reasoningEffort,
        ...(input.displayText ? { display_text: input.displayText } : {}),
    };
}

/** Ids of the composer attachments that finished uploading. */
function readyAttachmentIds(attachments: ComposerAttachment[]): string[] {
    return attachments
        .filter((item): item is ComposerAttachment & { attachment: ChatAttachment } =>
            item.status === "ready" && Boolean(item.attachment))
        .map((item) => item.attachment.id);
}

/** The optimistic user turn and the pending assistant turn that a send appends. */
function newTurnPair(content: string, attachmentIds: string[], displayText: string | null): [ChatTurn, ChatTurn] {
    const userLocalId = newLocalId("user");
    const assistantLocalId = newLocalId("assistant");
    const now = new Date().toISOString();
    return [
        {
            id: userLocalId,
            localKey: userLocalId,
            role: "user",
            content,
            attachment_ids: attachmentIds,
            display_text: displayText,
            status: "complete",
            created_at: now,
        },
        {
            id: assistantLocalId,
            localKey: assistantLocalId,
            role: "assistant",
            content: "",
            status: "complete",
            created_at: now,
            trace: [],
            pending: true,
            // Thinking starts when the message is sent, not when the first
            // reasoning chunk arrives: summaries often land in one burst just
            // before the answer, which would otherwise read as 0 seconds.
            reasoningStartedAt: Date.now(),
            reasoningStreaming: false,
            answerStarted: false,
            compacting: false,
            receivedEvent: false,
        },
    ];
}

const hasUploading = (attachments: ComposerAttachment[]) => attachments.some((item) => item.status === "uploading");

/** Server detail as the fields of a runtime. */
function detailPatch(detail: ChatSessionDetail): Partial<ChatRuntime> {
    return {
        messages: detail.messages.map((message) => ({
            ...message,
            cards: parseQaCards(message.cards),
            localKey: message.id,
            reasoningStreaming: false,
            answerStarted: Boolean(message.content),
        })),
        attachmentLookup: Object.fromEntries((detail.attachments ?? []).map((item) => [item.id, item])),
        compactedThroughMessageId: detail.compacted_through_message_id ?? null,
        model: detail.model,
        reasoningEffort: detail.reasoning_effort ?? "medium",
    };
}

/**
 * Fetches a conversation into its own runtime. A live turn keeps its local
 * messages (the stream is the source of truth); an idle one is synced quietly.
 */
async function syncSession(store: ChatRuntimeStore, id: string): Promise<ChatSessionDetail | null> {
    const wasLoaded = store.get(id).loaded;
    try {
        const detail = await fetchChatSession(id);
        const live = store.get(id).busy || store.get(id).live.turnRunning;
        store.update(id, live ? { loaded: true } : { ...detailPatch(detail), loaded: true, loadError: null });
        return detail;
    } catch (caught) {
        if (!wasLoaded) store.update(id, { loadError: errorText(caught) });
        return null;
    }
}

/** The composer state a send clears, remembering the sent attachments for their chips. */
function clearedComposer(runtime: ChatRuntime, attachmentIds: string[]): Partial<ChatRuntime> {
    const sent = runtime.attachments
        .map((item) => item.attachment)
        .filter((item): item is ChatAttachment => Boolean(item) && attachmentIds.includes(item!.id));
    return {
        draft: "",
        attachments: [],
        attachmentLookup: { ...runtime.attachmentLookup, ...Object.fromEntries(sent.map((item) => [item.id, item])) },
    };
}

/**
 * Owns the chat on screen: its view of a per-conversation runtime in `store`
 * (messages, composer, streaming turn). Every conversation keeps its own
 * runtime, so a reply keeps streaming into its own chat while another is
 * open. The session is created lazily on first send/attach, then the caller
 * navigates to `/chat/<id>` via the router replace triggered here.
 */
export function useChatSession(sessionId: string | null, defaultModel?: string, sharedStore?: ChatRuntimeStore) {
    const router = useRouter();
    const sessionsCtx = useChatSessions();
    const [ownStore] = useState(createChatRuntimeStore);
    const store = sharedStore ?? ownStore;

    // The conversation on screen. It follows the route, except right after a
    // session is created from the unsaved page, before the URL catches up.
    const [view, setView] = useState({ prop: sessionId, key: sessionId ?? NEW_SESSION_KEY });
    if (view.prop !== sessionId) setView({ prop: sessionId, key: sessionId ?? NEW_SESSION_KEY });
    const viewKey = view.prop === sessionId ? view.key : sessionId ?? NEW_SESSION_KEY;
    const keyRef = useRef(viewKey);
    keyRef.current = viewKey;

    const runtime = useSyncExternalStore(store.subscribe, () => store.get(viewKey), () => store.get(viewKey));
    const activeSessionId = useRef<string | null>(sessionId);
    // Sessions created by `ensureSession`. When the `sessionId` prop catches up to one of
    // these (the router navigating from `/chat` to `/chat/<id>`), the load effect must
    // not reset QA state or refetch the conversation it is actively streaming into.
    const selfCreatedIds = useRef<Set<string>>(new Set());
    // Declared below `ensureSession`; the ref lets the load effect reach it.
    const qaRef = useRef<ReturnType<typeof useQaSkill> | null>(null);

    // A model choice already picked for a fresh conversation should not be
    // clobbered once the model list resolves its default asynchronously.
    useEffect(() => {
        if (!sessionId) store.update(NEW_SESSION_KEY, (current) => ({ model: current.model ?? defaultModel }));
    }, [defaultModel, sessionId, store]);

    useEffect(() => {
        activeSessionId.current = sessionId;
        if (sessionId && selfCreatedIds.current.delete(sessionId)) return;
        qaRef.current?.reset();
        if (!sessionId) return;
        let cancelled = false;
        void syncSession(store, sessionId).then((detail) => {
            if (!cancelled && detail) qaRef.current?.hydrate(detail);
        });
        return () => {
            cancelled = true;
        };
    }, [sessionId, store]);

    /** The session id of `key`, creating the session first for the unsaved page. */
    const resolveSession = useCallback(async (key: string): Promise<string> => {
        if (key !== NEW_SESSION_KEY) return key;
        const created = await createChatSession(store.get(key).model);
        selfCreatedIds.current.add(created.id);
        store.move(NEW_SESSION_KEY, created.id);
        store.update(created.id, { model: created.model });
        void sessionsCtx.refresh();
        if (keyRef.current === NEW_SESSION_KEY) {
            keyRef.current = created.id;
            activeSessionId.current = created.id;
            setView((current) => ({ ...current, key: created.id }));
            router.replace(`/chat/${created.id}`);
        }
        return created.id;
    }, [router, sessionsCtx, store]);

    const ensureSession = useCallback(() => resolveSession(keyRef.current), [resolveSession]);

    // Filled in below `startTurn`; confirms on a card continue the flow through it.
    const continueRef = useRef<((continuation: QaContinuation, key?: string) => void) | null>(null);
    const onQaConfirmed = useCallback((continuation: QaContinuation) => continueRef.current?.(continuation), []);
    const qa = useQaSkill(activeSessionId, ensureSession, onQaConfirmed);
    qaRef.current = qa;
    const refreshQa = qa.refresh;
    /** The QA workspace follows the conversation on screen; a background one never touches it. */
    const refreshQaFor = useCallback((id: string) => {
        if (activeSessionId.current === id) void refreshQa();
    }, [refreshQa]);

    const { attachFiles, attachExisting, removeAttachment } = useChatAttachments({
        store, keyRef, activeSessionId, resolveSession, refreshQaFor,
    });

    // Filled in below `startTurn`; a queued confirm replays through it for its own conversation.
    const startRef = useRef<((continuation?: QaContinuation, key?: string) => Promise<void>) | null>(null);

    /** Holds a card confirm made while a turn streams; true when it was queued. */
    const queueIfStreaming = useCallback((key: string, continuation?: QaContinuation) => {
        const { live } = store.get(key);
        if (!continuation || !live.turnRunning) return false;
        live.queued = continuation;
        return true;
    }, [store]);

    /** Replays a queued confirm once its conversation's turn ended, wherever the user is by then. */
    const runQueued = useCallback((key: string) => {
        const { live } = store.get(key);
        const queued = live.queued;
        live.queued = null;
        if (queued) void startRef.current?.(queued, key);
    }, [store]);

    /** Settles a turn's bookkeeping in its own runtime. */
    const settleTurn = useCallback((targetId: string) => {
        const { live } = store.get(targetId);
        live.controller = null;
        live.turnRunning = false;
        store.update(targetId, { busy: false });
        refreshQaFor(targetId);
    }, [refreshQaFor, store]);

    /**
     * Runs one turn for the conversation `key` (the visible one by default). A `continuation`
     * is an automatic follow-up (e.g. after a card confirm): it never touches the composer
     * draft or attachments and renders as a status line.
     */
    const startTurn = useCallback(async (continuation?: QaContinuation, key: string = keyRef.current) => {
        if (queueIfStreaming(key, continuation)) return;
        const current = store.get(key);
        const input = turnInput(continuation, current.draft, current.attachments, {
            busy: current.busy || current.live.turnRunning, uploadsPending: hasUploading(current.attachments),
        });
        if (!input) return;
        const { live } = store.update(key, { sendError: null, busy: true, ...(continuation ? {} : clearedComposer(current, input.attachmentIds)) });
        live.turnRunning = true;

        let targetId: string;
        try {
            targetId = await resolveSession(key);
        } catch (caught) {
            live.turnRunning = false;
            store.update(key, { sendError: errorText(caught), busy: false });
            return;
        }

        const [userTurn, assistantTurn] = newTurnPair(input.content, input.attachmentIds, input.displayText);
        store.update(targetId, (runtime) => ({ messages: [...runtime.messages, userTurn, assistantTurn] }));
        const controller = new AbortController();
        live.controller = controller;
        const compacted = await streamTurn({
            store, targetId, assistantKey: assistantTurn.localKey, controller,
            request: messageRequest(input, store.get(targetId).model, store.get(targetId).reasoningEffort),
            hooks: { onSkillCard: () => refreshQaFor(targetId), refreshSessions: () => sessionsCtx.refresh() },
        });
        settleTurn(targetId);
        if (compacted) await syncCompaction(store, targetId);
        runQueued(targetId);
    }, [queueIfStreaming, refreshQaFor, resolveSession, runQueued, sessionsCtx, settleTurn, store]);

    startRef.current = startTurn;
    continueRef.current = (continuation, key) => { void startTurn(continuation, key); };

    const send = useCallback(() => startTurn(), [startTurn]);
    const stop = useCallback(() => {
        store.get(keyRef.current).live.controller?.abort();
    }, [store]);
    const setDraft = useCallback((draft: string) => {
        store.update(keyRef.current, { draft });
    }, [store]);
    const setModel = useCallback((model: string) => {
        store.update(keyRef.current, { model });
    }, [store]);

    const setReasoningEffort = useCallback((reasoningEffort: ChatReasoningEffort) => {
        store.update(keyRef.current, { reasoningEffort });
    }, [store]);

    return {
        sessionId: viewKey === NEW_SESSION_KEY ? null : viewKey,
        messages: runtime.messages,
        compactedThroughMessageId: runtime.compactedThroughMessageId,
        attachments: runtime.attachments,
        attachmentLookup: runtime.attachmentLookup,
        draft: runtime.draft,
        setDraft,
        model: runtime.model,
        setModel,
        reasoningEffort: runtime.reasoningEffort,
        setReasoningEffort,
        loading: viewKey !== NEW_SESSION_KEY && !runtime.loaded && !runtime.loadError,
        loadError: runtime.loadError,
        sendError: runtime.sendError,
        busy: runtime.busy,
        uploadsPending: hasUploading(runtime.attachments),
        attachFiles,
        attachExisting,
        removeAttachment,
        send,
        stop,
        qa,
    };
}

export type ChatSessionState = ReturnType<typeof useChatSession>;
