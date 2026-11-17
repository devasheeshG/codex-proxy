// Private read-only credential; regenerate after 30 days. Medium widget only.
const endpoint = __ENDPOINT__;
const token = __TOKEN__;
const widget = new ListWidget();
widget.backgroundColor = new Color("1c1c1e");
widget.setPadding(10, 16, 10, 16);
widget.url = URLScheme.forRunningScript();

function text(stack, value, size, color = "98989f") {
    const item = stack.addText(value);
    item.font = Font.mediumSystemFont(size);
    item.textColor = new Color(color);
    item.lineLimit = 1;
    item.minimumScaleFactor = 0.8;
    return item;
}
function metric(row, label, value, reset, width) {
    const column = row.addStack();
    column.layoutVertically();
    column.size = new Size(width, 0);
    const heading = column.addStack();
    heading.size = new Size(width, 26);
    const labelText = text(heading, label, 11);
    labelText.lineLimit = 2;
    column.addSpacer(3);
    text(column, value, 29, "f5f5f7");
    column.addSpacer(3);
    const line = column.addStack();
    if (reset === undefined) return;
    else if (reset && new Date(reset) > new Date()) {
        text(line, "", 10);
        const timer = line.addDate(new Date(reset));
        timer.applyTimerStyle();
        timer.font = Font.mediumSystemFont(10);
        timer.textColor = new Color("98989f");
    } else text(line, "Unknown", 10);
}
text(widget, __TITLE__, 12, "f5f5f7");
widget.addSpacer(6);
try {
    const request = new Request(endpoint);
    request.headers = { Authorization: `Bearer ${token}` };
    request.timeoutInterval = 15;
    const data = await request.loadJSON();
    if (request.response.statusCode !== 200) throw new Error("Reconnect in Widgets");
    const percent = (value) => (value == null ? "—" : `${(value * 100).toFixed(1)}%`);
    const row = widget.addStack();
    metric(row, "5-hour consumed", percent(data.five_hour_used_pct), data.five_hour_reset_at, 96);
    row.addSpacer(10);
    const dividerOne = row.addStack();
    dividerOne.size = new Size(1, 78);
    dividerOne.backgroundColor = new Color("38383a");
    row.addSpacer(10);
    metric(row, "Weekly consumed", percent(data.weekly_used_pct), data.weekly_reset_at, 96);
    row.addSpacer(10);
    const dividerTwo = row.addStack();
    dividerTwo.size = new Size(1, 78);
    dividerTwo.backgroundColor = new Color("38383a");
    row.addSpacer(10);
    metric(row, "Limit resets\navailable", String(data.reset_credits_available), undefined, 72);
    widget.addSpacer(5);
    const rule = widget.addStack();
    rule.size = new Size(306, 1);
    rule.backgroundColor = new Color("38383a");
    widget.addSpacer(4);
    const footer = widget.addStack();
    text(
        footer,
        `${data.available_accounts} avail · ${data.authenticated_accounts} auth · ${data.total_accounts} total`,
        10,
    );
    widget.addSpacer(2);
    const freshness = widget.addStack();
    text(freshness, "Updated ", 10);
    const age = freshness.addDate(new Date(data.generated_at));
    age.applyRelativeStyle();
    age.font = Font.mediumSystemFont(10);
    age.textColor = new Color("98989f");
    text(freshness, " ago", 10);
} catch {
    text(widget, "Unable to refresh", 12, "ffbb86");
    text(widget, "Reconnect from the Widgets page.", 9);
}
widget.refreshAfterDate = new Date(Date.now() + 5 * 60 * 1000);
Script.setWidget(widget);
if (!config.runsInWidget) await widget.presentMedium();
Script.complete();
