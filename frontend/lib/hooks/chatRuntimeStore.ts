import type { ChatAttachment, ChatMessageRecord, ChatReasoningEffort } from "../api/chat";
import type { QaContinuation } from "./useQaSkill";

/** Runtime key of the unsaved `/chat` page, before a session id exists. */
export const NEW_SESSION_KEY = "new";

export type ToolStep = { tool: string; label: string; done: boolean };
/** One entry of a turn's process, in the order it happened. */
export type TraceItem = { kind: "reasoning"; text: string } | ({ kind: "tool" } & ToolStep);

/**
 * One turn as rendered: server-shaped fields plus client-only streaming state.
 * `localKey` is a stable identity for matching in-flight updates; `id` itself
 * is replaced once the server assigns the real message id (`message_start`).
 */
export type ChatTurn = ChatMessageRecord & {
    localKey: string;
    trace?: TraceItem[];
    pending?: boolean;
    errorText?: string;
    reasoningStartedAt?: number;
    reasoningDurationSeconds?: number;
    reasoningStreaming?: boolean;
    answerStarted?: boolean;
    compacting?: boolean;
    receivedEvent?: boolean;
};

export type ComposerAttachment = {
    localId: string;
    /** Absent for files and knowledge-base documents attached from elsewhere. */
    file?: File;
    status: "uploading" | "ready" | "failed";
    attachment?: ChatAttachment;
    error?: string;
};

/** Mutable turn bookkeeping that must be readable synchronously and is not rendered. */
export type TurnLive = {
    /** Synchronous guard: `busy` lags a render behind, so two quick triggers could both pass it. */
    turnRunning: boolean;
    controller: AbortController | null;
    /** A card confirm that landed while a turn streamed; it runs once that turn ends. */
    queued: QaContinuation | null;
};

/** Everything one conversation owns while the app is open, whether or not it is on screen. */
export type ChatRuntime = {
    messages: ChatTurn[];
    busy: boolean;
    sendError: string | null;
    compactedThroughMessageId: string | null;
    attachmentLookup: Record<string, ChatAttachment>;
    loaded: boolean;
    loadError: string | null;
    draft: string;
    attachments: ComposerAttachment[];
    model: string | undefined;
    reasoningEffort: ChatReasoningEffort;
    live: TurnLive;
};

type Patch = Partial<ChatRuntime> | ((runtime: ChatRuntime) => Partial<ChatRuntime>);

function createRuntime(loaded: boolean): ChatRuntime {
    return {
        messages: [],
        busy: false,
        sendError: null,
        compactedThroughMessageId: null,
        attachmentLookup: {},
        loaded,
        loadError: null,
        draft: "",
        attachments: [],
        model: undefined,
        reasoningEffort: "medium",
        live: { turnRunning: false, controller: null, queued: null },
    };
}

/** What a key that has no runtime yet reads as. Never mutated: writers materialize their own first. */
const EMPTY_RUNTIME: ChatRuntime = createRuntime(false);
const EMPTY_BUSY: readonly string[] = [];

/** A key of the unsaved page starts out loaded: there is nothing to fetch. */
function initialRuntime(key: string): ChatRuntime {
    return createRuntime(key === NEW_SESSION_KEY);
}

export type ChatRuntimeStore = ReturnType<typeof createChatRuntimeStore>;

/**
 * Per-conversation runtimes behind a subscribe/snapshot pair, for
 * `useSyncExternalStore`. Created per provider (or per hook in tests), never global.
 */
export function createChatRuntimeStore() {
    const runtimes = new Map<string, ChatRuntime>();
    const listeners = new Set<() => void>();
    let busyIds = EMPTY_BUSY;

    function commit() {
        const next = [...runtimes]
            .filter(([key, runtime]) => runtime.busy && key !== NEW_SESSION_KEY)
            .map(([key]) => key)
            .sort();
        if (next.join("|") !== busyIds.join("|")) busyIds = next;
        listeners.forEach((listener) => listener());
    }

    function get(key: string): ChatRuntime {
        return runtimes.get(key) ?? (key === NEW_SESSION_KEY ? NEW_EMPTY : EMPTY_RUNTIME);
    }

    function update(key: string, patch: Patch): ChatRuntime {
        const current = runtimes.get(key) ?? initialRuntime(key);
        const next = { ...current, ...(typeof patch === "function" ? patch(current) : patch) };
        runtimes.set(key, next);
        commit();
        return next;
    }

    /** Moves a runtime to a new key (an unsaved chat that just got its session id). */
    function move(from: string, to: string) {
        const runtime = runtimes.get(from);
        if (!runtime) return;
        runtimes.delete(from);
        runtimes.set(to, runtime);
        commit();
    }

    function subscribe(listener: () => void) {
        listeners.add(listener);
        return () => {
            listeners.delete(listener);
        };
    }

    return { get, update, move, subscribe, getBusyIds: () => busyIds };
}

const NEW_EMPTY: ChatRuntime = createRuntime(true);
