// Private read-only credential; replace this script after 30 days.
const endpoint = __ENDPOINT__;
const token = __TOKEN__;
const widget = new ListWidget();
widget.backgroundColor = new Color("101916");
widget.setPadding(14, 16, 14, 16);

function text(stack, value, size, color = "a2b7ac") {
    const item = stack.addText(value);
    item.font = Font.mediumSystemFont(size);
    item.textColor = new Color(color);
    return item;
}

function metric(stack, label, value, color) {
    text(stack, label, 9);
    stack.addSpacer(3);
    text(stack, value == null ? "—" : `${Math.round(value * 100)}%`, 27, "edf7f1");
    const bar = new DrawContext();
    bar.size = new Size(120, 4);
    bar.opaque = false;
    bar.setFillColor(new Color("293c33"));
    bar.fillRect(new Rect(0, 0, 120, 4));
    bar.setFillColor(new Color(color));
    bar.fillRect(new Rect(0, 0, 120 * Math.max(0, Math.min(1, value ?? 0)), 4));
    stack.addSpacer(4);
    stack.addImage(bar.getImage()).imageSize = new Size(120, 4);
}

text(widget, __TITLE__, 11, "edf7f1");
widget.addSpacer(8);
try {
    const request = new Request(endpoint);
    request.headers = { Authorization: `Bearer ${token}` };
    request.timeoutInterval = 15;
    const data = await request.loadJSON();
    if (request.response.statusCode !== 200) throw new Error("Refresh script in Widgets");
    const account = data.account;
    if (account) {
        const row = widget.addStack();
        const session = row.addStack();
        session.layoutVertically();
        metric(session, "5-HOUR USED", account.five_hour_used_pct, "72deb2");
        row.addSpacer(12);
        const weekly = row.addStack();
        weekly.layoutVertically();
        metric(weekly, "WEEKLY USED", account.weekly_used_pct, "a8b8ff");
        widget.addSpacer(8);
        const reset = widget.addStack();
        text(reset, "Reset  ", 10);
        const date = new Date(account.five_hour_reset_at);
        if (account.five_hour_reset_at && date > new Date()) {
            const timer = reset.addDate(date);
            timer.applyTimerStyle();
            timer.font = Font.mediumSystemFont(11);
            timer.textColor = new Color("72deb2");
        } else text(reset, account.five_hour_reset_at ? "Awaiting refresh" : "Unknown", 10);
    } else {
        text(widget, "No accounts in pool", 12);
    }
    widget.addSpacer(6);
    text(
        widget,
        `${data.available_accounts} avail · ${data.authenticated_accounts} auth · ${data.total_accounts} total`,
        9,
    );
    text(widget, `Updated ${new Date(data.generated_at).toLocaleTimeString()}`, 8);
} catch {
    text(widget, "Unable to refresh", 12, "ffbb86");
    text(widget, "Open the Widgets page to reconnect.", 9);
}
widget.refreshAfterDate = new Date(Date.now() + 15 * 60 * 1000);
Script.setWidget(widget);
if (!config.runsInWidget) await widget.presentMedium();
Script.complete();
