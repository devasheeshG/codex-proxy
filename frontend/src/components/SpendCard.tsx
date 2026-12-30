"use client";

import {
    Bar,
    CartesianGrid,
    ComposedChart,
    Line,
    ResponsiveContainer,
    Tooltip,
    XAxis,
    YAxis,
} from "recharts";
import { Card } from "@/components/ui";
import { formatUsd } from "@/lib/format";

export interface SpendData {
    allTime: number;
    days: { date: string; models: Record<string, number> }[];
    models: { model: string; usd: number }[];
}

const COLORS = ["var(--color-chart-1)", "var(--color-chart-2)", "var(--color-chart-3)"];
const AXIS = { fontSize: 11, fill: "var(--color-chart-axis)" };
const sum = (values: number[]) => values.reduce((total, value) => total + value, 0);

/** Money billed by API fallbacks. Subscription traffic is never counted here. */
export function SpendCard({ data }: { data: SpendData }) {
    // The two biggest models this month get their own colour; the rest are "Other".
    const month: Record<string, number> = {};
    for (const day of data.days) {
        for (const [model, usd] of Object.entries(day.models)) {
            month[model] = (month[model] ?? 0) + usd;
        }
    }
    const series = Object.keys(month)
        .sort((a, b) => month[b] - month[a])
        .slice(0, 2);
    const rows = data.days.map((day, index) => {
        const total = sum(Object.values(day.models));
        const week = data.days.slice(Math.max(0, index - 6), index + 1);
        return {
            date: day.date,
            ...Object.fromEntries(series.map((name) => [name, day.models[name] ?? 0])),
            Other: total - sum(series.map((name) => day.models[name] ?? 0)),
            "7-day average": sum(week.flatMap((d) => Object.values(d.models))) / 7,
        };
    });
    const totals = data.days.map((day) => sum(Object.values(day.models)));
    // The average covers the seven full days before today.
    const average = sum(totals.slice(-8, -1)) / 7;
    const stats = [
        { label: "All time", value: formatUsd(data.allTime) },
        { label: "This month", value: formatUsd(sum(totals)) },
        { label: "7-day average", value: `${formatUsd(average)} a day` },
        { label: "Today so far", value: formatUsd(totals[totals.length - 1] ?? 0) },
    ];
    const bars = Object.keys(month).length > series.length ? [...series, "Other"] : series;

    return (
        <Card className="p-5 sm:p-6">
            <h2 className="text-fog-100 text-sm font-semibold">Money spent</h2>
            <p className="text-fog-400 mt-0.5 text-xs">
                API fallback usage at list prices. Subscription requests are not counted.
            </p>
            <dl className="mt-4 grid grid-cols-2 gap-4 sm:grid-cols-4">
                {stats.map((stat) => (
                    <div key={stat.label}>
                        <dt className="text-fog-400 text-xs">{stat.label}</dt>
                        <dd className="text-fog-100 mt-1 font-mono text-xl font-semibold tabular-nums">
                            {stat.value}
                        </dd>
                    </div>
                ))}
            </dl>
            <div className="mt-6 grid gap-6 lg:grid-cols-[1fr_240px]">
                <div className="min-w-0">
                    <div className="text-fog-300 mb-2 flex flex-wrap gap-x-4 gap-y-1 text-xs">
                        {bars.map((name, index) => (
                            <span key={name} className="flex items-center gap-1.5">
                                <span
                                    className="h-2 w-2 rounded-full"
                                    style={{ backgroundColor: COLORS[index] }}
                                />
                                {name}
                            </span>
                        ))}
                        <span className="flex items-center gap-1.5">
                            <span className="bg-fog-100 h-0.5 w-3" />
                            7-day average
                        </span>
                    </div>
                    <div className="h-64">
                        <ResponsiveContainer width="100%" height="100%">
                            <ComposedChart data={rows} margin={{ top: 4, right: 6 }}>
                                <CartesianGrid
                                    strokeDasharray="3 3"
                                    stroke="var(--color-chart-grid)"
                                    vertical={false}
                                />
                                <XAxis
                                    dataKey="date"
                                    tickLine={false}
                                    axisLine={false}
                                    tick={AXIS}
                                    minTickGap={16}
                                />
                                <YAxis
                                    tickLine={false}
                                    axisLine={false}
                                    tick={AXIS}
                                    width={44}
                                    tickFormatter={(value: number) => `$${value}`}
                                />
                                <Tooltip
                                    formatter={(value) => formatUsd(Number(value))}
                                    contentStyle={{
                                        background: "var(--color-ink-900)",
                                        border: "1px solid var(--color-ink-600)",
                                        borderRadius: 8,
                                        fontSize: 12,
                                    }}
                                    cursor={{ fill: "var(--color-fog-100)", fillOpacity: 0.04 }}
                                />
                                {bars.map((name, index) => (
                                    <Bar
                                        key={name}
                                        dataKey={name}
                                        stackId="spend"
                                        fill={COLORS[index]}
                                        maxBarSize={28}
                                        isAnimationActive={false}
                                    />
                                ))}
                                <Line
                                    dataKey="7-day average"
                                    type="monotone"
                                    stroke="var(--color-fog-100)"
                                    strokeWidth={2}
                                    dot={false}
                                    isAnimationActive={false}
                                />
                            </ComposedChart>
                        </ResponsiveContainer>
                    </div>
                </div>
                <div>
                    <h3 className="text-fog-400 text-xs">All time by model</h3>
                    <ul className="mt-3 space-y-3">
                        {data.models.map((entry) => (
                            <li key={entry.model} className="text-xs">
                                <div className="flex justify-between gap-3">
                                    <span className="text-fog-200 truncate">{entry.model}</span>
                                    <span className="text-fog-100 font-mono tabular-nums">
                                        {formatUsd(entry.usd)}
                                    </span>
                                </div>
                                <div className="bg-ink-700 mt-1 h-1.5 rounded-full">
                                    <div
                                        className="bg-brand-500 h-full rounded-full"
                                        style={{ width: `${(entry.usd / data.allTime) * 100}%` }}
                                    />
                                </div>
                            </li>
                        ))}
                    </ul>
                </div>
            </div>
        </Card>
    );
}
