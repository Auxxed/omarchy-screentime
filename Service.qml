import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Wayland
import Quickshell.Services.Mpris
import "Screen.js" as T

// One per shell, shared by the bar widget on every monitor. It owns the
// tracking daemon (bridge/screentime.py), restarts it with backoff, and
// tells it what only the shell can see: whether you are idle (IdleMonitor),
// whether media plays in the focused app (MPRIS), and whether the session
// is locked. Nothing here polls while you work: the daemon follows
// Hyprland's events, and the lock is only asked about when you come back
// from idle (then every 5 s until it is unlocked).
Item {
  id: root

  property var shell: null
  property var manifest: null

  // The bar widget that answers IPC, sends notifications and hands over
  // the settings below.
  property var owner: null
  property bool settingsReady: false
  property bool paused: false
  property int idleMinutes: 5
  property bool gamesIdle: true
  property bool terminals: true
  property var overrides: ({})
  property int goalMinutes: 0
  property bool nudge: true
  property string nudgedOn: ""
  property int breakMinutes: 0

  readonly property string bridgePath: {
    var url = String(Qt.resolvedUrl("bridge/screentime.py"))
    return url.indexOf("file://") === 0 ? url.slice(7) : url
  }

  // ---------------------------------------------------------------- state

  property bool ready: false
  property var live: T.cleanLive(null)
  property var report: T.cleanReport(null)
  property bool watching: false
  property string detailApp: ""
  property string lastError: ""
  property bool locked: false
  property double idleSince: 0

  signal forgot(string what)
  signal goalPassed(int seconds)
  signal breakDue(int seconds)
  signal failing(string message)

  readonly property int maxLine: 1024 * 1024

  // ------------------------------------------------------------- the daemon

  property bool stopping: false
  property double startedAt: 0
  property int restartDelay: 0
  property int failures: 0

  function start() {
    if (stopping || daemon.running) return
    startedAt = Date.now()
    daemon.running = true
  }

  function send(obj) {
    if (!daemon.running || !ready) return false
    daemon.write(JSON.stringify(obj) + "\n")
    return true
  }

  function pushAll() {
    send({ cmd: "config", gamesIdle: gamesIdle, terminals: terminals, overrides: T.cleanOverrides(overrides) })
    send({ cmd: "pause", paused: paused })
    send({ cmd: "lock", locked: locked })
    send({ cmd: "media", playing: mediaPlaying })
    if (idleMonitor.isIdle) send({ cmd: "idle", idle: true, since: idleSince / 1000 })
    if (watching) requestReport()
  }

  function onLine(line) {
    if (line.length > maxLine) {
      daemon.signal(15)
      return
    }
    var msg = null
    try {
      msg = JSON.parse(line)
    } catch (e) {
      return
    }
    if (!msg || typeof msg !== "object") return
    if (msg.ev === "ready") {
      ready = true
      lastError = ""
      pushAll()
    } else if (msg.ev === "live") {
      applyLive(T.cleanLive(msg))
    } else if (msg.ev === "report") {
      report = T.cleanReport(msg)
    } else if (msg.ev === "forgot") {
      forgot(msg.what === "hour" ? "hour" : "today")
      requestReport()
    } else if (msg.ev === "error") {
      lastError = T.plain(msg.message, 200)
    }
  }

  Process {
    id: daemon
    stdinEnabled: true
    command: ["/usr/bin/python3", "-I", "-S", root.bridgePath, "daemon"]
    stdout: SplitParser {
      onRead: function(line) { if (root) root.onLine(line) }
    }
    onExited: function(exitCode) {
      if (!root) return
      root.ready = false
      if (root.stopping) return
      var ran = Date.now() - root.startedAt
      root.restartDelay = T.backoff(root.restartDelay, ran)
      root.failures = ran >= 60000 ? 1 : root.failures + 1
      if (root.lastError === "") root.lastError = "The tracker stopped (exit " + exitCode + "); starting it again"
      // One notice per failure streak, not one per attempt.
      if (root.failures === 3) root.failing(root.lastError)
      restartTimer.interval = root.restartDelay
      restartTimer.restart()
    }
  }

  Timer {
    id: restartTimer
    onTriggered: if (root) root.start()
  }

  // A healthy minute resets the backoff and the failure streak.
  Timer {
    id: healthyTimer
    interval: 60000
    running: root ? (daemon.running && root.failures > 0) : false
    onTriggered: {
      if (!root) return
      root.failures = 0
      root.restartDelay = 0
    }
  }

  // The leader hands over the settings first, so a paused tracker never
  // counts a second. With no bar widget to hand them over, start anyway.
  onSettingsReadyChanged: if (settingsReady) start()
  Timer {
    id: startTimer
    interval: 5000
    running: root ? !root.settingsReady : false
    onTriggered: if (root) root.start()
  }

  Component.onDestruction: {
    stopping = true
    restartTimer.stop()
    healthyTimer.stop()
    startTimer.stop()
    lockPollTimer.stop()
    lockWatchdog.stop()
    // SIGTERM: the daemon writes what is pending and exits. A reload loses
    // nothing it has already counted.
    if (daemon.running) daemon.signal(15)
    if (lockProc.running) lockProc.signal(15)
  }

  // --------------------------------------------------------------- reports

  property double lastReportAt: 0

  function requestReport() {
    lastReportAt = Date.now()
    send({ cmd: "report", app: detailApp })
  }

  function forget(what) {
    return send({ cmd: "forget", what: what === "hour" ? "hour" : "today" })
  }

  onWatchingChanged: if (watching) requestReport()
  onDetailAppChanged: if (watching) requestReport()

  // ---------------------------------------------------------------- live

  property double streakStart: 0
  property double gapStart: 0
  property int remindedAt: 0

  function applyLive(l) {
    var now = Date.now()
    if (l.counting) {
      // Two minutes without counting start a new streak.
      if (streakStart === 0 || (gapStart > 0 && now - gapStart >= 120000)) {
        streakStart = now
        remindedAt = 0
      }
      gapStart = 0
    } else if (gapStart === 0) {
      gapStart = now
    }
    var dayChanged = l.day !== live.day
    live = l
    if (T.shouldNudge(l.today, goalMinutes, nudgedOn, l.day, nudge)) goalPassed(l.today)
    var streak = l.counting && streakStart > 0 ? Math.floor((now - streakStart) / 1000) : 0
    if (T.shouldBreak(streak, breakMinutes, remindedAt)) {
      remindedAt = streak
      breakDue(streak)
    }
    if (watching && (dayChanged || now - lastReportAt >= 15000)) requestReport()
  }

  // ------------------------------------------------------------------ idle

  IdleMonitor {
    id: idleMonitor
    enabled: true
    // A video or game that inhibits idle keeps counting.
    respectInhibitors: true
    timeout: root ? Math.max(1, root.idleMinutes) * 60 : 300
    onIsIdleChanged: if (root) root.idleChanged()
  }

  function idleChanged() {
    if (idleMonitor.isIdle) {
      // Idle began when input stopped, a timeout ago: the daemon takes
      // that time back.
      idleSince = Date.now() - idleMonitor.timeout * 1000
      send({ cmd: "idle", idle: true, since: idleSince / 1000 })
    } else {
      idleSince = 0
      send({ cmd: "idle", idle: false })
      checkLock()
    }
  }

  // ------------------------------------------------------------------ lock
  //
  // Typing a password is input, so coming back to the lock screen ends the
  // idle without the session being yours yet. The lock answers over IPC.

  property string lockBuf: ""

  function checkLock() {
    if (lockProc.running) return
    lockBuf = ""
    lockProc.running = true
  }

  function setLocked(value) {
    if (locked === value) return
    locked = value
    send({ cmd: "lock", locked: value })
  }

  Process {
    id: lockProc
    command: ["/usr/bin/omarchy-shell", "lock", "isLocked"]
    stdout: SplitParser {
      splitMarker: ""
      onRead: function(chunk) {
        // A plugin reload can deliver output after the service is torn down.
        if (root && root.lockBuf.length + chunk.length <= 64) root.lockBuf += chunk
      }
    }
    onExited: function(exitCode) {
      if (!root) return
      root.setLocked(root.lockBuf.replace(/\s+/g, "") === "true")
      root.lockBuf = ""
    }
  }

  // Only while locked: is it still?
  Timer {
    id: lockPollTimer
    interval: 5000
    repeat: true
    running: root ? root.locked : false
    onTriggered: if (root) root.checkLock()
  }

  // A hung omarchy-shell never blocks the next look.
  Timer {
    id: lockWatchdog
    interval: 4000
    running: lockProc.running
    onTriggered: if (lockProc && lockProc.running) lockProc.signal(15)
  }

  // ----------------------------------------------------------------- media

  readonly property bool mediaPlaying: {
    var list = Mpris.players ? Mpris.players.values : []
    if (!live.ok || live.cls === "" || !list) return false
    var focus = { cls: live.cls, pid: live.pid, app: live.app }
    for (var i = 0; i < list.length; i++) {
      var p = list[i]
      if (p && p.isPlaying && T.playerMatches(p, focus)) return true
    }
    return false
  }

  onMediaPlayingChanged: send({ cmd: "media", playing: mediaPlaying })

  // -------------------------------------------------------------- settings

  onPausedChanged: send({ cmd: "pause", paused: paused })
  onGamesIdleChanged: send({ cmd: "config", gamesIdle: gamesIdle })
  onTerminalsChanged: send({ cmd: "config", terminals: terminals })
  onOverridesChanged: {
    send({ cmd: "config", overrides: T.cleanOverrides(overrides) })
    if (watching) requestReport()
  }

  Component.onCompleted: checkLock()
}
