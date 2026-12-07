import type { AgentEvent, AgentNodeSnapshot } from "../../../lib/api/agents";
import { serverTimeMs } from "../../../lib/datetime";

export interface AgentAttemptView {
    nodeId: string;
    attempt: number;
    status: string;
    startedAt: string | null;
    finishedAt: string | null;
    durationMs: number | null;
    /** Content slides the author changed in this attempt (validator events only). */
    changedSlides?: number[] | null;
}

function parseChangedSlides(metadata: AgentEvent["metadata"] | undefined): number[] | null {
    if (!metadata || typeof metadata.changed_count !== "number") return null;
    const raw = typeof metadata.changed_slides === "string" ? metadata.changed_slides : "";
    return raw.split(",").map((item) => Number(item)).filter((item) => Number.isInteger(item) && item > 0);
}

/** 「本次變更：第 2、4 張」; null when the event carried no change data. */
export function formatChangedSlides(changed: number[] | null | undefined): string | null {
    if (!changed) return null;
    return changed.length === 0 ? "本次變更：無" : `本次變更：第 ${changed.join("、")} 張`;
}

const NODE_LIFECYCLE_EVENTS = new Set(["node_started", "node_completed", "node_failed"]);

function elapsed(startedAt: string | null, finishedAt: string | null, now: number): number | null {
    if (!startedAt) return null;
    const start = serverTimeMs(startedAt);
    const end = finishedAt ? serverTimeMs(finishedAt) : now;
    return Number.isNaN(start) || Number.isNaN(end) ? null : Math.max(0, end - start);
}

const keyFor = (nodeId: string, attempt: number) => `${nodeId}:${attempt}`;
const isTerminalStatus = (status: string) => status === "completed" || status === "failed";

function applyLifecycleEvent(current: AgentAttemptView | undefined, event: AgentEvent & { node_id: string; attempt: number }): AgentAttemptView {
    const next = current ?? {
        nodeId: event.node_id,
        attempt: event.attempt,
        status: "running",
        startedAt: null,
        finishedAt: null,
        durationMs: null,
    };
    if (event.event_type === "node_started") {
        next.status = "running";
        next.startedAt = next.startedAt ?? event.occurred_at;
    } else {
        next.status = event.event_type === "node_completed" ? "completed" : "failed";
        next.finishedAt = event.occurred_at;
        next.durationMs = event.duration_ms;
        const changed = event.event_type === "node_completed" ? parseChangedSlides(event.metadata) : null;
        if (changed) next.changedSlides = changed;
    }
    return next;
}

function mergeSnapshot(current: AgentAttemptView | undefined, node: AgentNodeSnapshot & { attempt: number }): AgentAttemptView {
    const snapshotAttempt: AgentAttemptView = {
        nodeId: node.node_id,
        attempt: node.attempt,
        status: node.status,
        startedAt: node.started_at,
        finishedAt: node.finished_at,
        durationMs: node.duration_ms,
    };
    if (!current) return snapshotAttempt;
    // The snapshot is read before the events, so it can lag them. Within one
    // attempt the lifecycle only moves forward, so a terminal event status
    // outranks an older non-terminal snapshot.
    const keepEventStatus = isTerminalStatus(current.status) && !isTerminalStatus(snapshotAttempt.status);
    return {
        ...current,
        status: keepEventStatus ? current.status : (snapshotAttempt.status || current.status),
        startedAt: current.startedAt ?? snapshotAttempt.startedAt,
        finishedAt: snapshotAttempt.finishedAt ?? current.finishedAt,
        durationMs: snapshotAttempt.durationMs ?? current.durationMs,
        changedSlides: current.changedSlides,
    };
}

/** Reconstruct activation history from lifecycle events; snapshots hold latest only. */
export function deriveAgentAttempts(
    events: AgentEvent[],
    nodes: AgentNodeSnapshot[],
    now = Date.now(),
): Map<string, AgentAttemptView[]> {
    const byKey = new Map<string, AgentAttemptView>();

    for (const event of events) {
        if (!event.node_id || event.attempt === null || !NODE_LIFECYCLE_EVENTS.has(event.event_type)) continue;
        const key = keyFor(event.node_id, event.attempt);
        byKey.set(key, applyLifecycleEvent(byKey.get(key), { ...event, node_id: event.node_id, attempt: event.attempt }));
    }

    for (const node of nodes) {
        if (node.attempt === null) continue;
        const key = keyFor(node.node_id, node.attempt);
        byKey.set(key, mergeSnapshot(byKey.get(key), { ...node, attempt: node.attempt }));
    }

    const byNode = new Map<string, AgentAttemptView[]>();
    for (const item of byKey.values()) {
        const durationMs = elapsed(item.startedAt, item.finishedAt, now) ?? item.durationMs;
        const list = byNode.get(item.nodeId) ?? [];
        list.push({ ...item, durationMs });
        byNode.set(item.nodeId, list);
    }
    for (const list of byNode.values()) list.sort((left, right) => left.attempt - right.attempt);
    return byNode;
}
