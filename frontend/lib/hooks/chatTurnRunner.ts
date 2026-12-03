import { ApiError } from "../api/client";
import { fetchChatSession, generateChatTitle, sendChatMessage } from "../api/chat";
import type { ChatSourceRef, ChatStreamHandlers } from "../api/chat";
import type { QaCard } from "../api/qa";
import type { ChatRuntimeStore, ChatTurn, TraceItem } from "./chatRuntimeStore";

export function errorText(error: unknown): string {
    return error instanceof ApiError ? error.message : "服務暫時無法使用，請稍後再試。";
}

/** Stops the thinking timer, recording how long it ran (at least 1 s). */
function finishReasoning(turn: ChatTurn): ChatTurn {
    return {
        ...turn,
        reasoningStreaming: false,
        reasoningDurationSeconds: turn.reasoningStartedAt !== undefined && turn.reasoningDurationSeconds === undefined
            ? Math.max(1, Math.round((Date.now() - turn.reasoningStartedAt) / 1000))
            : turn.reasoningDurationSeconds,
    };
}

/** Marks the oldest unfinished tool item of `tool` done, or appends a finished one if none is open. */
function finishToolStep(turn: ChatTurn, tool: string, label: string): ChatTurn {
    const trace = turn.trace ?? [];
    const index = trace.findIndex((item) => item.kind === "tool" && item.tool === tool && !item.done);
    if (index === -1) return { ...turn, receivedEvent: true, trace: [...trace, { kind: "tool", tool, label, done: true }] };
    const next = trace.slice();
    next[index] = { kind: "tool", tool, label, done: true };
    return { ...turn, receivedEvent: true, trace: next };
}

/** Appends reasoning text to the trailing reasoning item, or starts a new one after a tool step. */
function appendReasoning(trace: TraceItem[] | undefined, text: string): TraceItem[] {
    const items = trace ?? [];
    const last = items[items.length - 1];
    if (last?.kind === "reasoning") return [...items.slice(0, -1), { kind: "reasoning", text: last.text + text }];
    return [...items, { kind: "reasoning", text }];
}

type UpdateTurn = (update: (turn: ChatTurn) => ChatTurn) => void;

/** Updates one turn of one conversation's runtime, matched by `localKey` (which never changes). */
function turnUpdater(store: ChatRuntimeStore, targetId: string, localKey: string): UpdateTurn {
    return (update) => {
        store.update(targetId, (runtime) => ({
            messages: runtime.messages.map((item) => (item.localKey === localKey ? update(item) : item)),
        }));
    };
}

/** The handlers that shape the turn's content as events arrive. */
function contentHandlers(updateTurn: UpdateTurn): Partial<ChatStreamHandlers> {
    return {
        onMessageStart: (messageId) => updateTurn((turn) => ({ ...turn, id: messageId, receivedEvent: true })),
        onReasoningDelta: (text) => updateTurn((turn) => ({
            ...turn,
            reasoning: (turn.reasoning ?? "") + text,
            trace: appendReasoning(turn.trace, text),
            reasoningStartedAt: turn.reasoningStartedAt ?? Date.now(),
            reasoningStreaming: !turn.answerStarted,
            receivedEvent: true,
        })),
        onDelta: (text) => updateTurn((turn) => ({
            ...finishReasoning(turn),
            content: turn.content + text,
            answerStarted: true,
            receivedEvent: true,
        })),
        onToolStarted: (tool, label) => updateTurn((turn) => ({
            ...turn,
            receivedEvent: true,
            trace: [...(turn.trace ?? []), { kind: "tool", tool, label, done: false }],
        })),
        onToolFinished: (tool, label) => updateTurn((turn) => finishToolStep(turn, tool, label)),
        onSources: (sources: ChatSourceRef[]) => updateTurn((turn) => ({ ...turn, sources, receivedEvent: true })),
    };
}

export type TurnHooks = {
    /** A skill card arrived for this turn's own conversation. */
    onSkillCard: () => void;
    refreshSessions: () => unknown;
};

/** The handlers for turn lifecycle: compaction, skill cards and the final event. */
function lifecycleHandlers(
    updateTurn: UpdateTurn,
    targetId: string,
    hooks: TurnHooks,
    state: { compacted: boolean },
): Partial<ChatStreamHandlers> {
    return {
        onCompacting: () => updateTurn((turn) => ({ ...turn, compacting: true, receivedEvent: true })),
        onCompacted: (ok) => {
            state.compacted = ok;
            updateTurn((turn) => ({ ...turn, compacting: false, receivedEvent: true }));
        },
        onSkillCard: (card: QaCard) => {
            updateTurn((turn) => ({ ...turn, receivedEvent: true, cards: [...(turn.cards ?? []), card] }));
            hooks.onSkillCard();
        },
        onDone: (messageId, title, titlePending) => {
            updateTurn((turn) => ({
                ...finishReasoning(turn), id: messageId, pending: false,
                compacting: false, receivedEvent: true, status: "complete",
            }));
            if (title) void hooks.refreshSessions();
            if (titlePending) {
                void generateChatTitle(targetId)
                    .then(() => hooks.refreshSessions())
                    .catch(() => undefined);
            }
        },
    };
}

/** Records how a turn ended when the stream threw: an abort is a stop, anything else an error. */
function failTurn(store: ChatRuntimeStore, targetId: string, updateTurn: UpdateTurn, controller: AbortController, caught: unknown) {
    if (controller.signal.aborted) {
        updateTurn((turn) => ({ ...finishReasoning(turn), pending: false, compacting: false, status: "interrupted" }));
        return;
    }
    const message = errorText(caught);
    store.update(targetId, { sendError: message });
    updateTurn((turn) => ({
        ...finishReasoning(turn), pending: false, compacting: false, status: "error", errorText: message,
    }));
}

export type StreamTurnArgs = {
    store: ChatRuntimeStore;
    targetId: string;
    assistantKey: string;
    request: Parameters<typeof sendChatMessage>[1];
    controller: AbortController;
    hooks: TurnHooks;
};

/**
 * Streams one reply into the runtime of `targetId`, whichever conversation is on
 * screen. Resolves with whether the turn compacted the history.
 */
export async function streamTurn(args: StreamTurnArgs): Promise<boolean> {
    const { store, targetId, assistantKey, request, controller, hooks } = args;
    const updateTurn = turnUpdater(store, targetId, assistantKey);
    const state = { compacted: false };
    const handlers = {
        ...contentHandlers(updateTurn),
        ...lifecycleHandlers(updateTurn, targetId, hooks, state),
    } as ChatStreamHandlers;
    try {
        await sendChatMessage(targetId, request, handlers, { signal: controller.signal });
    } catch (caught) {
        failTurn(store, targetId, updateTurn, controller, caught);
    }
    return state.compacted;
}

/** After a compacting turn: fetch where the summary ends and adopt the persisted message ids. */
export async function syncCompaction(store: ChatRuntimeStore, targetId: string) {
    try {
        const detail = await fetchChatSession(targetId);
        // Earlier locally echoed user turns need their persisted ids so
        // the compaction divider can sit beside them without a reload.
        store.update(targetId, (runtime) => ({
            compactedThroughMessageId: detail.compacted_through_message_id ?? null,
            messages: sameMessages(runtime.messages, detail.messages)
                ? runtime.messages.map((item, index) => ({ ...item, id: detail.messages[index].id }))
                : runtime.messages,
        }));
    } catch {
        // The stream has finished; a failed marker refresh must not discard its answer.
    }
}

function sameMessages(local: ChatTurn[], remote: Array<{ role: string; content: string }>): boolean {
    return local.length === remote.length
        && local.every((item, index) => item.role === remote[index].role && item.content === remote[index].content);
}
