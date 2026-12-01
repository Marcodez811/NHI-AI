import { act, renderHook } from "@testing-library/react";
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../lib/api/client";
import type { CreateSlidePayload, SlideJob } from "../lib/api/slides";
import * as api from "../lib/api/slides";
import { useSlideJob } from "../lib/hooks/useSlideJob";

vi.mock("../lib/api/slides", async () => {
    const actual = await vi.importActual<typeof import("../lib/api/slides")>("../lib/api/slides");
    return {
        ...actual,
        createSlideJob: vi.fn(),
        getSlideJob: vi.fn(),
    };
});

const payload: CreateSlidePayload = {
    title: "政策簡報",
    document_ids: ["doc-1"],
    slides_count: 8,
    guidance: "保持精簡。",
};

const job = (overrides: Partial<SlideJob> = {}): SlideJob => ({
    job_id: "job-1",
    status: "running",
    phase: "drafting",
    stage: "working",
    message: "簡報生成中",
    started_at: null,
    finished_at: null,
    error: null,
    download_url: null,
    ...overrides,
});

describe("useSlideJob", () => {
    beforeEach(() => {
        vi.useFakeTimers();
        vi.resetAllMocks();
        window.sessionStorage.clear();
        vi.mocked(api.createSlideJob).mockResolvedValue({
            job_id: "job-1",
            status: "queued",
            phase: "queued",
        });
    });

    afterEach(() => {
        vi.useRealTimers();
    });

    it("backs off after transient failures and resumes polling after recovery", async () => {
        vi.mocked(api.getSlideJob)
            .mockRejectedValueOnce(new ApiError(503, "狀態暫時無法取得"))
            .mockResolvedValueOnce(job())
            .mockResolvedValueOnce(job({ status: "completed", stage: "completed", message: "完成" }));
        const { result } = renderHook(() =>
            useSlideJob({ pollIntervalMs: 250, maxPollIntervalMs: 500 }),
        );

        await act(async () => {
            await result.current.startJob(payload);
        });
        expect(result.current.phase).toBe("polling");
        expect(api.getSlideJob).not.toHaveBeenCalled();

        await act(async () => {
            await vi.advanceTimersByTimeAsync(250);
        });
        expect(result.current.warning).toBe("Status temporarily unavailable—retrying.");
        expect(result.current.consecutivePollFailures).toBe(1);

        await act(async () => {
            await vi.advanceTimersByTimeAsync(249);
        });
        expect(api.getSlideJob).toHaveBeenCalledTimes(1);
        await act(async () => {
            await vi.advanceTimersByTimeAsync(1);
        });
        expect(result.current.warning).toBeNull();
        expect(result.current.consecutivePollFailures).toBe(0);

        await act(async () => {
            await vi.advanceTimersByTimeAsync(250);
        });
        expect(result.current.phase).toBe("completed");
        expect(result.current.job?.status).toBe("completed");
        expect(api.getSlideJob).toHaveBeenCalledTimes(3);
    });

    it("retains the last known phase while a reconnect backs off", async () => {
        vi.mocked(api.getSlideJob)
            .mockResolvedValueOnce(job({ phase: "reviewing", stage: "reviewing" }))
            .mockRejectedValueOnce(new ApiError(503, "temporary outage"))
            .mockResolvedValueOnce(job({ phase: "revising", stage: "revising" }));
        const { result } = renderHook(() =>
            useSlideJob({ pollIntervalMs: 250, maxPollIntervalMs: 500 }),
        );

        await act(async () => {
            await result.current.startJob(payload);
            await vi.advanceTimersByTimeAsync(250);
        });
        expect(result.current.job?.phase).toBe("reviewing");

        await act(async () => {
            await vi.advanceTimersByTimeAsync(250);
        });
        expect(result.current.job?.phase).toBe("reviewing");
        expect(result.current.warning).toBe("Status temporarily unavailable—retrying.");

        await act(async () => {
            await vi.advanceTimersByTimeAsync(500);
        });
        expect(result.current.job?.phase).toBe("revising");
        expect(result.current.phaseHistory).toEqual(["queued", "reviewing", "revising"]);
    });

    it("loads the URL-owned job id and ignores the former single-slot storage key", async () => {
        window.sessionStorage.setItem("nhi-ai:active-slide-job-id", "job-stale");
        vi.mocked(api.getSlideJob).mockResolvedValueOnce(
            job({ job_id: "job-route", phase: "reviewing", stage: "reviewing" }),
        );

        const { result } = renderHook(() =>
            useSlideJob({ jobId: "job-route", pollIntervalMs: 250, maxPollIntervalMs: 500 }),
        );

        await act(async () => {
            await Promise.resolve();
            await Promise.resolve();
        });
        expect(result.current.job?.job_id).toBe("job-route");
        expect(api.getSlideJob).toHaveBeenCalledWith(
            "job-route",
            expect.objectContaining({ signal: expect.any(AbortSignal) }),
        );
        expect(result.current.phaseHistory).toContain("reviewing");
        expect(window.sessionStorage.getItem("nhi-ai:active-slide-job-id")).toBe("job-stale");
    });

    it("persists phase history per job id so a revision count survives a refresh", async () => {
        vi.mocked(api.getSlideJob).mockResolvedValueOnce(
            job({ job_id: "job-route", phase: "revising", stage: "revising" }),
        );
        const first = renderHook(() =>
            useSlideJob({ jobId: "job-route", pollIntervalMs: 250, maxPollIntervalMs: 500 }),
        );
        await act(async () => {
            await Promise.resolve();
            await Promise.resolve();
        });
        expect(first.result.current.phaseHistory).toContain("revising");
        first.unmount();

        // A fresh hook instance for the same URL-owned job id, as a refresh
        // would create, must recover that history before its own first poll
        // resolves — not a separate "active job" slot, only this job's own.
        vi.mocked(api.getSlideJob).mockImplementationOnce(() => new Promise(() => {}));
        const second = renderHook(() =>
            useSlideJob({ jobId: "job-route", pollIntervalMs: 250, maxPollIntervalMs: 500 }),
        );
        await act(async () => {
            await Promise.resolve();
        });
        expect(second.result.current.phaseHistory).toContain("revising");
    });

    it("does not persist a newly created slide job as a competing job selector", async () => {
        const { result } = renderHook(() => useSlideJob());

        await act(async () => {
            await result.current.startJob(payload);
        });

        expect(result.current.job?.job_id).toBe("job-1");
        expect(window.sessionStorage.getItem("nhi-ai:active-slide-job-id")).toBeNull();
    });

    it("parks polling while an outline awaits human review", async () => {
        vi.mocked(api.getSlideJob).mockResolvedValue(
            job({ status: "awaiting_input", phase: "awaiting_outline", stage: "awaiting_outline" }),
        );
        const { result } = renderHook(() => useSlideJob({ pollIntervalMs: 250 }));

        await act(async () => {
            await result.current.startJob(payload);
            await vi.advanceTimersByTimeAsync(250);
        });
        expect(result.current.phase).toBe("awaiting_outline");
        expect(result.current.polling).toBe(false);
        await act(async () => {
            await vi.advanceTimersByTimeAsync(2_000);
        });
        expect(api.getSlideJob).toHaveBeenCalledTimes(1);
    });

    it("keeps polling while phase is awaiting_outline but status is still running", async () => {
        vi.mocked(api.getSlideJob)
            .mockResolvedValueOnce(
                job({ status: "running", phase: "awaiting_outline", stage: "awaiting_outline" }),
            )
            .mockResolvedValueOnce(
                job({ status: "awaiting_input", phase: "awaiting_outline", stage: "awaiting_outline" }),
            );
        const { result } = renderHook(() => useSlideJob({ pollIntervalMs: 250 }));

        await act(async () => {
            await result.current.startJob(payload);
            await vi.advanceTimersByTimeAsync(250);
        });
        expect(result.current.phase).toBe("polling");
        expect(result.current.polling).toBe(true);

        await act(async () => {
            await vi.advanceTimersByTimeAsync(250);
        });
        expect(result.current.phase).toBe("awaiting_outline");
        expect(result.current.polling).toBe(false);
        expect(api.getSlideJob).toHaveBeenCalledTimes(2);
    });

    it("resumes polling after outline approval and leaves the parked phase", async () => {
        vi.mocked(api.getSlideJob)
            .mockResolvedValueOnce(
                job({ status: "awaiting_input", phase: "awaiting_outline", stage: "awaiting_outline" }),
            )
            .mockResolvedValueOnce(
                job({ status: "awaiting_input", phase: "awaiting_outline", stage: "awaiting_outline" }),
            )
            .mockResolvedValueOnce(job({ phase: "drafting", stage: "drafting" }));
        const { result } = renderHook(() => useSlideJob({ pollIntervalMs: 250 }));

        await act(async () => {
            await result.current.startJob(payload);
            await vi.advanceTimersByTimeAsync(250);
        });
        expect(result.current.phase).toBe("awaiting_outline");

        act(() => result.current.resumePolling());
        await act(async () => {
            await vi.advanceTimersByTimeAsync(500);
        });

        expect(result.current.phase).toBe("polling");
        expect(result.current.job?.phase).toBe("drafting");
        expect(api.getSlideJob).toHaveBeenCalledTimes(3);
    });

    it("stops as expired for a missing job and surfaces terminal backend errors", async () => {
        vi.mocked(api.getSlideJob).mockRejectedValueOnce(new ApiError(404, "missing"));
        const { result } = renderHook(() =>
            useSlideJob({ pollIntervalMs: 250, maxPollIntervalMs: 500 }),
        );
        await act(async () => {
            await result.current.startJob(payload);
            await vi.advanceTimersByTimeAsync(250);
        });
        expect(result.current.phase).toBe("expired");
        expect(result.current.error?.message).toBe("This agent job has expired or is no longer available.");

        vi.mocked(api.createSlideJob).mockResolvedValueOnce({ job_id: "job-2", status: "queued", phase: "queued" });
        vi.mocked(api.getSlideJob).mockResolvedValueOnce(
            job({ job_id: "job-2", status: "failed", phase: "failed", stage: "failed", error: "來源格式不支援" }),
        );
        await act(async () => {
            await result.current.retry();
            await vi.advanceTimersByTimeAsync(250);
        });
        expect(result.current.phase).toBe("failed");
        expect(result.current.error?.message).toBe("來源格式不支援");
    });

    it("cancels a scheduled poll when unmounted", async () => {
        vi.mocked(api.getSlideJob).mockResolvedValue(job());
        const { result, unmount } = renderHook(() =>
            useSlideJob({ pollIntervalMs: 250, maxPollIntervalMs: 500 }),
        );
        await act(async () => {
            await result.current.startJob(payload);
        });
        unmount();
        await act(async () => {
            await vi.advanceTimersByTimeAsync(1_000);
        });
        expect(api.getSlideJob).not.toHaveBeenCalled();
    });

    it("ignores a stale poll response after reset", async () => {
        let resolveJob!: (value: SlideJob) => void;
        vi.mocked(api.getSlideJob).mockImplementationOnce(
            () => new Promise((resolve) => { resolveJob = resolve; }),
        );
        const { result } = renderHook(() =>
            useSlideJob({ pollIntervalMs: 250, maxPollIntervalMs: 500 }),
        );

        await act(async () => {
            await result.current.startJob(payload);
            await vi.advanceTimersByTimeAsync(250);
        });
        act(() => result.current.reset());
        await act(async () => {
            resolveJob(job({ status: "completed", phase: "completed" }));
            await Promise.resolve();
        });

        expect(result.current.phase).toBe("idle");
        expect(result.current.job).toBeNull();
    });

    it("runs when session storage is unavailable", async () => {
        vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
            throw new DOMException("blocked", "SecurityError");
        });
        vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
            throw new DOMException("blocked", "SecurityError");
        });
        const { result } = renderHook(() =>
            useSlideJob({ pollIntervalMs: 250, maxPollIntervalMs: 500 }),
        );

        await act(async () => {
            await result.current.startJob(payload);
        });
        expect(result.current.job?.job_id).toBe("job-1");
        expect(result.current.phase).toBe("polling");
    });
});
