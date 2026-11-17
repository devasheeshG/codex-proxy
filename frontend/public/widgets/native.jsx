// ScriptWidget for Mac and Android. Private credential expires in 30 days.
const endpoint = __ENDPOINT__;
const token = __TOKEN__;
const percent = (value) => (value == null ? "—" : `${Math.round(value * 100)}%`);

function metric(label, value, color) {
    return (
        <vstack alignment="leading" spacing="4">
            <text font="caption2" color="#a2b7ac">
                {label}
            </text>
            <text font="title" fontWeight="semibold" color="#edf7f1">
                {percent(value)}
            </text>
            <progress
                value={Math.max(0, Math.min(1, value ?? 0))}
                total={1}
                color={color}
                trackColor="#293c33"
                style="linear"
            />
        </vstack>
    );
}

try {
    const raw = await fetch(endpoint, { headers: { Authorization: `Bearer ${token}` } });
    const data = JSON.parse(raw);
    if (!("account" in data)) {
        throw new Error("Refresh script in Widgets");
    }
    const a = data.account;
    const reset = a?.five_hour_reset_at ? Date.parse(a.five_hour_reset_at) : 0;
    const session = a && metric("5-HOUR USED", a.five_hour_used_pct, "#72deb2");
    const weekly = a && metric("WEEKLY USED", a.weekly_used_pct, "#a8b8ff");
    $render(
        <vstack frame="max" padding="14" alignment="leading" spacing="8" background="#101916">
            <text font="caption" fontWeight="semibold" color="#edf7f1">
                {__TITLE__}
            </text>
            {a ? (
                <hstack spacing="20">
                    {session}
                    {weekly}
                </hstack>
            ) : (
                <text color="#a2b7ac">No accounts in pool</text>
            )}
            {a && (
                <hstack spacing="6">
                    <text font="caption2" color="#a2b7ac">
                        5-hour reset
                    </text>
                    {reset > Date.now() ? (
                        <date date={reset} style="timer" color="#72deb2" font="caption" />
                    ) : (
                        <text font="caption2" color="#a2b7ac">
                            {reset ? "Awaiting refresh" : "Unknown"}
                        </text>
                    )}
                </hstack>
            )}
            <text font="caption2" color="#a2b7ac">
                {`${data.available_accounts} avail · ${data.authenticated_accounts} auth · ${data.total_accounts} total`}
            </text>
            <text font="caption2" color="#a2b7ac">
                {`Updated ${new Date(a?.updated_at || data.generated_at).toLocaleTimeString()}`}
            </text>
        </vstack>,
    );
} catch {
    $render(
        <vstack padding="14" background="#101916">
            <text color="#edf7f1">{__TITLE__}</text>
            <text color="#ffbb86">Unable to refresh. Reconnect from Widgets.</text>
        </vstack>,
    );
}
