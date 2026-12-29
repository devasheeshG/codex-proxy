"use client";

import { Field, SelectMenu, TextInput } from "@/components/ui";
import type { FallbackProviderType } from "@/lib/types";

export const PROVIDER_TYPES: { value: FallbackProviderType; label: string }[] = [
    { value: "openai", label: "OpenAI API key" },
    { value: "openai_compatible", label: "OpenAI-compatible provider" },
    { value: "azure", label: "Azure OpenAI" },
    { value: "bedrock", label: "AWS Bedrock" },
];

export function providerTypeLabel(type: FallbackProviderType): string {
    return PROVIDER_TYPES.find((option) => option.value === type)?.label ?? type;
}

/** Neither cloud lists what a key can call, so these types must name their models. */
export function requiresModelMap(type: FallbackProviderType): boolean {
    return type === "azure" || type === "bedrock";
}

export function defaultUpstreamName(type: FallbackProviderType, model: string): string {
    return type === "bedrock" ? `global.openai.${model}` : model;
}

export function ProviderConnectionFields({
    type,
    onTypeChange,
    address,
    onAddressChange,
    region,
    onRegionChange,
}: {
    type: FallbackProviderType;
    onTypeChange: (type: FallbackProviderType) => void;
    address: string;
    onAddressChange: (value: string) => void;
    region: string;
    onRegionChange: (value: string) => void;
}) {
    return (
        <>
            <Field label="Provider type">
                <SelectMenu
                    value={type}
                    onChange={(value) => onTypeChange(value as FallbackProviderType)}
                    ariaLabel="Select fallback provider type"
                    options={PROVIDER_TYPES}
                />
            </Field>
            {type === "openai_compatible" ? (
                <Field
                    label="Base URL"
                    hint="OpenAI-compatible API root. /responses is appended automatically."
                >
                    <TextInput
                        type="url"
                        value={address}
                        onChange={(event) => onAddressChange(event.target.value)}
                        required
                        placeholder="https://provider.example/v1"
                    />
                </Field>
            ) : null}
            {type === "azure" ? (
                <Field
                    label="Resource name or endpoint"
                    hint="For example my-resource, or https://my-resource.openai.azure.com."
                >
                    <TextInput
                        value={address}
                        onChange={(event) => onAddressChange(event.target.value)}
                        required
                        placeholder="my-resource"
                    />
                </Field>
            ) : null}
            {type === "bedrock" ? (
                <Field label="AWS region" hint="The region your Bedrock API key belongs to.">
                    <TextInput
                        value={region}
                        onChange={(event) => onRegionChange(event.target.value)}
                        required
                        placeholder="us-east-1"
                    />
                </Field>
            ) : null}
        </>
    );
}

export function ModelMapEditor({
    type,
    models,
    value,
    onChange,
}: {
    type: FallbackProviderType;
    models: string[];
    value: Record<string, string>;
    onChange: (value: Record<string, string>) => void;
}) {
    const required = requiresModelMap(type);
    const rows = [...new Set([...Object.keys(value), ...models])].sort((a, b) => {
        const chosen = Number(b in value) - Number(a in value);
        return chosen || a.localeCompare(b);
    });
    const upstreamLabel = type === "azure" ? "Deployment name" : "Name sent to provider";

    function toggle(model: string) {
        const next = { ...value };
        if (model in next) delete next[model];
        else next[model] = defaultUpstreamName(type, model);
        onChange(next);
    }

    return (
        <fieldset className="border-ink-700 min-w-0 space-y-3 rounded-lg border p-3 sm:p-4">
            <legend className="text-fog-100 px-1 text-sm font-medium">
                {type === "azure" ? "Deployed models" : "Provider models"}
            </legend>
            <p className="text-fog-400 text-xs">
                {required
                    ? "Choose each model this account can serve. Only these are routed here."
                    : "Optional. Leave empty to use the provider’s own model list. Choosing models limits this fallback to them."}
            </p>
            <div className="border-ink-700 divide-ink-800 bg-ink-900/40 max-h-56 divide-y overflow-y-auto rounded-md border">
                {rows.map((model) => (
                    <div
                        key={model}
                        className="flex flex-col gap-2 px-3 py-2 sm:flex-row sm:items-center"
                    >
                        <label className="text-fog-200 flex min-w-0 flex-1 cursor-pointer items-center gap-2 text-xs">
                            <input
                                type="checkbox"
                                checked={model in value}
                                onChange={() => toggle(model)}
                                className="accent-brand-500 h-4 w-4 shrink-0"
                            />
                            <span className="min-w-0 font-mono break-all">{model}</span>
                        </label>
                        {model in value ? (
                            <TextInput
                                aria-label={`${upstreamLabel} for ${model}`}
                                value={value[model]}
                                onChange={(event) =>
                                    onChange({ ...value, [model]: event.target.value })
                                }
                                className="font-mono !text-xs sm:max-w-[16rem]"
                                placeholder={defaultUpstreamName(type, model)}
                            />
                        ) : null}
                    </div>
                ))}
            </div>
        </fieldset>
    );
}
