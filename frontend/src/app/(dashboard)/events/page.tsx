"use client";
import { useCallback, useEffect, useMemo, useState, useRef, type ReactNode } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { api } from "@/lib/api";
import { EventGroup, ProxyEvent, UserLookup } from "@/lib/types";
import {
    DEFAULT_TIME_RANGE,
    normalizeTimeRangeQuery,
    readTimeRange,
    resolveTimeRange,
    timeRangeQuery,
} from "@/lib/timeRange";
import { RangePicker } from "@/components/RangePicker";
import { UserFilter } from "@/components/UserFilter";
import { EventTypeFilter } from "@/components/EventTypeFilter";
import { RequestCaptureOverlay } from "@/components/RequestCaptureOverlay";
import { Button, Pagination, SelectMenu, StatusToggle, TextInput } from "@/components/ui";
import { formatCompactNumber, formatDateTime } from "@/lib/format";

const EVENT_TYPES = [
    "request.received",
    "request.exhausted",
    "request.rejected",
    "account.attempt",
    "account.busy",
    "account.capacity",
    "account.cooldown",
    "account.limit_reset",
    "account.error",
    "account.rate_limited",
    "account.response_received",
    "account.transient_error",
    "fallback.attempt",
    "fallback.busy",
    "fallback.capacity",
    "fallback.error",
    "fallback.response_received",
    "fallback.transient_error",
    "response.returned",
    "response.completed",
    "response.failed",
    "response.interrupted",
];
const GROUP_BY_OPTIONS = ["agent_run", "conversation", "session"] as const;
type GroupBy = "request" | (typeof GROUP_BY_OPTIONS)[number];
const PAGE_SIZE_OPTIONS = [25, 50, 75, 100] as const;
const OPERATION_OPTIONS = ["inference", "web_search"] as const;
type Operation = "" | (typeof OPERATION_OPTIONS)[number];
const DEFAULT_PAGE_SIZE = 25;
const AUTO_REFRESH_KEY = "dashboard_auto_refresh";
const REFRESH_SECS_KEY = "dashboard_refresh_secs";
const rowTone = (type: string) =>
    type.includes("exhausted") ||
    type.includes("rejected") ||
    type.includes("error") ||
    type.includes("capacity") ||
    type.includes("failed") ||
    type.includes("interrupted")
        ? "bg-bad-500/10 hover:bg-bad-500/15"
        : type.includes("cooldown") || type.includes("rate_limited")
          ? "bg-warn-500/10 hover:bg-warn-500/15"
          : type.includes("response_received") ||
              type.includes("returned") ||
              type === "response.completed" ||
              type === "account.limit_reset"
            ? "bg-good-500/10 hover:bg-good-500/15"
            : "hover:bg-brand-500/5";

function displayUser(event: ProxyEvent, users: UserLookup[]): string {
    const name = event.metadata.user_name;
    if (typeof name === "string" && name) {
        return event.metadata.user_deleted && name !== "Deleted user" ? `${name} (deleted)` : name;
    }
    return (
        users.find((user) => user.id === event.user_id)?.name ??
        (event.user_id ? "User unavailable" : "Unattributed")
    );
}

function requestTone(events: ProxyEvent[]): string {
    const outcome = events.find((event) => typeof event.metadata.request_outcome === "string")
        ?.metadata.request_outcome;
    if (outcome === "failed") return "bg-bad-500/10 hover:bg-bad-500/15";
    if (outcome === "succeeded") return "bg-good-500/10 hover:bg-good-500/15";
    const terminal = [...events]
        .reverse()
        .find((event) =>
            ["response.returned", "request.exhausted", "request.rejected"].includes(
                event.event_type,
            ),
        );
    if (outcome !== "pending" && terminal?.status_code != null) {
        return terminal.status_code >= 400
            ? "bg-bad-500/10 hover:bg-bad-500/15"
            : "bg-good-500/10 hover:bg-good-500/15";
    }
    return "hover:bg-brand-500/5";
}

function displayModel(metadata: Record<string, unknown>): string {
    const effective = String(metadata.model ?? "—");
    const requested = typeof metadata.requested_model === "string" ? metadata.requested_model : "";
    const reported =
        typeof metadata.upstream_response_model === "string"
            ? metadata.upstream_response_model
            : "";
    const compact = (model: string) => model.replace(/^gpt-/, "");
    const details: string[] = [];
    if (requested && requested !== effective) details.push(`requested ${compact(requested)}`);
    if (reported && reported !== effective) details.push(`reported ${compact(reported)}`);
    return details.length > 0
        ? `${compact(effective)} (${details.join(", ")})`
        : compact(effective);
}

function displayOperation(metadata: Record<string, unknown>): string {
    return metadata.operation === "web_search" || metadata.client_protocol === "codex_search"
        ? "Web search"
        : "Inference";
}

function groupByLabel(groupBy: GroupBy): string {
    if (groupBy === "agent_run") return "Agent run";
    if (groupBy === "conversation") return "Conversation";
    if (groupBy === "session") return "Codex session";
    return "Individual requests";
}

function CacheReadMetric({ cached, input }: { cached: unknown; input: unknown }) {
    if (cached == null || input == null) return <>—</>;
    const cachedTokens = Number(cached);
    const inputTokens = Number(input);
    if (!Number.isFinite(cachedTokens) || !Number.isFinite(inputTokens)) return <>—</>;
    if (inputTokens <= 0) return <>{formatCompactNumber(cachedTokens)}</>;

    const percentage = (cachedTokens / inputTokens) * 100;
    const tone =
        percentage > 95
            ? "bg-good-500/15 text-good-300 ring-good-500/25"
            : "bg-bad-500/15 text-bad-300 ring-bad-500/25";
    return (
        <span
            className={`inline-flex min-w-0 items-center gap-1 rounded-md px-2 py-1 text-xs leading-tight whitespace-nowrap ring-1 ring-inset ${tone}`}
        >
            <span>{formatCompactNumber(cachedTokens)}</span>
            <span className="text-[11px] font-medium">({percentage.toFixed(1)}%)</span>
        </span>
    );
}

export default function EventsPage() {
    const router = useRouter();
    const pathname = usePathname();
    const searchParams = useSearchParams();
    const queryString = searchParams.toString();
    const query = useMemo(() => {
        const params = new URLSearchParams(queryString);
        const pageSizeValue = Number(params.get("pageSize"));
        const pageValue = Number(params.get("page"));
        const pageSize = PAGE_SIZE_OPTIONS.includes(
            pageSizeValue as (typeof PAGE_SIZE_OPTIONS)[number],
        )
            ? pageSizeValue
            : DEFAULT_PAGE_SIZE;
        const page = Number.isInteger(pageValue) && pageValue > 0 ? pageValue : 1;
        const rawGroupBy = params.get("groupBy");
        const groupBy: GroupBy = GROUP_BY_OPTIONS.includes(
            rawGroupBy as (typeof GROUP_BY_OPTIONS)[number],
        )
            ? (rawGroupBy as GroupBy)
            : "request";
        const rawOperation = params.get("operation");
        return {
            pageSize,
            offset: (page - 1) * pageSize,
            groupBy,
            operation:
                rawOperation &&
                OPERATION_OPTIONS.includes(rawOperation as (typeof OPERATION_OPTIONS)[number])
                    ? (rawOperation as Operation)
                    : "",
            eventType: params.get("event") ?? "",
            model: params.get("model") ?? "",
            userId: params.get("user") || null,
            range: readTimeRange(params),
        };
    }, [queryString]);
    const [range, setRange] = useState(DEFAULT_TIME_RANGE);
    const [users, setUsers] = useState<UserLookup[]>([]);
    const [models, setModels] = useState<string[]>([]);
    const [userId, setUserId] = useState<string | null>(null);
    const [eventType, setEventType] = useState("");
    const [model, setModel] = useState("");
    const [groupBy, setGroupBy] = useState<GroupBy>("request");
    const [operation, setOperation] = useState<Operation>("");
    const [groups, setGroups] = useState<EventGroup[]>([]);
    const [requestDetails, setRequestDetails] = useState<Record<string, ProxyEvent[]>>({});
    const pendingDetails = useRef(new Set<string>());
    const [events, setEvents] = useState<ProxyEvent[]>([]);
    const [expandedRequests, setExpandedRequests] = useState<Set<string>>(new Set());
    const [total, setTotal] = useState(0);
    const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE);
    const [offset, setOffset] = useState(0);
    const [queryHydrated, setQueryHydrated] = useState(false);
    const [loading, setLoading] = useState(true);
    const [refreshing, setRefreshing] = useState(false);
    const [autoRefresh, setAutoRefresh] = useState(false);
    const [refreshSecs, setRefreshSecs] = useState(10);
    const [error, setError] = useState<string | null>(null);
    const [captureEventId, setCaptureEventId] = useState<string | null>(null);
    const [captureSide, setCaptureSide] = useState<"request" | "response">("response");
    const eventRequestId = useRef(0);
    const rangeSnapshot = useRef<{ selection: typeof range; bounds: typeof range } | null>(null);
    const eventRange = useCallback(
        (refresh = false) => {
            if (refresh || rangeSnapshot.current?.selection !== range) {
                rangeSnapshot.current = { selection: range, bounds: resolveTimeRange(range) };
            }
            return rangeSnapshot.current.bounds;
        },
        [range],
    );
    const load = useCallback(
        (pageOffset: number, refreshRange = false) => {
            const requestId = ++eventRequestId.current;
            setLoading(true);
            setError(null);
            const { start, end } = eventRange(refreshRange);
            return api
                .events(
                    pageSize,
                    pageOffset,
                    eventType || undefined,
                    userId || undefined,
                    start,
                    end,
                    undefined,
                    model || undefined,
                    operation || undefined,
                    groupBy,
                )
                .then((page) => {
                    if (requestId !== eventRequestId.current) return;
                    setEvents(page.events);
                    setGroups(page.groups);
                    setRequestDetails({});
                    setExpandedRequests(new Set());
                    setTotal(page.total);
                })
                .catch((e) => {
                    if (requestId === eventRequestId.current)
                        setError(e instanceof Error ? e.message : "Unable to load events.");
                })
                .finally(() => {
                    if (requestId === eventRequestId.current) setLoading(false);
                });
        },
        [eventRange, eventType, groupBy, model, operation, pageSize, userId],
    );
    const toggleRequest = async (requestId: string) => {
        if (expandedRequests.has(requestId)) {
            setExpandedRequests((current) => {
                const next = new Set(current);
                next.delete(requestId);
                return next;
            });
            return;
        }
        if (pendingDetails.current.has(requestId)) return;
        const generation = eventRequestId.current;
        let details = requestDetails[requestId];
        if (!details) {
            pendingDetails.current.add(requestId);
            try {
                // Page through even unusually long retry histories without truncation.
                details = [];
                let nextOffset = 0;
                while (true) {
                    const page = await api.events(
                        500,
                        nextOffset,
                        undefined,
                        undefined,
                        undefined,
                        undefined,
                        requestId,
                    );
                    details.push(...page.events);
                    nextOffset += page.events.length;
                    if (nextOffset >= page.total || !page.events.length) break;
                }
                if (generation !== eventRequestId.current) return;
                setRequestDetails((current) => ({ ...current, [requestId]: details! }));
            } catch (e) {
                setError(e instanceof Error ? e.message : "Unable to load request events.");
                return;
            } finally {
                pendingDetails.current.delete(requestId);
            }
        }
        if (generation === eventRequestId.current)
            setExpandedRequests((current) => new Set(current).add(requestId));
    };
    const updateUrl = useCallback(
        (updates: Record<string, string | null | undefined>) => {
            const params = new URLSearchParams(queryString);
            Object.entries(updates).forEach(([key, value]) => {
                if (value === null || value === undefined || value === "") params.delete(key);
                else params.set(key, value);
            });
            normalizeTimeRangeQuery(params);
            const nextQueryString = params.toString();
            if (nextQueryString === queryString) return;
            router.replace(nextQueryString ? `${pathname}?${nextQueryString}` : pathname, {
                scroll: false,
            });
        },
        [pathname, queryString, router],
    );

    useEffect(() => {
        updateUrl({});
    }, [updateUrl]);
    const refreshEvents = useCallback(async () => {
        setRefreshing(true);
        try {
            await load(0, true);
            setOffset(0);
            updateUrl({ page: "1" });
        } finally {
            setRefreshing(false);
        }
    }, [load, updateUrl]);
    useEffect(() => {
        if (!queryHydrated) return;
        let cancelled = false;
        api.analyticsLookups(eventRange(), userId || undefined)
            .then((data) => {
                if (!cancelled) {
                    setUsers(data.users);
                    setModels(data.models);
                }
            })
            .catch(() => {});
        return () => {
            cancelled = true;
        };
    }, [eventRange, queryHydrated, userId]);
    useEffect(() => {
        setRange((current) =>
            current.start === query.range.start &&
            current.end === query.range.end &&
            current.label === query.range.label
                ? current
                : query.range,
        );
        setUserId(query.userId);
        setEventType(query.eventType);
        setModel(query.model);
        setGroupBy(query.groupBy);
        setOperation(query.operation);
        setPageSize(query.pageSize);
        setOffset(query.offset);
        setQueryHydrated(true);
    }, [query]);
    useEffect(() => {
        if (!queryHydrated) return;
        load(offset);
    }, [load, offset, queryHydrated]);
    useEffect(() => {
        if (!queryHydrated || total <= 0 || offset < total) return;
        const lastPageOffset = Math.max(0, (Math.ceil(total / pageSize) - 1) * pageSize);
        setOffset(lastPageOffset);
        updateUrl({ page: String(Math.floor(lastPageOffset / pageSize) + 1) });
    }, [offset, pageSize, queryHydrated, total, updateUrl]);
    useEffect(() => {
        try {
            if (window.localStorage.getItem(AUTO_REFRESH_KEY) === "1") setAutoRefresh(true);
            const seconds = Number(window.localStorage.getItem(REFRESH_SECS_KEY));
            if (Number.isFinite(seconds) && seconds > 0) setRefreshSecs(Math.floor(seconds));
        } catch {}
    }, []);
    useEffect(() => {
        try {
            window.localStorage.setItem(AUTO_REFRESH_KEY, autoRefresh ? "1" : "0");
        } catch {}
    }, [autoRefresh]);
    useEffect(() => {
        try {
            window.localStorage.setItem(REFRESH_SECS_KEY, String(refreshSecs));
        } catch {}
    }, [refreshSecs]);
    useEffect(() => {
        if (!autoRefresh) return;
        const id = setInterval(() => void refreshEvents(), Math.max(1, refreshSecs) * 1000);
        return () => clearInterval(id);
    }, [autoRefresh, refreshEvents, refreshSecs]);
    return (
        <main className="space-y-5">
            <header className="flex flex-wrap items-start justify-between gap-3">
                <div>
                    <h1 className="text-fog-100 font-serif text-2xl font-semibold tracking-tight">
                        Proxy events
                    </h1>
                    <p className="text-fog-400 mt-0.5 text-sm">
                        Trace request routing, retries, capacity failures, cooldowns, and completed
                        responses.
                    </p>
                </div>
                <div className="flex flex-wrap items-center gap-3">
                    {autoRefresh ? (
                        <span className="text-good-500 inline-flex items-center gap-1.5 text-xs font-medium tracking-wider uppercase">
                            <span className="bg-good-500 h-1.5 w-1.5 animate-pulse rounded-full" />
                            Live
                        </span>
                    ) : null}
                    <div className="border-ink-700 bg-ink-900 flex h-9 items-center gap-2 rounded-lg border px-3">
                        <StatusToggle
                            on={autoRefresh}
                            onClick={() => setAutoRefresh((current) => !current)}
                            onLabel="Auto"
                            offLabel="Auto"
                            srLabel={autoRefresh ? "Disable auto-refresh" : "Enable auto-refresh"}
                        />
                        <div className="w-14">
                            <TextInput
                                type="number"
                                min={1}
                                value={String(refreshSecs)}
                                disabled={!autoRefresh}
                                aria-label="Auto-refresh interval in seconds"
                                onChange={(event) => {
                                    const seconds = Number(event.target.value);
                                    if (Number.isFinite(seconds) && seconds > 0)
                                        setRefreshSecs(Math.floor(seconds));
                                }}
                                className="px-2 py-0.5 text-center disabled:opacity-50"
                            />
                        </div>
                        <span className="text-fog-400 text-xs">sec</span>
                    </div>
                    <Button
                        variant="ghost"
                        className="h-9"
                        onClick={() => void refreshEvents()}
                        disabled={refreshing}
                    >
                        {refreshing ? "Refreshing…" : "Refresh"}
                    </Button>
                    <RangePicker
                        value={range}
                        onChange={(next) => {
                            setRange(next);
                            setOffset(0);
                            updateUrl({
                                ...timeRangeQuery(next),
                                page: "1",
                            });
                        }}
                    />
                    <UserFilter
                        users={users}
                        value={userId}
                        onChange={(next) => {
                            setUserId(next);
                            setOffset(0);
                            updateUrl({ user: next, page: "1" });
                        }}
                    />
                </div>
            </header>
            <div className="border-ink-700 bg-ink-900 flex flex-wrap items-end gap-3 rounded-xl border p-3">
                <EventTypeFilter
                    value={eventType}
                    options={EVENT_TYPES}
                    onChange={(next) => {
                        setEventType(next);
                        setOffset(0);
                        updateUrl({ event: next, page: "1" });
                    }}
                />
                <EventTypeFilter
                    value={model}
                    options={models}
                    onChange={(next) => {
                        setModel(next);
                        setOffset(0);
                        updateUrl({ model: next, page: "1" });
                    }}
                    label="Model"
                    allLabel="All models"
                    idPrefix="event-model-options"
                    showArrow={false}
                />
                <EventTypeFilter
                    value={operation}
                    options={[...OPERATION_OPTIONS]}
                    onChange={(next) => {
                        setOperation(next as Operation);
                        setOffset(0);
                        updateUrl({ operation: next, page: "1" });
                    }}
                    label="Operation"
                    allLabel="All operations"
                    idPrefix="event-operation-options"
                />
                <div className="min-w-[220px]">
                    <span className="text-fog-400 block text-xs">Group by</span>
                    <SelectMenu
                        value={groupBy}
                        options={[
                            { value: "request", label: "Individual requests" },
                            { value: "agent_run", label: "Agent run" },
                            { value: "conversation", label: "Conversation" },
                            { value: "session", label: "Codex session" },
                        ]}
                        onChange={(next) => {
                            const nextGroupBy = next as GroupBy;
                            setGroupBy(nextGroupBy);
                            setOffset(0);
                            updateUrl({
                                groupBy: nextGroupBy === "request" ? null : nextGroupBy,
                                page: "1",
                            });
                        }}
                        ariaLabel="Group events by"
                        className="mt-1"
                    />
                </div>
                <button
                    onClick={() => {
                        setOffset(0);
                        updateUrl({
                            event: eventType,
                            model,
                            operation,
                            user: userId,
                            ...timeRangeQuery(range),
                            page: "1",
                            pageSize: String(pageSize),
                        });
                    }}
                    className="bg-brand-500 text-ink-950 rounded-lg px-3 py-2 text-sm font-semibold"
                >
                    Apply filters
                </button>
            </div>
            <section className="border-ink-700 bg-ink-900 overflow-hidden rounded-xl border">
                {loading ? (
                    <div className="text-fog-400 p-6 text-sm">Loading…</div>
                ) : error ? (
                    <div className="text-bad-400 p-6 text-sm">{error}</div>
                ) : events.length === 0 ? (
                    <div className="text-fog-400 p-6 text-sm">No events in this range.</div>
                ) : (
                    <div className="overflow-x-auto overscroll-x-contain">
                        <table className="w-full min-w-[1820px] text-left text-sm">
                            <thead className="bg-ink-850 text-fog-400 border-ink-700 border-b text-xs uppercase">
                                <tr>
                                    {[
                                        "Date / time",
                                        "User",
                                        "Model",
                                        "Thinking",
                                        "Mode",
                                        "Account / provider",
                                        "Operation",
                                        groupBy === "request" ? "Request / event" : "Event",
                                        "Input",
                                        "Output",
                                        "TPS",
                                        "Cache read",
                                        "Cache write",
                                        "Cost",
                                        "Status",
                                    ].map((x) => (
                                        <th
                                            key={x}
                                            className="px-3 py-3 font-medium whitespace-nowrap"
                                        >
                                            {x}
                                        </th>
                                    ))}
                                </tr>
                            </thead>
                            <tbody>
                                {(() => {
                                    const rows: ReactNode[] = [];
                                    groups.forEach(({ requests, key: topKey }) => {
                                        if (groupBy !== "request") {
                                            const missing =
                                                requests.length === 1 &&
                                                topKey === requests[0].request_id;
                                            rows.push(
                                                <tr
                                                    key={`group-${topKey}`}
                                                    className="bg-ink-850 border-ink-700 border-b"
                                                >
                                                    <td colSpan={14} className="px-3 py-2 text-xs">
                                                        <span className="text-fog-200 font-medium">
                                                            {groupByLabel(groupBy)}
                                                        </span>
                                                        <span className="text-fog-500 mx-2">·</span>
                                                        <span
                                                            className={
                                                                missing
                                                                    ? "text-fog-500"
                                                                    : "text-brand-300 font-mono"
                                                            }
                                                        >
                                                            {missing
                                                                ? "No identifier in this event"
                                                                : topKey}
                                                        </span>
                                                        <span className="text-fog-500 ml-2">
                                                            · {requests.length} requests
                                                        </span>
                                                    </td>
                                                </tr>,
                                            );
                                        }
                                        requests.forEach(
                                            ({
                                                request_id: key,
                                                summary,
                                                event_count: eventCount,
                                            }) => {
                                                const expanded = expandedRequests.has(key);
                                                const allEvents = requestDetails[key] ?? [summary];
                                                const visibleEvents = [
                                                    { event: summary, summary: true },
                                                    ...(expanded
                                                        ? allEvents.map((event) => ({
                                                              event,
                                                              summary: false,
                                                          }))
                                                        : []),
                                                ];
                                                visibleEvents.forEach(
                                                    ({ event: e, summary: isSummary }) => {
                                                        const m = e.metadata as Record<
                                                            string,
                                                            unknown
                                                        >;
                                                        rows.push(
                                                            <tr
                                                                key={
                                                                    isSummary
                                                                        ? `request-${key}`
                                                                        : e.id
                                                                }
                                                                className={`border-ink-800 border-b align-top ${isSummary ? requestTone(allEvents) : rowTone(e.event_type)}`}
                                                            >
                                                                <td
                                                                    className={`text-fog-400 w-44 min-w-44 py-3 pr-3 font-mono text-xs whitespace-nowrap ${!isSummary ? "pl-8" : "pl-3"}`}
                                                                >
                                                                    <span className="block">
                                                                        {formatDateTime(
                                                                            e.created_at,
                                                                        )}
                                                                    </span>
                                                                    {isSummary ? (
                                                                        <button
                                                                            type="button"
                                                                            aria-expanded={expanded}
                                                                            aria-label={`${expanded ? "Collapse" : "Expand"} request ${key}`}
                                                                            onClick={() =>
                                                                                toggleRequest(key)
                                                                            }
                                                                            className="border-brand-400/40 bg-brand-500/10 text-brand-200 hover:bg-brand-500/20 focus-visible:outline-brand-400 mt-2 inline-flex items-center gap-1.5 rounded-md border px-2 py-1.5 font-sans text-xs font-semibold focus-visible:outline-2"
                                                                        >
                                                                            {expanded ? (
                                                                                <ChevronDown
                                                                                    size={16}
                                                                                    aria-hidden="true"
                                                                                />
                                                                            ) : (
                                                                                <ChevronRight
                                                                                    size={16}
                                                                                    aria-hidden="true"
                                                                                />
                                                                            )}
                                                                            {expanded
                                                                                ? "Hide events"
                                                                                : `Show events (${eventCount})`}
                                                                        </button>
                                                                    ) : null}
                                                                </td>
                                                                <td className="text-fog-300 w-32 min-w-32 px-3 py-3 text-xs whitespace-nowrap">
                                                                    {displayUser(e, users)}
                                                                </td>
                                                                <td className="text-fog-300 w-56 min-w-56 px-3 py-3 text-xs">
                                                                    <span
                                                                        className="block max-w-56 truncate"
                                                                        title={displayModel(m)}
                                                                    >
                                                                        {displayModel(m)}
                                                                    </span>
                                                                </td>
                                                                <td className="text-fog-300 w-28 min-w-28 px-3 py-3 text-xs whitespace-nowrap">
                                                                    {String(
                                                                        m.thinking_level ??
                                                                            m.reasoning_level ??
                                                                            "—",
                                                                    )}
                                                                </td>
                                                                <td className="text-fog-300 w-24 min-w-24 px-3 py-3 text-xs whitespace-nowrap capitalize">
                                                                    {String(m.request_mode ?? "—")}
                                                                </td>
                                                                <td className="text-fog-400 w-80 max-w-80 min-w-80 px-3 py-3 font-mono text-xs whitespace-normal">
                                                                    <span className="block [overflow-wrap:anywhere] break-words">
                                                                        {String(
                                                                            m.account_name ?? "—",
                                                                        )}
                                                                    </span>
                                                                </td>
                                                                <td className="text-fog-300 w-28 min-w-28 px-3 py-3 text-xs whitespace-nowrap">
                                                                    <span
                                                                        className={
                                                                            displayOperation(m) ===
                                                                            "Web search"
                                                                                ? "text-brand-300"
                                                                                : "text-fog-400"
                                                                        }
                                                                    >
                                                                        {displayOperation(m)}
                                                                    </span>
                                                                </td>
                                                                <td className="text-brand-300 w-64 min-w-64 px-3 py-3 font-medium whitespace-normal">
                                                                    <div className="flex flex-wrap items-center gap-2">
                                                                        {isSummary ? (
                                                                            <span>
                                                                                <span
                                                                                    className="block font-mono text-xs"
                                                                                    title={key}
                                                                                >
                                                                                    {key.length > 22
                                                                                        ? `${key.slice(0, 12)}…${key.slice(-6)}`
                                                                                        : key}
                                                                                </span>
                                                                            </span>
                                                                        ) : (
                                                                            <span>
                                                                                {e.event_type}
                                                                            </span>
                                                                        )}
                                                                        {displayOperation(m) !==
                                                                            "Web search" &&
                                                                        (isSummary ||
                                                                            e.event_type ===
                                                                                "request.received" ||
                                                                            [
                                                                                "response.returned",
                                                                                "response.completed",
                                                                                "response.failed",
                                                                                "response.interrupted",
                                                                            ].includes(
                                                                                e.event_type,
                                                                            )) &&
                                                                        e.archive_hot !== false &&
                                                                        e.request_id?.startsWith(
                                                                            "req_",
                                                                        ) ? (
                                                                            <button
                                                                                type="button"
                                                                                onClick={() => {
                                                                                    setCaptureSide(
                                                                                        !isSummary &&
                                                                                            e.event_type ===
                                                                                                "request.received"
                                                                                            ? "request"
                                                                                            : "response",
                                                                                    );
                                                                                    setCaptureEventId(
                                                                                        e.request_id.slice(
                                                                                            4,
                                                                                        ),
                                                                                    );
                                                                                }}
                                                                                className="text-fog-300 hover:text-brand-200 rounded border border-current/30 px-1.5 py-0.5 text-[10px] font-medium tracking-wide uppercase"
                                                                            >
                                                                                View capture
                                                                            </button>
                                                                        ) : null}
                                                                    </div>
                                                                </td>
                                                                <td className="w-24 min-w-24 px-3 py-3 font-mono text-xs whitespace-nowrap">
                                                                    {formatCompactNumber(
                                                                        m.input_tokens,
                                                                    )}
                                                                </td>
                                                                <td className="w-24 min-w-24 px-3 py-3 font-mono text-xs whitespace-nowrap">
                                                                    {formatCompactNumber(
                                                                        m.output_tokens,
                                                                    )}
                                                                </td>
                                                                <td className="text-fog-300 w-24 min-w-24 px-3 py-3 font-mono text-xs whitespace-nowrap">
                                                                    {m.tokens_per_second == null
                                                                        ? "—"
                                                                        : `${Number(m.tokens_per_second).toFixed(1)} t/s`}
                                                                </td>
                                                                <td className="w-32 min-w-32 px-3 py-3 font-mono text-xs">
                                                                    <CacheReadMetric
                                                                        cached={
                                                                            m.cached_input_tokens
                                                                        }
                                                                        input={m.input_tokens}
                                                                    />
                                                                </td>
                                                                <td className="w-28 min-w-28 px-3 py-3 font-mono text-xs whitespace-nowrap">
                                                                    {formatCompactNumber(
                                                                        m.cache_write_tokens,
                                                                    )}
                                                                </td>
                                                                <td className="w-28 min-w-28 px-3 py-3 font-mono text-xs whitespace-nowrap">
                                                                    {m.cost_usd == null
                                                                        ? "—"
                                                                        : `$${Number(m.cost_usd).toFixed(4)}`}
                                                                </td>
                                                                <td className="text-fog-300 w-24 min-w-24 px-3 py-3 whitespace-nowrap">
                                                                    {e.status_code ?? "—"}
                                                                </td>
                                                            </tr>,
                                                        );
                                                    },
                                                );
                                            },
                                        );
                                    });
                                    return rows;
                                })()}
                            </tbody>
                        </table>
                    </div>
                )}
            </section>
            {total > 0 ? (
                <Pagination
                    total={total}
                    page={Math.floor(offset / pageSize) + 1}
                    pageSize={pageSize}
                    pageSizeOptions={[...PAGE_SIZE_OPTIONS]}
                    disabled={loading}
                    onPageSizeChange={(next) => {
                        setPageSize(next);
                        setOffset(0);
                        updateUrl({ pageSize: String(next), page: "1" });
                    }}
                    onPageChange={(nextPage) => {
                        setOffset((nextPage - 1) * pageSize);
                        updateUrl({ page: String(nextPage) });
                    }}
                />
            ) : null}
            {captureEventId ? (
                <RequestCaptureOverlay
                    eventId={captureEventId}
                    initialSide={captureSide}
                    onClose={() => setCaptureEventId(null)}
                />
            ) : null}
        </main>
    );
}
