import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useChatSession } from "../lib/hooks/useChatSession";
import { createChatRuntimeStore } from "../lib/hooks/chatRuntimeStore";
import type { ChatStreamHandlers } from "../lib/api/chat";

vi.mock("next/navigation", () => ({ useRouter: () => ({ replace: vi.fn(), push: vi.fn() }) }));
vi.mock("../lib/hooks/useChatSessions", () => ({
    useChatSessions: () => ({ sessions: [], loading: false, error: null, refresh: vi.fn(), rename: vi.fn(), remove: vi.fn() }),
}));

const api = vi.hoisted(() => ({ fetchChatSession: vi.fn(), sendChatMessage: vi.fn(), generateChatTitle: vi.fn() }));
vi.mock("../lib/api/chat", async (importOriginal) => ({
    ...(await importOriginal<typeof import("../lib/api/chat")>()),
    ...api,
}));
const qaApi = vi.hoisted(() => ({ fetchQaWorkspace: vi.fn() }));
vi.mock("../lib/api/qa", async (importOriginal) => ({
    ...(await importOriginal<typeof import("../lib/api/qa")>()),
    ...qaApi,
}));

const detail = (id: string, skill: string | null = null) => ({
    id, title: id, model: "m", created_at: "", updated_at: "", compacted_through_message_id: null,
    messages: [], attachments: [], skill,
});

type Stream = { handlers: ChatStreamHandlers; signal?: AbortSignal; end: () => void };

/** Mocks sendChatMessage so each call becomes a controllable stream, keyed by session id. */
function mockStreams(): Record<string, Stream> {
    const streams: Record<string, Stream> = {};
    api.sendChatMessage.mockImplementation((id, _payload, handlers, options) => new Promise<void>((resolve, reject) => {
        streams[id] = { handlers, signal: options?.signal, end: resolve };
        options?.signal?.addEventListener("abort", () => reject(new Error("aborted")));
    }));
    return streams;
}

function setup(initial: string) {
    const store = createChatRuntimeStore();
    return renderHook(({ id }) => useChatSession(id, "m", store), { initialProps: { id: initial } });
}

async function startReply(result: { current: ReturnType<typeof useChatSession> }, text: string) {
    act(() => result.current.setDraft(text));
    act(() => { void result.current.send(); });
    await waitFor(() => expect(result.current.busy).toBe(true));
}

describe("concurrent chat replies", () => {
    afterEach(() => vi.clearAllMocks());

    it("lets a second chat send while the first still streams, and keeps the first's text", async () => {
        api.fetchChatSession.mockImplementation(async (id: string) => detail(id));
        const streams = mockStreams();
        const { result, rerender } = setup("A");
        await waitFor(() => expect(result.current.loading).toBe(false));
        await startReply(result, "問A");
        await waitFor(() => expect(streams.A).toBeDefined());
        act(() => streams.A.handlers.onDelta("甲"));

        rerender({ id: "B" });
        await waitFor(() => expect(result.current.loading).toBe(false));
        expect(result.current.sessionId).toBe("B");
        expect(result.current.busy).toBe(false);
        expect(result.current.messages).toEqual([]);
        await startReply(result, "問B");
        await waitFor(() => expect(streams.B).toBeDefined());

        // Stopping B must leave A streaming.
        act(() => result.current.stop());
        expect(streams.B.signal?.aborted).toBe(true);
        expect(streams.A.signal?.aborted).toBe(false);
        await waitFor(() => expect(result.current.busy).toBe(false));

        act(() => streams.A.handlers.onDelta("乙"));
        rerender({ id: "A" });
        await waitFor(() => expect(result.current.busy).toBe(true));
        expect(result.current.messages[1].content).toBe("甲乙");
        act(() => streams.A.handlers.onDelta("丙"));
        expect(result.current.messages[1].content).toBe("甲乙丙");
        act(() => streams.A.handlers.onDone?.("m1", "", false));
        await act(async () => { streams.A.end(); });
        await waitFor(() => expect(result.current.busy).toBe(false));
        expect(result.current.messages[1]).toMatchObject({ pending: false, content: "甲乙丙" });
    });

    it("does not refresh another chat's QA workspace when a background reply gets a skill card", async () => {
        api.fetchChatSession.mockImplementation(async (id: string) => detail(id, "legislative_qa"));
        qaApi.fetchQaWorkspace.mockResolvedValue({ stage: "questions" });
        const streams = mockStreams();
        const { result, rerender } = setup("A");
        await waitFor(() => expect(result.current.qa.skill).toBe("legislative_qa"));
        await startReply(result, "問A");
        await waitFor(() => expect(streams.A).toBeDefined());

        rerender({ id: "B" });
        await waitFor(() => expect(result.current.sessionId).toBe("B"));
        await waitFor(() => expect(result.current.qa.skill).toBe("legislative_qa"));
        await waitFor(() => expect(qaApi.fetchQaWorkspace).toHaveBeenCalledWith("B"));
        qaApi.fetchQaWorkspace.mockClear();

        act(() => streams.A.handlers.onSkillCard?.({ kind: "questions", data: { items: [], confirmed: false } }));
        await act(async () => { streams.A.end(); });
        expect(qaApi.fetchQaWorkspace).not.toHaveBeenCalledWith("A");
    });
});
