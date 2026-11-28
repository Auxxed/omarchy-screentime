import QtQuick
import QtQuick.Controls
import QtQuick.Shapes
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Screen.js" as T

// Screen time in the bar: a glyph and today's total, with the top three
// apps in the tooltip. The panel has today against your 7-day average, a
// donut of today by app, the hours of the day, the last 7 days stacked by
// category, a 52-week heatmap, the top apps (click one for its own week),
// an optional daily goal, and the privacy controls: pause, forget the last
// hour, forget today.
Panel {
  id: root
  moduleName: "auxxed.screentime"
  // One IPC handler for all bars, registered by the leader below.
  ipcTarget: ""
  manageIpc: false

  readonly property var service: (bar && bar.shell && typeof bar.shell.serviceFor === "function")
    ? bar.shell.serviceFor(moduleName) : null
  readonly property bool leader: service ? service.owner === root : false

  function claim() {
    if (service && !service.owner) service.owner = root
  }

  readonly property color fg: bar ? bar.foreground : Commons.Color.foreground
  readonly property color dim: Qt.darker(fg, 1.45)
  readonly property color faint: Qt.darker(fg, 2.2)
  readonly property color urgent: bar ? bar.urgent : Commons.Color.urgent
  readonly property color track: Qt.rgba(fg.r, fg.g, fg.b, 0.08)
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family
  readonly property string accentHex: String(Commons.Color.accent)
  readonly property var colors: T.palette(accentHex, T.DONUT_SLICES)
  readonly property color restColor: Qt.rgba(fg.r, fg.g, fg.b, 0.22)

  function catColor(category) { return T.categoryColor(accentHex, category) }

  // -------------------------------------------------------------- settings

  readonly property bool paused: setting("paused", false) === true
  readonly property bool showTotal: setting("showTotal", true) !== false
  readonly property bool nudge: setting("nudge", true) !== false
  readonly property bool gamesIdle: setting("gamesIdle", true) !== false
  readonly property bool terminals: setting("terminals", true) !== false
  readonly property int goalMinutes: T.clampInt(setting("goalMinutes", 0), 0, 1440, 0)
  readonly property int idleMinutes: T.clampInt(setting("idleMinutes", 5), 1, 30, 5)
  readonly property int breakMinutes: T.clampInt(setting("breakMinutes", 0), 0, 240, 0)
  readonly property string view: T.cleanView(setting("view", "day"))
  readonly property var overrides: T.cleanOverrides(setting("overrides", ({})))
  readonly property string nudgedOn: String(setting("nudgedOn", ""))

  function persist(values) {
    var entry = { id: moduleName }
    var src = settings || {}
    for (var key in src) if (key !== "id") entry[key] = src[key]
    for (var name in values) entry[name] = values[name]
    settings = entry
    if (bar && bar.shell && typeof bar.shell.updateEntryInline === "function")
      bar.shell.updateEntryInline(moduleName, entry)
  }

  // The service runs on the leader's copy of the settings.
  function pushSettings() {
    if (!leader || !service) return
    service.paused = paused
    service.idleMinutes = idleMinutes
    service.gamesIdle = gamesIdle
    service.terminals = terminals
    service.overrides = overrides
    service.goalMinutes = goalMinutes
    service.nudge = nudge
    service.nudgedOn = nudgedOn
    service.breakMinutes = breakMinutes
    service.settingsReady = true
  }

  onLeaderChanged: pushSettings()
  onPausedChanged: pushSettings()
  onIdleMinutesChanged: pushSettings()
  onGamesIdleChanged: pushSettings()
  onTerminalsChanged: pushSettings()
  onOverridesChanged: pushSettings()
  onGoalMinutesChanged: pushSettings()
  onNudgeChanged: pushSettings()
  onNudgedOnChanged: pushSettings()
  onBreakMinutesChanged: pushSettings()

  // ----------------------------------------------------------------- state

  readonly property bool ready: service ? service.ready === true : false
  readonly property var live: service && service.live ? service.live : T.cleanLive(null)
  readonly property var r: service && service.report ? service.report : T.cleanReport(null)
  readonly property string error: service ? String(service.lastError || "") : ""
  readonly property string detail: service ? String(service.detailApp || "") : ""

  readonly property var look: T.barState(live, paused, showTotal, goalMinutes, ready)
  readonly property string barText: look.glyph + (look.text !== "" && !(bar && bar.vertical) ? " " + look.text : "")
  readonly property string tooltip: T.tooltip(live, paused, goalMinutes, ready, ready ? "" : error)

  // Today's total: the live one is the freshest.
  readonly property int todayTotal: live.ok ? live.today : r.day.total
  readonly property var cmp: T.compare(todayTotal, r.avg7, r.avgDays)
  readonly property var goal: T.goalState(todayTotal, goalMinutes)
  // Re-read with every live update (every 20 s while counting).
  readonly property int nowHour: live.today >= 0 ? new Date().getHours() : 0

  readonly property var segments: T.donutSegments(r.day.apps, colors, T.DONUT_SLICES, 3)
  readonly property var viewApps: view === "week" ? r.week.apps : (view === "year" ? r.year.apps : r.day.apps)
  readonly property var rows: detail !== "" ? [] : T.appRows(viewApps, T.LIST_ROWS)
  readonly property var weekBars: T.weekBars(r.week.days, r.today)
  readonly property int weekTotal: {
    var s = 0
    for (var i = 0; i < r.week.days.length; i++) s += r.week.days[i].total
    return s
  }
  readonly property int weekActive: {
    var n = 0
    for (var i = 0; i < r.week.days.length; i++) if (r.week.days[i].total >= 60) n++
    return n
  }
  readonly property var heat: view === "year" && r.ok ? T.heatmap(r.year.days, r.today, goalMinutes * 60, 53) : null
  readonly property var yearStats: T.yearStats(r.year.days, r.today)
  readonly property var app: r.app && r.app.name === detail ? r.app : null

  // ---------------------------------------------------------------- actions

  function setView(value) {
    var v = T.cleanView(value)
    if (service) service.detailApp = ""
    cursorIndex = -1
    if (v !== view) persist({ view: v })
  }

  function cycleView(step) {
    var at = 0
    for (var i = 0; i < T.VIEWS.length; i++) if (T.VIEWS[i].value === view) at = i
    setView(T.VIEWS[(at + step + T.VIEWS.length) % T.VIEWS.length].value)
  }

  function openApp(name) {
    if (!service || name === "") return
    service.detailApp = name
    cursorIndex = -1
    if (panelFlick) panelFlick.contentY = 0
  }

  function closeApp() {
    if (service) service.detailApp = ""
  }

  function setPaused(value) {
    if (value !== paused) persist({ paused: value })
    say(value ? "Paused: nothing is counted until you resume" : "Counting again")
  }

  function setCategory(category) {
    if (detail === "" || !app) return
    // Picking the category the app has anyway drops the override.
    persist({ overrides: T.withOverride(overrides, detail, category, app.natural) })
  }

  property bool confirmForget: false

  function forgetToday() {
    if (!service || !ready) return
    if (!confirmForget) {
      confirmForget = true
      confirmTimer.restart()
      say("Press Forget today again to delete today's time")
      return
    }
    confirmForget = false
    service.forget("today")
  }

  function forgetHour() {
    if (service && ready) service.forget("hour")
  }

  Timer {
    id: confirmTimer
    interval: 4000
    onTriggered: if (root) root.confirmForget = false
  }

  property string toast: ""
  function say(text) {
    toast = T.plain(text, 120)
    toastTimer.restart()
  }

  Timer {
    id: toastTimer
    interval: 3000
    onTriggered: if (root) root.toast = ""
  }

  // --------------------------------------------------------------- keyboard

  property int cursorIndex: -1
  property bool keyboardNav: false
  property bool settingsOpen: false

  function moveCursor(delta) {
    if (rows.length === 0) return
    keyboardNav = true
    if (cursorIndex < 0) cursorIndex = delta > 0 ? 0 : rows.length - 1
    else cursorIndex = Math.max(0, Math.min(rows.length - 1, cursorIndex + delta))
  }

  function scrollIntoView(item) {
    if (!panelFlick || !item) return
    Qt.callLater(function() {
      if (!root || !item || !panelFlick) return
      var margin = Style.space(8)
      var top = item.mapToItem(panelFlick.contentItem, 0, 0).y
      var bottom = top + item.height
      var maxY = Math.max(0, panelFlick.contentHeight - panelFlick.height)
      if (top < panelFlick.contentY + margin) panelFlick.contentY = Math.max(0, top - margin)
      else if (bottom > panelFlick.contentY + panelFlick.height - margin)
        panelFlick.contentY = Math.min(maxY, bottom + margin - panelFlick.height)
    })
  }

  onRowsChanged: if (cursorIndex >= rows.length) cursorIndex = rows.length - 1

  // ------------------------------------------------------ shell plumbing

  // The shell's own summon/hide/toggle pick the focused monitor's copy.
  function viaShell(action) {
    var sh = bar ? bar.shell : null
    if (!sh || typeof sh[action] !== "function") return false
    if (action === "hide") sh.hide(moduleName)
    else sh[action](moduleName, "{}")
    return true
  }

  function sendNotice(headline, body, glyph) {
    if (!root.leader) return
    Quickshell.execDetached([
      "/usr/bin/omarchy-notification-send",
      "-g", glyph,
      "-u", "normal",
      T.noticeText(headline, 80),
      T.noticeText(body, 240)
    ])
  }

  function todayJson() {
    var top = []
    var apps = r.ok && r.today === live.day ? r.day.apps : live.top
    for (var i = 0; i < apps.length && i < 10; i++)
      top.push({ app: apps[i].name, category: apps[i].category, seconds: apps[i].seconds })
    return JSON.stringify({
      day: live.day,
      seconds: todayTotal,
      text: T.duration(todayTotal),
      goalMinutes: goalMinutes,
      overGoal: goal.over,
      apps: top
    })
  }

  onServiceChanged: {
    claim()
    pushSettings()
  }
  onOpenedChanged: {
    if (service) {
      service.watching = opened
      if (!opened) service.detailApp = ""
    }
    if (opened) {
      keyboardNav = false
      cursorIndex = -1
      confirmForget = false
      if (panelFlick) panelFlick.contentY = 0
      Qt.callLater(function() { if (root && root.opened && keyCatcher) keyCatcher.forceActiveFocus() })
    }
  }
  Component.onCompleted: {
    claim()
    pushSettings()
  }
  Component.onDestruction: {
    confirmTimer.stop()
    toastTimer.stop()
    if (service) {
      if (opened) {
        service.watching = false
        service.detailApp = ""
      }
      if (service.owner === root) service.owner = null
    }
  }

  Connections {
    target: root.service
    ignoreUnknownSignals: true
    // Deferred so a leader leaving during shell teardown never builds a new
    // IpcHandler mid-destruction.
    function onOwnerChanged() { Qt.callLater(function() { if (root) root.claim() }) }
    function onForgot(what) {
      if (root.opened) root.say(what === "hour" ? "The last hour is forgotten" : "Today is forgotten")
    }
    function onGoalPassed(seconds) {
      if (!root.leader) return
      root.persist({ nudgedOn: root.live.day })
      root.sendNotice("Past your daily goal", T.duration(seconds) + " on screen today; your goal is " + T.duration(root.goalMinutes * 60) + ".", T.GLYPH.target)
    }
    function onBreakDue(seconds) {
      if (!root.leader) return
      root.sendNotice("Time for a break", T.duration(seconds) + " on screen without one.", T.GLYPH.coffee)
    }
    function onFailing(message) {
      if (!root.leader) return
      root.sendNotice("Screen time is not counting", message, T.GLYPH.donut)
    }
  }

  Loader {
    active: root.leader
    sourceComponent: IpcHandler {
      target: "screentime"

      // The leader answers IPC, but the panel belongs on the monitor you're
      // looking at: the bar knows which copy that is.
      function open(): void { if (!root.viaShell("summon")) root.open() }
      function close(): void { if (!root.viaShell("hide")) root.close() }
      function toggle(): void { if (!root.viaShell("toggle")) root.toggle() }
      function status(): string {
        return JSON.stringify({
          ready: root.ready,
          paused: root.paused,
          counting: root.live.counting,
          reason: root.paused ? "paused" : root.live.reason,
          app: root.live.app,
          category: root.live.counting ? root.live.category : "",
          today: root.todayTotal,
          locked: root.service ? root.service.locked : false,
          media: root.service ? root.service.mediaPlaying : false,
          error: root.ready ? "" : root.error
        })
      }
      function today(): string { return root.todayJson() }
      function pause(): string {
        root.setPaused(true)
        return "paused"
      }
      function resume(): string {
        root.setPaused(false)
        return "counting"
      }
    }
  }

  // ------------------------------------------------------------- bar button

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.barText
    tooltipText: root.tooltip
    useActiveColor: true
    // Past the goal is not trouble: the accent says it.
    activeColor: Commons.Color.accent
    active: root.look.alert
    dimmed: root.look.dimmed
    onPressed: function(b) {
      if (b === Qt.MiddleButton) root.setPaused(!root.paused)
      else root.toggle()
    }
  }

  // ------------------------------------------------------------------ panel

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: panel.fittedContentWidth(Style.space(420))
    contentHeight: panel.fittedContentHeight(column.implicitHeight, Style.space(720))

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      blocked: goalField.field.activeFocus || idleField.field.activeFocus || breakField.field.activeFocus
      onMoveRequested: function(dx, dy) {
        if (dy !== 0) root.moveCursor(dy)
        else if (root.detail !== "" && dx < 0) root.closeApp()
        else if (dx !== 0 && root.detail === "") root.cycleView(dx > 0 ? 1 : -1)
      }
      onActivateRequested: {
        if (root.keyboardNav && root.cursorIndex >= 0 && root.cursorIndex < root.rows.length)
          root.openApp(root.rows[root.cursorIndex].name)
      }
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onTextKey: function(t) {
        var k = t.toLowerCase()
        if (k === "p") root.setPaused(!root.paused)
        else if (k === "d") root.setView("day")
        else if (k === "w") root.setView("week")
        else if (k === "y") root.setView("year")
        else if (k === "b" || t === "\b") root.closeApp()
      }

      Flickable {
        id: panelFlick
        anchors.fill: parent
        contentWidth: width
        contentHeight: column.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        interactive: contentHeight > height
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        Column {
          id: column
          width: panelFlick.width
          spacing: Style.space(14)
          // The key catcher stands aside while a number field has focus;
          // Esc still closes the panel.
          Keys.onEscapePressed: function(event) {
            root.close()
            event.accepted = true
          }

          // ---------------------------------------------------------- hero
          Item {
            width: parent.width
            implicitHeight: Math.max(heroIcon.implicitHeight, heroLabels.implicitHeight, trackSwitch.implicitHeight)

            Text {
              id: heroIcon
              textFormat: Text.PlainText
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
              text: root.paused ? T.GLYPH.paused : T.GLYPH.donut
              color: root.live.counting && !root.paused ? Commons.Color.accent : root.fg
              opacity: root.paused || !root.ready ? 0.45 : 1
              font.family: root.fontFamily
              font.pixelSize: Style.font.display + Style.space(4)
              Behavior on color { ColorAnimation { duration: Style.duration(180) } }
            }

            ToggleSwitch {
              id: trackSwitch
              checked: !root.paused
              foreground: root.fg
              accent: Commons.Color.accent
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              onToggled: root.setPaused(!root.paused)

              PanelToolTip {
                visible: trackSwitch.containsMouse
                text: root.paused ? "Resume counting (P)" : "Pause counting (P)"
                fontFamily: root.fontFamily
              }
            }

            Column {
              id: heroLabels
              anchors.left: heroIcon.right
              anchors.leftMargin: Style.space(14)
              anchors.right: trackSwitch.left
              anchors.rightMargin: Style.space(12)
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(3)

              Row {
                width: parent.width
                spacing: Style.space(8)

                Text {
                  textFormat: Text.PlainText
                  text: "Screen time"
                  color: root.fg
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.title
                  font.bold: true
                  anchors.verticalCenter: parent.verticalCenter
                }

                Rectangle {
                  visible: root.ready
                  width: pillText.implicitWidth + Style.space(10)
                  height: pillText.implicitHeight + Style.space(4)
                  radius: Style.cornerRadius
                  color: "transparent"
                  border.width: 1
                  border.color: root.live.counting && !root.paused ? Commons.Color.accent : root.faint
                  anchors.verticalCenter: parent.verticalCenter

                  Text {
                    id: pillText
                    textFormat: Text.PlainText
                    anchors.centerIn: parent
                    text: T.pillText(root.live, root.paused)
                    color: root.live.counting && !root.paused ? Commons.Color.accent : root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                  }
                }
              }

              Text {
                textFormat: Text.PlainText
                width: parent.width
                text: (root.paused ? "Paused · nothing is counted" : T.statusLine(root.live, root.ready)).toUpperCase()
                color: !root.ready && root.error !== "" ? root.urgent : root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                font.letterSpacing: 1.1
                elide: Text.ElideRight
              }
            }
          }

          // ------------------------------------------------- today total
          Item {
            width: parent.width
            implicitHeight: Math.max(totalColumn.implicitHeight, goalRing.visible ? goalRing.height : 0)

            Column {
              id: totalColumn
              anchors.left: parent.left
              anchors.right: goalRing.visible ? goalRing.left : parent.right
              anchors.rightMargin: Style.space(12)
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(4)

              Text {
                textFormat: Text.PlainText
                text: "TODAY"
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                font.letterSpacing: 1.1
              }

              Text {
                textFormat: Text.PlainText
                text: T.duration(root.todayTotal)
                color: root.goal.over ? root.urgent : root.fg
                font.family: root.fontFamily
                font.pixelSize: Style.font.displayLarge
                font.bold: true
              }

              Row {
                width: parent.width
                spacing: Style.space(6)

                Text {
                  textFormat: Text.PlainText
                  visible: root.cmp.trend !== 0
                  text: root.cmp.trend > 0 ? T.GLYPH.up : T.GLYPH.down
                  color: Commons.Color.accent
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                  anchors.verticalCenter: parent.verticalCenter
                }

                Text {
                  textFormat: Text.PlainText
                  width: parent.width - Style.space(20)
                  text: root.r.ok ? root.cmp.text : "Reading your history"
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  wrapMode: Text.WordWrap
                  anchors.verticalCenter: parent.verticalCenter
                }
              }
            }

            // The goal: a ring that fills toward it and turns urgent past it.
            Item {
              id: goalRing
              visible: root.goal.on
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              width: Style.space(64)
              height: width

              Ring {
                anchors.fill: parent
                thickness: Style.space(6)
                tint: root.track
                startDeg: 0
                sweepDeg: 360
              }

              Ring {
                anchors.fill: parent
                thickness: Style.space(6)
                tint: root.goal.over ? root.urgent : Commons.Color.accent
                startDeg: 0
                sweepDeg: Math.max(0.5, root.goal.fraction * 360)
              }

              Text {
                textFormat: Text.PlainText
                anchors.centerIn: parent
                text: Math.round(root.goal.fraction * 100) + "%"
                color: root.goal.over ? root.urgent : root.fg
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
                font.bold: true
              }

              MouseArea {
                id: goalMouse
                anchors.fill: parent
                hoverEnabled: true
              }

              PanelToolTip {
                visible: goalMouse.containsMouse
                text: root.goal.text
                fontFamily: root.fontFamily
              }
            }
          }

          // ------------------------------------------------ messages
          Text {
            textFormat: Text.PlainText
            visible: root.error !== "" && !root.ready
            width: parent.width
            wrapMode: Text.WordWrap
            text: root.error
            color: root.urgent
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
          }

          Text {
            textFormat: Text.PlainText
            visible: root.toast !== ""
            width: parent.width
            wrapMode: Text.WordWrap
            text: root.toast
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
          }

          ButtonGroup {
            visible: root.detail === ""
            options: T.VIEWS
            value: root.view
            foreground: root.fg
            fontFamily: root.fontFamily
            fontSize: Style.font.bodySmall
            focusable: false
            onChanged: function(value) { root.setView(value) }
          }

          // ------------------------------------------------------- day
          Column {
            visible: root.detail === "" && root.view === "day"
            width: parent.width
            spacing: Style.space(14)

            Text {
              textFormat: Text.PlainText
              visible: root.r.ok && root.r.day.total < 60
              width: parent.width
              wrapMode: Text.WordWrap
              text: "Nothing counted yet today. Time counts while an app has focus and you are at the computer."
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
            }

            Item {
              visible: root.segments.length > 0
              width: parent.width
              implicitHeight: Math.max(donut.height, legend.implicitHeight)

              Item {
                id: donut
                width: Style.space(132)
                height: width
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter

                Repeater {
                  model: root.segments
                  Ring {
                    required property var modelData
                    anchors.fill: parent
                    thickness: Style.space(16)
                    tint: modelData.other ? root.restColor : modelData.color
                    startDeg: modelData.start
                    sweepDeg: modelData.sweep
                  }
                }

                Column {
                  anchors.centerIn: parent
                  spacing: 0

                  Text {
                    textFormat: Text.PlainText
                    anchors.horizontalCenter: parent.horizontalCenter
                    text: String(root.r.day.apps.length)
                    color: root.fg
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.heading
                    font.bold: true
                  }

                  Text {
                    textFormat: Text.PlainText
                    anchors.horizontalCenter: parent.horizontalCenter
                    text: root.r.day.apps.length === 1 ? "app" : "apps"
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                  }
                }
              }

              Column {
                id: legend
                anchors.left: donut.right
                anchors.leftMargin: Style.space(18)
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                spacing: Style.space(2)

                Repeater {
                  model: root.segments
                  CursorSurface {
                    id: legendRow
                    required property var modelData
                    width: legend.width
                    implicitHeight: legendName.implicitHeight + Style.space(6)
                    foreground: root.fg
                    hasCursor: legendMouse.containsMouse && !modelData.other

                    Rectangle {
                      id: legendDot
                      anchors.left: parent.left
                      anchors.leftMargin: Style.space(4)
                      anchors.verticalCenter: parent.verticalCenter
                      width: Style.space(8)
                      height: width
                      radius: width / 2
                      color: legendRow.modelData.other ? root.restColor : legendRow.modelData.color
                    }

                    Text {
                      id: legendName
                      textFormat: Text.PlainText
                      anchors.left: legendDot.right
                      anchors.leftMargin: Style.space(8)
                      anchors.right: legendTime.left
                      anchors.rightMargin: Style.space(8)
                      anchors.verticalCenter: parent.verticalCenter
                      text: legendRow.modelData.name
                      color: legendRow.modelData.other ? root.dim : root.fg
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.bodySmall
                      elide: Text.ElideRight
                    }

                    Text {
                      id: legendTime
                      textFormat: Text.PlainText
                      anchors.right: parent.right
                      anchors.rightMargin: Style.space(4)
                      anchors.verticalCenter: parent.verticalCenter
                      text: T.duration(legendRow.modelData.seconds)
                      color: root.dim
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.caption
                    }

                    MouseArea {
                      id: legendMouse
                      anchors.fill: parent
                      hoverEnabled: true
                      cursorShape: legendRow.modelData.other ? Qt.ArrowCursor : Qt.PointingHandCursor
                      onClicked: if (!legendRow.modelData.other) root.openApp(legendRow.modelData.name)
                    }
                  }
                }
              }
            }

            Column {
              visible: root.r.day.total >= 60
              width: parent.width
              spacing: Style.space(6)

              Caption { text: "BY HOUR" }

              HourStrip {
                width: parent.width
                hours: root.r.day.hours
                tint: Commons.Color.accent
                nowHour: root.nowHour
              }

              Text {
                textFormat: Text.PlainText
                width: parent.width
                text: T.insights(root.r, root.nowHour)
                color: root.faint
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                elide: Text.ElideRight
              }
            }
          }

          // ------------------------------------------------------ week
          Column {
            visible: root.detail === "" && root.view === "week"
            width: parent.width
            spacing: Style.space(14)

            Grid {
              id: weekStats
              width: parent.width
              columns: 3
              columnSpacing: Style.space(12)
              readonly property real cell: (width - columnSpacing * 2) / 3

              Stat {
                width: weekStats.cell
                caption: "7 DAYS"
                value: T.duration(root.weekTotal)
                sub: root.weekActive + (root.weekActive === 1 ? " day with use" : " days with use")
              }
              Stat {
                width: weekStats.cell
                caption: "DAILY AVERAGE"
                value: T.duration(root.weekActive > 0 ? root.weekTotal / root.weekActive : 0)
                sub: "On days with use"
              }
              Stat {
                width: weekStats.cell
                caption: "TOP"
                value: root.r.week.apps.length > 0 ? root.r.week.apps[0].name : "—"
                sub: root.r.week.apps.length > 0 ? T.duration(root.r.week.apps[0].seconds) : ""
              }
            }

            WeekChart {
              width: parent.width
              bars: root.weekBars
              stacked: true
            }

            Flow {
              width: parent.width
              spacing: Style.space(12)

              Repeater {
                model: T.categoryTotals(root.r.week.apps)
                Row {
                  required property var modelData
                  spacing: Style.space(6)

                  Rectangle {
                    width: Style.space(8)
                    height: width
                    radius: width / 2
                    color: root.catColor(parent.modelData.category)
                    anchors.verticalCenter: parent.verticalCenter
                  }

                  Text {
                    textFormat: Text.PlainText
                    text: parent.modelData.category + " " + T.duration(parent.modelData.seconds)
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                  }
                }
              }
            }
          }

          // ------------------------------------------------------ year
          Column {
            visible: root.detail === "" && root.view === "year"
            width: parent.width
            spacing: Style.space(14)

            Heatmap {
              width: parent.width
              map: root.heat
            }

            Grid {
              id: yearGrid
              width: parent.width
              columns: 2
              columnSpacing: Style.space(12)
              rowSpacing: Style.space(10)
              readonly property real cell: (width - columnSpacing) / 2

              Stat {
                width: yearGrid.cell
                caption: "52 WEEKS"
                value: T.duration(root.yearStats.total)
                sub: root.r.firstDay !== "" ? "Since " + T.dayLabel(root.r.firstDay) : ""
              }
              Stat {
                width: yearGrid.cell
                caption: "DAILY AVERAGE"
                value: T.duration(root.yearStats.average)
                sub: root.yearStats.active + (root.yearStats.active === 1 ? " day with use" : " days with use")
              }
              Stat {
                width: yearGrid.cell
                caption: "BUSIEST DAY"
                value: root.yearStats.best ? T.duration(root.yearStats.best.seconds) : "—"
                sub: root.yearStats.best ? T.dayLabel(root.yearStats.best.day) : ""
              }
              Stat {
                width: yearGrid.cell
                caption: "STREAK"
                value: root.yearStats.streak + (root.yearStats.streak === 1 ? " day" : " days")
                sub: "Days in a row with use"
              }
            }
          }

          // ------------------------------------------------- top apps
          Column {
            visible: root.detail === "" && root.rows.length > 0
            width: parent.width
            spacing: Style.space(8)

            PanelSectionHeader {
              text: root.view === "week" ? "APPS · 7 DAYS" : (root.view === "year" ? "APPS · 52 WEEKS" : "APPS · TODAY")
              foreground: root.fg
              fontFamily: root.fontFamily
            }

            Column {
              width: parent.width
              spacing: Style.space(2)

              Repeater {
                model: root.rows
                AppRow {
                  required property var modelData
                  required property int index
                  width: parent.width
                  entry: modelData
                  navIndex: index
                }
              }
            }
          }

          // --------------------------------------------- one app's week
          Column {
            visible: root.detail !== ""
            width: parent.width
            spacing: Style.space(14)

            Item {
              width: parent.width
              implicitHeight: Math.max(backButton.implicitHeight, appTitle.implicitHeight)

              Button {
                id: backButton
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                iconText: T.GLYPH.back
                text: "Back"
                tooltipText: "Back to the list (Left or B)"
                foreground: root.fg
                fontFamily: root.fontFamily
                fontSize: Style.font.bodySmall
                onClicked: root.closeApp()
              }

              Text {
                id: appTitle
                textFormat: Text.PlainText
                anchors.left: backButton.right
                anchors.leftMargin: Style.space(10)
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                text: root.detail
                color: root.fg
                font.family: root.fontFamily
                font.pixelSize: Style.font.heading
                font.bold: true
                elide: Text.ElideRight
              }
            }

            Grid {
              id: appGrid
              width: parent.width
              columns: 3
              columnSpacing: Style.space(12)
              readonly property real cell: (width - columnSpacing * 2) / 3

              Stat {
                width: appGrid.cell
                caption: "TODAY"
                value: T.duration(root.app ? root.app.days.length > 0 ? root.app.days[root.app.days.length - 1].total : 0 : 0)
              }
              Stat {
                width: appGrid.cell
                caption: "7 DAYS"
                value: T.duration(root.app ? root.app.week : 0)
              }
              Stat {
                width: appGrid.cell
                caption: "30 DAYS"
                value: T.duration(root.app ? root.app.month : 0)
              }
            }

            WeekChart {
              width: parent.width
              bars: root.app ? T.weekBars(root.app.days, root.r.today) : []
              stacked: false
              tint: root.catColor(root.app ? root.app.category : "Other")
            }

            Column {
              width: parent.width
              spacing: Style.space(6)

              Caption { text: "TODAY BY HOUR" }

              HourStrip {
                width: parent.width
                hours: root.app ? root.app.hours : []
                tint: root.catColor(root.app ? root.app.category : "Other")
                nowHour: root.nowHour
              }
            }

            Column {
              width: parent.width
              spacing: Style.space(8)

              Caption { text: "CATEGORY" }

              ButtonGroup {
                options: T.CATEGORIES.map(function(c) { return { value: c, label: c, tooltip: "Count " + root.detail + " as " + c } })
                value: root.app ? root.app.category : ""
                foreground: root.fg
                fontFamily: root.fontFamily
                fontSize: Style.font.caption
                focusable: false
                onChanged: function(value) { root.setCategory(value) }
              }
            }
          }

          // -------------------------------------------------- privacy
          PanelSeparator { foreground: root.fg }

          Column {
            width: parent.width
            spacing: Style.space(10)

            PanelSectionHeader {
              text: "PRIVACY"
              foreground: root.fg
              fontFamily: root.fontFamily
            }

            Flow {
              width: parent.width
              spacing: Style.space(8)

              Button {
                text: root.paused ? "Resume" : "Pause"
                iconText: root.paused ? T.GLYPH.play : T.GLYPH.pause
                tooltipText: root.paused ? "Count time again (P)" : "Count nothing until you resume (P)"
                bordered: true
                foreground: root.fg
                fontFamily: root.fontFamily
                onClicked: root.setPaused(!root.paused)
              }

              Button {
                text: "Forget last hour"
                iconText: T.GLYPH.forget
                tooltipText: "Delete what counted in the last 60 minutes"
                bordered: true
                enabled: root.ready
                foreground: root.fg
                fontFamily: root.fontFamily
                onClicked: root.forgetHour()
              }

              Button {
                text: root.confirmForget ? "Really forget today" : "Forget today"
                iconText: T.GLYPH.forget
                tooltipText: "Delete everything counted today (click twice)"
                bordered: true
                enabled: root.ready
                foreground: root.confirmForget ? root.urgent : root.fg
                fontFamily: root.fontFamily
                onClicked: root.forgetToday()
              }
            }

            Text {
              textFormat: Text.PlainText
              width: parent.width
              wrapMode: Text.WordWrap
              text: "Kept on this computer only: app names and minutes per hour, never window titles or sites."
              color: root.faint
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
            }
          }

          // ------------------------------------------------- settings
          PanelSeparator { foreground: root.fg }

          Column {
            width: parent.width
            spacing: Style.space(10)

            Item {
              width: parent.width
              implicitHeight: settingsHeader.implicitHeight

              PanelSectionHeader {
                id: settingsHeader
                text: "SETTINGS"
                foreground: root.fg
                fontFamily: root.fontFamily
              }

              Text {
                textFormat: Text.PlainText
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                text: root.settingsOpen ? "\u{F0143}" : "\u{F0140}"
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.icon
              }

              MouseArea {
                anchors.fill: parent
                cursorShape: Qt.PointingHandCursor
                onClicked: {
                  root.settingsOpen = !root.settingsOpen
                  if (root.settingsOpen) root.scrollIntoView(settingsHeader)
                }
              }
            }

            Column {
              visible: root.settingsOpen
              width: parent.width
              spacing: Style.space(10)

              NumberField {
                id: goalField
                width: parent.width
                label: "Daily goal in minutes (0 is off)"
                value: root.goalMinutes
                from: 0
                to: 1440
                stepSize: 15
                foreground: root.fg
                accent: Commons.Color.accent
                fontFamily: root.fontFamily
                onModified: function(value) { root.persist({ goalMinutes: T.clampInt(value, 0, 1440, 0) }) }
              }

              OptionToggle {
                label: "Tell me when I pass it"
                description: "One notification a day, the first time today's total goes over the goal"
                checked: root.nudge
                onClicked: root.persist({ nudge: !root.nudge })
              }

              NumberField {
                id: breakField
                width: parent.width
                label: "Break reminder after minutes (0 is off)"
                value: root.breakMinutes
                from: 0
                to: 240
                stepSize: 5
                foreground: root.fg
                accent: Commons.Color.accent
                fontFamily: root.fontFamily
                onModified: function(value) { root.persist({ breakMinutes: T.clampInt(value, 0, 240, 0) }) }
              }

              NumberField {
                id: idleField
                width: parent.width
                label: "Away after minutes without input"
                value: root.idleMinutes
                from: 1
                to: 30
                foreground: root.fg
                accent: Commons.Color.accent
                fontFamily: root.fontFamily
                onModified: function(value) { root.persist({ idleMinutes: T.clampInt(value, 1, 30, 5) }) }
              }

              OptionToggle {
                label: "Games count while away"
                description: "A controller is not input to the desktop, so a focused game keeps counting"
                checked: root.gamesIdle
                onClicked: root.persist({ gamesIdle: !root.gamesIdle })
              }

              OptionToggle {
                label: "Name what runs in terminals"
                description: "Claude Code, Neovim, SSH and other known commands count on their own; anything else counts as the terminal"
                checked: root.terminals
                onClicked: root.persist({ terminals: !root.terminals })
              }

              OptionToggle {
                label: "Total in the bar"
                description: "Today's time beside the glyph"
                checked: root.showTotal
                onClicked: root.persist({ showTotal: !root.showTotal })
              }
            }

            Text {
              textFormat: Text.PlainText
              width: parent.width
              elide: Text.ElideMiddle
              text: "~/.local/share/auxxed.screentime/usage.db · middle click the bar to pause"
              color: root.faint
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
            }
          }
        }
      }
    }
  }

  // ------------------------------------------------------------- components

  component Caption: Text {
    textFormat: Text.PlainText
    color: root.dim
    font.family: root.fontFamily
    font.pixelSize: Style.font.caption
    font.bold: true
    font.letterSpacing: 1.1
  }

  // An arc of a ring, clockwise from 12 o'clock.
  component Ring: Shape {
    id: ring
    property real thickness: 8
    property color tint: root.fg
    property real startDeg: 0
    property real sweepDeg: 360
    preferredRendererType: Shape.CurveRenderer

    ShapePath {
      strokeColor: ring.tint
      strokeWidth: ring.thickness
      fillColor: "transparent"
      capStyle: ShapePath.FlatCap

      PathAngleArc {
        centerX: ring.width / 2
        centerY: ring.height / 2
        radiusX: (ring.width - ring.thickness) / 2
        radiusY: (ring.height - ring.thickness) / 2
        startAngle: ring.startDeg - 90
        sweepAngle: Math.min(359.99, ring.sweepDeg)
      }
    }
  }

  component Stat: Item {
    id: stat
    property string caption: ""
    property string value: ""
    property string sub: ""

    implicitHeight: statColumn.implicitHeight

    Column {
      id: statColumn
      width: parent.width
      spacing: Style.space(2)

      Text {
        textFormat: Text.PlainText
        width: parent.width
        text: stat.caption
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: true
        font.letterSpacing: 1.1
        elide: Text.ElideRight
      }

      Text {
        textFormat: Text.PlainText
        width: parent.width
        text: stat.value
        color: root.fg
        font.family: root.fontFamily
        font.pixelSize: Style.font.subtitle
        elide: Text.ElideRight
      }

      Text {
        textFormat: Text.PlainText
        visible: stat.sub !== ""
        width: parent.width
        text: stat.sub
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        elide: Text.ElideRight
      }
    }
  }

  component OptionToggle: Toggle {
    width: parent ? parent.width : implicitWidth
    foreground: root.fg
    accent: Commons.Color.accent
    fontFamily: root.fontFamily
    titleSize: Style.font.body
  }

  // 24 bars for the hours of a day; the current hour is outlined.
  component HourStrip: Item {
    id: strip
    property var hours: []
    property color tint: Commons.Color.accent
    property int nowHour: -1
    readonly property var bars: T.hourBars(hours, nowHour)
    readonly property real gap: Style.space(2)
    readonly property real barWidth: (width - gap * 23) / 24
    readonly property real barHeight: Style.space(40)
    property int hovered: -1

    implicitHeight: barHeight + stripLabels.implicitHeight + Style.space(4)

    Repeater {
      model: strip.bars
      Item {
        required property var modelData
        required property int index
        x: index * (strip.barWidth + strip.gap)
        width: strip.barWidth
        height: strip.barHeight

        Rectangle {
          anchors.fill: parent
          radius: Math.min(2, width / 2)
          color: root.track
          border.width: parent.modelData.now ? 1 : 0
          border.color: root.faint
        }

        Rectangle {
          anchors.bottom: parent.bottom
          width: parent.width
          height: parent.modelData.seconds > 0 ? Math.max(2, parent.height * parent.modelData.fraction) : 0
          radius: Math.min(2, width / 2)
          color: strip.tint
          opacity: strip.hovered === parent.index ? 1 : 0.85
          Behavior on height { NumberAnimation { duration: Style.duration(260); easing.type: Easing.OutCubic } }
        }
      }
    }

    Text {
      id: hourProbe
      textFormat: Text.PlainText
      visible: false
      text: "00:00"
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
    }

    Item {
      id: stripLabels
      y: strip.barHeight + Style.space(4)
      width: parent.width
      implicitHeight: hourProbe.implicitHeight

      Repeater {
        model: [0, 6, 12, 18]
        Text {
          required property var modelData
          textFormat: Text.PlainText
          x: modelData * (strip.barWidth + strip.gap)
          text: T.hourLabel(modelData)
          color: root.faint
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
        }
      }
    }

    MouseArea {
      id: stripMouse
      width: parent.width
      height: strip.barHeight
      hoverEnabled: true
      onPositionChanged: function(mouse) {
        strip.hovered = Math.max(0, Math.min(23, Math.floor(mouse.x / (strip.barWidth + strip.gap))))
      }
      onExited: strip.hovered = -1
    }

    PanelToolTip {
      visible: stripMouse.containsMouse && strip.hovered >= 0
      x: Math.max(0, Math.min(strip.width - width, strip.hovered * (strip.barWidth + strip.gap) - width / 2))
      y: -height - Style.space(4)
      text: strip.hovered >= 0
        ? T.hourLabel(strip.hovered) + " · " + T.duration(strip.bars[strip.hovered].seconds) : ""
      fontFamily: root.fontFamily
    }
  }

  // Seven day columns, today in full colour, optionally stacked by category.
  component WeekChart: Item {
    id: chart
    property var bars: []
    property bool stacked: true
    property color tint: Commons.Color.accent
    readonly property real chartHeight: Style.space(96)
    readonly property real gap: Style.space(8)
    readonly property real colWidth: bars.length > 0 ? (width - gap * (bars.length - 1)) / bars.length : 0

    implicitHeight: chartHeight + dayLabelProbe.implicitHeight * 2 + Style.space(8)

    Text {
      id: dayLabelProbe
      textFormat: Text.PlainText
      visible: false
      text: "Mon"
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
    }

    Repeater {
      model: chart.bars
      Item {
        id: col
        required property var modelData
        required property int index
        x: index * (chart.colWidth + chart.gap)
        width: chart.colWidth
        height: chart.implicitHeight

        Text {
          textFormat: Text.PlainText
          anchors.horizontalCenter: parent.horizontalCenter
          y: barArea.y - height - Style.space(2)
          visible: col.modelData.total >= 60
          text: T.duration(col.modelData.total)
          color: col.modelData.today ? root.fg : root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
        }

        Item {
          id: barArea
          y: dayLabelProbe.implicitHeight + Style.space(2) + chart.chartHeight - barBody.height
          width: parent.width
          height: barBody.height

          Item {
            id: barBody
            width: parent.width
            height: col.modelData.total > 0 ? Math.max(3, chart.chartHeight * col.modelData.fraction) : 2
            clip: true

            Rectangle {
              anchors.fill: parent
              visible: col.modelData.total <= 0
              color: root.track
              radius: 1
            }

            Rectangle {
              anchors.fill: parent
              visible: !chart.stacked && col.modelData.total > 0
              radius: Math.min(3, width / 4)
              color: chart.tint
              opacity: col.modelData.today ? 1 : 0.6
            }

            Column {
              visible: chart.stacked
              anchors.bottom: parent.bottom
              width: parent.width
              opacity: col.modelData.today ? 1 : 0.6

              Repeater {
                model: col.modelData.stack.slice().reverse()
                Rectangle {
                  required property var modelData
                  width: parent.width
                  height: col.modelData.total > 0 ? barBody.height * modelData.seconds / col.modelData.total : 0
                  color: root.catColor(modelData.category)
                }
              }
            }
          }
        }

        Text {
          textFormat: Text.PlainText
          anchors.horizontalCenter: parent.horizontalCenter
          y: dayLabelProbe.implicitHeight + Style.space(6) + chart.chartHeight
          text: col.modelData.label
          color: col.modelData.today ? root.fg : root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          font.bold: col.modelData.today
        }
      }
    }
  }

  // 53 Monday-first week columns; darker is more. One mouse area for all
  // 371 cells keeps it cheap.
  component Heatmap: Item {
    id: hm
    property var map: null
    readonly property var columns: map ? map.columns : []
    readonly property real gap: Style.space(2)
    readonly property real cell: columns.length > 0 ? Math.floor((width - gap * (columns.length - 1)) / columns.length * 10) / 10 : 0
    readonly property real gridTop: monthProbe.implicitHeight + Style.space(4)
    property var hoveredCell: null

    implicitHeight: gridTop + cell * 7 + gap * 6 + Style.space(8) + legendRow.implicitHeight

    function shade(level) {
      if (level < 0) return "transparent"
      if (level === 0) return root.track
      return Qt.rgba(Commons.Color.accent.r, Commons.Color.accent.g, Commons.Color.accent.b, [0, 0.3, 0.5, 0.75, 1][level])
    }

    Text {
      id: monthProbe
      textFormat: Text.PlainText
      visible: false
      text: "Jan"
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
    }

    Repeater {
      model: hm.map ? hm.map.months : []
      Text {
        required property var modelData
        textFormat: Text.PlainText
        x: modelData.column * (hm.cell + hm.gap)
        visible: x + implicitWidth <= hm.width
        text: modelData.label
        color: root.faint
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
      }
    }

    Repeater {
      model: hm.columns
      Column {
        id: weekCol
        required property var modelData
        required property int index
        x: index * (hm.cell + hm.gap)
        y: hm.gridTop
        spacing: hm.gap

        Repeater {
          model: weekCol.modelData
          Rectangle {
            required property var modelData
            width: hm.cell
            height: hm.cell
            radius: Math.min(2, hm.cell / 3)
            color: hm.shade(modelData.level)
            border.width: modelData.today ? 1 : 0
            border.color: root.fg
          }
        }
      }
    }

    MouseArea {
      id: hmMouse
      y: hm.gridTop
      width: parent.width
      height: hm.cell * 7 + hm.gap * 6
      hoverEnabled: true
      onPositionChanged: function(mouse) {
        var c = Math.floor(mouse.x / (hm.cell + hm.gap))
        var r = Math.floor(mouse.y / (hm.cell + hm.gap))
        hm.hoveredCell = c >= 0 && c < hm.columns.length && r >= 0 && r < 7 && hm.columns[c][r].level >= 0
          ? { col: c, row: r, cell: hm.columns[c][r] } : null
      }
      onExited: hm.hoveredCell = null
    }

    PanelToolTip {
      visible: hmMouse.containsMouse && hm.hoveredCell !== null
      x: hm.hoveredCell ? Math.max(0, Math.min(hm.width - width, hm.hoveredCell.col * (hm.cell + hm.gap) - width / 2)) : 0
      y: hm.hoveredCell ? hm.gridTop + hm.hoveredCell.row * (hm.cell + hm.gap) - height - Style.space(4) : 0
      text: hm.hoveredCell ? T.dayLabel(hm.hoveredCell.cell.day) + " · " + T.duration(hm.hoveredCell.cell.seconds) : ""
      fontFamily: root.fontFamily
    }

    Row {
      id: legendRow
      anchors.right: parent.right
      y: hm.gridTop + hm.cell * 7 + hm.gap * 6 + Style.space(8)
      spacing: Style.space(4)

      Text {
        textFormat: Text.PlainText
        text: root.goalMinutes > 0 ? "Under goal" : "Less"
        color: root.faint
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        anchors.verticalCenter: parent.verticalCenter
      }

      Repeater {
        model: [0, 1, 2, 3, 4]
        Rectangle {
          required property var modelData
          width: Math.max(6, hm.cell)
          height: width
          radius: Math.min(2, width / 3)
          color: hm.shade(modelData)
          anchors.verticalCenter: parent.verticalCenter
        }
      }

      Text {
        textFormat: Text.PlainText
        text: root.goalMinutes > 0 ? "Over goal" : "More"
        color: root.faint
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        anchors.verticalCenter: parent.verticalCenter
      }
    }
  }

  component AppRow: CursorSurface {
    id: rowItem
    property var entry: null
    property int navIndex: -1
    // Today's rows wear their donut colour; the week and year rows their
    // category's, like the stacked bars.
    readonly property color tone: !entry ? root.dim
      : (root.view === "day" ? (navIndex < root.colors.length ? root.colors[navIndex] : root.restColor) : root.catColor(entry.category))

    hasCursor: root.keyboardNav && root.cursorIndex === navIndex
    foreground: root.fg
    implicitHeight: rowColumn.implicitHeight + Style.space(12)
    onHasCursorChanged: if (hasCursor) root.scrollIntoView(rowItem)

    MouseArea {
      id: rowMouse
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onEntered: {
        root.keyboardNav = true
        root.cursorIndex = rowItem.navIndex
      }
      onClicked: if (rowItem.entry) root.openApp(rowItem.entry.name)
    }

    PanelToolTip {
      visible: rowMouse.containsMouse && rowItem.entry !== null
      text: rowItem.entry ? rowItem.entry.category + " · click for its week (Enter)" : ""
      fontFamily: root.fontFamily
    }

    Text {
      id: rowGlyph
      textFormat: Text.PlainText
      anchors.left: parent.left
      anchors.leftMargin: Style.space(8)
      anchors.top: rowColumn.top
      width: Style.space(20)
      horizontalAlignment: Text.AlignHCenter
      text: rowItem.entry ? T.GLYPH[rowItem.entry.category] || T.GLYPH.Other : ""
      color: rowItem.tone
      font.family: root.fontFamily
      font.pixelSize: Style.font.icon
    }

    Column {
      id: rowColumn
      anchors.left: rowGlyph.right
      anchors.leftMargin: Style.space(8)
      anchors.right: parent.right
      anchors.rightMargin: Style.space(10)
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(5)

      Item {
        width: parent.width
        implicitHeight: rowName.implicitHeight

        Text {
          id: rowName
          textFormat: Text.PlainText
          anchors.left: parent.left
          anchors.right: rowTime.left
          anchors.rightMargin: Style.space(8)
          text: rowItem.entry ? rowItem.entry.name : ""
          color: root.fg
          font.family: root.fontFamily
          font.pixelSize: Style.font.body
          elide: Text.ElideRight
        }

        Text {
          id: rowTime
          textFormat: Text.PlainText
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          text: rowItem.entry ? T.duration(rowItem.entry.seconds) : ""
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
        }
      }

      Rectangle {
        width: parent.width
        height: Style.space(3)
        radius: height / 2
        color: root.track

        Rectangle {
          width: rowItem.entry ? Math.max(height, parent.width * rowItem.entry.fraction) : 0
          height: parent.height
          radius: parent.radius
          color: rowItem.tone
          Behavior on width { NumberAnimation { duration: Style.duration(260); easing.type: Easing.OutCubic } }
        }
      }
    }
  }
}
