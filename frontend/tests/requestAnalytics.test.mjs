import assert from "node:assert/strict";
import test from "node:test";
import {
    groupRequestCountsByTotals,
    groupRequestOutcomes,
    groupRequestUsers,
    OTHERS_ID,
    orderRequestSeries,
    REQUEST_CHART_X_KEY,
    rankedTpsModels,
    requestRateBuckets,
    requestSeriesKey,
    requestChartRow,
    requestTooltipEntries,
} from "../src/lib/requestAnalytics.ts";

test("groups users below five percent and preserves every bucket total", () => {
    const buckets = [
        { large: 90, boundary: 5, smallA: 3, smallB: 2 },
        { large: 90, boundary: 5, smallA: 2, smallB: 3 },
    ];
    const grouped = groupRequestUsers(buckets);
    assert.deepEqual(grouped, [
        { large: 90, boundary: 5, [OTHERS_ID]: 5 },
        { large: 90, boundary: 5, [OTHERS_ID]: 5 },
    ]);
    grouped.forEach((bucket, i) =>
        assert.equal(
            Object.values(bucket).reduce((a, b) => a + b, 0),
            Object.values(buckets[i]).reduce((a, b) => a + b, 0),
        ),
    );
});
test("uses selected-range share, not each bucket's share", () => {
    assert.deepEqual(groupRequestUsers([{ major: 1000 }, { burst: 10 }]), [
        { major: 1000 },
        { [OTHERS_ID]: 10 },
    ]);
});
test("handles empty histories and all-small cohorts", () => {
    assert.deepEqual(groupRequestUsers([{}, {}]), [{}, {}]);
    const many = Object.fromEntries(Array.from({ length: 25 }, (_, i) => ["u" + i, 1]));
    assert.deepEqual(groupRequestUsers([many]), [{ [OTHERS_ID]: 25 }]);
});

test("failure grouping uses finalized request volume and combines counts before computing rates", () => {
    const grouped = groupRequestOutcomes([
        {
            major: { failed: 1, total: 93 },
            smallA: { failed: 1, total: 1 },
            boundary: { failed: 0, total: 5 },
        },
        {
            major: { failed: 0, total: 92 },
            smallA: { failed: 1, total: 1 },
            smallB: { failed: 0, total: 3 },
            boundary: { failed: 0, total: 5 },
        },
        {},
    ]);
    assert.deepEqual(grouped, [
        {
            major: { failed: 1, total: 93 },
            boundary: { failed: 0, total: 5 },
            [OTHERS_ID]: { failed: 1, total: 1 },
        },
        {
            major: { failed: 0, total: 92 },
            boundary: { failed: 0, total: 5 },
            [OTHERS_ID]: { failed: 1, total: 4 },
        },
        {},
    ]);
});

test("fallback grouping uses the same finalized request volume as failures", () => {
    assert.deepEqual(
        groupRequestCountsByTotals(
            [
                { major: 5, small: 1 },
                { major: 2, small: 1 },
            ],
            [
                { major: { failed: 0, total: 90 }, small: { failed: 1, total: 1 } },
                { major: { failed: 0, total: 90 }, small: { failed: 0, total: 1 } },
            ],
        ),
        [
            { major: 5, [OTHERS_ID]: 1 },
            { major: 2, [OTHERS_ID]: 1 },
        ],
    );
});

const definitions = (ids, view = "users") =>
    ids.map((id) => ({ id, key: requestSeriesKey(view, id), label: id, color: id + "-color" }));

test("fallback rates plot zero for finalized requests and leave gaps for empty buckets", () => {
    const outcomes = groupRequestOutcomes([
        { major: { failed: 0, total: 90 }, minor: { failed: 0, total: 1 } },
        { major: { failed: 0, total: 10 } },
        {},
    ]);
    assert.deepEqual(requestRateBuckets([{}, {}, {}], outcomes), [
        { major: 0, [OTHERS_ID]: 0 },
        { major: 0 },
        {},
    ]);
    const rates = requestRateBuckets([{}, { major: 2 }, { major: 1 }], outcomes);
    assert.deepEqual(rates, [{ major: 0, [OTHERS_ID]: 0 }, { major: 0.2 }, {}]);
    const series = definitions(["major"], "fallbacks");
    const row = requestChartRow("2026-11-01T08:00:00Z", rates[0], series, null);
    assert.equal(requestTooltipEntries(row, series, new Set(), "fallbacks")[0].value, 0);
});

test("series keep the same data key when user rankings change", () => {
    const before = definitions(["devasheesh", "osama", "sanket"]);
    const after = definitions(["sanket", "devasheesh", "osama"]);
    for (const item of before)
        assert.equal(after.find((other) => other.id === item.id).key, item.key);
    const row = requestChartRow("2026-11-01T08:00:00Z", { devasheesh: 174 }, after, 0);
    assert.equal(row[before[0].key], 174);
    assert.deepEqual(
        requestTooltipEntries(row, after, new Set(), "users").map(({ id, value }) => [id, value]),
        [
            ["sanket", 0],
            ["devasheesh", 174],
            ["osama", 0],
        ],
    );
});
test("hour labels repeat across days but plotted bucket identities do not", () => {
    const series = definitions(["osama"]);
    const first = requestChartRow("2026-11-01T08:00:00Z", { osama: 0 }, series, 0);
    const second = requestChartRow("2026-11-02T08:00:00Z", { osama: 44 }, series, 0);
    assert.notEqual(first[REQUEST_CHART_X_KEY], second[REQUEST_CHART_X_KEY]);
    assert.equal(requestTooltipEntries(first, series, new Set(), "users")[0].value, 0);
    assert.equal(requestTooltipEntries(second, series, new Set(), "users")[0].value, 44);
});
test("model dots are not object paths; missing TPS stays absent and hidden series stay hidden", () => {
    const series = definitions(["gpt-6.1-sol", "gpt-6-luna"], "tps");
    assert.ok(!series[0].key.includes("."));
    assert.notEqual(requestSeriesKey("users", "same"), requestSeriesKey("models", "same"));
    const row = requestChartRow("2026-11-01T08:00:00Z", { "gpt-6.1-sol": 25.5 }, series, null);
    assert.equal(row[series[1].key], null);
    assert.equal(requestTooltipEntries(row, series, new Set(), "tps").length, 1);
    assert.deepEqual(requestTooltipEntries(row, series, new Set(["tps:gpt-6.1-sol"]), "tps"), []);
});

test("Others stays last even when it has the highest user total", () => {
    const totals = new Map([
        [OTHERS_ID, 50],
        ["alex", 2],
        ["sam", 8],
        ["jules", 2],
    ]);
    assert.deepEqual(orderRequestSeries(totals, true), ["sam", "alex", "jules", OTHERS_ID]);
    assert.deepEqual(
        orderRequestSeries(
            new Map([
                ["zebra", 10],
                ["alpha", 2],
            ]),
            false,
        ),
        ["alpha", "zebra"],
    );
});

test("TPS model options default to the most requested measured model across the range", () => {
    const points = [
        {
            requests_by_model: { alpha: 40, zeta: 30, unmeasured: 200 },
            model_tps_by_user: { alpha: { one: 80 }, zeta: { one: 10 } },
        },
        {
            requests_by_model: { zeta: 20 },
            model_tps_by_user: { zeta: { two: 20 }, beta: { two: 30 } },
        },
    ];
    assert.deepEqual(rankedTpsModels(points), ["zeta", "alpha", "beta"]);
    assert.deepEqual(rankedTpsModels([{ requests_by_model: { alpha: 10 } }]), []);
});
