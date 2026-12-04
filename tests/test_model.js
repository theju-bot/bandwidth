const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");

const code = fs.readFileSync(path.join(__dirname, "../Model.js"), "utf8");
const ctx = {};
vm.createContext(ctx);
vm.runInContext(code, ctx);

const { formatBytes, formatSpeed, formatDate } = ctx;

// formatBytes tests
assert.strictEqual(formatBytes(0), "0 B");
assert.strictEqual(formatBytes(-10), "0 B");
assert.strictEqual(formatBytes(-0.5), "0 B");
assert.strictEqual(formatBytes(NaN), "0 B");
assert.strictEqual(formatBytes(undefined), "0 B");
assert.strictEqual(formatBytes(null), "0 B");
assert.strictEqual(formatBytes("abc"), "0 B");
assert.strictEqual(formatBytes(Infinity), "0 B");
assert.strictEqual(formatBytes(-Infinity), "0 B");
assert.strictEqual(formatBytes(500), "500 B");
assert.strictEqual(formatBytes(1024), "1.0 KB");
assert.strictEqual(formatBytes(1536), "1.5 KB");
assert.strictEqual(formatBytes(10240), "10 KB");
assert.strictEqual(formatBytes(10240, 1), "10.0 KB");
assert.strictEqual(formatBytes(1048576), "1.0 MB");
assert.strictEqual(formatBytes(1073741824), "1.0 GB");
assert.strictEqual(formatBytes(1073741824 * 2.5, 2), "2.50 GB");
assert.strictEqual(formatBytes(1073741824 * 15.25, 1), "15.3 GB");
assert.strictEqual(formatBytes(1073741824 * 2.5, 0), "3 GB");
assert.strictEqual(formatBytes(1073741824 * 2.5, -1), "2.5 GB");
assert.strictEqual(formatBytes(1073741824 * 2.5, NaN), "2.5 GB");

// formatSpeed tests
assert.strictEqual(formatSpeed(0), "0 B/s");
assert.strictEqual(formatSpeed(-100), "0 B/s");
assert.strictEqual(formatSpeed(NaN), "0 B/s");
assert.strictEqual(formatSpeed(undefined), "0 B/s");
assert.strictEqual(formatSpeed(null), "0 B/s");
assert.strictEqual(formatSpeed("bad"), "0 B/s");
assert.strictEqual(formatSpeed(Infinity), "0 B/s");
assert.strictEqual(formatSpeed(-Infinity), "0 B/s");
assert.strictEqual(formatSpeed(500), "500 B/s");
assert.strictEqual(formatSpeed(1024), "1.0 KB/s");
assert.strictEqual(formatSpeed(1536), "1.5 KB/s");
assert.strictEqual(formatSpeed(10240), "10 KB/s");
assert.strictEqual(formatSpeed(1048576), "1.0 MB/s");
assert.strictEqual(formatSpeed(1073741824), "1.0 GB/s");

// formatDate tests
assert.strictEqual(formatDate("2026-11-15", true), "Today");
assert.strictEqual(formatDate("", true), "Today");
assert.strictEqual(formatDate("2026-11-14", false), "Nov 14");
assert.strictEqual(formatDate("2026-01-01", false), "Jan 1");
assert.strictEqual(formatDate("2026-12-31", false), "Dec 31");
assert.strictEqual(formatDate("", false), "");
assert.strictEqual(formatDate(null, false), "");
assert.strictEqual(formatDate(undefined, false), "");
assert.strictEqual(formatDate("2026-01-foo", false), "2026-01-foo");
assert.strictEqual(formatDate("2026-01-NaN", false), "2026-01-NaN");
assert.strictEqual(formatDate("2026-01-00", false), "2026-01-00");
assert.strictEqual(formatDate("2026-01-32", false), "2026-01-32");
assert.strictEqual(formatDate("2026-00-10", false), "2026-00-10");
assert.strictEqual(formatDate("2026-13-01", false), "2026-13-01");
assert.strictEqual(formatDate("not-a-date", false), "not-a-date");
assert.strictEqual(formatDate("2026-01", false), "2026-01");
assert.strictEqual(formatDate("2026-01-15-extra", false), "2026-01-15-extra");

console.log("All Model.js tests passed successfully.");
