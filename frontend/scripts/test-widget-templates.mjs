import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const root = fileURLToPath(new URL("../public/widgets", import.meta.url));
const endpoint = "https://example.com/api/v1/widgets/summary";
const modes = ["normal", "empty", "unknown", "expired", "offline", "reset-due"];

function source(file) {
    return fs
        .readFileSync(path.join(root, file), "utf8")
        .replaceAll("__ENDPOINT__", JSON.stringify(endpoint))
        .replaceAll("__TOKEN__", JSON.stringify("private-test-token"))
        .replaceAll("__TITLE__", JSON.stringify("Proxy"));
}
function data(mode) {
    return {
        generated_at: new Date().toISOString(),
        available_accounts: 8,
        authenticated_accounts: 24,
        total_accounts: 26,
        account:
            mode === "empty"
                ? null
                : {
                      five_hour_used_pct: mode === "unknown" ? null : 0.42,
                      weekly_used_pct: mode === "unknown" ? null : 0.68,
                      five_hour_reset_at: new Date(
                          Date.now() + (mode === "reset-due" ? -1000 : 60000),
                      ).toISOString(),
                  },
    };
}
async function testIphone(mode) {
    const values = [];
    let rendered = false;
    class Stack {
        addText(value) {
            values.push(value);
            return {};
        }
        addStack() {
            return new Stack();
        }
        addDate() {
            return { applyTimerStyle() {} };
        }
        addSpacer() {}
        setPadding() {}
        layoutVertically() {}
        addImage() {
            return {};
        }
    }
    class Request {
        constructor(url) {
            assert.equal(url, endpoint);
            this.response = { statusCode: mode === "expired" ? 401 : 200 };
        }
        async loadJSON() {
            assert.equal(this.headers.Authorization, "Bearer private-test-token");
            if (mode === "offline") throw new Error("Offline");
            return mode === "expired" ? { detail: "Expired" } : data(mode);
        }
    }
    class Draw {
        setFillColor() {}
        fillRect() {}
        getImage() {}
    }
    const script = source("iphone.js");
    assert(!script.includes("widgetParameter"));
    await new AsyncFunction(
        "ListWidget",
        "Color",
        "Font",
        "Request",
        "DrawContext",
        "Size",
        "Rect",
        "Script",
        "config",
        script,
    )(
        Stack,
        class {},
        { mediumSystemFont() {} },
        Request,
        Draw,
        class {},
        class {},
        {
            setWidget() {
                rendered = true;
            },
            complete() {},
        },
        { runsInWidget: true, widgetFamily: "medium" },
    );
    assert(rendered);
    if (["expired", "offline"].includes(mode)) assert(values.includes("Unable to refresh"));
    else {
        assert(values.includes("8 avail · 24 auth · 26 total"));
        if (mode === "empty") assert(values.includes("No accounts in pool"));
        if (mode === "normal") assert(values.includes("42%") && values.includes("68%"));
        if (mode === "unknown") assert(values.includes("—"));
        if (mode === "reset-due") assert(values.includes("Awaiting refresh"));
    }
}
async function testNative(mode) {
    let tree;
    const script = ts.transpileModule(source("native.jsx"), {
        compilerOptions: {
            jsx: ts.JsxEmit.React,
            jsxFactory: "element",
            target: ts.ScriptTarget.ES2022,
            module: ts.ModuleKind.ESNext,
        },
        fileName: "main.jsx",
    }).outputText;
    await new AsyncFunction("fetch", "$render", "element", script)(
        async (url, options) => {
            assert.equal(url, endpoint);
            assert.equal(options.headers.Authorization, "Bearer private-test-token");
            if (mode === "offline") throw new Error("Offline");
            return JSON.stringify(mode === "expired" ? { detail: "Expired" } : data(mode));
        },
        (value) => {
            tree = value;
        },
        (tag, props, ...children) => ({ tag, props, children }),
    );
    const output = JSON.stringify(tree);
    assert(tree);
    if (["expired", "offline"].includes(mode)) assert(output.includes("Unable to refresh"));
    else {
        assert(output.includes("8 avail · 24 auth · 26 total"));
        if (mode === "normal") assert(output.includes('"tag":"date"'));
        if (mode === "empty") assert(output.includes("No accounts in pool"));
        if (mode === "unknown") assert(output.includes("—"));
        if (mode === "reset-due") assert(output.includes("Awaiting refresh"));
    }
}
(async () => {
    for (const mode of modes) {
        await testIphone(mode);
        await testNative(mode);
    }
    console.log(
        "Widget templates: 12 execution checks passed (iPhone and Mac/Android runtime contracts).",
    );
})().catch((error) => {
    console.error(error);
    process.exitCode = 1;
});
