import { describe, expect, it } from "vitest";
import type { AgentEvent, AgentNodeSnapshot } from "../lib/api/agents";
import { deriveAgentAttempts, formatChangedSlides } from "../components/dev/agent/attempts";
import { nodeLabel } from "../components/dev/agent/format";

const event = (
    sequence: number,
    eventType: AgentEvent["event_type"],
    occurredAt: string,
    attempt: number,
    durationMs: number | null = null,
): AgentEvent => ({
    run_id: "run-1",
    workflow: "slides",
    node_id: "author",
    agent_role: "author",
    runner: "codex",
    model: "gpt-5.6-luna",
    reasoning_effort: "high",
    worker_id: "worker-1",
    attempt,
    sequence,
    event_type: eventType,
    status: "running",
    phase: "drafting",
    message: null,
    occurred_at: occurredAt,
    duration_ms: durationMs,
    metadata: {},
});

const node: AgentNodeSnapshot = {
    node_id: "author",
    agent_role: "author",
    runner: "codex",
    model: "gpt-5.6-luna",
    reasoning_effort: "high",
    status: "running",
    attempt: 2,
    task_id: "task-1",
    worker_id: "worker-1",
    provider_run_id: null,
    started_at: "2026-01-01T00:00:10Z",
    updated_at: "2026-01-01T00:00:11Z",
    finished_at: null,
    duration_ms: null,
    message: null,
    last_heartbeat_at: "2026-01-01T00:00:11Z",
};

describe("deriveAgentAttempts", () => {
    it("keeps completed attempts and a live latest attempt separate", () => {
        const attempts = deriveAgentAttempts(
            [
                event(1, "node_started", "2026-01-01T00:00:00Z", 1),
                event(2, "node_completed", "2026-01-01T00:00:05Z", 1, 5_000),
                event(3, "node_started", "2026-01-01T00:00:10Z", 2),
            ],
            [node],
            new Date("2026-01-01T00:00:13Z").valueOf(),
        ).get("author");

        expect(attempts).toMatchObject([
            { attempt: 1, status: "completed", durationMs: 5_000 },
            { attempt: 2, status: "running", durationMs: 3_000 },
        ]);
    });
});

describe("nodeLabel", () => {
    it("labels extraction and planning nodes in Traditional Chinese", () => {
        expect(nodeLabel({ node_id: "extraction" })).toBe("擷取 Agent");
        expect(nodeLabel({ node_id: "planning" })).toBe("規劃 Agent");
    });

    it("uses case-insensitive partial matching for known nodes", () => {
        expect(nodeLabel({ node_id: "SOURCE_EXTRACTION" })).toBe("擷取 Agent");
        expect(nodeLabel({ node_id: "planning_v2" })).toBe("規劃 Agent");
    });

    it("preserves an unknown node id", () => {
        expect(nodeLabel({ node_id: "future_node" })).toBe("future_node");
    });

    it("keeps an event-derived terminal status when the snapshot is older", () => {
        const attempts = deriveAgentAttempts(
            [
                event(1, "node_started", "2026-01-01T00:00:00Z", 1),
                event(2, "node_completed", "2026-01-01T00:00:05Z", 1, 5_000),
            ],
            [{ ...node, attempt: 1, started_at: "2026-01-01T00:00:00Z", finished_at: null }],
            new Date("2026-01-01T00:00:13Z").valueOf(),
        );
        const [first] = attempts.get("author") ?? [];
        expect(first.status).toBe("completed");
        expect(first.finishedAt).toBe("2026-01-01T00:00:05Z");
    });
});

describe("validator changed slides", () => {
    it("reads changed_slides from the validator completion event", () => {
        const completed: AgentEvent = {
            ...event(3, "node_completed", "2026-01-01T00:00:09Z", 2, 100),
            node_id: "validator",
            metadata: { changed_slides: "2,4", changed_count: 2 },
        };
        const attempts = deriveAgentAttempts([completed], []);
        const view = attempts.get("validator")?.[0];

        expect(view?.changedSlides).toEqual([2, 4]);
        expect(formatChangedSlides(view?.changedSlides)).toBe("本次變更：第 2、4 張");
    });

    it("reports no change when the count is zero and nothing when metadata is absent", () => {
        expect(formatChangedSlides([])).toBe("本次變更：無");
        expect(formatChangedSlides(undefined)).toBeNull();
    });
});
