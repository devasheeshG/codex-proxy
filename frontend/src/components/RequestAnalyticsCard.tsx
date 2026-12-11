"use client";

import { useId, useMemo, useState } from "react";
import {
    CartesianGrid,
    Line,
    LineChart,
    ResponsiveContainer,
    Tooltip,
    XAxis,
    YAxis,
} from "recharts";
import { ActivityResponse, RequestOutcomeCounts } from "@/lib/types";
import { formatCompactNumber } from "@/lib/format";
import {
    groupRequestCountsByTotals,
    groupRequestOutcomes,
    groupRequestUsers,
    OTHERS_ID,
    orderRequestSeries,
    REQUEST_CHART_X_KEY,
    requestRateBuckets,
    requestSeriesKey,
    requestChartRow,
    requestTooltipEntries,
} from "@/lib/requestAnalytics";
import { STACK_COLORS } from "@/components/Charts";

type View =
    | "tps"
    | "userTps"
    | "ttft"
    | "models"
    | "users"
    | "pooledFailures"
    | "failures"
    | "fallbacks";
const VIEWS: { value: View; label: string }[] = [
    { value: "tps", label: "TPS" },
    { value: "userTps", label: "TPS by user" },
    { value: "ttft", label: "Time to first token" },
    { value: "models", label: "Requests by model" },
    { value: "users", label: "Requests by user" },
    { value: "pooledFailures", label: "Pooled account failure rate by user" },
    { value: "failures", label: "Total failure rate by user" },
    { value: "fallbacks", label: "Fallback rate by user" },
];
const AXIS = "var(--color-chart-axis)";
const GRID = "var(--color-chart-grid)";
const percent = new Intl.NumberFormat(undefined, { style: "percent", maximumFractionDigits: 2 });
const seconds = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });

function formatFirstToken(ms: number) {
    return ms < 1000 ? `${Math.round(ms)} ms` : `${seconds.format(ms / 1000)} s`;
}
function colorFor(index: number) {
    return index < STACK_COLORS.length
        ? STACK_COLORS[index]
        : `hsl(${(index * 137.5) % 360} 55% 60%)`;
}

function dates(ts: string, hourly: boolean) {
    const date = new Date(ts);
    return {
        axis: hourly
            ? date.toLocaleTimeString(undefined, {
                  hour: "2-digit",
                  minute: "2-digit",
                  hour12: false,
              })
            : date.toLocaleDateString(undefined, { month: "short", day: "numeric" }),
        label: date.toLocaleString(undefined, {
            month: "short",
            day: "numeric",
            year: "numeric",
            ...(hourly ? { hour: "2-digit", minute: "2-digit" } : {}),
        }),
    };
}

export function RequestAnalyticsCard({ activity }: { activity: ActivityResponse }) {
    const [view, setView] = useState<View>("tps");
    const [tpsModel, setTpsModel] = useState("");
    const [hidden, setHidden] = useState<Set<string>>(new Set());
    const id = useId();
    const hourly = activity.granularity === "hour";
    const userTpsView = view === "userTps";
    const ttftView = view === "ttft";
    const tpsView = view === "tps" || userTpsView;
    const tpsModels = useMemo(
        () =>
            [
                ...new Set(
                    activity.points.flatMap((point) => Object.keys(point.model_tps_by_user ?? {})),
                ),
            ].sort(),
        [activity],
    );
    const selectedTpsModel = tpsModels.includes(tpsModel) ? tpsModel : (tpsModels[0] ?? "");
    const userView =
        userTpsView ||
        ttftView ||
        view === "users" ||
        view === "pooledFailures" ||
        view === "failures" ||
        view === "fallbacks";
    const pooledFailureView = view === "pooledFailures";
    const failureView = view === "failures";
    const fallbackView = view === "fallbacks";
    const rateView = pooledFailureView || failureView || fallbackView;
    const outcomeBuckets = useMemo(
        () =>
            pooledFailureView || failureView || fallbackView
                ? groupRequestOutcomes(
                      activity.points.map((point) => point.request_outcomes_by_user ?? {}),
                  )
                : [],
        [activity, failureView, fallbackView, pooledFailureView],
    );
    const fallbackBuckets = useMemo(
        () =>
            groupRequestCountsByTotals(
                activity.points.map((point) => point.fallback_requests_by_user ?? {}),
                activity.points.map((point) => point.request_outcomes_by_user ?? {}),
            ),
        [activity],
    );
    const pooledFailureBuckets = useMemo(
        () =>
            groupRequestCountsByTotals(
                activity.points.map((point) => point.pooled_failure_requests_by_user ?? {}),
                activity.points.map((point) => point.request_outcomes_by_user ?? {}),
            ),
        [activity],
    );
    const buckets = useMemo(() => {
        if (view === "users")
            return groupRequestUsers(activity.points.map((point) => point.requests_by_user ?? {}));
        if (view === "pooledFailures")
            return requestRateBuckets(pooledFailureBuckets, outcomeBuckets);
        if (view === "failures")
            return outcomeBuckets.map((bucket) =>
                Object.fromEntries(
                    Object.entries(bucket)
                        .filter(([, counts]) => counts.total > 0)
                        .map(([key, counts]) => [key, counts.failed / counts.total]),
                ),
            );
        if (view === "fallbacks") return requestRateBuckets(fallbackBuckets, outcomeBuckets);
        if (view === "userTps")
            return activity.points.map(
                (point) => point.model_tps_by_user?.[selectedTpsModel] ?? {},
            );
        if (view === "ttft")
            return activity.points.map((point) => point.median_first_token_ms_by_user ?? {});
        return activity.points.map((point) =>
            view === "tps" ? point.model_tps : point.requests_by_model,
        );
    }, [activity, fallbackBuckets, outcomeBuckets, pooledFailureBuckets, selectedTpsModel, view]);

    const series = useMemo(() => {
        const totals = new Map<string, number>();
        for (const [index, bucket] of buckets.entries()) {
            for (const [key, value] of Object.entries(bucket ?? {})) {
                const count = failureView
                    ? (outcomeBuckets[index]?.[key]?.failed ?? 0)
                    : pooledFailureView
                      ? (pooledFailureBuckets[index]?.[key] ?? 0)
                      : fallbackView
                        ? (fallbackBuckets[index]?.[key] ?? 0)
                        : value;
                totals.set(key, (totals.get(key) ?? 0) + count);
            }
        }
        const colorKeys =
            userTpsView || ttftView
                ? [...new Set([...Object.keys(activity.user_names ?? {}), ...totals.keys()])].sort()
                : userView
                  ? [...totals.keys()].sort()
                  : [
                        ...new Set(
                            activity.points.flatMap((point) => [
                                ...Object.keys(point.requests_by_model ?? {}),
                                ...Object.keys(point.model_tps ?? {}),
                            ]),
                        ),
                    ].sort();
        return orderRequestSeries(totals, userView).map((key) => ({
            id: key,
            key: requestSeriesKey(view, key),
            label:
                key === OTHERS_ID ? "Others" : userView ? (activity.user_names?.[key] ?? key) : key,
            color: key === OTHERS_ID ? "var(--color-fog-400)" : colorFor(colorKeys.indexOf(key)),
        }));
    }, [
        activity,
        buckets,
        failureView,
        fallbackBuckets,
        fallbackView,
        pooledFailureBuckets,
        pooledFailureView,
        outcomeBuckets,
        ttftView,
        userTpsView,
        userView,
        view,
    ]);
    const visible = series.filter((s) => !hidden.has(`${view}:${s.id}`));
    const effectiveHidden = visible.length ? hidden : new Set<string>();
    const data = activity.points.map((point, index) => ({
        ...dates(point.ts, hourly),
        ...requestChartRow(
            point.ts,
            buckets[index],
            series,
            tpsView || ttftView || rateView ? null : 0,
        ),
        outcomes: rateView ? outcomeBuckets[index] : undefined,
        fallbacks: fallbackView ? fallbackBuckets[index] : undefined,
        pooledFailures: pooledFailureView ? pooledFailureBuckets[index] : undefined,
    }));
    return (
        <section
            aria-label="Request analytics"
            className="border-ink-700 bg-ink-850 min-w-0 overflow-hidden rounded-xl border shadow-[var(--shadow-card)]"
        >
            <div className="flex flex-col gap-4 p-4 sm:p-5 xl:flex-row xl:items-center xl:justify-between">
                <div className="min-w-0">
                    <h3 className="text-fog-100 text-sm font-semibold">Request analytics</h3>
                </div>
                <div
                    role="tablist"
                    aria-label="Request analytics view"
                    className="border-ink-700 bg-ink-900 grid grid-cols-2 gap-1 rounded-lg border p-1 sm:grid-cols-4"
                >
                    {VIEWS.map((tab) => (
                        <button
                            type="button"
                            role="tab"
                            key={tab.value}
                            id={`${id}-${tab.value}`}
                            aria-controls={`${id}-panel`}
                            aria-selected={view === tab.value}
                            tabIndex={view === tab.value ? 0 : -1}
                            onKeyDown={(event) => {
                                const index = VIEWS.findIndex((item) => item.value === tab.value);
                                const next =
                                    event.key === "ArrowRight"
                                        ? (index + 1) % VIEWS.length
                                        : event.key === "ArrowLeft"
                                          ? (index + VIEWS.length - 1) % VIEWS.length
                                          : event.key === "Home"
                                            ? 0
                                            : event.key === "End"
                                              ? VIEWS.length - 1
                                              : -1;
                                if (next < 0) return;
                                event.preventDefault();
                                setView(VIEWS[next].value);
                                document.getElementById(`${id}-${VIEWS[next].value}`)?.focus();
                            }}
                            onClick={() => setView(tab.value)}
                            className={`focus-visible:outline-brand-400 min-w-0 rounded-md px-2 py-2.5 text-xs font-medium whitespace-normal transition-colors focus-visible:outline-2 sm:px-3 ${view === tab.value ? "bg-ink-700 text-fog-100 shadow-sm" : "text-fog-400 hover:text-fog-200"}`}
                        >
                            {tab.label}
                        </button>
                    ))}
                </div>
            </div>
            <div
                role="tabpanel"
                id={`${id}-panel`}
                aria-labelledby={`${id}-${view}`}
                className="border-ink-700 min-w-0 border-t px-3 py-5 sm:px-5"
            >
                {userTpsView && tpsModels.length ? (
                    <label className="mb-4 flex max-w-full flex-wrap items-center gap-2 sm:gap-3">
                        <span className="text-fog-300 text-xs font-medium">Model</span>
                        <select
                            value={selectedTpsModel}
                            onChange={(event) => setTpsModel(event.target.value)}
                            className="border-ink-600 bg-ink-900 text-fog-100 focus-visible:outline-brand-400 min-h-9 max-w-full min-w-0 flex-1 rounded-md border px-2.5 text-sm focus-visible:outline-2 sm:flex-none"
                        >
                            {tpsModels.map((model) => (
                                <option key={model} value={model}>
                                    {model}
                                </option>
                            ))}
                        </select>
                    </label>
                ) : null}
                {ttftView && series.length ? (
                    <p className="text-fog-400 mb-3 text-xs">Median time to first text</p>
                ) : null}
                {series.length ? (
                    <>
                        <div
                            className="mb-5 flex max-h-28 flex-wrap gap-x-4 gap-y-1 overflow-y-auto"
                            aria-label={userView ? "User series" : "Model series"}
                        >
                            {series.map((s) => {
                                const isHidden = effectiveHidden.has(`${view}:${s.id}`);
                                return (
                                    <button
                                        type="button"
                                        key={s.id}
                                        aria-pressed={!isHidden}
                                        disabled={!isHidden && visible.length === 1}
                                        onClick={() =>
                                            setHidden((current) => {
                                                const next = new Set(current);
                                                const key = `${view}:${s.id}`;
                                                if (next.has(key)) next.delete(key);
                                                else next.add(key);
                                                return next;
                                            })
                                        }
                                        className={`text-fog-300 focus-visible:outline-brand-400 inline-flex max-w-full items-center gap-2 rounded py-1 text-left text-xs focus-visible:outline-2 ${isHidden ? "opacity-35" : ""}`}
                                    >
                                        <span
                                            className="h-2 w-2 shrink-0 rounded-full"
                                            style={{ backgroundColor: s.color }}
                                        />
                                        <span className="min-w-0 font-mono [overflow-wrap:anywhere] whitespace-normal">
                                            {userView
                                                ? s.label
                                                : s.label.replace(/^(gpt-|claude-)/, "")}
                                        </span>
                                    </button>
                                );
                            })}
                        </div>
                        <div className="h-[280px] w-full sm:h-[320px]">
                            <ResponsiveContainer width="100%" height="100%">
                                <LineChart
                                    key={view}
                                    data={data}
                                    margin={{ top: 8, right: 12, left: 0, bottom: 8 }}
                                    accessibilityLayer
                                >
                                    <CartesianGrid
                                        stroke={GRID}
                                        strokeDasharray="3 5"
                                        vertical={false}
                                    />
                                    <XAxis
                                        dataKey={REQUEST_CHART_X_KEY}
                                        tickFormatter={(value) => dates(String(value), hourly).axis}
                                        stroke={AXIS}
                                        tickLine={false}
                                        axisLine={false}
                                        minTickGap={32}
                                        tick={{ fontSize: 11 }}
                                        dy={8}
                                    />
                                    <YAxis
                                        stroke={AXIS}
                                        tickLine={false}
                                        axisLine={false}
                                        width={rateView || ttftView ? 56 : 44}
                                        tick={{ fontSize: 11 }}
                                        domain={rateView ? [0, 1] : [0, "auto"]}
                                        ticks={rateView ? [0, 0.25, 0.5, 0.75, 1] : undefined}
                                        allowDecimals={tpsView || ttftView || rateView}
                                        tickFormatter={(value: number) =>
                                            rateView
                                                ? percent.format(value)
                                                : ttftView
                                                  ? formatFirstToken(value)
                                                  : String(formatCompactNumber(value))
                                        }
                                    />
                                    <Tooltip
                                        content={({ active, payload }) => {
                                            if (!active || !payload?.length) return null;
                                            const row = payload[0]?.payload;
                                            if (!row) return null;
                                            const entries = requestTooltipEntries(
                                                row,
                                                series,
                                                effectiveHidden,
                                                view,
                                            );
                                            if (!entries.length) return null;
                                            return (
                                                <div className="border-ink-600 bg-ink-950 text-fog-200 w-max max-w-[calc(100vw-5rem)] rounded-xl border p-3 text-xs shadow-xl sm:max-w-[22rem]">
                                                    <p className="text-fog-400 mb-2">
                                                        {String(row.label ?? "")}
                                                    </p>
                                                    <ul className="divide-ink-800 divide-y">
                                                        {entries.map((entry) => {
                                                            const counts = (
                                                                row.outcomes as
                                                                    | Record<
                                                                          string,
                                                                          RequestOutcomeCounts
                                                                      >
                                                                    | undefined
                                                            )?.[entry.id];
                                                            const count = pooledFailureView
                                                                ? ((
                                                                      row.pooledFailures as
                                                                          | Record<string, number>
                                                                          | undefined
                                                                  )?.[entry.id] ?? 0)
                                                                : fallbackView
                                                                  ? ((
                                                                        row.fallbacks as
                                                                            | Record<string, number>
                                                                            | undefined
                                                                    )?.[entry.id] ?? 0)
                                                                  : counts?.failed;
                                                            const value = rateView
                                                                ? percent.format(entry.value)
                                                                : tpsView
                                                                  ? `${entry.value.toFixed(2)} t/s`
                                                                  : ttftView
                                                                    ? formatFirstToken(entry.value)
                                                                    : `${entry.value.toLocaleString()} req`;
                                                            return (
                                                                <li
                                                                    key={entry.key}
                                                                    className={
                                                                        rateView
                                                                            ? "grid gap-y-1 py-1.5"
                                                                            : "flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 py-1.5"
                                                                    }
                                                                >
                                                                    <span
                                                                        className="min-w-0 [overflow-wrap:anywhere] whitespace-normal"
                                                                        style={{
                                                                            color: entry.color,
                                                                        }}
                                                                    >
                                                                        {entry.label}
                                                                    </span>
                                                                    <span className="flex flex-wrap items-baseline gap-x-2 font-mono tabular-nums">
                                                                        <span>{value}</span>
                                                                        {counts &&
                                                                        count !== undefined ? (
                                                                            <span className="text-fog-400">
                                                                                {count.toLocaleString()}{" "}
                                                                                of{" "}
                                                                                {counts.total.toLocaleString()}{" "}
                                                                                requests
                                                                            </span>
                                                                        ) : null}
                                                                    </span>
                                                                </li>
                                                            );
                                                        })}
                                                    </ul>
                                                </div>
                                            );
                                        }}
                                    />
                                    {series.map((s) => (
                                        <Line
                                            key={s.id}
                                            dataKey={s.key}
                                            name={s.label}
                                            stroke={s.color}
                                            strokeWidth={2.4}
                                            type={userTpsView || ttftView ? "linear" : "monotone"}
                                            dot={{ r: 2, strokeWidth: 0, fill: s.color }}
                                            activeDot={{ r: 5, fill: s.color }}
                                            hide={effectiveHidden.has(`${view}:${s.id}`)}
                                            connectNulls={false}
                                            isAnimationActive={false}
                                        />
                                    ))}
                                </LineChart>
                            </ResponsiveContainer>
                        </div>
                    </>
                ) : (
                    <div className="text-fog-400 flex h-[280px] items-center justify-center text-sm">
                        {tpsView
                            ? "No TPS measurements in this range."
                            : ttftView
                              ? "No first-token measurements in this range."
                              : rateView
                                ? "No finalized requests in this range."
                                : "No requests in this range."}
                    </div>
                )}
            </div>
        </section>
    );
}
