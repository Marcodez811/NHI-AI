"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
    fetchAgentRun,
    fetchAgentRunEvents,
    fetchAgentRuns,
} from "../api/agents";
import type {
    AgentEvent,
    AgentRunListResponse,
    AgentRunSnapshot,
    AgentRunSummary,
} from "../api/agents";
import { ApiError, getApiErrorMessage } from "../api/client";

export interface UseAgentDevRunsOptions {
    pollIntervalMs?: number;
    runLimit?: number;
    eventLimit?: number;
}

export interface UseAgentDevRunsResult {
    runs: AgentRunSummary[];
    selectedRunId: string | null;
    selectRun: (runId: string) => void;
    snapshot: AgentRunSnapshot | null;
    events: AgentEvent[];
    loading: boolean;
    detailLoading: boolean;
    error: ApiError | null;
    detailError: ApiError | null;
    lastUpdatedAt: Date | null;
    refresh: () => Promise<void>;
}

const DEFAULT_POLL_INTERVAL = 10_000;
const DEFAULT_RUN_LIMIT = 50;
const DEFAULT_EVENT_LIMIT = 200;
const TERMINAL_STATUSES = new Set(["completed", "failed"]);
const LIFECYCLE_EVENT_TYPES = new Set([
    "run_started",
    "phase_changed",
    "node_started",
    "node_completed",
    "node_failed",
    "run_completed",
    "run_failed",
]);

function asApiError(error: unknown, fallback: string): ApiError {
    if (error instanceof ApiError) return error;
    if (error instanceof Error && error.message) return new ApiError(0, error.message);
    return new ApiError(0, getApiErrorMessage(error, fallback));
}

function isTerminal(status: string | undefined | null): boolean {
    return status ? TERMINAL_STATUSES.has(status) : false;
}

function pickSelection(runs: AgentRunSummary[], currentId: string | null): string | null {
    if (currentId && runs.some((run) => run.run_id === currentId)) return currentId;
    return runs[0]?.run_id ?? null;
}

interface EventPageOptions {
    startCursor: number;
    targetSequence: number;
    limit: number;
    signal: AbortSignal;
    isStale: () => boolean;
}

/**
 * Page through events after ``startCursor`` until ``targetSequence``. Returns
 * null when the load went stale, so callers never commit a partial cursor.
 */
async function fetchEventPages(
    runId: string,
    { startCursor, targetSequence, limit, signal, isStale }: EventPageOptions,
): Promise<{ cursor: number; lifecycle: Map<number, AgentEvent> } | null> {
    let cursor = startCursor;
    const lifecycle = new Map<number, AgentEvent>();
    do {
        const previousCursor = cursor;
        const page = await fetchAgentRunEvents(runId, { after: cursor, limit, signal });
        if (isStale()) return null;
        for (const event of page.events) {
            cursor = Math.max(cursor, event.sequence);
            if (LIFECYCLE_EVENT_TYPES.has(event.event_type)) lifecycle.set(event.sequence, event);
        }
        cursor = Math.max(cursor, page.next_after ?? cursor);
        if (!page.events.length || cursor <= previousCursor) break;
    } while (cursor < targetSequence);
    return { cursor, lifecycle };
}

/**
 * Polls the gated agent telemetry endpoints. Event cursors are sequence based,
 * so reconnects and overlapping list/detail responses cannot duplicate rows.
 */
export function useAgentDevRuns(
    options: UseAgentDevRunsOptions = {},
): UseAgentDevRunsResult {
    const pollInterval = Math.max(500, options.pollIntervalMs ?? DEFAULT_POLL_INTERVAL);
    const runLimit = Math.max(1, options.runLimit ?? DEFAULT_RUN_LIMIT);
    const eventLimit = Math.max(1, options.eventLimit ?? DEFAULT_EVENT_LIMIT);
    const mounted = useRef(true);
    const selectedRunIdRef = useRef<string | null>(null);
    const terminalRunRef = useRef(false);
    const eventCursor = useRef(0);
    const eventsBySequence = useRef(new Map<number, AgentEvent>());
    const listRequest = useRef<AbortController | null>(null);
    const detailRequest = useRef<AbortController | null>(null);
    const inFlight = useRef(false);
    const pendingForced = useRef(false);
    const selectionGeneration = useRef(0);

    const [runs, setRuns] = useState<AgentRunSummary[]>([]);
    const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
    const [snapshot, setSnapshot] = useState<AgentRunSnapshot | null>(null);
    const [events, setEvents] = useState<AgentEvent[]>([]);
    const [loading, setLoading] = useState(true);
    const [detailLoading, setDetailLoading] = useState(false);
    const [error, setError] = useState<ApiError | null>(null);
    const [detailError, setDetailError] = useState<ApiError | null>(null);
    const [lastUpdatedAt, setLastUpdatedAt] = useState<Date | null>(null);

    const resetEvents = useCallback(() => {
        selectionGeneration.current += 1;
        eventCursor.current = 0;
        eventsBySequence.current.clear();
        setEvents([]);
    }, []);

    const selectRun = useCallback((runId: string) => {
        if (!runId || runId === selectedRunIdRef.current) return;
        selectedRunIdRef.current = runId;
        terminalRunRef.current = false;
        detailRequest.current?.abort();
        setSelectedRunId(runId);
        setSnapshot(null);
        setDetailError(null);
        resetEvents();
    }, [resetEvents]);

    const isMounted = useCallback(() => typeof window !== "undefined" && mounted.current, []);
    const isGone = useCallback((signal: AbortSignal) => !isMounted() || signal.aborted, [isMounted]);

    const commitDetail = useCallback((
        nextSnapshot: AgentRunSnapshot,
        { cursor, lifecycle }: { cursor: number; lifecycle: Map<number, AgentEvent> },
    ) => {
        eventCursor.current = cursor;
        for (const [sequence, event] of lifecycle) eventsBySequence.current.set(sequence, event);
        setSnapshot(nextSnapshot);
        terminalRunRef.current = isTerminal(nextSnapshot.status) && cursor >= nextSnapshot.last_sequence;
        setDetailError(null);
        setEvents([...eventsBySequence.current.values()].sort((a, b) => a.sequence - b.sequence));
        setLastUpdatedAt(new Date());
    }, []);

    const loadDetail = useCallback(async (runId: string, signal: AbortSignal) => {
        setDetailLoading(true);
        const generation = selectionGeneration.current;
        const isStale = () => isGone(signal) || selectionGeneration.current !== generation;
        try {
            // Read the snapshot first so a terminal run gives us a fixed
            // sequence target. The event stream is paginated, and fetching
            // only one page can otherwise leave a terminal run incomplete.
            const nextSnapshot = await fetchAgentRun(runId, { signal });
            if (isStale()) return;
            const fetched = await fetchEventPages(runId, {
                startCursor: eventCursor.current,
                targetSequence: nextSnapshot.last_sequence,
                limit: eventLimit,
                signal,
                isStale,
            });
            // A selection change mid-load cleared the timeline; committing
            // this load's cursor would skip the events before it.
            if (fetched && !isStale()) commitDetail(nextSnapshot, fetched);
        } catch (requestError) {
            if (isGone(signal)) return;
            setDetailError(asApiError(requestError, "代理執行詳情暫時無法載入。"));
        } finally {
            if (isMounted()) setDetailLoading(false);
        }
    }, [commitDetail, eventLimit, isGone, isMounted]);

    const applySelection = useCallback((runId: string | null) => {
        selectedRunIdRef.current = runId;
        terminalRunRef.current = false;
        setSelectedRunId(runId);
        setSnapshot(null);
        setDetailError(null);
        resetEvents();
    }, [resetEvents]);

    const refreshDetail = useCallback(async (runId: string) => {
        detailRequest.current?.abort();
        const detailController = new AbortController();
        detailRequest.current = detailController;
        await loadDetail(runId, detailController.signal);
    }, [loadDetail]);

    const fetchAndApplyRuns = useCallback(async (forceDetail: boolean) => {
        const controller = new AbortController();
        listRequest.current = controller;
        try {
            const response: AgentRunListResponse = await fetchAgentRuns(runLimit, {
                signal: controller.signal,
            });
            if (isGone(controller.signal)) return;
            setRuns(response.runs);
            setError(null);
            setLoading(false);
            setLastUpdatedAt(new Date());

            const nextSelected = pickSelection(response.runs, selectedRunIdRef.current);
            if (nextSelected !== selectedRunIdRef.current) applySelection(nextSelected);
            if (nextSelected && (forceDetail || !terminalRunRef.current)) await refreshDetail(nextSelected);
        } catch (requestError) {
            if (isGone(controller.signal)) return;
            setError(asApiError(requestError, "代理執行清單暫時無法載入。"));
            setLoading(false);
        }
    }, [applySelection, isGone, refreshDetail, runLimit]);

    const refreshRuns = useCallback(async function run(forceDetail = false): Promise<void> {
        if (!mounted.current) return;
        if (inFlight.current) {
            // Interval ticks can be dropped, but a forced refresh (manual or
            // after selecting a run) must run once the current poll ends.
            if (forceDetail) pendingForced.current = true;
            return;
        }
        inFlight.current = true;
        try {
            await fetchAndApplyRuns(forceDetail);
        } finally {
            inFlight.current = false;
        }
        if (pendingForced.current && mounted.current) {
            pendingForced.current = false;
            await run(true);
        }
    }, [fetchAndApplyRuns]);

    const refresh = useCallback(async () => {
        await refreshRuns(true);
    }, [refreshRuns]);

    useEffect(() => {
        mounted.current = true;
        void refreshRuns();
        const timer = window.setInterval(() => void refreshRuns(), pollInterval);
        return () => {
            mounted.current = false;
            window.clearInterval(timer);
            listRequest.current?.abort();
            detailRequest.current?.abort();
        };
    }, [pollInterval, refreshRuns]);

    return {
        runs,
        selectedRunId,
        selectRun,
        snapshot,
        events,
        loading,
        detailLoading,
        error,
        detailError,
        lastUpdatedAt,
        refresh,
    };
}
