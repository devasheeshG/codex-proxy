"use client";

import { useRef, useState } from "react";
import { API_BASE_URL, getToken } from "@/lib/api";

type Platform = "iphone" | "mac" | "windows" | "android";
const platforms: { id: Platform; label: string; app: string }[] = [
    { id: "iphone", label: "iPhone", app: "Scriptable" },
    { id: "mac", label: "Mac / MacBook", app: "ScriptWidget" },
    { id: "windows", label: "Windows", app: "Rainmeter" },
    { id: "android", label: "Android", app: "ScriptWidget" },
];

function CopyCode({ value, label }: { value: string; label: string }) {
    const field = useRef<HTMLTextAreaElement>(null);
    const [message, setMessage] = useState("");
    async function copy() {
        try {
            await navigator.clipboard.writeText(value);
            setMessage("Copied to clipboard.");
        } catch {
            field.current?.focus();
            field.current?.select();
            setMessage("Clipboard access unavailable. The code is selected; copy it manually.");
        }
    }
    return (
        <div className="space-y-3">
            <div className="flex items-center justify-between gap-3">
                <span className="text-fog-300 text-sm">{label}</span>
                <button
                    onClick={copy}
                    className="bg-brand-500 text-ink-950 rounded-lg px-4 py-2 text-sm font-semibold"
                >
                    {label === "widget.json" ? "Copy configuration" : "Copy script"}
                </button>
            </div>
            <textarea
                key={value}
                ref={field}
                aria-label={label}
                readOnly
                spellCheck={false}
                value={value}
                className="border-ink-700 bg-ink-950 text-fog-200 h-80 w-full rounded-xl border p-4 font-mono text-xs leading-6"
            />
            <p role="status" className="text-fog-400 min-h-5 text-xs">
                {message}
            </p>
        </div>
    );
}

export default function WidgetsPage() {
    const [platform, setPlatform] = useState<Platform>("iphone");
    const [script, setScript] = useState("");
    const [manifest, setManifest] = useState("");
    const [error, setError] = useState("");
    const [busy, setBusy] = useState(false);
    const selected = platforms.find((item) => item.id === platform)!;
    const native = platform === "mac" || platform === "android";
    async function generate() {
        setBusy(true);
        setError("");
        setScript("");
        setManifest("");
        try {
            const response = await fetch(`${API_BASE_URL}/v1/widgets/token`, {
                method: "POST",
                headers: { Authorization: `Bearer ${getToken()}` },
            });
            if (!response.ok)
                throw new Error(
                    "Unable to create widget token. Check your session and account permissions.",
                );
            const { token } = await response.json();
            const endpoint = new URL(`${API_BASE_URL}/v1/widgets/summary`, window.location.origin);
            const file =
                platform === "iphone"
                    ? "iphone.js"
                    : platform === "windows"
                      ? "windows.ini"
                      : "native.jsx";
            const template = await fetch(`/widgets/${file}`);
            if (!template.ok) throw new Error("Unable to load widget template. Please try again.");
            const code = (await template.text())
                .replaceAll("__ENDPOINT__", JSON.stringify(endpoint.href))
                .replaceAll("__TOKEN__", JSON.stringify(token))
                .replaceAll("__TITLE__", JSON.stringify("CODEX PROXY"))
                .replaceAll("__URL__", endpoint.href.replace(/summary$/, "rainmeter?layout=wide"))
                .replaceAll("__CREDENTIAL__", token)
                .replaceAll("__LABEL__", "CODEX PROXY");
            setScript(code);
            if (native)
                setManifest(
                    JSON.stringify(
                        {
                            entry: "main.jsx",
                            formatVersion: 2,
                            id: "app.codex-proxy.usage-widget",
                            name: "Codex Proxy",
                            version: "1.0.0",
                            runtimeVersion: "1.0",
                            permissions: ["network"],
                            networkDomains: [endpoint.hostname],
                            plugins: [],
                            supportedFamilies: ["systemMedium"],
                        },
                        null,
                        2,
                    ),
                );
        } catch (e) {
            setError(e instanceof Error ? e.message : "Unable to generate script");
        } finally {
            setBusy(false);
        }
    }
    return (
        <div className="mx-auto max-w-4xl space-y-8 p-6">
            <div>
                <h1 className="text-fog-100 text-3xl font-semibold">Widgets</h1>
                <p className="text-fog-400 mt-3">
                    Your limits, one glance away. Choose your platform, copy the script, and add a
                    wide widget.
                </p>
            </div>
            <section aria-label="Wide widget layout preview" className="space-y-3">
                <div className="flex items-center justify-between">
                    <h2 className="text-fog-200 font-semibold">Wide widget</h2>
                    <span className="text-fog-400 text-xs">338 × 158 pt · illustrative data</span>
                </div>
                <div
                    className="mx-auto h-[158px] w-[338px] max-w-full overflow-hidden rounded-[22px] border border-[#38383a] bg-[#1c1c1e] px-4 py-[14px] text-[#f5f5f7]"
                    aria-label="338 by 158 point medium widget preview"
                >
                    <div className="mb-[14px] text-[11px] font-semibold tracking-wide">
                        CODEX PROXY
                    </div>
                    <div className="grid grid-cols-[1fr_1fr_0.8fr]">
                        {[
                            {
                                label: "5-hour limit",
                                value: "60.7",
                                unit: "%",
                                detail: "Reset in 28m",
                            },
                            {
                                label: "Weekly limit",
                                value: "55.2",
                                unit: "%",
                                detail: "Reset in 1d 13h",
                            },
                            { label: "Reset credits", value: "16", unit: "", detail: "Available" },
                        ].map((item, i) => (
                            <div
                                key={item.label}
                                className={`${i ? "border-l border-[#38383a] pl-[10px]" : ""} ${i < 2 ? "pr-[10px]" : ""}`}
                            >
                                <div className="text-[10px] whitespace-nowrap text-[#98989f]">
                                    {item.label}
                                </div>
                                <div className="my-[6px] text-[27px] leading-[1.2] font-semibold tracking-tight">
                                    {item.value}
                                    <span className="text-[15px]">{item.unit}</span>
                                </div>
                                <div className="text-[9px] whitespace-nowrap text-[#98989f]">
                                    {item.detail}
                                </div>
                            </div>
                        ))}
                    </div>
                    <div className="mt-[13px] flex justify-between gap-1 border-t border-[#38383a] pt-[9px] text-[8px] whitespace-nowrap text-[#98989f]">
                        <span>8 avail · 24 auth · 26 total</span>
                        <span>Updated 2m ago</span>
                    </div>
                </div>
                <p className="text-fog-400 text-xs">
                    Available = usable for traffic. Authenticated matches the dashboard’s
                    authenticated accounts filter, including manual overrides. Total includes every
                    pooled account. Percentages show average consumed usage across enabled,
                    authenticated accounts with known usage. Each countdown is the earliest future
                    reset among those accounts, not a reset of the entire pool. Reset credits are
                    summed across those enabled, authenticated accounts.
                </p>
            </section>
            <section className="border-ink-700 bg-ink-900 space-y-5 rounded-xl border p-6">
                <div role="tablist" aria-label="Widget platform" className="flex flex-wrap gap-2">
                    {platforms.map((item) => (
                        <button
                            key={item.id}
                            role="tab"
                            id={`tab-${item.id}`}
                            aria-controls="platform-panel"
                            aria-selected={platform === item.id}
                            disabled={busy}
                            onClick={() => {
                                setPlatform(item.id);
                                setScript("");
                                setManifest("");
                                setError("");
                            }}
                            className={`rounded-lg border px-4 py-2 text-sm ${platform === item.id ? "border-brand-500 bg-brand-500/10 text-brand-300" : "border-ink-700 text-fog-400"}`}
                        >
                            {item.label}
                        </button>
                    ))}
                </div>
                <div
                    role="tabpanel"
                    id="platform-panel"
                    aria-labelledby={`tab-${platform}`}
                    className="space-y-5"
                >
                    <div>
                        <h2 className="text-fog-100 text-xl font-semibold">
                            Add to {platform === "mac" ? "Mac or MacBook" : selected.label}
                        </h2>
                        <p className="text-fog-400 mt-2 text-sm">
                            {selected.app} · wide format
                            {platform === "mac"
                                ? " · runs directly on your Mac, independently of your iPhone"
                                : ""}
                            {platform === "windows"
                                ? " · desktop widget, not the Windows Widgets board"
                                : ""}
                        </p>
                    </div>
                    {platform === "iphone" && (
                        <ol className="text-fog-300 list-decimal space-y-3 pl-5 text-sm">
                            <li>
                                Install{" "}
                                <a
                                    href="https://apps.apple.com/app/scriptable/id1405459188"
                                    className="text-brand-300 underline"
                                >
                                    Scriptable
                                </a>{" "}
                                on your iPhone.
                            </li>
                            <li>
                                Generate and copy the script below. In Scriptable, tap +, paste it,
                                and name it Codex Proxy. Tap Run to check the widget.
                            </li>
                            <li>
                                Swipe right to Today View, or touch and hold your Home Screen.
                                Choose Edit → Add Widget (or +), search for Scriptable, and select
                                the medium, wide widget.
                            </li>
                            <li>
                                Touch and hold the widget → Edit Widget → Script → Codex Proxy.
                                Leave Parameter empty.
                            </li>
                        </ol>
                    )}
                    {platform === "mac" && (
                        <ol className="text-fog-300 list-decimal space-y-3 pl-5 text-sm">
                            <li>
                                Install{" "}
                                <a
                                    href="https://apps.apple.com/app/id1555600758?platform=mac"
                                    className="text-brand-300 underline"
                                >
                                    ScriptWidget for Mac
                                </a>{" "}
                                directly on your Mac or MacBook.
                            </li>
                            <li>
                                Create a blank widget in ScriptWidget Studio and name it Codex
                                Proxy. Generate the code below and paste the script into main.jsx.
                            </li>
                            <li>
                                Paste the configuration into widget.json, or use the Config panel to
                                enable Network and allow this proxy’s hostname. Keep only the medium
                                widget family.
                            </li>
                            <li>
                                Press Command-S to save, then Command-R to run. Check that data
                                loads on your Mac.
                            </li>
                            <li>
                                Click the date and time → Edit Widgets → ScriptWidget. Add its
                                medium widget to Notification Center, then edit it to select Codex
                                Proxy. You can also add it from the desktop’s Edit Widgets menu.
                            </li>
                        </ol>
                    )}
                    {platform === "android" && (
                        <ol className="text-fog-300 list-decimal space-y-3 pl-5 text-sm">
                            <li>
                                Use Android 15 or newer. Install ScriptWidget from the developer’s{" "}
                                <a
                                    href="https://github.com/everettjf/scriptwidget/releases/tag/android-v1.0.0"
                                    className="text-brand-300 underline"
                                >
                                    official Android release
                                </a>
                                . It is currently distributed as an APK rather than a public Google
                                Play release.
                            </li>
                            <li>
                                Create a blank widget project in ScriptWidget. Generate the code
                                below, paste the script into main.jsx and the configuration into
                                widget.json, and save as Codex Proxy.
                            </li>
                            <li>
                                Run the project to check network access. The configuration allows
                                only this proxy’s hostname.
                            </li>
                            <li>
                                Touch and hold your Home Screen → Widgets → ScriptWidget. Choose a
                                medium widget, select Codex Proxy, and resize it into a wide
                                rectangle if your launcher requires it.
                            </li>
                            <li>
                                Android may delay background refreshes. If updates stop, check
                                ScriptWidget’s battery/background settings. Your phone needs
                                internet access to this proxy.
                            </li>
                        </ol>
                    )}
                    {platform === "windows" && (
                        <ol className="text-fog-300 list-decimal space-y-3 pl-5 text-sm">
                            <li>
                                Install{" "}
                                <a
                                    href="https://www.rainmeter.net/"
                                    className="text-brand-300 underline"
                                >
                                    Rainmeter
                                </a>{" "}
                                on your Windows PC. This creates an independent desktop widget.
                            </li>
                            <li>
                                Open your Documents → Rainmeter → Skins folder. Create a folder
                                named Codex Proxy.
                            </li>
                            <li>
                                Generate and copy the skin below. Paste it into Notepad and save it
                                inside that folder as Usage.ini. Choose “All files” and UTF-8 so
                                Notepad does not append .txt.
                            </li>
                            <li>
                                Open Rainmeter → Refresh all → Codex Proxy → Usage.ini → Load. Drag
                                the wide widget where you want it.
                            </li>
                            <li>
                                Rainmeter fetches usage every 15 minutes; the reset countdown
                                updates each second. Keep Rainmeter running for the widget to stay
                                visible.
                            </li>
                        </ol>
                    )}
                    <p className="text-fog-400 text-xs">
                        The script contains a private, read-only credential that expires after 30
                        days. Regenerate and replace it when it expires. No account IDs are
                        embedded. Your device fetches current data directly from this proxy.
                        Availability can vary by model.
                    </p>
                    <button
                        disabled={busy}
                        onClick={generate}
                        className="bg-brand-500 text-ink-950 rounded-lg px-4 py-2 font-semibold disabled:opacity-50"
                    >
                        {busy ? "Creating…" : `Generate ${selected.app} script`}
                    </button>
                    {error && (
                        <p role="alert" className="text-bad-500">
                            {error}
                        </p>
                    )}
                    {script && (
                        <CopyCode
                            key={`${platform}-${script}`}
                            value={script}
                            label={
                                platform === "windows"
                                    ? "Usage.ini"
                                    : native
                                      ? "main.jsx"
                                      : "Scriptable script"
                            }
                        />
                    )}
                    {manifest && <CopyCode value={manifest} label="widget.json" />}
                    <p className="text-fog-400 text-xs">
                        Usage percentages are snapshots. Apple and Android schedule background
                        refreshes; exact timing is not guaranteed. The countdown uses the last
                        reported reset time and does not prove quota has refreshed.
                    </p>
                </div>
            </section>
        </div>
    );
}
