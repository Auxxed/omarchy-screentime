.pragma library

// Decisions and wording for the screen time panel, kept out of the QML so
// node can test them (tests/test_screen.js).

var CATEGORIES = ["Games", "Code", "Web", "Chat", "Media", "Other"]
var VIEWS = [
  { value: "day", label: "Day", tooltip: "Today (D)" },
  { value: "week", label: "Week", tooltip: "The last 7 days (W)" },
  { value: "year", label: "Year", tooltip: "The last 52 weeks (Y)" }
]
var MAX_APPS = 60
var DONUT_SLICES = 6
var LIST_ROWS = 8
var WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

// Material Design glyphs from the Nerd Font.
var GLYPH = {
  donut: "\u{F07AF}",
  paused: "\u{F06D1}",
  play: "\u{F040C}",
  pause: "\u{F03E5}",
  target: "\u{F04FE}",
  up: "\u{F0535}",
  down: "\u{F0533}",
  forget: "\u{F09E7}",
  back: "\u{F0141}",
  coffee: "\u{F0176}",
  Games: "\u{F0297}",
  Code: "\u{F0169}",
  Web: "\u{F059F}",
  Chat: "\u{F028C}",
  Media: "\u{F127A}",
  Other: "\u{F003B}"
}

var DAY_RE = /^\d{4}-\d{2}-\d{2}$/

// Text for sinks the plugin cannot pin to plain text (bar tooltip,
// notifications): no markup characters, no controls or bidi marks, capped.
// Line breaks stay only where asked for.
function plain(value, limit, keepLines) {
  var s = String(value === undefined || value === null ? "" : value)
  s = s.replace(/[<>&\u0000-\u0009\u000b-\u001f\u007f-\u009f\u061C\u200B-\u200F\u202A-\u202E\u2060-\u2069\uFEFF]/g, "")
  if (!keepLines) s = s.replace(/\n/g, " ")
  return s.slice(0, limit || 200)
}

// One line for a notification: plain, capped, and never something the
// notifier could read as one of its options.
function noticeText(value, limit) {
  return plain(value, limit || 200).replace(/^[\s-]+/, "")
}

function whole(value, high) {
  var v = typeof value === "number" && isFinite(value) ? value : 0
  return Math.max(0, Math.min(high || 1e9, Math.floor(v)))
}

function cleanCategory(value) {
  return CATEGORIES.indexOf(value) >= 0 ? value : "Other"
}

function cleanView(value) {
  for (var i = 0; i < VIEWS.length; i++) if (VIEWS[i].value === value) return value
  return "day"
}

// ------------------------------------------------------------------- time

// 4h 12m, 12m, 45s under a minute only when asked for, 0m.
function duration(seconds, withSeconds) {
  var s = whole(seconds)
  if (s < 60) return withSeconds && s > 0 ? s + "s" : (s > 0 ? "<1m" : "0m")
  var m = Math.floor(s / 60)
  if (m < 60) return m + "m"
  var h = Math.floor(m / 60)
  if (h >= 100) return Math.round(m / 60) + "h"
  return (m % 60) ? h + "h " + (m % 60) + "m" : h + "h"
}

// The bar's form: 4h 12m, 38m.
function barDuration(seconds) {
  var s = whole(seconds)
  return s < 60 ? "0m" : duration(s)
}

function parseDay(day) {
  if (!DAY_RE.test(String(day))) return null
  var p = String(day).split("-")
  return new Date(Number(p[0]), Number(p[1]) - 1, Number(p[2]), 12, 0, 0)
}

function dayString(date) {
  function two(n) { return n < 10 ? "0" + n : String(n) }
  return date.getFullYear() + "-" + two(date.getMonth() + 1) + "-" + two(date.getDate())
}

function addDays(day, delta) {
  var d = parseDay(day)
  if (!d) return ""
  d.setDate(d.getDate() + delta)
  return dayString(d)
}

function weekday(day) {
  var d = parseDay(day)
  return d ? WEEKDAYS[d.getDay()] : ""
}

// Mon 20 Oct
function dayLabel(day) {
  var d = parseDay(day)
  return d ? WEEKDAYS[d.getDay()] + " " + d.getDate() + " " + MONTHS[d.getMonth()] : ""
}

function hourLabel(hour) {
  var h = whole(hour, 23)
  return (h < 10 ? "0" : "") + h + ":00"
}

// --------------------------------------------------------------- messages

function cleanApps(list, limit) {
  var out = []
  if (!list || typeof list.length !== "number") return out
  for (var i = 0; i < list.length && out.length < (limit || MAX_APPS); i++) {
    var e = list[i]
    if (!e || typeof e !== "object" || typeof e.length !== "number" || e.length < 3) continue
    var name = plain(e[0], 40)
    if (name === "") continue
    out.push({ name: name, category: cleanCategory(e[1]), seconds: whole(e[2]) })
  }
  return out
}

var REASONS = ["", "paused", "locked", "nothing", "idle"]

function cleanLive(msg) {
  var out = { ok: false, day: "", today: 0, top: [], app: "", category: "Other", kind: "", counting: false,
              reason: "nothing", keepAwake: false, cls: "", pid: 0 }
  if (!msg || typeof msg !== "object" || msg.ev !== "live") return out
  out.ok = true
  out.day = DAY_RE.test(String(msg.day)) ? String(msg.day) : ""
  out.today = whole(msg.today)
  out.top = cleanApps(msg.top, 3)
  out.app = plain(msg.app, 40)
  out.category = cleanCategory(msg.category)
  out.kind = /^[a-z]{0,10}$/.test(String(msg.kind)) ? String(msg.kind) : ""
  out.counting = msg.counting === true
  out.reason = REASONS.indexOf(msg.reason) >= 0 ? msg.reason : "nothing"
  out.keepAwake = msg.keepAwake === true
  out.cls = typeof msg.cls === "string" ? msg.cls.slice(0, 200) : ""
  out.pid = whole(msg.pid, 4194304)
  return out
}

function hours24(list) {
  var out = []
  for (var i = 0; i < 24; i++) out.push(list && typeof list.length === "number" ? whole(list[i]) : 0)
  return out
}

function emptyReport() {
  return { ok: false, today: "", day: { total: 0, hours: hours24(null), apps: [] }, week: { days: [], apps: [] },
           avg7: 0, avgDays: 0, year: { first: "", days: [], apps: [] }, firstDay: "", app: null }
}

function cleanReport(msg) {
  var out = emptyReport()
  if (!msg || typeof msg !== "object" || msg.ev !== "report" || !DAY_RE.test(String(msg.today))) return out
  out.ok = true
  out.today = String(msg.today)
  var d = msg.day && typeof msg.day === "object" ? msg.day : {}
  out.day = { total: whole(d.total), hours: hours24(d.hours), apps: cleanApps(d.apps) }
  var w = msg.week && typeof msg.week === "object" ? msg.week : {}
  var days = []
  if (w.days && typeof w.days.length === "number") {
    for (var i = 0; i < w.days.length && days.length < 7; i++) {
      var e = w.days[i]
      if (!e || !DAY_RE.test(String(e.day))) continue
      var cats = {}
      var src = e.categories && typeof e.categories === "object" ? e.categories : {}
      for (var c = 0; c < CATEGORIES.length; c++) {
        var v = whole(src[CATEGORIES[c]])
        if (v > 0) cats[CATEGORIES[c]] = v
      }
      days.push({ day: String(e.day), total: whole(e.total), categories: cats })
    }
  }
  out.week = { days: days, apps: cleanApps(w.apps) }
  out.avg7 = whole(msg.avg7)
  out.avgDays = whole(msg.avgDays, 7)
  var y = msg.year && typeof msg.year === "object" ? msg.year : {}
  var ydays = []
  if (y.days && typeof y.days.length === "number") {
    for (var j = 0; j < y.days.length && ydays.length < 400; j++) {
      var row = y.days[j]
      if (row && DAY_RE.test(String(row[0]))) ydays.push([String(row[0]), whole(row[1])])
    }
  }
  out.year = { first: DAY_RE.test(String(y.first)) ? String(y.first) : "", days: ydays, apps: cleanApps(y.apps, 12) }
  out.firstDay = DAY_RE.test(String(msg.firstDay)) ? String(msg.firstDay) : ""
  var a = msg.app
  if (a && typeof a === "object" && plain(a.name, 40) !== "") {
    var adays = []
    if (a.days && typeof a.days.length === "number")
      for (var k = 0; k < a.days.length && adays.length < 7; k++)
        if (a.days[k] && DAY_RE.test(String(a.days[k][0]))) adays.push({ day: String(a.days[k][0]), total: whole(a.days[k][1]) })
    out.app = { name: plain(a.name, 40), category: cleanCategory(a.category), natural: cleanCategory(a.natural), days: adays,
                week: whole(a.week), month: whole(a.month), hours: hours24(a.hours) }
  }
  return out
}

// ----------------------------------------------------------------- colour

function hexToRgb(hex) {
  var m = /^#?([0-9a-f]{2})?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(String(hex))
  if (!m) return { r: 0.6, g: 0.6, b: 0.6 }
  return { r: parseInt(m[2], 16) / 255, g: parseInt(m[3], 16) / 255, b: parseInt(m[4], 16) / 255 }
}

function rgbToHsl(c) {
  var max = Math.max(c.r, c.g, c.b), min = Math.min(c.r, c.g, c.b)
  var l = (max + min) / 2, h = 0, s = 0
  if (max !== min) {
    var d = max - min
    s = l > 0.5 ? d / (2 - max - min) : d / (max + min)
    if (max === c.r) h = (c.g - c.b) / d + (c.g < c.b ? 6 : 0)
    else if (max === c.g) h = (c.b - c.r) / d + 2
    else h = (c.r - c.g) / d + 4
    h /= 6
  }
  return { h: h, s: s, l: l }
}

function hslToHex(h, s, l) {
  function f(n) {
    var k = (n + h * 12) % 12
    var a = s * Math.min(l, 1 - l)
    var v = l - a * Math.max(-1, Math.min(k - 3, 9 - k, 1))
    var x = Math.round(Math.max(0, Math.min(1, v)) * 255).toString(16)
    return x.length < 2 ? "0" + x : x
  }
  return "#" + f(0) + f(8) + f(4)
}

// n colours that belong to the theme: the accent first, then neighbours
// around it on the colour wheel at the accent's own strength. A grey accent
// (some themes) stays grey and steps in lightness instead.
function palette(accentHex, n) {
  var hsl = rgbToHsl(hexToRgb(accentHex))
  var steps = [0, 0.13, -0.13, 0.26, -0.26, 0.39, -0.39, 0.5]
  var out = []
  for (var i = 0; i < n; i++) {
    if (hsl.s < 0.12) {
      var l = hsl.l > 0.5 ? hsl.l - i * 0.09 : hsl.l + i * 0.09
      out.push(hslToHex(hsl.h, hsl.s, Math.max(0.15, Math.min(0.9, l))))
    } else {
      var h = (hsl.h + steps[i % steps.length] + 1) % 1
      var s = Math.max(0.35, Math.min(0.85, hsl.s))
      var light = Math.max(0.42, Math.min(0.72, hsl.l + (i % 2 ? 0.04 : 0)))
      out.push(hslToHex(h, s, light))
    }
  }
  return out
}

// The same category always gets the same colour: six hues evenly round
// the wheel from the accent, so stacked bars stay apart.
function categoryColor(accentHex, category) {
  var i = CATEGORIES.indexOf(category)
  if (i < 0) i = CATEGORIES.length - 1
  var hsl = rgbToHsl(hexToRgb(accentHex))
  if (hsl.s < 0.12) return palette(accentHex, CATEGORIES.length)[i]
  var s = Math.max(0.35, Math.min(0.75, hsl.s))
  var l = Math.max(0.45, Math.min(0.68, hsl.l))
  return hslToHex((hsl.h + i / CATEGORIES.length) % 1, s, l)
}

// ------------------------------------------------------------------ donut

// Top slices plus "Other apps", as fractions and angles (degrees, clockwise
// from 12 o'clock). A gap separates slices; tiny slices keep a minimum.
function donutSegments(apps, colors, slices, gapDegrees) {
  var list = apps || []
  var total = 0
  for (var i = 0; i < list.length; i++) total += whole(list[i].seconds)
  if (total <= 0) return []
  var n = Math.min(slices || DONUT_SLICES, list.length)
  var items = []
  for (var j = 0; j < n; j++) items.push({ name: list[j].name, seconds: whole(list[j].seconds), color: colors ? colors[j] : "", other: false })
  var rest = 0
  for (var k = n; k < list.length; k++) rest += whole(list[k].seconds)
  if (rest > 0) items.push({ name: (list.length - n) + " more", seconds: rest, color: "", other: true })
  var gap = items.length > 1 ? (gapDegrees === undefined ? 3 : gapDegrees) : 0
  var at = 0
  for (var m = 0; m < items.length; m++) {
    var it = items[m]
    it.fraction = it.seconds / total
    it.start = at + gap / 2
    it.sweep = Math.max(0.6, it.fraction * 360 - gap)
    at += it.fraction * 360
  }
  return items
}

// ------------------------------------------------------------------- bars

function maxOf(values) {
  var m = 0
  for (var i = 0; i < values.length; i++) if (values[i] > m) m = values[i]
  return m
}

// Week bars, oldest first, each with its share of the tallest day and its
// categories stacked in a fixed order.
function weekBars(days, today) {
  var list = days || []
  var totals = list.map(function(d) { return d.total })
  var top = maxOf(totals)
  return list.map(function(d) {
    var stack = []
    for (var i = 0; i < CATEGORIES.length; i++) {
      var v = d.categories ? whole(d.categories[CATEGORIES[i]]) : 0
      if (v > 0) stack.push({ category: CATEGORIES[i], seconds: v, fraction: top > 0 ? v / top : 0 })
    }
    return { day: d.day, label: weekday(d.day), total: d.total, fraction: top > 0 ? d.total / top : 0,
             today: d.day === today, stack: stack }
  })
}

function hourBars(hours, nowHour) {
  var h = hours24(hours)
  var top = maxOf(h)
  return h.map(function(v, i) { return { hour: i, seconds: v, fraction: top > 0 ? v / top : 0, now: i === nowHour } })
}

function busiestHour(hours) {
  var h = hours24(hours)
  var best = -1
  for (var i = 0; i < 24; i++) if (h[i] > 0 && (best < 0 || h[i] > h[best])) best = i
  return best
}

function appRows(apps, limit) {
  var list = (apps || []).slice(0, limit || LIST_ROWS)
  var top = list.length > 0 ? list[0].seconds : 0
  return list.map(function(a) {
    return { name: a.name, category: a.category, seconds: a.seconds, fraction: top > 0 ? a.seconds / top : 0 }
  })
}

function categoryTotals(apps) {
  var sums = {}
  var total = 0
  ;(apps || []).forEach(function(a) {
    sums[a.category] = (sums[a.category] || 0) + a.seconds
    total += a.seconds
  })
  var out = []
  for (var key in sums) out.push({ category: key, seconds: sums[key], fraction: total > 0 ? sums[key] / total : 0 })
  out.sort(function(a, b) { return b.seconds - a.seconds || CATEGORIES.indexOf(a.category) - CATEGORIES.indexOf(b.category) })
  return out
}

// --------------------------------------------------------------- heatmap

// Seconds -> 0..4. With a goal the steps are a share of it, so "dark" means
// "over your goal"; without one they follow your own quartiles.
function heatThresholds(values, goalSeconds) {
  if (goalSeconds > 0) return [1, goalSeconds * 0.5, goalSeconds * 0.85, goalSeconds * 1.15]
  var nz = values.filter(function(v) { return v > 0 }).sort(function(a, b) { return a - b })
  if (nz.length === 0) return [1, 3600, 7200, 14400]
  function q(p) { return nz[Math.min(nz.length - 1, Math.floor(p * nz.length))] }
  return [1, q(0.25), q(0.5), q(0.75)]
}

function heatLevel(seconds, thresholds) {
  var s = whole(seconds)
  if (s < 60) return 0
  var level = 1
  for (var i = 1; i < thresholds.length; i++) if (s >= thresholds[i]) level = i + 1
  return Math.min(4, level)
}

// 53 week columns, Monday first, ending with the week that holds today.
// Cells after today are marked future; month labels sit on the column of
// each month's first Monday.
function heatmap(days, today, goalSeconds, weeks) {
  var count = weeks || 53
  var t = parseDay(today)
  if (!t) return { columns: [], months: [], thresholds: [] }
  var byDay = {}
  var values = []
  ;(days || []).forEach(function(d) { byDay[d[0]] = d[1]; values.push(d[1]) })
  var th = heatThresholds(values, goalSeconds || 0)
  var offset = (t.getDay() + 6) % 7
  var start = addDays(today, -offset - (count - 1) * 7)
  var columns = []
  var months = []
  var lastMonth = -1
  for (var c = 0; c < count; c++) {
    var col = []
    for (var r = 0; r < 7; r++) {
      var day = addDays(start, c * 7 + r)
      var future = day > today
      var secs = future ? 0 : whole(byDay[day])
      col.push({ day: day, seconds: secs, level: future ? -1 : heatLevel(secs, th), today: day === today })
    }
    var first = parseDay(col[0].day)
    if (first.getMonth() !== lastMonth) {
      if (c > 0 || first.getDate() <= 7) months.push({ column: c, label: MONTHS[first.getMonth()] })
      lastMonth = first.getMonth()
    }
    columns.push(col)
  }
  return { columns: columns, months: months, thresholds: th }
}

function yearStats(days, today) {
  var list = days || []
  var total = 0, active = 0, best = null
  var byDay = {}
  list.forEach(function(d) {
    byDay[d[0]] = d[1]
    total += d[1]
    if (d[1] >= 60) active++
    if (!best || d[1] > best[1]) best = d
  })
  // Days in a row with use, counting back from today (or yesterday, when
  // today has none yet).
  var streak = 0
  var at = whole(byDay[today]) >= 60 ? today : addDays(today, -1)
  while (whole(byDay[at]) >= 60 && streak < 400) {
    streak++
    at = addDays(at, -1)
  }
  return { total: total, active: active, average: active > 0 ? Math.round(total / active) : 0,
           best: best ? { day: best[0], seconds: best[1] } : null, streak: streak }
}

// -------------------------------------------------------------- the hero

// How today compares with the average of the last 7 days that had use.
function compare(today, avg7, avgDays) {
  var t = whole(today), a = whole(avg7)
  if (whole(avgDays) === 0 || a < 60) return { text: "No earlier days to compare with yet", trend: 0 }
  var diff = t - a
  if (Math.abs(diff) < 60) return { text: "Right on your 7-day average", trend: 0 }
  var pct = Math.round(Math.abs(diff) / a * 100)
  var word = diff > 0 ? "more" : "less"
  return { text: duration(Math.abs(diff)) + " " + word + " than your 7-day average (" + pct + "%)", trend: diff > 0 ? 1 : -1 }
}

function goalState(today, goalMinutes) {
  var g = whole(goalMinutes, 1440) * 60
  if (g <= 0) return { on: false, fraction: 0, over: false, text: "" }
  var t = whole(today)
  var over = t > g
  return {
    on: true,
    fraction: Math.min(1, t / g),
    over: over,
    text: over ? duration(t - g) + " over your " + duration(g) + " goal" : duration(g - t) + " left of your " + duration(g) + " goal"
  }
}

// Once a day, the first time today's total passes the goal.
function shouldNudge(today, goalMinutes, nudgedOn, day, enabled) {
  if (!enabled || !DAY_RE.test(String(day))) return false
  var g = whole(goalMinutes, 1440) * 60
  return g > 0 && whole(today) > g && nudgedOn !== day
}

// A break reminder after this many minutes of time that counted without a
// gap of at least two minutes.
function shouldBreak(streakSeconds, breakMinutes, remindedAt) {
  var b = whole(breakMinutes, 600) * 60
  return b > 0 && whole(streakSeconds) >= b && whole(remindedAt) < b
}

var REASON_TEXT = {
  "": "Counting",
  "paused": "Paused",
  "locked": "Locked",
  "nothing": "Nothing focused",
  "idle": "Away"
}

function statusLine(live, ready) {
  if (!ready) return "Starting"
  if (!live || !live.ok) return "Not tracking"
  if (live.reason === "paused") return "Paused · nothing is counted"
  if (live.reason === "") {
    var line = "Counting · " + live.app
    return live.keepAwake && live.kind !== "" ? line + " · media" : line
  }
  if (live.reason === "idle") return "Away · not counting"
  if (live.reason === "locked") return "Locked · not counting"
  return "Nothing focused"
}

function pillText(live, paused) {
  if (paused) return "Paused"
  if (!live || !live.ok) return "Off"
  return REASON_TEXT[live.reason] || "Off"
}

function barState(live, paused, showTotal, goal, ready) {
  var text = ready && live && live.ok && showTotal ? barDuration(live.today) : ""
  if (paused) return { glyph: GLYPH.paused, text: text, dimmed: true, alert: false }
  if (!ready || !live || !live.ok) return { glyph: GLYPH.donut, text: "", dimmed: true, alert: false }
  var g = goalState(live.today, goal)
  return { glyph: GLYPH.donut, text: text, dimmed: !g.over, alert: g.over }
}

function tooltip(live, paused, goal, ready, error) {
  if (error) return plain("Screen time\n" + error, 300, true)
  if (!ready || !live || !live.ok) return "Screen time\nStarting"
  var lines = ["Screen time today · " + duration(live.today)]
  if (paused) lines[0] += " · paused"
  live.top.forEach(function(a) { lines.push(a.name + " · " + duration(a.seconds)) })
  var g = goalState(live.today, goal)
  if (g.on) lines.push(g.text)
  return plain(lines.join("\n"), 400, true)
}

// A few plain facts about the day, for the line under the hourly strip.
function insights(report, nowHour) {
  if (!report || !report.ok || report.day.total < 60) return ""
  var parts = []
  var b = busiestHour(report.day.hours)
  if (b >= 0) parts.push("Busiest hour " + hourLabel(b))
  var cats = categoryTotals(report.day.apps)
  if (cats.length > 0 && cats[0].fraction >= 0.4)
    parts.push(cats[0].category + " " + Math.round(cats[0].fraction * 100) + "% of today")
  var a = report.day.apps.length
  parts.push(a === 1 ? "1 app" : a + " apps")
  return parts.join(" · ")
}

// --------------------------------------------------------------------- media

// Whether an MPRIS player belongs to the focused window: Chromium-family
// players carry the browser's pid in their bus name, the rest are matched
// by desktop entry or identity against the window class and the app name.
function playerMatches(player, focus) {
  if (!player || !focus || !focus.cls) return false
  var bus = String(player.dbusName || "")
  var m = /\.instance_?(\d+)(?:_\d+)?$/.exec(bus)
  if (m && whole(focus.pid) > 0 && Number(m[1]) === whole(focus.pid)) return true
  var cls = String(focus.cls).toLowerCase()
  var app = String(focus.app || "").toLowerCase()
  var entry = String(player.desktopEntry || "").toLowerCase()
  var ident = String(player.identity || "").toLowerCase()
  if (entry !== "" && (entry === cls || cls.indexOf(entry) === 0 || entry.indexOf(cls) === 0)) return true
  if (ident !== "" && (ident === app || ident === cls || (app !== "" && ident.indexOf(app) === 0))) return true
  return false
}

// --------------------------------------------------------------- settings

function clampInt(value, low, high, fallback) {
  var n = Math.round(Number(value))
  if (!isFinite(n)) return fallback
  return Math.max(low, Math.min(high, n))
}

function cleanOverrides(value) {
  var out = {}
  if (!value || typeof value !== "object" || value instanceof Array) return out
  var n = 0
  for (var key in value) {
    if (n >= 200) break
    var name = plain(key, 40)
    if (name !== "" && CATEGORIES.indexOf(value[key]) >= 0) {
      out[name] = value[key]
      n++
    }
  }
  return out
}

// overrides with app set to category, or dropped when that is what it
// already is without one.
function withOverride(overrides, app, category, natural) {
  var out = cleanOverrides(overrides)
  var name = plain(app, 40)
  if (name === "") return out
  if (CATEGORIES.indexOf(category) < 0 || category === natural) delete out[name]
  else out[name] = category
  return out
}

// Restart delay for the daemon: 1, 2, 4 … 60 s; back to 1 s after a run that
// lasted a minute.
function backoff(previous, ranMs) {
  if (ranMs >= 60000) return 1000
  return Math.min(60000, Math.max(1000, (previous || 500) * 2))
}
