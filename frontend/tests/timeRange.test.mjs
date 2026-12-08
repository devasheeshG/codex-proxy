import assert from "node:assert/strict";
import test from "node:test";
import {
    TIME_RANGE_PRESETS,
    normalizeTimeRangeQuery,
    readTimeRange,
    resolveTimeRange,
    timeRangeQuery,
} from "../src/lib/timeRange.ts";

function toParams(range) {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(timeRangeQuery(range))) {
        if (value !== undefined) params.set(key, value);
    }
    return params;
}

test("every rolling preset keeps only its name in the URL and rolls forward on reload", () => {
    const before = new Date("2026-12-08T06:00:00Z");
    const after = new Date("2026-12-08T08:00:00Z");

    for (const preset of TIME_RANGE_PRESETS) {
        if (!("minutes" in preset)) continue;
        const params = toParams(resolveTimeRange({ label: preset.label }, before));
        assert.deepEqual([...params], [["range", preset.label]]);
        assert.deepEqual(resolveTimeRange(readTimeRange(params), after), {
            label: preset.label,
            start: new Date(after.getTime() - preset.minutes * 60000).toISOString(),
            end: after.toISOString(),
        });
    }
});

test("legacy preset links ignore their frozen timestamps and retain other filters", () => {
    const params = new URLSearchParams({
        range: "Last 6 hours",
        start: "2026-12-07T00:00:00Z",
        end: "2026-12-07T06:00:00Z",
        user: "user-id",
        page: "2",
    });
    const now = new Date("2026-12-08T08:00:00Z");
    assert.deepEqual(resolveTimeRange(readTimeRange(params), now), {
        label: "Last 6 hours",
        start: "2026-12-08T02:00:00.000Z",
        end: now.toISOString(),
    });
    normalizeTimeRangeQuery(params);
    assert.deepEqual(Object.fromEntries(params), {
        range: "Last 6 hours",
        user: "user-id",
        page: "2",
    });
});

test("This month uses the current local month, including after a year rollover", () => {
    const params = toParams({ label: "This month" });
    const now = new Date(2027, 0, 2, 12);
    const expected = {
        label: "This month",
        start: new Date(2027, 0, 1).toISOString(),
        end: now.toISOString(),
    };
    assert.deepEqual(resolveTimeRange(readTimeRange(params), now), expected);
    assert.deepEqual([...params], [["range", "This month"]]);
    assert.deepEqual(resolveTimeRange(readTimeRange(new URLSearchParams()), now), expected);
});

test("All time has no lower bound and its API upper bound follows the clock", () => {
    const url = toParams({ label: "All time" });
    assert.deepEqual([...url], [["range", "All time"]]);
    const now = new Date("2026-12-08T09:00:00Z");
    const legacy = new URLSearchParams("range=All+time&end=2026-12-07T09%3A00%3A00Z");
    assert.deepEqual(resolveTimeRange(readTimeRange(legacy), now), {
        label: "All time",
        end: now.toISOString(),
    });
});

test("custom windows and unlabeled timestamp links keep exact bounds on reload", () => {
    const range = {
        label: "Dec 7, 1:15 PM → Dec 7, 4:45 PM",
        start: "2026-12-07T13:15:00.000Z",
        end: "2026-12-07T16:45:00.000Z",
    };
    const params = toParams(range);
    normalizeTimeRangeQuery(params);
    assert.deepEqual(resolveTimeRange(readTimeRange(params), new Date("2027-01-01")), range);
    params.delete("range");
    assert.deepEqual(resolveTimeRange(readTimeRange(params)), { ...range, label: "Custom range" });
});
