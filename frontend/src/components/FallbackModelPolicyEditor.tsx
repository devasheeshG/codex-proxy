"use client";

import { useState } from "react";
import { Button, SelectMenu, TextInput } from "@/components/ui";
import type { FallbackModelPolicy } from "@/lib/types";

export const DEFAULT_FALLBACK_MODEL_POLICY: FallbackModelPolicy = {
    allowed_models: null,
    denied_models: [],
};

function ModelList({
    label,
    models,
    value,
    onChange,
}: {
    label: string;
    models: string[];
    value: string[];
    onChange: (models: string[]) => void;
}) {
    const [input, setInput] = useState("");
    const add = (text: string) => {
        const ids = text
            .toLowerCase()
            .split(/[\s,]+/)
            .filter(Boolean);
        if (!ids.length) return;
        onChange([...new Set([...value, ...ids])]);
        setInput("");
    };
    const available = models.filter((model) => !value.includes(model));
    return (
        <div className="min-w-0 space-y-2">
            <div className="text-fog-200 text-xs font-medium">{label}</div>
            {value.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                    {value.map((id) => (
                        <button
                            key={id}
                            type="button"
                            aria-label={`Remove ${id} from ${label.toLowerCase()}`}
                            onClick={() => onChange(value.filter((model) => model !== id))}
                            className="border-ink-600 bg-ink-850 text-fog-200 hover:border-ink-500 max-w-full rounded border px-2 py-1 text-left font-mono text-xs break-all"
                        >
                            {id} <span aria-hidden>×</span>
                        </button>
                    ))}
                </div>
            )}
            {available.length > 0 && (
                <SelectMenu
                    value=""
                    ariaLabel={`Choose from ${label.toLowerCase()} options`}
                    options={[
                        { value: "", label: "Choose a model" },
                        ...available.map((model) => ({ value: model, label: model })),
                    ]}
                    onChange={add}
                />
            )}
            <div className="flex items-center gap-2">
                <TextInput
                    aria-label={`Model IDs for ${label.toLowerCase()}`}
                    placeholder="Enter model IDs"
                    className="min-w-0 flex-1"
                    value={input}
                    onChange={(event) => setInput(event.target.value)}
                    onKeyDown={(event) => {
                        if (event.key !== "Enter") return;
                        event.preventDefault();
                        add(input);
                    }}
                />
                <Button
                    type="button"
                    variant="ghost"
                    disabled={!input.trim()}
                    onClick={() => add(input)}
                >
                    Add
                </Button>
            </div>
        </div>
    );
}

export function FallbackModelPolicyEditor({
    value,
    onChange,
    models = [],
}: {
    value: FallbackModelPolicy;
    onChange: (policy: FallbackModelPolicy) => void;
    models?: string[];
}) {
    return (
        <fieldset className="border-ink-700 min-w-0 space-y-3 rounded-md border px-3 py-3">
            <legend className="text-fog-200 px-1 text-sm font-medium">API fallback models</legend>
            <label className="text-fog-200 flex items-center gap-2 text-sm">
                <input
                    type="checkbox"
                    checked={value.allowed_models !== null}
                    onChange={(event) =>
                        onChange({ ...value, allowed_models: event.target.checked ? [] : null })
                    }
                    className="accent-brand-500 h-4 w-4"
                />
                Only allow listed models
            </label>
            <p className="text-fog-400 text-xs">
                An empty allowlist blocks all models. Blocked models take precedence.
            </p>
            {value.allowed_models !== null && (
                <ModelList
                    label="Allowed models"
                    models={models}
                    value={value.allowed_models}
                    onChange={(allowed_models) => onChange({ ...value, allowed_models })}
                />
            )}
            <ModelList
                label="Blocked models"
                models={models}
                value={value.denied_models}
                onChange={(denied_models) => onChange({ ...value, denied_models })}
            />
        </fieldset>
    );
}
