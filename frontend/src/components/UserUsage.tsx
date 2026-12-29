import { formatDateTime, formatNumber, formatTokens, formatUsd } from "@/lib/format";
import type { User } from "@/lib/types";

// Shared by codex-proxy and claude-code-proxy; keep the two copies identical.

function Measure({
    label,
    used,
    limit,
    total,
    totalLimit,
    format,
}: {
    label: string;
    used: number;
    limit: number | null;
    total: number;
    totalLimit: number | null;
    format: (value: number) => string;
}) {
    const fraction = limit ? Math.min(Math.max(used / limit, 0), 1) : null;
    const tone =
        fraction !== null && fraction >= 0.9
            ? "bg-bad-500"
            : fraction !== null && fraction >= 0.7
              ? "bg-warn-500"
              : "bg-brand-500";

    return (
        <div className="bg-ink-900 min-w-0 px-4 py-3">
            <div className="text-fog-400 text-xs">{label} this month</div>
            <div className="text-fog-100 mt-1 truncate font-mono text-lg font-semibold tabular-nums">
                {format(used)}
                {limit ? (
                    <span className="text-fog-400 text-sm font-normal"> of {format(limit)}</span>
                ) : null}
            </div>

            {/* Same height with or without a limit, so cards stay aligned. */}
            <div className="mt-1.5 flex h-4 items-center">
                {fraction === null ? (
                    <span className="text-fog-500 text-xs">No monthly limit</span>
                ) : (
                    <div
                        role="progressbar"
                        aria-label={`${label} limit used`}
                        aria-valuenow={Math.round(fraction * 100)}
                        className="bg-ink-700 h-1.5 w-full overflow-hidden rounded-full"
                    >
                        <div
                            className={`h-full rounded-full transition-all ${tone}`}
                            style={{ width: `${fraction * 100}%` }}
                        />
                    </div>
                )}
            </div>

            <div className="border-ink-700 mt-2 border-t pt-2 text-xs">
                <div className="text-fog-400">All time</div>
                <div className="text-fog-200 mt-0.5 truncate font-mono tabular-nums">
                    {format(total)}
                    {totalLimit ? ` of ${format(totalLimit)}` : ""}
                </div>
            </div>
        </div>
    );
}

function Fact({ label, value }: { label: string; value: string }) {
    return (
        <div className="flex min-w-0 justify-between gap-3 @sm:block">
            <dt className="text-fog-500">{label}</dt>
            <dd className="text-fog-200 truncate tabular-nums @sm:mt-0.5" title={value}>
                {value}
            </dd>
        </div>
    );
}

export function UserUsage({ user }: { user: User }) {
    return (
        <div className="@container mt-4">
            <div className="bg-ink-700 border-ink-700 grid gap-px overflow-hidden rounded-lg border @xs:grid-cols-2">
                <Measure
                    label="Tokens"
                    used={Math.max(0, user.monthly_tokens_used)}
                    limit={user.monthly_token_budget}
                    total={user.total_tokens}
                    totalLimit={user.lifetime_token_budget}
                    format={formatTokens}
                />
                <Measure
                    label="Spend"
                    used={Math.max(0, user.monthly_spend_usd)}
                    limit={user.monthly_spend_budget_usd}
                    total={user.total_spend_usd}
                    totalLimit={user.lifetime_spend_budget_usd}
                    format={formatUsd}
                />
            </div>
            <dl className="mt-3 grid gap-x-4 gap-y-1 text-xs @sm:grid-cols-[auto_1fr_1fr]">
                <Fact label="Requests" value={formatNumber(user.total_requests)} />
                <Fact label="Last used" value={formatDateTime(user.last_used_at)} />
                <Fact label="Limits reset" value={formatDateTime(user.monthly_reset_at)} />
            </dl>
        </div>
    );
}
