import assert from "node:assert";
import { due, dispatch, posterDue } from "./src/clock.js";
const at = (s) => new Date(s);
const ALL = ["reels.yml", "shorts.yml", "tiktok.yml", "linkedin.yml", "x.yml", "pinterest.yml"];
assert.deepStrictEqual(due(at("2026-12-12T11:45:00Z")), ALL);
assert.deepStrictEqual(due(at("2026-12-12T11:30:00Z")), ALL);
assert.deepStrictEqual(due(at("2026-12-12T11:15:00Z")), ALL);
assert.deepStrictEqual(due(at("2026-12-12T11:16:30Z")), ALL);
assert.deepStrictEqual(due(at("2026-12-12T06:45:00Z")), [...ALL, "dashboard.yml"]);
assert.deepStrictEqual(due(at("2026-12-14T06:00:00Z")), ALL);
let seen;
const status = await dispatch("reels.yml", "T", async (url, init) => { seen = { url, init }; return { status: 204 }; });
assert.strictEqual(status, 204);
assert.strictEqual(seen.url, "https://api.github.com/repos/humiwell/humiwell-reels/actions/workflows/reels.yml/dispatches");
assert.strictEqual(JSON.parse(seen.init.body).ref, "main");
assert.strictEqual(seen.init.headers.Authorization, "Bearer T");
import worker from "./src/clock.js";
const calls = [];
globalThis.fetch = async (url, init) => { calls.push(init.headers.Authorization); return { status: 204 }; };
await worker.scheduled({ scheduledTime: Date.parse("2026-12-13T11:45:00Z") }, { GH_DISPATCH_TOKEN: "\uFEFFgithub_pat_X\r\n" });
assert.deepStrictEqual(calls, Array(ALL.length).fill("Bearer github_pat_X"));
// Sajjad's LinkedIn robot: weekdays only, :00 and :30, 11-14 UTC.
assert.strictEqual(posterDue(at("2026-12-17T12:00:00Z")), true);  // Thu 12:00 UTC
assert.strictEqual(posterDue(at("2026-12-17T11:30:20Z")), true);
assert.strictEqual(posterDue(at("2026-12-17T14:30:00Z")), true);
assert.strictEqual(posterDue(at("2026-12-17T12:15:00Z")), false); // only :00 and :30
assert.strictEqual(posterDue(at("2026-12-17T10:30:00Z")), false);
assert.strictEqual(posterDue(at("2026-12-17T15:00:00Z")), false);
assert.strictEqual(posterDue(at("2026-12-19T12:00:00Z")), false); // Saturday
assert.strictEqual(posterDue(at("2026-12-20T12:00:00Z")), false); // Sunday
const urls = [];
globalThis.fetch = async (url) => { urls.push(url); return { status: 204 }; };
await worker.scheduled({ scheduledTime: Date.parse("2026-12-17T12:00:00Z") }, { GH_DISPATCH_TOKEN: "github_pat_X" });
assert.strictEqual(urls.length, ALL.length + 1);
assert.strictEqual(urls.at(-1), "https://api.github.com/repos/humiwell/linkedin-poster/actions/workflows/robot.yml/dispatches");
console.log("clock tests pass");
