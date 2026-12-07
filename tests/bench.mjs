import fs from "node:fs";
import path from "node:path";
import { performance } from "node:perf_hooks";

process.env.TZ = "UTC";
const src = fs.readFileSync(path.resolve("Screen.js"), "utf8").replace(/^\.pragma library\s*/, "");
const exported = "return {" + [...src.matchAll(/^(?:function|var) (\w+)/gm)].map((m) => m[1]).join(",") + "}";
const T = new Function(src + "\n" + exported)();

const today = "2026-10-20";
const days = [];
for (let i = 0; i < 365; i++) {
  days.push([T.addDays(today, -i), 1800 + ((i * 7919) % 14400)]);
}

function bench(name, fn, iters) {
  for (let i = 0; i < 20; i++) fn();
  const t0 = performance.now();
  let sink = 0;
  for (let i = 0; i < iters; i++) sink += fn();
  const dt = performance.now() - t0;
  console.log(`${name}: ${dt.toFixed(2)} ms total (${((dt * 1000) / iters).toFixed(2)} us/op, sink=${sink})`);
}

bench("heatmap (53 weeks, 365 days)", () => T.heatmap(days, today, 0).columns.length, 300);
bench("yearStats (365-day streak)", () => T.yearStats(days, today).streak, 300);
