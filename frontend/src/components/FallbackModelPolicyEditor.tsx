"use client";

import { useId, useState } from "react";
import { TextInput } from "@/components/ui";
import type { FallbackModelPolicy } from "@/lib/types";

export const DEFAULT_FALLBACK_MODEL_POLICY: FallbackModelPolicy = {
    allowed_models: null,
    denied_models: [],
};

export function FallbackModelPolicyEditor({
    value,
    onChange,
    models = [],
}: {
    value: FallbackModelPolicy;
    onChange: (policy: FallbackModelPolicy) => void;
    models?: string[];
}) {
    const id = useId();
    const [query, setQuery] = useState("");
    const onlyListed = value.allowed_models !== null;
    const selected = value.allowed_models ?? value.denied_models;
    const available = [...new Set(models)].sort((a, b) => a.localeCompare(b));
    const filter = query.trim().toLowerCase();
    // Selected models lead, so the current choice can be read at a glance.
    const visible = [...new Set([...selected, ...available])]
        .filter((model) => model.toLowerCase().includes(filter))
        .sort(
            (a, b) =>
                Number(selected.includes(b)) - Number(selected.includes(a)) || a.localeCompare(b),
        );

    function changeMode(allow: boolean) {
        setQuery("");
        onChange({ allowed_models: allow ? [] : null, denied_models: [] });
    }

    function toggle(model: string) {
        const next = selected.includes(model)
            ? selected.filter((item) => item !== model)
            : [...selected, model];
        onChange({
            allowed_models: onlyListed ? next : null,
            denied_models: onlyListed ? [] : next,
        });
    }

    return (
        <fieldset className="border-ink-700 min-w-0 space-y-3 rounded-lg border p-3 sm:p-4">
            <legend className="text-fog-100 px-1 text-sm font-medium">API fallback models</legend>
            <div className="grid gap-2 sm:grid-cols-2">
                {[
                    { allow: true, label: "Only allow listed models" },
                    { allow: false, label: "Block listed models" },
                ].map(({ allow, label }) => (
                    <label
                        key={label}
                        className="border-ink-700 bg-ink-900/60 text-fog-200 hover:border-ink-500 has-[:checked]:border-brand-500/60 has-[:checked]:bg-brand-500/10 flex cursor-pointer items-center gap-2 rounded-md border px-3 py-2 text-xs font-medium"
                    >
                        <input
                            type="radio"
                            name={id}
                            checked={onlyListed === allow}
                            onChange={() => changeMode(allow)}
                            className="accent-brand-500 h-4 w-4 shrink-0"
                        />
                        {label}
                    </label>
                ))}
            </div>

            <div className="flex items-center justify-between gap-2">
                <span id={`${id}-models`} className="text-fog-200 text-xs font-medium">
                    {onlyListed ? "Allowed models" : "Blocked models"}
                </span>
                <span className="text-fog-400 font-mono text-xs tabular-nums">
                    {selected.length} selected
                </span>
            </div>
            {available.length > 8 && (
                <TextInput
                    aria-label="Filter fallback models"
                    type="search"
                    placeholder="Filter models"
                    value={query}
                    onChange={(event) => setQuery(event.target.value)}
                    onKeyDown={(event) => {
                        if (event.key === "Enter") event.preventDefault();
                    }}
                />
            )}
            {visible.length > 0 ? (
                <div
                    role="group"
                    aria-labelledby={`${id}-models`}
                    className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3"
                >
                    {visible.map((model) => (
                        <label
                            key={model}
                            className="border-ink-700 bg-ink-900/60 text-fog-200 hover:border-ink-500 hover:text-fog-100 flex cursor-pointer items-center gap-2 rounded-md border px-3 py-2 text-xs transition-colors"
                        >
                            <input
                                type="checkbox"
                                checked={selected.includes(model)}
                                onChange={() => toggle(model)}
                                className="accent-brand-500 h-4 w-4 shrink-0"
                            />
                            <span className="break-all">{model}</span>
                        </label>
                    ))}
                </div>
            ) : (
                <p className="text-fog-400 text-xs">
                    {filter ? "No models match your search." : "No models available."}
                </p>
            )}
            {selected.length === 0 && (
                <p className="text-fog-400 text-xs">
                    {onlyListed
                        ? "No models can use this fallback."
                        : "All eligible models can use this fallback."}
                </p>
            )}
        </fieldset>
    );
}
