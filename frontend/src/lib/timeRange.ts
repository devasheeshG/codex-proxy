import type { TimeRange } from "./types";

export const TIME_RANGE_PRESETS = [
    { label: "Last hour", minutes: 60 },
    { label: "Last 6 hours", minutes: 360 },
    { label: "Last 24 hours", minutes: 1440 },
    { label: "Last 7 days", minutes: 10080 },
    { label: "This month", kind: "month" },
    { label: "Last 30 days", minutes: 43200 },
    { label: "Last 90 days", minutes: 129600 },
    { label: "All time", kind: "all" },
] as const;

export const DEFAULT_TIME_RANGE: TimeRange = { label: "This month" };

function findPreset(label: string | null) {
    return TIME_RANGE_PRESETS.find((preset) => preset.label === label);
}

/** Older URLs contain fixed timestamps even for presets. The preset takes precedence. */
export function readTimeRange(params: URLSearchParams): TimeRange {
    const label = params.get("range");
    const preset = findPreset(label);
    if (preset) return { label: preset.label };

    const start = params.get("start") || undefined;
    const end = params.get("end") || undefined;
    if (start || end) return { start, end, label: label || "Custom range" };

    return DEFAULT_TIME_RANGE;
}

export function timeRangeQuery(range: TimeRange) {
    const preset = findPreset(range.label);
    return {
        range: range.label,
        start: preset ? undefined : range.start,
        end: preset ? undefined : range.end,
    };
}

export function normalizeTimeRangeQuery(params: URLSearchParams) {
    if (findPreset(params.get("range"))) {
        params.delete("start");
        params.delete("end");
    }
}

/** Resolve presets at fetch time. Keep an explicit end for All time because the API uses default windows when both bounds are absent. */
export function resolveTimeRange(range: TimeRange, now = new Date()): TimeRange {
    const preset = findPreset(range.label);
    if (!preset) return range;

    const end = now.toISOString();
    if ("minutes" in preset) {
        const start = new Date(now.getTime() - preset.minutes * 60000).toISOString();
        return { start, end, label: preset.label };
    }
    if (preset.kind === "month") {
        // UTC, like spend caps and provider bills, whatever the viewer's timezone.
        const start = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), 1)).toISOString();
        return { start, end, label: preset.label };
    }
    return { end, label: preset.label };
}
