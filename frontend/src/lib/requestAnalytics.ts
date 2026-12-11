import type { ActivityPoint, RequestOutcomeCounts } from "./types";

export const OTHERS_ID = "__others__";

export function rankedTpsModels(
    points: readonly Pick<ActivityPoint, "model_tps_by_user" | "requests_by_model">[],
): string[] {
    const measured = new Set<string>();
    const counts = new Map<string, number>();
    for (const point of points) {
        for (const model of Object.keys(point.model_tps_by_user ?? {})) measured.add(model);
        for (const [model, count] of Object.entries(point.requests_by_model ?? {})) {
            counts.set(model, (counts.get(model) ?? 0) + count);
        }
    }
    return [...measured].sort(
        (a, b) => (counts.get(b) ?? 0) - (counts.get(a) ?? 0) || a.localeCompare(b),
    );
}

/** Group by request volume over the full selected range, before bucketing. */
function groupUserBuckets<T>(
    buckets: Record<string, T>[],
    volume: (value: T) => number,
    combine: (current: T | undefined, value: T) => T,
    cutoff: number,
): Record<string, T>[] {
    const totals = new Map<string, number>();
    for (const bucket of buckets) {
        for (const [id, value] of Object.entries(bucket))
            totals.set(id, (totals.get(id) ?? 0) + volume(value));
    }
    const total = [...totals.values()].reduce((sum, count) => sum + count, 0);
    const smaller = new Set(
        [...totals].filter(([, count]) => total > 0 && count / total < cutoff).map(([id]) => id),
    );
    return buckets.map((bucket) => {
        const result: Record<string, T> = {};
        for (const [id, value] of Object.entries(bucket)) {
            const key = smaller.has(id) ? OTHERS_ID : id;
            result[key] = combine(result[key], value);
        }
        return result;
    });
}

export function groupRequestUsers(buckets: Record<string, number>[], cutoff = 0.05) {
    return groupUserBuckets(
        buckets,
        (count) => count,
        (current, count) => (current ?? 0) + count,
        cutoff,
    );
}

export function groupRequestOutcomes(
    buckets: Record<string, RequestOutcomeCounts>[],
    cutoff = 0.05,
) {
    return groupUserBuckets(
        buckets,
        (counts) => counts.total,
        (current, counts) => ({
            failed: (current?.failed ?? 0) + counts.failed,
            total: (current?.total ?? 0) + counts.total,
        }),
        cutoff,
    );
}

export function groupRequestCountsByTotals(
    buckets: Record<string, number>[],
    totalBuckets: Record<string, RequestOutcomeCounts>[],
    cutoff = 0.05,
) {
    const totals = new Map<string, number>();
    for (const bucket of totalBuckets)
        for (const [id, counts] of Object.entries(bucket))
            totals.set(id, (totals.get(id) ?? 0) + counts.total);
    const total = [...totals.values()].reduce((sum, count) => sum + count, 0);
    const smaller = new Set(
        [...totals].filter(([, count]) => total > 0 && count / total < cutoff).map(([id]) => id),
    );
    return buckets.map((bucket) => {
        const result: Record<string, number> = {};
        for (const [id, count] of Object.entries(bucket)) {
            const key = smaller.has(id) ? OTHERS_ID : id;
            result[key] = (result[key] ?? 0) + count;
        }
        return result;
    });
}

export function requestRateBuckets(
    countBuckets: Record<string, number>[],
    outcomeBuckets: Record<string, RequestOutcomeCounts>[],
) {
    return outcomeBuckets.map((bucket, index) =>
        Object.fromEntries(
            Object.entries(bucket)
                .filter(([, counts]) => counts.total > 0)
                .map(([key, counts]) => [key, (countBuckets[index]?.[key] ?? 0) / counts.total]),
        ),
    );
}

export function orderRequestSeries(totals: ReadonlyMap<string, number>, userView: boolean) {
    return [...totals.keys()].sort((a, b) => {
        if (userView) {
            const othersLast = Number(a === OTHERS_ID) - Number(b === OTHERS_ID);
            if (othersLast) return othersLast;
            const byCount = (totals.get(b) ?? 0) - (totals.get(a) ?? 0);
            if (byCount) return byCount;
        }
        return a.localeCompare(b);
    });
}

export const REQUEST_CHART_X_KEY = "timestamp";

/** Recharts interprets dots/brackets as object paths. Encode the identity,
 * never its current ranking, so one line cannot inherit another series' data. */
export function requestSeriesKey(view: string, id: string): string {
    return `${view}_${Array.from(id, (character) => character.codePointAt(0)!.toString(16)).join("_")}`;
}

export function requestChartRow(
    timestamp: string,
    values: Record<string, number> | undefined,
    series: readonly { id: string; key: string }[],
    missing: number | null,
): Record<string, number | string | null> {
    return {
        [REQUEST_CHART_X_KEY]: timestamp,
        ...Object.fromEntries(series.map((item) => [item.key, values?.[item.id] ?? missing])),
    };
}

/** Use the exact row plotted by the lines, rather than cached tooltip registrations. */
export function requestTooltipEntries(
    row: Record<string, unknown>,
    series: readonly { id: string; key: string; label: string; color: string }[],
    hidden: ReadonlySet<string>,
    view: string,
) {
    return series.flatMap((item) => {
        const value = row[item.key];
        return !hidden.has(`${view}:${item.id}`) &&
            typeof value === "number" &&
            Number.isFinite(value)
            ? [{ ...item, value }]
            : [];
    });
}
