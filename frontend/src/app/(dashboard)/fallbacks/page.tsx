"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Check, Gauge, KeyRound, ListChecks, RefreshCw, ShieldCheck } from "lucide-react";
import { api } from "@/lib/api";
import {
    DEFAULT_FALLBACK_MODEL_POLICY,
    FallbackModelPolicyEditor,
} from "@/components/FallbackModelPolicyEditor";
import {
    ModelMapEditor,
    ProviderConnectionFields,
    providerTypeLabel,
    requiresModelMap,
} from "@/components/FallbackProviderFields";
import {
    AccountStatus,
    EgressTarget,
    FallbackProviderType,
    OpenAIFallback,
    ProviderHealth,
} from "@/lib/types";
import { formatDateTime, formatUsd } from "@/lib/format";
import {
    Badge,
    BulkPriorityBar,
    Button,
    Card,
    ConfirmDialog,
    EmptyState,
    ErrorState,
    Field,
    LoadingState,
    Modal,
    Spinner,
    StatusToggle,
    SelectMenu,
    TextInput,
    UsageBar,
} from "@/components/ui";

function healthBadge(health: ProviderHealth) {
    if (health === "HEALTHY") return <Badge tone="good">Healthy</Badge>;
    if (health === "REAUTH_REQUIRED") return <Badge tone="bad">Key rejected</Badge>;
    if (health === "DEGRADED") return <Badge tone="warn">Temporarily unavailable</Badge>;
    return <Badge tone="neutral">Not tested</Badge>;
}

function statusBadge(status: AccountStatus) {
    if (status === "DISABLED") return <Badge tone="neutral">Disabled</Badge>;
    if (status === "COOLDOWN") return <Badge tone="warn">Cooldown</Badge>;
    return <Badge tone="good">Enabled</Badge>;
}

// Same meaning as the rail on account cards: red cannot serve, amber needs a look, green is ready.
function railTone(provider: OpenAIFallback): string {
    if (provider.status !== "ACTIVE" || provider.provider_health === "REAUTH_REQUIRED") {
        return "bg-bad-500";
    }
    return provider.provider_health === "HEALTHY" ? "bg-good-500" : "bg-warn-500";
}

function spendFraction(provider: OpenAIFallback): number | null {
    if (!provider.monthly_spend_limit_usd) return null;
    return provider.monthly_spend_usd / provider.monthly_spend_limit_usd;
}

function egressTargetLabel(provider: OpenAIFallback, targets: EgressTarget[]): string {
    const target = targets.find((candidate) => candidate.id === provider.egress_target_id);
    if (!target) return "First configured path";
    if (target.interface_name && target.private_ip) {
        return `${target.interface_name} · ${target.private_ip}${target.public_ip ? ` → ${target.public_ip}` : ""}`;
    }
    return target.label;
}

export default function FallbacksPage() {
    const [providers, setProviders] = useState<OpenAIFallback[] | null>(null);
    const [configuredModels, setConfiguredModels] = useState<string[]>([]);
    const [egressTargets, setEgressTargets] = useState<EgressTarget[]>([]);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState<string | null>(null);
    const [busyId, setBusyId] = useState<string | null>(null);
    const [showAdd, setShowAdd] = useState(false);
    const [editTarget, setEditTarget] = useState<OpenAIFallback | null>(null);
    const [deleteTarget, setDeleteTarget] = useState<OpenAIFallback | null>(null);
    // Unsaved priority moves, kept apart so reloads after other actions do not discard them.
    const [moves, setMoves] = useState<Record<string, number>>({});
    const [draggedId, setDraggedId] = useState<string | null>(null);
    const [selectionMode, setSelectionMode] = useState(false);
    const [selectedIds, setSelectedIds] = useState<string[]>([]);
    const [bulkPriority, setBulkPriority] = useState("1");
    const [savingPriority, setSavingPriority] = useState(false);
    const [applyingBulkPriority, setApplyingBulkPriority] = useState(false);
    const loadRequestId = useRef(0);

    const load = useCallback(async (background = false) => {
        const requestId = ++loadRequestId.current;
        if (!background) setLoading(true);
        if (!background) setError(null);
        try {
            const [loaded, targets] = await Promise.all([api.fallbacks(), api.egressTargets()]);
            if (requestId !== loadRequestId.current) return;
            setProviders(loaded.fallbacks);
            setConfiguredModels(loaded.configured_models ?? []);
            setEgressTargets(targets);
        } catch (err) {
            if (requestId !== loadRequestId.current) return;
            setError(err instanceof Error ? err.message : "Could not load API fallbacks.");
        } finally {
            if (requestId === loadRequestId.current) setLoading(false);
        }
    }, []);

    const applyProvider = useCallback((updated: OpenAIFallback) => {
        setProviders(
            (current) =>
                current?.map((provider) => (provider.id === updated.id ? updated : provider)) ??
                current,
        );
    }, []);

    useEffect(() => {
        void load();
    }, [load]);

    const summary = useMemo(() => {
        const values = providers ?? [];
        return {
            enabled: values.filter((provider) => provider.status !== "DISABLED").length,
            healthy: values.filter(
                (provider) =>
                    provider.status === "ACTIVE" && provider.provider_health === "HEALTHY",
            ).length,
            spend: values.reduce((total, provider) => total + provider.monthly_spend_usd, 0),
        };
    }, [providers]);

    const laneOf = (provider: OpenAIFallback) => moves[provider.id] ?? provider.priority;
    const priorityDirty = (providers ?? []).some(
        (provider) => laneOf(provider) !== provider.priority,
    );
    // Within a lane, the order shown is the order tried: the backend breaks ties by age.
    const ordered = [...(providers ?? [])].sort(
        (a, b) => laneOf(a) - laneOf(b) || a.created_at.localeCompare(b.created_at),
    );
    const priorityLanes = Array.from(new Set(ordered.map(laneOf)));

    const dropProvider = (priority: number) => {
        if (draggedId) setMoves((current) => ({ ...current, [draggedId]: priority }));
        setDraggedId(null);
    };

    const writePriorities = async (changes: [string, number][]) => {
        setError(null);
        try {
            const updated = await Promise.all(
                changes.map(([id, priority]) => api.updateFallback(id, { priority })),
            );
            updated.forEach(applyProvider);
            setMoves((current) =>
                Object.fromEntries(
                    Object.entries(current).filter(
                        ([id]) => !changes.some(([done]) => done === id),
                    ),
                ),
            );
            return true;
        } catch (err) {
            setError(err instanceof Error ? err.message : "Could not save priority order.");
            return false;
        } finally {
            void load(true);
        }
    };

    const savePriority = async () => {
        setSavingPriority(true);
        await writePriorities(
            ordered
                .filter((provider) => laneOf(provider) !== provider.priority)
                .map((provider) => [provider.id, laneOf(provider)]),
        );
        setSavingPriority(false);
    };

    const applyBulkPriority = async () => {
        const priority = Number(bulkPriority);
        if (!selectedIds.length || !Number.isInteger(priority) || priority < 1) return;
        setApplyingBulkPriority(true);
        if (await writePriorities(selectedIds.map((id) => [id, priority]))) exitSelectionMode();
        setApplyingBulkPriority(false);
    };

    const exitSelectionMode = () => {
        setSelectedIds([]);
        setSelectionMode(false);
    };

    const toggleSelection = (id: string) => {
        setSelectedIds((current) =>
            current.includes(id) ? current.filter((value) => value !== id) : [...current, id],
        );
    };

    const act = async (provider: OpenAIFallback, action: "test" | "toggle") => {
        setBusyId(provider.id);
        setError(null);
        try {
            let updated: OpenAIFallback;
            if (action === "test") {
                updated = await api.testFallback(provider.id);
            } else if (provider.status === "DISABLED") {
                updated = await api.enableFallback(provider.id);
            } else {
                updated = await api.disableFallback(provider.id);
            }
            applyProvider(updated);
            void load(true);
        } catch (err) {
            setError(err instanceof Error ? err.message : "Fallback update failed.");
        } finally {
            setBusyId(null);
        }
    };

    const remove = async () => {
        if (!deleteTarget) return;
        setBusyId(deleteTarget.id);
        try {
            await api.deleteFallback(deleteTarget.id);
            setProviders(
                (current) =>
                    current?.filter((provider) => provider.id !== deleteTarget.id) ?? current,
            );
            setDeleteTarget(null);
            void load(true);
        } catch (err) {
            setError(err instanceof Error ? err.message : "Could not delete fallback.");
        } finally {
            setBusyId(null);
        }
    };

    return (
        <div className="space-y-5">
            <header className="flex flex-wrap items-start justify-between gap-4">
                <div>
                    <h1 className="text-fog-100 font-serif text-2xl font-semibold tracking-tight">
                        API fallbacks
                    </h1>
                    <p className="text-fog-400 mt-1 max-w-2xl text-sm">
                        Pay-as-you-go providers used only after every eligible ChatGPT subscription
                        account is unavailable. Drag a provider between priority lanes to change its
                        priority; lower lanes are tried first, and providers within a lane in the
                        order shown.
                    </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                    <Button variant="ghost" onClick={() => void load(true)} disabled={loading}>
                        <RefreshCw size={15} /> Refresh
                    </Button>
                    <Button
                        variant={selectionMode ? "primary" : "ghost"}
                        onClick={() =>
                            selectionMode ? exitSelectionMode() : setSelectionMode(true)
                        }
                    >
                        <ListChecks size={15} aria-hidden="true" />
                        {selectionMode ? "Selecting" : "Bulk priority"}
                    </Button>
                    <Button
                        variant="primary"
                        disabled={!priorityDirty || savingPriority}
                        onClick={() => void savePriority()}
                    >
                        {savingPriority ? <Spinner /> : null} Save priority changes
                    </Button>
                    <Button variant="primary" onClick={() => setShowAdd(true)}>
                        Add fallback
                    </Button>
                </div>
            </header>

            <Card className="grid grid-cols-1 overflow-hidden sm:grid-cols-3">
                <SummaryCell
                    icon={<ShieldCheck size={17} />}
                    label="Ready"
                    value={`${summary.healthy}`}
                    hint={`${summary.enabled} enabled`}
                />
                <SummaryCell
                    icon={<Gauge size={17} />}
                    label="Month-to-date"
                    value={formatUsd(summary.spend)}
                    hint="Locally metered API spend"
                    divided
                />
                <SummaryCell
                    icon={<KeyRound size={17} />}
                    label="Credentials"
                    value={`${providers?.length ?? 0}`}
                    hint="Encrypted at rest"
                    divided
                />
            </Card>

            {selectionMode ? (
                <BulkPriorityBar
                    entityLabel="provider"
                    selectedCount={selectedIds.length}
                    visibleCount={ordered.length}
                    priority={bulkPriority}
                    onPriorityChange={setBulkPriority}
                    onSelectVisible={() =>
                        setSelectedIds(
                            selectedIds.length === ordered.length
                                ? []
                                : ordered.map((provider) => provider.id),
                        )
                    }
                    onApply={() => void applyBulkPriority()}
                    onCancel={() => setSelectedIds([])}
                    onClose={exitSelectionMode}
                    applying={applyingBulkPriority}
                />
            ) : null}

            {error ? <ErrorState message={error} onRetry={() => void load()} /> : null}
            {loading && providers === null ? (
                <Card>
                    <LoadingState label="Loading fallback providers…" />
                </Card>
            ) : providers?.length === 0 ? (
                <Card>
                    <EmptyState message="No API fallback is connected. Subscription accounts remain the only route." />
                </Card>
            ) : (
                <div className="space-y-8">
                    {priorityLanes.map((priority) => {
                        const laneProviders = ordered.filter(
                            (provider) => laneOf(provider) === priority,
                        );
                        return (
                            <section
                                key={priority}
                                aria-labelledby={`priority-${priority}`}
                                onDragOver={(event) => event.preventDefault()}
                                onDrop={() => dropProvider(priority)}
                                className={`rounded-xl border p-4 transition-colors ${
                                    draggedId
                                        ? "border-brand-500/50 bg-brand-500/5"
                                        : "border-ink-700 bg-ink-950/20"
                                }`}
                            >
                                <div className="mb-4 flex items-center justify-between gap-3">
                                    <div>
                                        <h2
                                            id={`priority-${priority}`}
                                            className="text-fog-100 text-sm font-semibold tracking-[0.18em] uppercase"
                                        >
                                            Priority {priority}
                                        </h2>
                                        <p className="text-fog-500 mt-1 text-xs">
                                            {laneProviders.length} provider
                                            {laneProviders.length === 1 ? "" : "s"} · drop here to
                                            assign
                                        </p>
                                    </div>
                                    {draggedId ? (
                                        <span className="text-brand-300 text-xs">
                                            Release to move
                                        </span>
                                    ) : null}
                                </div>
                                <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-2">
                                    {laneProviders.map((provider) => {
                                        const enabled = provider.status !== "DISABLED";
                                        const busy = busyId === provider.id;
                                        const selected = selectedIds.includes(provider.id);
                                        return (
                                            <div
                                                key={provider.id}
                                                draggable
                                                aria-label={`Drag ${provider.label} to another priority lane`}
                                                aria-grabbed={draggedId === provider.id}
                                                onDragStart={() => setDraggedId(provider.id)}
                                                onDragEnd={() => setDraggedId(null)}
                                                className={`min-w-0 ${draggedId === provider.id ? "opacity-60" : ""}`}
                                            >
                                                <Card
                                                    className={`relative cursor-grab overflow-hidden p-5 transition-shadow active:cursor-grabbing ${selected ? "border-brand-400/80 shadow-[0_0_0_2px_color-mix(in_srgb,var(--color-brand-500)_35%,transparent)]" : ""}`}
                                                >
                                                    <div
                                                        aria-hidden="true"
                                                        className={`absolute inset-y-0 left-0 w-1 ${railTone(provider)}`}
                                                    />
                                                    <div className="flex items-start justify-between gap-4 pl-2">
                                                        <div className="min-w-0">
                                                            <div className="flex flex-wrap items-center gap-2">
                                                                <h2 className="text-fog-100 truncate text-base font-semibold">
                                                                    {provider.label}
                                                                </h2>
                                                                {selectionMode ? (
                                                                    <button
                                                                        type="button"
                                                                        onClick={() =>
                                                                            toggleSelection(
                                                                                provider.id,
                                                                            )
                                                                        }
                                                                        aria-pressed={selected}
                                                                        aria-label={`Select ${provider.label}`}
                                                                        className={`flex h-5 w-5 shrink-0 items-center justify-center rounded-md border transition-colors ${selected ? "border-brand-400 bg-brand-500 text-ink-950" : "border-ink-600 bg-ink-900 hover:border-brand-400 text-transparent"}`}
                                                                    >
                                                                        <Check
                                                                            size={13}
                                                                            strokeWidth={3}
                                                                            aria-hidden="true"
                                                                        />
                                                                    </button>
                                                                ) : null}
                                                                {statusBadge(provider.status)}
                                                                {healthBadge(
                                                                    provider.provider_health,
                                                                )}
                                                                <Badge tone="neutral">
                                                                    {providerTypeLabel(
                                                                        provider.provider_type,
                                                                    )}
                                                                </Badge>
                                                                <Badge tone="neutral">
                                                                    Priority {laneOf(provider)}
                                                                </Badge>
                                                            </div>
                                                            <div className="text-fog-400 mt-2 flex min-w-0 items-center gap-2 font-mono text-xs">
                                                                <span className="truncate">
                                                                    {provider.base_url}
                                                                </span>
                                                                <span aria-hidden>·</span>
                                                                <span className="shrink-0">
                                                                    {provider.key_hint}
                                                                </span>
                                                            </div>
                                                            <div className="text-fog-500 mt-1 truncate text-[11px]">
                                                                Egress ·{" "}
                                                                {egressTargetLabel(
                                                                    provider,
                                                                    egressTargets,
                                                                )}
                                                            </div>
                                                        </div>
                                                        <StatusToggle
                                                            on={enabled}
                                                            busy={busy}
                                                            onClick={() =>
                                                                void act(provider, "toggle")
                                                            }
                                                            onLabel="On"
                                                            offLabel="Off"
                                                            srLabel={`${enabled ? "Disable" : "Enable"} ${provider.label}`}
                                                        />
                                                    </div>

                                                    <div className="border-ink-700 bg-ink-900/55 mt-5 rounded-lg border p-4">
                                                        <UsageBar
                                                            label="Monthly spend cap"
                                                            fraction={spendFraction(provider)}
                                                        />
                                                        <div className="text-fog-400 mt-2 flex flex-wrap justify-between gap-2 text-xs">
                                                            <span>
                                                                {formatUsd(
                                                                    provider.monthly_spend_usd,
                                                                )}{" "}
                                                                used
                                                                {provider.monthly_spend_limit_usd
                                                                    ? ` of ${formatUsd(provider.monthly_spend_limit_usd)}`
                                                                    : " · no cap"}
                                                            </span>
                                                            <span>
                                                                Resets{" "}
                                                                {formatDateTime(
                                                                    provider.monthly_spend_reset_at,
                                                                )}
                                                            </span>
                                                        </div>
                                                    </div>

                                                    <dl className="text-fog-400 mt-4 grid grid-cols-2 gap-x-4 gap-y-3 pl-2 text-xs">
                                                        <div>
                                                            <dt>Models</dt>
                                                            <dd className="text-fog-200 mt-1">
                                                                {provider.model_count ||
                                                                    "Not tested"}
                                                            </dd>
                                                        </div>
                                                        <div>
                                                            <dt>Last used</dt>
                                                            <dd className="text-fog-200 mt-1">
                                                                {formatDateTime(
                                                                    provider.last_used_at,
                                                                )}
                                                            </dd>
                                                        </div>
                                                        {provider.provider_health_message ? (
                                                            <div className="col-span-2">
                                                                <dt>Provider status</dt>
                                                                <dd className="text-warn-500 mt-1 break-words">
                                                                    {
                                                                        provider.provider_health_message
                                                                    }
                                                                </dd>
                                                            </div>
                                                        ) : null}
                                                    </dl>

                                                    <div className="border-ink-700 mt-5 flex flex-wrap gap-2 border-t pt-4 pl-2">
                                                        <Button
                                                            variant="ghost"
                                                            onClick={() => setEditTarget(provider)}
                                                        >
                                                            Edit
                                                        </Button>
                                                        <Button
                                                            variant="subtle"
                                                            onClick={() =>
                                                                void act(provider, "test")
                                                            }
                                                            disabled={busy}
                                                        >
                                                            {busy ? <Spinner /> : null} Test
                                                            connection
                                                        </Button>
                                                        <Button
                                                            variant="danger"
                                                            onClick={() =>
                                                                setDeleteTarget(provider)
                                                            }
                                                        >
                                                            Delete
                                                        </Button>
                                                    </div>
                                                </Card>
                                            </div>
                                        );
                                    })}
                                </div>
                            </section>
                        );
                    })}
                </div>
            )}

            {showAdd ? (
                <FallbackModal
                    egressTargets={egressTargets}
                    configuredModels={configuredModels}
                    onClose={() => setShowAdd(false)}
                    onDone={(created) => {
                        setShowAdd(false);
                        setProviders((current) => (current ? [...current, created] : [created]));
                        void load(true);
                    }}
                />
            ) : null}
            {editTarget ? (
                <FallbackModal
                    provider={editTarget}
                    egressTargets={egressTargets}
                    configuredModels={configuredModels}
                    onClose={() => setEditTarget(null)}
                    onDone={(updated) => {
                        setEditTarget(null);
                        applyProvider(updated);
                        void load(true);
                    }}
                />
            ) : null}
            {deleteTarget ? (
                <ConfirmDialog
                    title="Delete API fallback"
                    message={`Delete “${deleteTarget.label}”? Its encrypted API key will be removed permanently; historical usage remains detached.`}
                    confirmLabel="Delete"
                    busy={busyId === deleteTarget.id}
                    onConfirm={() => void remove()}
                    onCancel={() => setDeleteTarget(null)}
                />
            ) : null}
        </div>
    );
}

function SummaryCell({
    icon,
    label,
    value,
    hint,
    divided = false,
}: {
    icon: React.ReactNode;
    label: string;
    value: string;
    hint: string;
    divided?: boolean;
}) {
    return (
        <div
            className={`p-5 ${divided ? "border-ink-700 border-t sm:border-t-0 sm:border-l" : ""}`}
        >
            <div className="text-fog-400 flex items-center gap-2 text-xs font-medium tracking-wider uppercase">
                {icon}
                {label}
            </div>
            <div className="text-fog-100 mt-2 font-mono text-2xl font-semibold tabular-nums">
                {value}
            </div>
            <div className="text-fog-400 mt-1 text-xs">{hint}</div>
        </div>
    );
}

function FallbackModal({
    provider,
    egressTargets,
    configuredModels,
    onClose,
    onDone,
}: {
    provider?: OpenAIFallback;
    egressTargets: EgressTarget[];
    configuredModels: string[];
    onClose: () => void;
    onDone: (provider: OpenAIFallback) => void;
}) {
    const [label, setLabel] = useState(provider?.label ?? "");
    const [providerType, setProviderType] = useState<FallbackProviderType>(
        provider?.provider_type ?? "openai",
    );
    const savedAddress =
        provider?.provider_type === "openai_compatible" || provider?.provider_type === "azure"
            ? provider.base_url
            : "";
    const [address, setAddress] = useState(savedAddress);
    const [region, setRegion] = useState(provider?.region ?? "us-east-1");
    const [modelMap, setModelMap] = useState<Record<string, string>>(provider?.model_map ?? {});
    const [apiKey, setApiKey] = useState("");
    const [fallbackModelPolicy, setFallbackModelPolicy] = useState(
        provider?.fallback_model_policy ?? DEFAULT_FALLBACK_MODEL_POLICY,
    );
    const [spendLimit, setSpendLimit] = useState(
        provider?.monthly_spend_limit_usd?.toString() ?? "",
    );
    const [priority, setPriority] = useState(provider?.priority.toString() ?? "1");
    const defaultEgressTargetId = egressTargets.find((target) => target.enabled)?.id ?? "";
    const [egressTargetId, setEgressTargetId] = useState(
        provider?.egress_target_id ?? defaultEgressTargetId,
    );
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const changeType = (next: FallbackProviderType) => {
        setProviderType(next);
        setAddress(next === provider?.provider_type ? savedAddress : "");
        setModelMap(next === provider?.provider_type ? provider.model_map : {});
    };
    const needsAddress = providerType === "openai_compatible" || providerType === "azure";
    const connection = {
        ...(needsAddress ? { base_url: address.trim() } : {}),
        ...(providerType === "bedrock" ? { region: region.trim() } : {}),
    };
    const sameEndpoint =
        !!provider &&
        providerType === provider.provider_type &&
        address === savedAddress &&
        !apiKey.trim();
    const missingConnection =
        (needsAddress && !address.trim()) ||
        (providerType === "bedrock" && !region.trim()) ||
        (requiresModelMap(providerType) && Object.keys(modelMap).length === 0);

    const save = async (event: React.FormEvent) => {
        event.preventDefault();
        setSaving(true);
        setError(null);
        const parsedLimit = spendLimit.trim() ? Number(spendLimit) : null;
        const parsedPriority = Number(priority);
        try {
            const saved = provider
                ? await api.updateFallback(provider.id, {
                      label: label.trim(),
                      provider_type: providerType,
                      ...connection,
                      model_map: modelMap,
                      ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
                      ...(parsedLimit === null
                          ? { clear_monthly_spend_limit: true }
                          : { monthly_spend_limit_usd: parsedLimit }),
                      priority: parsedPriority,
                      fallback_model_policy: fallbackModelPolicy,
                      egress_target_id: egressTargetId || defaultEgressTargetId || null,
                  })
                : await api.createFallback({
                      label: label.trim(),
                      provider_type: providerType,
                      ...connection,
                      model_map: modelMap,
                      api_key: apiKey.trim(),
                      monthly_spend_limit_usd: parsedLimit,
                      priority: parsedPriority,
                      fallback_model_policy: fallbackModelPolicy,
                      egress_target_id: egressTargetId || defaultEgressTargetId || null,
                  });
            onDone(saved);
        } catch (err) {
            setError(err instanceof Error ? err.message : "Could not save fallback.");
            setSaving(false);
        }
    };

    return (
        <Modal
            title={provider ? `Edit ${provider.label}` : "Connect API fallback"}
            onClose={onClose}
            widthClass="max-w-xl"
        >
            <form onSubmit={save} className="space-y-4">
                <Field label="Label" hint="A private name shown only in this console.">
                    <TextInput
                        value={label}
                        onChange={(event) => setLabel(event.target.value)}
                        required
                        maxLength={200}
                        placeholder="Production API reserve"
                    />
                </Field>
                <ProviderConnectionFields
                    type={providerType}
                    onTypeChange={changeType}
                    address={address}
                    onAddressChange={setAddress}
                    region={region}
                    onRegionChange={setRegion}
                />
                <Field
                    label={provider ? "Replace API key" : "API key"}
                    hint={
                        provider
                            ? `Leave blank to keep ${provider.key_hint}. Saved secrets can never be viewed again.`
                            : "Encrypted before storage. It can never be viewed again after saving."
                    }
                >
                    <TextInput
                        type="password"
                        autoComplete="new-password"
                        value={apiKey}
                        onChange={(event) => setApiKey(event.target.value)}
                        required={!provider}
                        placeholder={
                            provider
                                ? "Leave blank to keep current key"
                                : providerType === "bedrock"
                                  ? "Bedrock API key"
                                  : providerType === "azure"
                                    ? "Azure resource key"
                                    : "sk-…"
                        }
                    />
                </Field>
                <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                    <Field
                        label="Egress network path"
                        hint="Choose the source interface/IP used for this fallback."
                    >
                        <SelectMenu
                            value={egressTargetId}
                            onChange={setEgressTargetId}
                            ariaLabel="Select fallback egress network path"
                            options={egressTargets
                                .filter((target) => target.enabled)
                                .map((target) => ({
                                    value: target.id,
                                    label:
                                        target.interface_name && target.private_ip
                                            ? `${target.interface_name} · ${target.private_ip}${target.public_ip ? ` → ${target.public_ip}` : ""}`
                                            : target.label,
                                }))}
                        />
                    </Field>
                    <Field label="Monthly spend cap (USD)" hint="Blank means no proxy-side cap.">
                        <TextInput
                            type="number"
                            min="0.01"
                            step="0.01"
                            value={spendLimit}
                            onChange={(event) => setSpendLimit(event.target.value)}
                            placeholder="100.00"
                        />
                    </Field>
                    <Field label="Fallback priority" hint="Lower numbers are attempted first.">
                        <TextInput
                            type="number"
                            min="1"
                            step="1"
                            value={priority}
                            onChange={(event) => setPriority(event.target.value)}
                            required
                        />
                    </Field>
                </div>
                <ModelMapEditor
                    type={providerType}
                    models={configuredModels}
                    value={modelMap}
                    onChange={setModelMap}
                />
                <FallbackModelPolicyEditor
                    models={[
                        ...configuredModels,
                        ...(sameEndpoint ? (provider.discovered_models ?? []) : []),
                    ]}
                    value={fallbackModelPolicy}
                    onChange={setFallbackModelPolicy}
                />
                {error ? (
                    <div className="border-bad-500/30 bg-bad-500/10 text-bad-500 rounded-md border px-3 py-2 text-sm">
                        {error}
                    </div>
                ) : null}
                <div className="flex justify-end gap-2 pt-2">
                    <Button type="button" variant="ghost" onClick={onClose} disabled={saving}>
                        Cancel
                    </Button>
                    <Button
                        type="submit"
                        variant="primary"
                        disabled={
                            saving ||
                            !label.trim() ||
                            missingConnection ||
                            (!provider && !apiKey.trim())
                        }
                    >
                        {saving ? <Spinner /> : null} Save fallback
                    </Button>
                </div>
            </form>
        </Modal>
    );
}
