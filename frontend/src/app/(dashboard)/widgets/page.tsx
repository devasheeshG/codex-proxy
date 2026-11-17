"use client";

import { useState } from "react";
import { API_BASE_URL, getToken } from "@/lib/api";

export default function WidgetsPage() {
    const [script, setScript] = useState("");
    const [error, setError] = useState("");
    const [busy, setBusy] = useState(false);
    async function generate() {
        setBusy(true);
        setError("");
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
            const endpoint = new URL(`${API_BASE_URL}/v1/widgets/snapshot`, window.location.origin)
                .href;
            const snapshot = await fetch(endpoint, {
                headers: { Authorization: `Bearer ${token}` },
            });
            if (!snapshot.ok) throw new Error("Unable to load widget account list.");
            const data = await snapshot.json();
            const accountNotes = data.accounts
                .map((a: { id: string; label: string }) => `// ${a.label}: ${a.id}`)
                .join("\n");
            setScript(
                `// Codex Proxy · Scriptable widget. Credential expires after 30 days.\n// Widget parameter: account ID from the list below, or leave blank for first usable account.\n${accountNotes}\nconst endpoint = ${JSON.stringify(endpoint)};\nconst token = ${JSON.stringify(token)};\nconst w = new ListWidget();\nw.backgroundColor = new Color("111715");\nw.setPadding(10,12,10,12);\nfunction line(text, size=11) { const t=w.addText(text); t.textColor=Color.white(); t.font=Font.systemFont(size); w.addSpacer(2); return t; }\ntry {\n const r=new Request(endpoint); r.headers={Authorization:"Bearer "+token}; r.timeoutInterval=15;\n const data=await r.loadJSON();\n if(r.response.statusCode!==200) throw new Error("Regenerate script in Widgets: token expired or access denied.");\n const id=args.widgetParameter;\n const a=id ? data.accounts.find(a=>a.id===id) : (data.accounts.find(a=>a.available)||data.accounts[0]);\n line("Codex Proxy",16);\n line(data.available_accounts+" available / "+data.total_accounts+" accounts");\n if(a) {\n line(a.label);\n for(const [label,value] of [["Weekly",a.weekly_used_pct],["5-hour",a.five_hour_used_pct]]) {\n line(label+": "+(value==null?"Unknown":Math.round(value*100)+"% used"));\n const bar=new DrawContext(); bar.size=new Size(240,5); bar.opaque=false; bar.setFillColor(new Color("343c38")); bar.fillRect(new Rect(0,0,240,5)); if(value!=null){bar.setFillColor(new Color("72deb2"));bar.fillRect(new Rect(0,0,240*Math.max(0,Math.min(1,value)),5));} w.addImage(bar.getImage()).imageSize=new Size(240,5);w.addSpacer(2);\n }\n if(a.five_hour_reset_at) {const date=new Date(a.five_hour_reset_at); if(date>new Date()){line("5-hour reset in");const timer=w.addDate(date);timer.applyTimerStyle();timer.textColor=new Color("72deb2");}else line("Reset due · awaiting quota refresh");}\n line(a.updated_at?"Quota: "+new Date(a.updated_at).toLocaleString():"Quota update time unavailable",10);\n } else line(id?"Account not found. Check widget parameter.":"No accounts in pool");\n line("Fetched: "+new Date(data.generated_at).toLocaleTimeString(),10);\n} catch(e) { line("Codex Proxy",16); line("Unable to refresh"); line(String(e),11); }\nw.refreshAfterDate=new Date(Date.now()+15*60*1000);\nScript.setWidget(w);\nif(!config.runsInWidget) await w.presentMedium();\nScript.complete();`,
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
                    Your limits, one swipe away. Weekly usage, 5-hour usage, a reset countdown, and
                    accounts ready to serve traffic.
                </p>
            </div>
            <section className="border-ink-700 bg-ink-900 space-y-4 rounded-xl border p-6">
                <h2 className="text-fog-100 text-xl font-semibold">1. Create your widget script</h2>
                <p className="text-fog-400">
                    The script includes a read-only credential valid for 30 days. Keep it private.
                    Generate and replace the script again when it expires. It cannot send traffic or
                    change proxy settings. Availability follows the general account routing rules;
                    individual model availability may differ.
                </p>
                <button
                    disabled={busy}
                    onClick={generate}
                    className="bg-brand-500 text-ink-950 rounded-lg px-4 py-2 font-semibold disabled:opacity-50"
                >
                    {busy ? "Creating…" : "Generate Scriptable script"}
                </button>
                {error && (
                    <p role="alert" className="text-bad-500">
                        {error}
                    </p>
                )}
                {script && (
                    <>
                        <p className="text-fog-400">
                            Copy this into Scriptable on your iPhone. Use a medium or large widget.
                        </p>
                        <textarea
                            aria-label="Scriptable widget script"
                            readOnly
                            value={script}
                            className="border-ink-700 bg-ink-950 text-fog-200 h-72 w-full rounded-lg border p-4 font-mono text-xs"
                        />
                        <button
                            onClick={() => {
                                const blob = new Blob([script], { type: "text/javascript" });
                                const url = URL.createObjectURL(blob);
                                const a = document.createElement("a");
                                a.href = url;
                                a.download = "proxy-widget.js";
                                a.click();
                                URL.revokeObjectURL(url);
                            }}
                            className="text-brand-300 underline"
                        >
                            Download script
                        </button>
                    </>
                )}
            </section>
            <section className="border-ink-700 space-y-4 rounded-xl border p-6">
                <h2 className="text-fog-100 text-xl font-semibold">2. Add to iPhone</h2>
                <ol className="text-fog-300 list-decimal space-y-3 pl-5">
                    <li>
                        Install{" "}
                        <a
                            className="text-brand-300 underline"
                            href="https://apps.apple.com/app/scriptable/id1405459188"
                        >
                            Scriptable
                        </a>{" "}
                        from the App Store.
                    </li>
                    <li>
                        Generate the script above. Open Scriptable, tap +, paste the entire script,
                        and name it Codex Proxy.
                    </li>
                    <li>
                        Tap Run to check the widget. Your iPhone must be able to reach this proxy’s
                        URL.
                    </li>
                    <li>
                        Swipe right from your first Home Screen to Today View. Touch and hold an
                        empty area, choose Edit → Add Widget (or +), and search for Scriptable.
                    </li>
                    <li>
                        Select a medium or large widget and tap Add Widget. You can also place it
                        directly on your Home Screen.
                    </li>
                    <li>
                        Touch and hold the widget → Edit Widget → Script, then select Codex Proxy.
                        Leave Parameter empty to show the first usable account, or enter an account
                        ID from the comments at the top of the generated script for a specific
                        account.
                    </li>
                </ol>
            </section>
            <section className="border-ink-700 space-y-4 rounded-xl border p-6">
                <h2 className="text-fog-100 text-xl font-semibold">3. Add to Mac or MacBook</h2>
                <ol className="text-fog-300 list-decimal space-y-3 pl-5">
                    <li>
                        Use macOS Sonoma 14 or later and iOS 17 or later. Sign in to the same Apple
                        Account on both devices.
                    </li>
                    <li>
                        Keep your iPhone nearby or on the same Wi-Fi network. Set up the iPhone
                        widget first.
                    </li>
                    <li>
                        On your Mac or MacBook, open System Settings → Desktop &amp; Dock → Widgets,
                        then turn on Use iPhone widgets.
                    </li>
                    <li>
                        Click the date and time in the menu bar to open Notification Center. Click
                        Edit Widgets, find Scriptable in the iPhone widgets, and add a medium or
                        large widget.
                    </li>
                    <li>
                        If needed, edit the widget and select the script. You can also right-click
                        the desktop → Edit Widgets to add it to your desktop. No separate Mac app is
                        required.
                    </li>
                </ol>
                <p className="text-fog-400">
                    iOS controls refresh timing; a 15-minute refresh request is not a guarantee. The
                    countdown uses the supplied reset timestamp. Check the quota timestamp for
                    freshness. Mac visibility and configuration depend on Continuity and Scriptable
                    support on your devices.
                </p>
                <a
                    href="https://support.apple.com/guide/mac-help/add-and-customize-widgets-mchl52be5da5/mac"
                    className="text-brand-300 underline"
                >
                    Apple’s widget setup guide
                </a>
            </section>
        </div>
    );
}
