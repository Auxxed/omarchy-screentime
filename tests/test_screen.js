// Tests for Screen.js. Run: node tests/test_screen.js
const fs = require("fs")
const path = require("path")
const assert = require("assert")

process.env.TZ = "UTC"
const src = fs.readFileSync(path.join(__dirname, "..", "Screen.js"), "utf8").replace(/^\.pragma library\s*/, "")
const exported = "return {" + [...src.matchAll(/^(?:function|var) (\w+)/gm)].map(m => m[1]).join(",") + "}"
const T = new Function(src + "\n" + exported)()

let passed = 0
function test(name, fn) {
  try {
    fn()
    passed++
  } catch (e) {
    console.error("FAIL " + name)
    throw e
  }
}

function live(over) {
  return T.cleanLive(Object.assign({
    ev: "live", day: "2026-10-20", today: 15120, top: [["Claude Code", "Code", 7260], ["Brave", "Web", 3000], ["Discord", "Chat", 900]],
    app: "Claude Code", category: "Code", kind: "terminal", counting: true, reason: "", keepAwake: false, cls: "foot", pid: 4242
  }, over || {}))
}

function report(over) {
  return T.cleanReport(Object.assign({
    ev: "report", today: "2026-10-20",
    day: { total: 7200, hours: [0, 0, 0, 0, 0, 0, 0, 0, 0, 3600, 2400, 1200], apps: [["Claude Code", "Code", 5000], ["Brave", "Web", 2200]] },
    week: { days: [], apps: [] }, avg7: 6000, avgDays: 5, year: { first: "2025-10-15", days: [], apps: [] }, firstDay: "2026-01-01"
  }, over || {}))
}

// ------------------------------------------------------------------- text

test("plain strips markup, controls and bidi marks", () => {
  assert.strictEqual(T.plain("<img src=x>&amp;"), "img src=xamp;")
  assert.strictEqual(T.plain("a\u202Eb\u0007c\u200Bd\u061Ce\uFEFFf"), "abcdef")
  assert.strictEqual(T.plain("x".repeat(500), 10).length, 10)
  assert.strictEqual(T.plain(null), "")
  assert.strictEqual(T.plain("a\nb"), "a b")
  assert.strictEqual(T.plain("a\nb", 10, true), "a\nb")
  // Letters next to the stripped ranges survive (a broken \u{...} range would eat them).
  assert.strictEqual(T.plain("Zed ABC xyz 0123"), "Zed ABC xyz 0123")
})

test("noticeText can never read as an option", () => {
  assert.strictEqual(T.noticeText("--exec rm"), "exec rm")
  assert.strictEqual(T.noticeText("  -g x"), "g x")
  assert.strictEqual(T.noticeText("Over <b>"), "Over b")
})

test("durations read like 4h 12m", () => {
  assert.strictEqual(T.duration(0), "0m")
  assert.strictEqual(T.duration(30), "<1m")
  assert.strictEqual(T.duration(30, true), "30s")
  assert.strictEqual(T.duration(59 * 60 + 59), "59m")
  assert.strictEqual(T.duration(3600), "1h")
  assert.strictEqual(T.duration(15120), "4h 12m")
  assert.strictEqual(T.duration(-5), "0m")
  assert.strictEqual(T.duration(NaN), "0m")
  assert.strictEqual(T.barDuration(30), "0m")
  assert.strictEqual(T.barDuration(25 * 3600), "25h")
  assert.strictEqual(T.duration(1419 * 3600 + 44 * 60), "1420h")
})

test("days and labels", () => {
  assert.strictEqual(T.addDays("2026-10-20", -6), "2026-10-14")
  assert.strictEqual(T.addDays("2024-03-01", -1), "2024-02-29")
  assert.strictEqual(T.addDays("2026-12-31", 1), "2027-01-01")
  assert.strictEqual(T.addDays("nope", 1), "")
  assert.strictEqual(T.weekday("2026-10-20"), "Tue")
  assert.strictEqual(T.dayLabel("2026-10-20"), "Tue 20 Oct")
  assert.strictEqual(T.hourLabel(9), "09:00")
})

// --------------------------------------------------------------- messages

test("cleanLive keeps only known, bounded fields", () => {
  const l = T.cleanLive({ ev: "live", day: "../../x", today: -5, top: [["<b>x</b>", "Evil", 1e99], "junk", ["", "Code", 5]],
                          app: "\u202Eapp", reason: "hacked", pid: "12", kind: "<x>" })
  assert.strictEqual(l.ok, true)
  assert.strictEqual(l.day, "")
  assert.strictEqual(l.today, 0)
  assert.deepStrictEqual(l.top, [{ name: "bx/b", category: "Other", seconds: 1e9 }])
  assert.strictEqual(l.app, "app")
  assert.strictEqual(l.reason, "nothing")
  assert.strictEqual(l.pid, 0)
  assert.strictEqual(l.kind, "")
  assert.strictEqual(T.cleanLive(null).ok, false)
  assert.strictEqual(T.cleanLive({ ev: "report" }).ok, false)
})

test("cleanReport bounds the lists and checks every day key", () => {
  const big = []
  for (let i = 0; i < 500; i++) big.push(["2026-01-01", 5])
  const r = T.cleanReport({ ev: "report", today: "2026-10-20", day: { total: 5, hours: [1, 2], apps: [] },
    week: { days: [{ day: "2026-10-20", total: 5, categories: { Code: 5, Evil: 9 } }, { day: "bad" }], apps: [] },
    year: { days: big.concat([["x", 1]]), apps: [] }, app: { name: "Foot", days: [["2026-10-20", 60]], hours: null } })
  assert.strictEqual(r.ok, true)
  assert.strictEqual(r.day.hours.length, 24)
  assert.strictEqual(r.day.hours[1], 2)
  assert.deepStrictEqual(r.week.days, [{ day: "2026-10-20", total: 5, categories: { Code: 5 } }])
  assert.strictEqual(r.year.days.length, 400)
  assert.strictEqual(r.app.name, "Foot")
  assert.deepStrictEqual(r.app.days, [{ day: "2026-10-20", total: 60 }])
  assert.strictEqual(T.cleanReport({ ev: "report", today: "x" }).ok, false)
  assert.strictEqual(T.cleanReport({ ev: "report", today: "2026-10-20" }).app, null)
})

// ----------------------------------------------------------------- colour

test("the palette starts at the accent and stays valid", () => {
  const p = T.palette("#7aa2f7", 7)
  assert.strictEqual(p.length, 7)
  p.forEach(c => assert.match(c, /^#[0-9a-f]{6}$/))
  assert.strictEqual(new Set(p).size, 7)
  const a = T.rgbToHsl(T.hexToRgb("#7aa2f7"))
  const first = T.rgbToHsl(T.hexToRgb(p[0]))
  assert.ok(Math.abs(first.h - a.h) < 0.01)
  // Qt's #AARRGGBB form reads the same.
  assert.deepStrictEqual(T.palette("#ff7aa2f7", 3), T.palette("#7aa2f7", 3))
  // A grey accent steps in lightness and stays grey.
  const grey = T.palette("#cacccc", 4)
  assert.strictEqual(new Set(grey).size, 4)
  grey.forEach(c => assert.ok(T.rgbToHsl(T.hexToRgb(c)).s < 0.12, c))
  const cats = T.CATEGORIES.map(c => T.categoryColor("#7aa2f7", c))
  assert.strictEqual(new Set(cats).size, 6)
  const hues = cats.map(c => T.rgbToHsl(T.hexToRgb(c)).h)
  for (let i = 1; i < 6; i++) {
    const gap = ((hues[i] - hues[i - 1]) + 1) % 1
    assert.ok(Math.abs(gap - 1 / 6) < 0.02, "hue gap " + gap)
  }
  assert.ok(Math.abs(hues[0] - a.h) < 0.01)
  assert.strictEqual(T.categoryColor("#7aa2f7", "bogus"), T.categoryColor("#7aa2f7", "Other"))
  assert.strictEqual(T.categoryColor("#cacccc", "Code"), grey[1])
})

// ------------------------------------------------------------------ donut

test("donut: top six plus the rest, angles add up", () => {
  const apps = []
  for (let i = 0; i < 9; i++) apps.push({ name: "App " + i, seconds: (9 - i) * 600 })
  const segs = T.donutSegments(apps, T.palette("#7aa2f7", 6), 6, 4)
  assert.strictEqual(segs.length, 7)
  assert.strictEqual(segs[6].other, true)
  assert.strictEqual(segs[6].name, "3 more")
  assert.strictEqual(segs[6].seconds, (3 + 2 + 1) * 600)
  const total = segs.reduce((s, x) => s + x.fraction, 0)
  assert.ok(Math.abs(total - 1) < 1e-9)
  const swept = segs.reduce((s, x) => s + x.sweep + 4, 0)
  assert.ok(Math.abs(swept - 360) < 1e-6, swept)
  assert.strictEqual(segs[0].start, 2)
  assert.ok(segs[1].start > segs[0].start + segs[0].sweep)
})

test("donut: one app is a full ring, nothing is nothing", () => {
  const one = T.donutSegments([{ name: "Foot", seconds: 60 }], ["#123456"], 6)
  assert.strictEqual(one.length, 1)
  assert.strictEqual(one[0].sweep, 360)
  assert.deepStrictEqual(T.donutSegments([], [], 6), [])
  assert.deepStrictEqual(T.donutSegments([{ name: "x", seconds: 0 }], [], 6), [])
  // A sliver still shows.
  const tiny = T.donutSegments([{ name: "a", seconds: 100000 }, { name: "b", seconds: 1 }], [], 6)
  assert.ok(tiny[1].sweep >= 0.6)
})

// ------------------------------------------------------------------- week

test("week bars scale to the tallest day and stack categories in order", () => {
  const days = [
    { day: "2026-10-19", total: 7200, categories: { Web: 3600, Code: 3600 } },
    { day: "2026-10-20", total: 3600, categories: { Games: 3600 } }
  ]
  const bars = T.weekBars(days, "2026-10-20")
  assert.strictEqual(bars[0].fraction, 1)
  assert.strictEqual(bars[1].fraction, 0.5)
  assert.strictEqual(bars[1].today, true)
  assert.strictEqual(bars[0].label, "Mon")
  assert.deepStrictEqual(bars[0].stack.map(s => s.category), ["Code", "Web"])
  assert.strictEqual(bars[0].stack[0].fraction, 0.5)
  assert.deepStrictEqual(T.weekBars([{ day: "2026-10-20", total: 0, categories: {} }], "2026-10-20")[0].fraction, 0)
})

test("hours, busiest hour, app rows and category totals", () => {
  const h = T.hourBars([0, 0, 10, 40], 3)
  assert.strictEqual(h.length, 24)
  assert.strictEqual(h[3].fraction, 1)
  assert.strictEqual(h[2].fraction, 0.25)
  assert.strictEqual(h[3].now, true)
  assert.strictEqual(T.busiestHour([0, 5, 9, 9]), 2)
  assert.strictEqual(T.busiestHour([]), -1)
  const rows = T.appRows([{ name: "a", category: "Code", seconds: 100 }, { name: "b", category: "Web", seconds: 25 }], 8)
  assert.deepStrictEqual(rows.map(r => r.fraction), [1, 0.25])
  const cats = T.categoryTotals([{ name: "a", category: "Code", seconds: 100 }, { name: "b", category: "Web", seconds: 25 },
                                 { name: "c", category: "Code", seconds: 75 }])
  assert.deepStrictEqual(cats.map(c => [c.category, c.seconds]), [["Code", 175], ["Web", 25]])
  assert.strictEqual(cats[0].fraction, 0.875)
})

// ---------------------------------------------------------------- heatmap

test("heat levels follow your own quartiles without a goal", () => {
  const th = T.heatThresholds([100, 200, 300, 400, 0], 0)
  assert.deepStrictEqual(th, [1, 200, 300, 400])
  assert.strictEqual(T.heatLevel(0, th), 0)
  assert.strictEqual(T.heatLevel(59, th), 0)
  assert.strictEqual(T.heatLevel(100, th), 1)
  assert.strictEqual(T.heatLevel(250, th), 2)
  assert.strictEqual(T.heatLevel(399, th), 3)
  assert.strictEqual(T.heatLevel(1e6, th), 4)
})

test("heat levels follow the goal when there is one", () => {
  const th = T.heatThresholds([1, 2, 3], 4 * 3600)
  assert.strictEqual(T.heatLevel(1 * 3600, th), 1)
  assert.strictEqual(T.heatLevel(2.5 * 3600, th), 2)
  assert.strictEqual(T.heatLevel(4 * 3600, th), 3)
  assert.strictEqual(T.heatLevel(5 * 3600, th), 4)
})

test("heatmap: 53 Monday-first columns ending this week, future cells marked", () => {
  const map = T.heatmap([["2026-10-20", 3600], ["2026-10-19", 7200], ["2025-10-20", 60]], "2026-10-20", 0)
  assert.strictEqual(map.columns.length, 53)
  map.columns.forEach(col => assert.strictEqual(col.length, 7))
  const last = map.columns[52]
  assert.strictEqual(last[0].day, "2026-10-19")  // Monday
  assert.strictEqual(last[1].today, true)
  assert.strictEqual(last[1].seconds, 3600)
  assert.strictEqual(last[6].level, -1)          // Sunday is still ahead
  assert.strictEqual(T.weekday(map.columns[0][0].day), "Mon")
  assert.ok(map.columns[0][0].day <= "2025-10-20")
  assert.ok(map.months.length >= 12 && map.months.length <= 14)
  map.months.forEach(m => assert.ok(m.column >= 0 && m.column < 53))
  assert.strictEqual(T.heatmap([], "bad", 0).columns.length, 0)
})

test("year stats: totals, active days, best day and the streak", () => {
  const days = [["2026-10-17", 3600], ["2026-10-18", 30], ["2026-10-19", 7200], ["2026-10-20", 1800]]
  const s = T.yearStats(days, "2026-10-20")
  assert.strictEqual(s.total, 12630)
  assert.strictEqual(s.active, 3)
  assert.strictEqual(s.average, Math.round(12630 / 3))
  assert.deepStrictEqual(s.best, { day: "2026-10-19", seconds: 7200 })
  assert.strictEqual(s.streak, 2)  // a 30 s day breaks it
  // Nothing yet today: the streak runs to yesterday.
  assert.strictEqual(T.yearStats([["2026-10-19", 600], ["2026-10-18", 600]], "2026-10-20").streak, 2)
  assert.deepStrictEqual(T.yearStats([], "2026-10-20"), { total: 0, active: 0, average: 0, best: null, streak: 0 })
})

// ------------------------------------------------------------------- hero

test("compare with the 7-day average", () => {
  assert.deepStrictEqual(T.compare(7200, 3600, 4), { text: "1h more than your 7-day average (100%)", trend: 1 })
  assert.deepStrictEqual(T.compare(1800, 3600, 4), { text: "30m less than your 7-day average (50%)", trend: -1 })
  assert.strictEqual(T.compare(3630, 3600, 4).trend, 0)
  assert.strictEqual(T.compare(3600, 0, 0).text, "No earlier days to compare with yet")
})

test("goal ring and the once-a-day nudge", () => {
  assert.deepStrictEqual(T.goalState(3600, 0), { on: false, fraction: 0, over: false, text: "" })
  const under = T.goalState(3600, 240)
  assert.strictEqual(under.fraction, 0.25)
  assert.strictEqual(under.text, "3h left of your 4h goal")
  const over = T.goalState(5 * 3600, 240)
  assert.strictEqual(over.over, true)
  assert.strictEqual(over.fraction, 1)
  assert.strictEqual(over.text, "1h over your 4h goal")
  assert.strictEqual(T.shouldNudge(5 * 3600, 240, "", "2026-10-20", true), true)
  assert.strictEqual(T.shouldNudge(5 * 3600, 240, "2026-10-20", "2026-10-20", true), false)
  assert.strictEqual(T.shouldNudge(5 * 3600, 240, "2026-10-19", "2026-10-20", false), false)
  assert.strictEqual(T.shouldNudge(3 * 3600, 240, "", "2026-10-20", true), false)
  assert.strictEqual(T.shouldNudge(5 * 3600, 0, "", "2026-10-20", true), false)
})

test("break reminders fire once per streak", () => {
  assert.strictEqual(T.shouldBreak(50 * 60, 50, 0), true)
  assert.strictEqual(T.shouldBreak(49 * 60, 50, 0), false)
  assert.strictEqual(T.shouldBreak(80 * 60, 50, 50 * 60), false)
  assert.strictEqual(T.shouldBreak(80 * 60, 0, 0), false)
})

test("bar: dim total, alert past the goal, paused glyph", () => {
  const l = live()
  assert.deepStrictEqual(T.barState(l, false, true, 0, true), { glyph: T.GLYPH.donut, text: "4h 12m", dimmed: true, alert: false })
  assert.strictEqual(T.barState(l, false, false, 0, true).text, "")
  const over = T.barState(l, false, true, 240, true)
  assert.strictEqual(over.alert, true)
  assert.strictEqual(over.dimmed, false)
  assert.strictEqual(T.barState(l, true, true, 0, true).glyph, T.GLYPH.paused)
  assert.strictEqual(T.barState(null, false, true, 0, false).text, "")
})

test("tooltip lists the top three and the goal", () => {
  const tip = T.tooltip(live(), false, 300, true, "")
  assert.strictEqual(tip, "Screen time today · 4h 12m\nClaude Code · 2h 1m\nBrave · 50m\nDiscord · 15m\n48m left of your 5h goal")
  assert.ok(T.tooltip(live(), true, 0, true, "").startsWith("Screen time today · 4h 12m · paused"))
  assert.strictEqual(T.tooltip(null, false, 0, false, ""), "Screen time\nStarting")
  assert.strictEqual(T.tooltip(null, false, 0, true, "Boom <b>"), "Screen time\nBoom b")
})

test("status line says what is true now", () => {
  assert.strictEqual(T.statusLine(live(), true), "Counting · Claude Code")
  assert.strictEqual(T.statusLine(live({ keepAwake: true, kind: "app", app: "mpv" }), true), "Counting · mpv · media")
  assert.strictEqual(T.statusLine(live({ reason: "idle", counting: false }), true), "Away · not counting")
  assert.strictEqual(T.statusLine(live({ reason: "paused" }), true), "Paused · nothing is counted")
  assert.strictEqual(T.statusLine(live({ reason: "locked" }), true), "Locked · not counting")
  assert.strictEqual(T.statusLine(live(), false), "Starting")
  assert.strictEqual(T.pillText(live(), true), "Paused")
  assert.strictEqual(T.pillText(live({ reason: "idle" }), false), "Away")
})

test("insights", () => {
  assert.strictEqual(T.insights(report(), 12), "Busiest hour 09:00 · Code 69% of today · 2 apps")
  assert.strictEqual(T.insights(report({ day: { total: 10, hours: [], apps: [] } }), 12), "")
})

// -------------------------------------------------------------------- media

test("MPRIS players match the focused window", () => {
  const focus = { cls: "brave-origin", pid: 4242, app: "Brave" }
  assert.strictEqual(T.playerMatches({ dbusName: "org.mpris.MediaPlayer2.brave.instance4242", desktopEntry: "", identity: "Brave" }, focus), true)
  assert.strictEqual(T.playerMatches({ dbusName: "org.mpris.MediaPlayer2.chromium.instance99", desktopEntry: "chromium", identity: "Chromium" }, focus), false)
  assert.strictEqual(T.playerMatches({ dbusName: "org.mpris.MediaPlayer2.mpv", desktopEntry: "mpv", identity: "mpv" }, { cls: "mpv", pid: 1, app: "Media Player" }), true)
  assert.strictEqual(T.playerMatches({ dbusName: "org.mpris.MediaPlayer2.spotify", desktopEntry: "spotify", identity: "Spotify" }, { cls: "foot", pid: 1, app: "Foot" }), false)
  assert.strictEqual(T.playerMatches({ dbusName: "org.mpris.MediaPlayer2.firefox.instance_1_42", desktopEntry: "firefox", identity: "Mozilla Firefox" }, { cls: "firefox", pid: 7, app: "Firefox" }), true)
  assert.strictEqual(T.playerMatches({ desktopEntry: "spotify" }, { cls: "", pid: 0 }), false)
  assert.strictEqual(T.playerMatches(null, focus), false)
})

// ----------------------------------------------------------------- settings

test("settings are cleaned and clamped", () => {
  assert.strictEqual(T.cleanView("year"), "year")
  assert.strictEqual(T.cleanView("decade"), "day")
  assert.strictEqual(T.clampInt("12", 1, 30, 5), 12)
  assert.strictEqual(T.clampInt(1e309, 1, 30, 5), 5)
  assert.strictEqual(T.clampInt(-4, 1, 30, 5), 1)
  assert.strictEqual(T.clampInt("x", 1, 30, 5), 5)
  assert.deepStrictEqual(T.cleanOverrides({ Obsidian: "Code", Bad: "Evil", "<b>": "Web" }), { Obsidian: "Code", b: "Web" })
  assert.deepStrictEqual(T.cleanOverrides([1, 2]), {})
  assert.deepStrictEqual(T.cleanOverrides(null), {})
})

test("overrides drop out when they match the natural category", () => {
  assert.deepStrictEqual(T.withOverride({}, "Obsidian", "Code", "Other"), { Obsidian: "Code" })
  assert.deepStrictEqual(T.withOverride({ Obsidian: "Code" }, "Obsidian", "Other", "Other"), {})
  assert.deepStrictEqual(T.withOverride({ Obsidian: "Code" }, "Obsidian", "nope", "Other"), {})
  assert.deepStrictEqual(T.withOverride({ a: "Web" }, "", "Code", "Other"), { a: "Web" })
})

test("daemon restarts back off and recover", () => {
  let d = T.backoff(0, 0)
  assert.strictEqual(d, 1000)
  const seq = [d]
  for (let i = 0; i < 8; i++) { d = T.backoff(d, 100); seq.push(d) }
  assert.deepStrictEqual(seq, [1000, 2000, 4000, 8000, 16000, 32000, 60000, 60000, 60000])
  assert.strictEqual(T.backoff(60000, 61000), 1000)
})

console.log(passed + " tests passed")
