import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

process.env.TZ = "UTC";
const src = fs.readFileSync(path.resolve("Screen.js"), "utf8").replace(/^\.pragma library\s*/, "");
const exported = "return {" + [...src.matchAll(/^(?:function|var) (\w+)/gm)].map((m) => m[1]).join(",") + "}";
const T = new Function(src + "\n" + exported)();

function rng(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// Reference Date-based oracle for heatmap & yearStats
function oracleHeatmap(days, today, goalSeconds, weeks = 53) {
  const t = T.parseDay(today);
  if (!t) return { columns: [], months: [], thresholds: [] };
  const byDay = Object.create(null);
  const values = [];
  for (const d of days || []) { byDay[d[0]] = d[1]; values.push(d[1]); }
  const th = T.heatThresholds(values, goalSeconds || 0);
  const offset = (t.getDay() + 6) % 7;
  const start = T.addDays(today, -offset - (weeks - 1) * 7);
  const columns = [], months = [];
  let lastMonth = -1;
  for (let c = 0; c < weeks; c++) {
    const col = [];
    for (let r = 0; r < 7; r++) {
      const day = T.addDays(start, c * 7 + r);
      const future = day > today;
      const secs = future ? 0 : T.whole(byDay[day]);
      col.push({ day, seconds: secs, level: future ? -1 : T.heatLevel(secs, th), today: day === today });
    }
    const first = T.parseDay(col[0].day);
    if (first.getMonth() !== lastMonth) {
      if (c > 0 || first.getDate() <= 7) months.push({ column: c, label: T.MONTHS[first.getMonth()] });
      lastMonth = first.getMonth();
    }
    columns.push(col);
  }
  return { columns, months, thresholds: th };
}

test("parseDay & addDays reject impossible calendar dates and handle leap years", () => {
  for (const bad of ["2026-02-29", "2026-02-31", "2026-04-31", "2026-00-10", "2026-13-01", "2026-01-00", "2100-02-29"]) {
    assert.equal(T.parseDay(bad), null, `expected null for ${bad}`);
    assert.equal(T.addDays(bad, 1), "", `expected empty for ${bad}`);
    assert.equal(T.cleanReport({ ev: "report", today: bad }).ok, false);
  }
  for (const good of ["2024-02-29", "2000-02-29", "2026-12-31", "2026-01-01"]) {
    assert.ok(T.parseDay(good) instanceof Date, `expected Date for ${good}`);
    assert.equal(T.addDays(T.addDays(good, 40), -40), good);
  }
});

test("heatmap & yearStats match Date oracle across 100 random years/goals (incl. leap years)", () => {
  const rand = rng(2026);
  const anchors = ["2024-02-29", "2024-03-01", "2025-01-01", "2026-10-20", "2026-12-31", "2028-03-05"];
  for (let i = 0; i < 100; i++) {
    const base = anchors[i % anchors.length];
    const today = T.addDays(base, Math.floor((rand() - 0.5) * 400));
    const n = Math.floor(rand() * 120);
    const days = [];
    for (let k = 0; k < n; k++) {
      days.push([T.addDays(today, -Math.floor(rand() * 380)), Math.floor(rand() * 20000)]);
    }
    const goal = rand() < 0.5 ? 0 : Math.floor(rand() * 28800);
    assert.deepEqual(T.heatmap(days, today, goal), oracleHeatmap(days, today, goal));

    // Verify yearStats streak against step-by-step addDays
    const stats = T.yearStats(days, today);
    const byDay = Object.create(null);
    for (const d of days) byDay[d[0]] = d[1];
    let at = T.whole(byDay[today]) >= 60 ? today : T.addDays(today, -1);
    let expStreak = 0;
    while (T.whole(byDay[at]) >= 60 && expStreak < 400) { expStreak++; at = T.addDays(at, -1); }
    assert.equal(stats.streak, expStreak);
  }
});

test("plain, noticeText, duration, and backoff safety invariants", () => {
  const rand = rng(7);
  const chars = "abcXYZ0123<>&-\n \t\u0007\u200B\u202E\u061C\uFEFF";
  for (let i = 0; i < 200; i++) {
    let s = "";
    const len = Math.floor(rand() * 80);
    for (let j = 0; j < len; j++) s += chars[Math.floor(rand() * chars.length)];
    const p = T.plain(s, 30);
    assert.ok(p.length <= 30);
    assert.ok(!/[<>&\n\x00-\x1f\u200B\u202E\u061C\uFEFF]/.test(p));
    const n = T.noticeText(s, 30);
    assert.ok(!/^[\s-]/.test(n));
  }
  // Commit d13bf29: compact long durations >= 100h never include minutes
  for (let h = 100; h <= 2000; h += 37) {
    const out = T.duration(h * 3600 + 45 * 60);
    assert.match(out, /^\d+h$/);
  }
  for (const prev of [0, -100, 500, 1000, 30000, 60000, 999999]) {
    for (const ran of [0, 59999, 60000, 120000]) {
      const b = T.backoff(prev, ran);
      assert.ok(b >= 1000 && b <= 60000);
      if (ran >= 60000) assert.equal(b, 1000);
    }
  }
});
