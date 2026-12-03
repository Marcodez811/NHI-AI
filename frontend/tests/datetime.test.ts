import { describe, expect, it } from "vitest";
import { appZoneParts, parseServerTime, serverTimeMs } from "../lib/datetime";
import { versionTime } from "../components/chat/qa/QaCards";

describe("server times", () => {
    it("reads an ISO time without an offset as UTC", () => {
        expect(parseServerTime("2026-12-03T03:51:12.008807")?.toISOString()).toBe("2026-12-03T03:51:12.008Z");
        expect(serverTimeMs("2026-12-03T03:51:12Z")).toBe(serverTimeMs("2026-12-03T11:51:12+08:00"));
    });

    it("rejects missing or invalid values", () => {
        expect(parseServerTime(null)).toBeNull();
        expect(parseServerTime("not a date")).toBeNull();
        expect(serverTimeMs(undefined)).toBeNaN();
    });

    it("shows Taiwan time whatever the machine's zone", () => {
        expect(appZoneParts(new Date("2026-12-03T03:51:00Z"))).toMatchObject({ month: 12, day: 3, hour: 11, minute: 51 });
        expect(versionTime("2026-12-03T03:51:12.008807")).toBe("12/3 11:51");
        expect(versionTime("2026-12-03T17:05:00+00:00")).toBe("12/4 01:05");
    });
});
