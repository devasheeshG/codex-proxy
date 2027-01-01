"use client";

import { Field, TextInput } from "@/components/ui";

export function MaxInputTokensField({
    value,
    onChange,
}: {
    value: string;
    onChange: (value: string) => void;
}) {
    return (
        <Field
            label="Max input tokens per request"
            hint="Larger requests are rejected before they reach a provider. Leave blank for no limit."
        >
            <TextInput
                type="number"
                min={0}
                max={10_000_000}
                step={1}
                value={value}
                onChange={(event) => onChange(event.target.value)}
                placeholder="No limit"
            />
        </Field>
    );
}
