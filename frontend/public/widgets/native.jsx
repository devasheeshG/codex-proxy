// ScriptWidget for Mac/Android. Private credential expires after 30 days.
const endpoint = __ENDPOINT__;
const token = __TOKEN__;
const percent = (value) => (value == null ? "—" : `${(value * 100).toFixed(1)}%`);
function metric(label, value, reset) {
    return (
        <vstack alignment="leading" spacing="3">
            <text frame="max,26" font="caption" color="#98989f">
                {label}
            </text>
            <text font="title" fontWeight="semibold" color="#f5f5f7">
                {value}
            </text>
            {reset === undefined ? (
                <text font="caption" color="#98989f">
                    {" "}
                </text>
            ) : reset && Date.parse(reset) > Date.now() ? (
                <hstack spacing="2">
                    <text font="caption" color="#98989f">
                        Reset
                    </text>
                    <date date={Date.parse(reset)} style="timer" font="caption" color="#98989f" />
                </hstack>
            ) : (
                <text font="caption" color="#98989f">
                    Reset unknown
                </text>
            )}
        </vstack>
    );
}
try {
    const data = JSON.parse(
        await fetch(endpoint, { headers: { Authorization: `Bearer ${token}` } }),
    );
    if (!("reset_credits_available" in data)) throw new Error("Reconnect in Widgets");
    $render(
        <vstack frame="max" padding="10" alignment="leading" spacing="4" background="#1c1c1e">
            <text font="caption" fontWeight="semibold" color="#f5f5f7">
                {__TITLE__}
            </text>
            <hstack spacing="10">
                {metric(
                    "5-hour consumed",
                    percent(data.five_hour_used_pct),
                    data.five_hour_reset_at,
                )}
                <rect frame="1,60" color="#38383a" />
                {metric("Weekly consumed", percent(data.weekly_used_pct), data.weekly_reset_at)}
                <rect frame="1,60" color="#38383a" />
                {metric("Limit resets available", String(data.reset_credits_available))}
            </hstack>
            <hstack spacing="8">
                <text
                    font="caption"
                    color="#98989f"
                >{`${data.available_accounts} avail · ${data.authenticated_accounts} auth · ${data.total_accounts} total`}</text>
            </hstack>
            <hstack spacing="3">
                <text font="caption" color="#98989f">
                    Updated
                </text>
                <date
                    date={Date.parse(data.generated_at)}
                    style="relative"
                    font="caption"
                    color="#98989f"
                />
                <text font="caption" color="#98989f">
                    ago
                </text>
            </hstack>
        </vstack>,
    );
} catch {
    $render(
        <vstack padding="10" background="#1c1c1e">
            <text color="#f5f5f7">{__TITLE__}</text>
            <text color="#ffbb86">Unable to refresh. Reconnect from Widgets.</text>
        </vstack>,
    );
}
