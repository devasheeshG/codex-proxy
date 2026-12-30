"use client";

// ---------------------------------------------------------------------------
// Dashboard charts, built on Recharts and themed to the neutral Codex palette.
//
//   - TimeSeriesChart: area or bar over a time axis (daily volume, hourly peaks)
//     with hairline horizontal gridlines, muted axes and a dark tooltip card.
//   - RankedBars: a horizontal ranked list (e.g. top users) — clearer than a
//     vertical bar for a handful of labelled categories.
//   - ChartCard: the surrounding card with title, subtitle and an optional
//     total / control row.
//
// Colours come from the --color-chart-* tokens in globals.css.
// ---------------------------------------------------------------------------

import {
    Area,
    AreaChart,
    Bar,
    BarChart,
    CartesianGrid,
    ResponsiveContainer,
    Tooltip,
    XAxis,
    YAxis,
} from "recharts";
import { formatNumber } from "@/lib/format";

export type ChartTone = "green" | "blue" | "violet" | "amber";

const TONE_COLOR: Record<ChartTone, string> = {
    green: "var(--color-chart-1)",
    blue: "var(--color-chart-2)",
    violet: "var(--color-chart-3)",
    amber: "var(--color-chart-4)",
};

const GRID = "var(--color-chart-grid)";
const AXIS = "var(--color-chart-axis)";

// Compact y-axis ticks: 950 -> "950", 12_300 -> "12.3k", 1_200_000 -> "1.2M".
function compact(value: number): string {
    if (Math.abs(value) < 1_000) return String(value);
    if (Math.abs(value) < 1_000_000) return `${trimDecimal(value / 1_000)}k`;
    if (Math.abs(value) < 1_000_000_000) return `${trimDecimal(value / 1_000_000)}M`;
    return `${trimDecimal(value / 1_000_000_000)}B`;
}
function trimDecimal(n: number): string {
    return n.toFixed(1).replace(/\.0$/, "");
}

// --- Tooltip ----------------------------------------------------------------

// --- Time-series (area / bar) ----------------------------------------------

// --- Dual-area chart (two overlaid series with independent formatting) -------

export interface DualSeries {
    key: string;
    label: string;
    tone: ChartTone;
    format: (v: number) => string;
}

function DualAreaTooltip({
    active,
    payload,
    series,
}: {
    active?: boolean;
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    payload?: Array<{ payload: any }>;
    series: [DualSeries, DualSeries];
}) {
    if (!active || !payload || payload.length === 0) return null;
    const row = payload[0].payload;
    return (
        <div className="border-ink-600 bg-ink-900/95 rounded-md border px-3 py-2 shadow-[var(--shadow-pop)] backdrop-blur-sm">
            <div className="text-fog-400 text-[11px]">{row.label}</div>
            <div className="mt-1 space-y-0.5">
                {series.map((s) => (
                    <div key={s.key} className="flex items-center gap-1.5">
                        <span
                            className="h-2 w-2 shrink-0 rounded-full"
                            style={{ backgroundColor: TONE_COLOR[s.tone] }}
                        />
                        <span className="text-fog-300 text-[11px]">{s.label}</span>
                        <span className="text-fog-100 ml-auto font-mono text-[11px] font-semibold tabular-nums">
                            {s.format(Number(row[s.key]) || 0)}
                        </span>
                    </div>
                ))}
            </div>
        </div>
    );
}

export function DualAreaChart({
    data,
    series,
    height = 220,
    axisInterval = "preserveStartEnd",
}: {
    data: Array<Record<string, string | number> & { label: string; axis?: string }>;
    series: [DualSeries, DualSeries];
    height?: number;
    axisInterval?: number | "preserveStartEnd";
}) {
    const axisTick = { fontSize: 11, fill: AXIS };

    return (
        <div style={{ height, width: "100%" }}>
            <ResponsiveContainer width="100%" height="100%">
                <AreaChart data={data} margin={{ top: 4, right: 6, bottom: 0, left: 0 }}>
                    <defs>
                        {series.map((s) => (
                            <linearGradient
                                key={s.key}
                                id={`grad-dual-${s.key}`}
                                x1="0"
                                y1="0"
                                x2="0"
                                y2="1"
                            >
                                <stop
                                    offset="0%"
                                    stopColor={TONE_COLOR[s.tone]}
                                    stopOpacity={0.25}
                                />
                                <stop
                                    offset="100%"
                                    stopColor={TONE_COLOR[s.tone]}
                                    stopOpacity={0}
                                />
                            </linearGradient>
                        ))}
                    </defs>
                    <CartesianGrid strokeDasharray="3 3" stroke={GRID} vertical={false} />
                    <XAxis
                        dataKey="axis"
                        tickLine={false}
                        axisLine={false}
                        tick={axisTick}
                        interval={axisInterval}
                        minTickGap={12}
                        dy={6}
                    />
                    <YAxis
                        yAxisId="left"
                        tickLine={false}
                        axisLine={false}
                        tick={axisTick}
                        width={42}
                        tickFormatter={compact}
                        allowDecimals={false}
                    />
                    <YAxis
                        yAxisId="right"
                        orientation="right"
                        tickLine={false}
                        axisLine={false}
                        tick={axisTick}
                        width={42}
                        tickFormatter={compact}
                        allowDecimals={false}
                    />
                    <Tooltip
                        cursor={{ fill: "var(--color-fog-100)", fillOpacity: 0.04 }}
                        content={<DualAreaTooltip series={series} />}
                    />
                    <Area
                        yAxisId="left"
                        type="monotone"
                        dataKey={series[0].key}
                        stroke={TONE_COLOR[series[0].tone]}
                        strokeWidth={2}
                        fill={`url(#grad-dual-${series[0].key})`}
                        isAnimationActive={false}
                        activeDot={{ r: 3.5, strokeWidth: 0 }}
                        dot={false}
                    />
                    <Area
                        yAxisId="right"
                        type="monotone"
                        dataKey={series[1].key}
                        stroke={TONE_COLOR[series[1].tone]}
                        strokeWidth={2}
                        fill={`url(#grad-dual-${series[1].key})`}
                        isAnimationActive={false}
                        activeDot={{ r: 3.5, strokeWidth: 0 }}
                        dot={false}
                    />
                </AreaChart>
            </ResponsiveContainer>
        </div>
    );
}

// --- Stacked bar chart (e.g. peak hours by user) ----------------------------

export const STACK_COLORS = [
    "var(--color-chart-1)",
    "var(--color-chart-2)",
    "var(--color-chart-3)",
    "var(--color-chart-4)",
    "#22c55e",
    "#38bdf8",
    "#818cf8",
    "#f59e0b",
];

export interface StackSeries {
    key: string;
    label: string;
    color: string;
}

function StackedTooltip({
    active,
    payload,
    series,
    format,
}: {
    active?: boolean;
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    payload?: Array<{ payload: any }>;
    series: StackSeries[];
    format: (v: number) => string;
}) {
    if (!active || !payload || payload.length === 0) return null;
    const row = payload[0].payload;
    const total = series.reduce((s, sr) => s + (Number(row[sr.key]) || 0), 0);
    return (
        <div className="border-ink-600 bg-ink-900/95 rounded-md border px-3 py-2 shadow-[var(--shadow-pop)] backdrop-blur-sm">
            <div className="text-fog-400 text-[11px]">{row.label}</div>
            <div className="text-fog-100 mt-0.5 font-mono text-sm font-semibold tabular-nums">
                {format(total)}
            </div>
            <div className="mt-1.5 space-y-0.5">
                {series
                    .filter((s) => (Number(row[s.key]) || 0) > 0)
                    .map((s) => (
                        <div key={s.key} className="flex items-center gap-1.5">
                            <span
                                className="h-2 w-2 shrink-0 rounded-full"
                                style={{ backgroundColor: s.color }}
                            />
                            <span className="text-fog-300 text-[11px]">{s.label}</span>
                            <span className="text-fog-100 ml-auto font-mono text-[11px] tabular-nums">
                                {format(Number(row[s.key]) || 0)}
                            </span>
                        </div>
                    ))}
            </div>
        </div>
    );
}

export function StackedBarChart({
    data,
    series,
    height = 220,
    format = (v: number) => formatNumber(v),
    axisInterval = "preserveStartEnd",
}: {
    data: Array<Record<string, string | number> & { label: string; axis?: string }>;
    series: StackSeries[];
    height?: number;
    format?: (v: number) => string;
    axisInterval?: number | "preserveStartEnd";
}) {
    const axisTick = { fontSize: 11, fill: AXIS };

    return (
        <div style={{ height, width: "100%" }}>
            <ResponsiveContainer width="100%" height="100%">
                <BarChart data={data} margin={{ top: 4, right: 6, bottom: 0, left: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke={GRID} vertical={false} />
                    <XAxis
                        dataKey="axis"
                        tickLine={false}
                        axisLine={false}
                        tick={axisTick}
                        interval={axisInterval}
                        minTickGap={12}
                        dy={6}
                    />
                    <YAxis
                        tickLine={false}
                        axisLine={false}
                        tick={axisTick}
                        width={42}
                        tickFormatter={compact}
                        allowDecimals={false}
                    />
                    <Tooltip
                        cursor={{ fill: "var(--color-fog-100)", fillOpacity: 0.04 }}
                        content={<StackedTooltip series={series} format={format} />}
                    />
                    {series.map((s, i) => (
                        <Bar
                            key={s.key}
                            dataKey={s.key}
                            stackId="a"
                            fill={s.color}
                            fillOpacity={0.85}
                            radius={i === series.length - 1 ? [3, 3, 0, 0] : [0, 0, 0, 0]}
                            maxBarSize={34}
                            isAnimationActive={false}
                        />
                    ))}
                </BarChart>
            </ResponsiveContainer>
        </div>
    );
}

// --- Ranked horizontal bars (e.g. top users) --------------------------------

// --- Section wrapper --------------------------------------------------------
