const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");

const code = fs.readFileSync(path.join(__dirname, "../Model.js"), "utf8");
const ctx = {};
vm.createContext(ctx);
vm.runInContext(code, ctx);

const { formatBytes, formatSpeed, formatDate, pushHistorySample, pushHistoryWindow, historyValues, dateIconGlyph, appIconGlyph } = ctx;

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

// pushHistorySample tests
assert.deepStrictEqual(Array.from(pushHistorySample(null, 100, 24)), [100]);
assert.deepStrictEqual(Array.from(pushHistorySample([], -5, 24)), [0]);
assert.deepStrictEqual(Array.from(pushHistorySample([], NaN, 24)), [0]);
{
  const h0 = [10, 20];
  const h1 = pushHistorySample(h0, 30, 3);
  assert.deepStrictEqual(h0, [10, 20], "pushHistorySample must not mutate input");
  assert.deepStrictEqual(Array.from(h1), [10, 20, 30]);
  const h2 = pushHistorySample(h1, 40, 3);
  assert.deepStrictEqual(Array.from(h2), [20, 30, 40]);
}

// pushHistoryWindow & historyValues tests (30s rolling window clearing older records)
{
  const w0 = pushHistoryWindow(null, 500, 10000, 30000, 20);
  const w1 = pushHistoryWindow(w0, 1200, 25000, 30000, 20);
  assert.deepStrictEqual(Array.from(historyValues(w1)), [500, 1200]);
  // Advance past 30s (t=41000 -> cutoff=11000 drops the 10000 sample)
  const w2 = pushHistoryWindow(w1, 0, 41000, 30000, 20);
  assert.deepStrictEqual(Array.from(historyValues(w2)), [1200, 0]);
  // Advance another 30s (t=72000 -> cutoff=42000 drops all previous spikes)
  const w3 = pushHistoryWindow(w2, -50, 72000, 30000, 20);
  assert.deepStrictEqual(Array.from(historyValues(w3)), [0]);
}

// dateIconGlyph test
assert.strictEqual(dateIconGlyph(), "󰃭");

// appIconGlyph tests
assert.strictEqual(appIconGlyph("uget-gtk"), "󰇚");
assert.strictEqual(appIconGlyph("antigravity"), "󰝨");
assert.strictEqual(appIconGlyph("codex"), "󰚩");
assert.strictEqual(appIconGlyph("copilot-runtime"), "󰚩");
assert.strictEqual(appIconGlyph("zen-bin"), "󰖟");
assert.strictEqual(appIconGlyph("firefox"), "󰈹");
assert.strictEqual(appIconGlyph("google-chrome"), "󰊯");
assert.strictEqual(appIconGlyph("code"), "󰨞");
assert.strictEqual(appIconGlyph("code-oss"), "󰨞");
assert.strictEqual(appIconGlyph("pacman"), "󰮮");
assert.strictEqual(appIconGlyph("git-remote-http"), "󰊤");
assert.strictEqual(appIconGlyph("curl"), "󰌹");
assert.strictEqual(appIconGlyph("rclone"), "󰅦");
assert.strictEqual(appIconGlyph("ssh"), "󰣀");
assert.strictEqual(appIconGlyph("dockerd"), "󰡨");
assert.strictEqual(appIconGlyph("python3.12"), "󰌠");
assert.strictEqual(appIconGlyph("node"), "󰎙");
assert.strictEqual(appIconGlyph("NetworkManager"), "󰖂");
assert.strictEqual(appIconGlyph("unknown-proc-xyz"), "󰆧");
assert.strictEqual(appIconGlyph(""), "󰆧");
assert.strictEqual(appIconGlyph(null), "󰆧");
assert.strictEqual(appIconGlyph("  CURL  "), appIconGlyph("curl"));

console.log("All Model.js tests passed successfully.");
