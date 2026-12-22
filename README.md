# Screen Time (for Hyprland & Omarchy)

**Event-driven, zero-polling, privacy-first screen time tracking for Linux/Hyprland — compact local SQLite history, idle rollback, media/game awareness, 52-week heatmap, standalone CLI/Waybar/systemd support, and an Omarchy bar panel.**

Website: **https://auxxed.github.io/omarchy-screentime/**

### Standalone Hyprland / Waybar Quick Start (No Omarchy Needed)

```bash
git clone https://github.com/Auxxed/omarchy-screentime.git
cd omarchy-screentime
./bin/screentime-cli --install-service   # install & start systemd user daemon

./bin/screentime-cli                     # today's total & top apps
./bin/screentime-cli --week              # 7-day summary
./bin/screentime-cli --waybar            # Waybar JSON {text, tooltip, class}
./bin/screentime-cli --json              # full day/week/year report JSON
```

---

Where your time goes, per app, kept on this computer.

- **Bar:** a donut glyph and today's total (`4h 12m`), dim. The tooltip lists the top three apps and how you stand against your goal. Past the goal the glyph takes the accent colour. Left click opens the panel, middle click pauses counting.
- **Panel:** today's total against your 7-day average, and a goal ring when you set a goal. Then three views:
  - **Day:** a donut of today by app (top six plus the rest, in colours derived from the theme's accent), the hours of the day, and a line of facts (busiest hour, the leading category, how many apps).
  - **Week:** the last 7 days as bars stacked by category (Games, Code, Web, Chat, Media, Other), the week's total, the daily average and the top app.
  - **Year:** a 52-week heatmap, GitHub-style, with the year's total, the daily average, the busiest day and your streak.
  - Every view lists its top apps with bars. Click one, or press Enter on it, for **its own week**: today, 7 days, 30 days, a bar per day, its hours today, and its category, which you can change.
- **Daily goal:** optional. A ring that fills toward it and turns urgent past it, and one notification the first time each day you pass it.
- **Break reminder:** optional. A notification after N minutes on screen without a two-minute gap.
- **Privacy controls:** pause (it stays paused across restarts), forget the last hour, forget today (click twice).

## Why it beats the screen time plugins on the marketplace

I read the four most popular ones: agx.screen-time (38 stars), rimuru.screentime, io.github.ricky.screentime and yass-gr.screen-time. This plugin keeps their best ideas and fixes what they get wrong.

| | Them | This one |
| --- | --- | --- |
| Following focus | agx and rimuru spawn a Python resolver every 2.5–5 s while a terminal is focused; ricky samples every few seconds and runs `ss` for network use | No polling. One daemon reads Hyprland's event socket and asks for the focused window only when focus changes. A burst of focus changes (an alt-tab storm) asks once. A terminal's command is looked at again only when its title changes (the title is never kept) and at each 20 s write. Nothing is spawned while you work. |
| Storage | agx rewrites a whole-history JSON file in `~/.config` after every focus switch; others keep JSON too | sqlite (stdlib), one row per app per hour: one or two MB a year. Written every 20 s while counting, and on exit. Reports take a few ms on a year of data. |
| Shell reloads | Lose whatever wasn't saved | A reload kills the daemon outright. The next one picks up the gap (same boot, same app, under 45 s), so a reload loses nothing. |
| Away from the computer | agx keeps counting until the screensaver starts | IdleMonitor stops counting after 5 minutes without input (you can change it) and **takes those 5 minutes back**. |
| Watching or playing | Counted as idle, or not handled | Counting goes on while you're away if media plays in the focused app (MPRIS, matched to the window), the window shows a video or game (Hyprland's content type), it holds an idle inhibitor (Wayland's, or a logind one taken by the app or a child such as `systemd-inhibit --what=idle`), or it's a game (a controller isn't desktop input; this can be turned off). |
| Locked or asleep | Partly | Never counted. Sleep can't count, because time is measured on the monotonic clock. A lock is noticed when you come back from idle, and then checked every 5 s until you unlock, only while it's locked. The screensaver window doesn't count. |
| Names | ricky stores the browser site and the terminal's working directory; rimuru stores the project folder | Window titles are never stored or kept. Terminals name a short whitelist of commands (Claude Code, Neovim, SSH, btop, Lazygit and others); anything else counts as the terminal, so your own scripts' names stay private. Steam games come from their app manifest (`steam_app_<id>`, or `SteamAppId` in the game's environment); a non-Steam game has the name you gave it in the Steam library (only the id and the name are read from `shortcuts.vdf`). A game Lutris started has its Lutris name (`GAME_NAME` in its environment). One with no name in either (`steam_app_default`) counts generically as `Steam game` rather than reading executable paths or folders. Installer and redistributable windows count together as `Installer`. Browsers and browser web-app/PWA windows count as the browser (or `Web App`), never per site. Everything else uses its desktop file's Name, found by the window class or, failing that, by the process name (a JVM app's class is its main class: `com-nuvio-app-MainKt` is Nuvio). With no desktop file the class is tidied: the last part of an application id that says something (`org.telegram.desktop` is Telegram). |
| Day, week, year | agx: donut, 52-week trend, yearly overview | All three, plus each app's own week, and a heatmap that follows your goal when you have one. |
| Theme | Some hard-code colours | Every colour comes from the theme: the accent, hues stepped around it, and the foreground's dim and faint tints. |

Not taken: yass's overlay that covers an over-budget app's window until midnight, which is heavy-handed for a personal desktop (a goal and a nudge do the job here), and ricky's per-app network use.

## Exactly what is stored

`~/.local/share/auxxed.screentime/usage.db` (sqlite; data folder enforced `0700`, database, lock, and SQLite sidecar files enforced `0600` on every start, symlinks refused):

- `usage`: local date, hour (0–23), app name, category, seconds. Example: `2026-10-20 | 14 | Claude Code | Code | 1820`.
- `state`: one row recording where counting stood at the last write (app name, time, boot id), so the next daemon can pick up after a reload.
- `alias`: old app name, the name it has now. When an app gets a better name (1.0.1 renamed `Com nuvio app MainKt` to Nuvio), its history is not rewritten: reports read the old rows under the new name. Delete the row and the old name is back.

That's everything. No window titles, no URLs or sites (including browser web-app/PWA windows, which count as the browser or `Web App`), no file names, no directory names, no command arguments. Rows older than about two years are pruned when the daemon starts. The panel's settings (goal, category changes, paused) live on the bar entry in `~/.config/omarchy/shell.json`.

To look at the data yourself:

```
sqlite3 ~/.local/share/auxxed.screentime/usage.db 'SELECT * FROM usage ORDER BY day DESC, hour DESC LIMIT 20'
/usr/bin/python3 -I -S ~/.config/omarchy/plugins/auxxed.screentime/bridge/screentime.py report   # the panel's report as JSON
/usr/bin/python3 -I -S ~/.config/omarchy/plugins/auxxed.screentime/bridge/screentime.py resolve  # what the focused window counts as
```

## When time counts

All of these must hold:

1. Counting isn't paused.
2. The session isn't locked.
3. An app has focus (the screensaver, portals and the polkit agent don't count).
4. You've had input within the "away" time (5 min), **or** the focused app plays media, shows a video or game, holds an idle inhibitor, or is a game.

A film with no input for 30 minutes counts while it plays in the focused app. Paused, it stops after the away time, and that time is taken back.

## Keys in the panel

| Key | Does |
| --- | --- |
| ← → | Day, Week, Year (← goes back from an app) |
| D W Y | Day, Week, Year |
| ↑ ↓ | Move through the apps |
| Enter | Open the app under the cursor |
| B | Back from an app |
| P | Pause or resume |
| Esc | Close |

## IPC

```
omarchy-shell screentime open | close | toggle
omarchy-shell screentime status    # JSON: counting or why not, the app, today's seconds, locked, media
omarchy-shell screentime today     # JSON: today's seconds and text, the goal, the top 10 apps
omarchy-shell screentime pause     # stop counting until resume (saved)
omarchy-shell screentime resume
```

IPC can't delete anything. Forgetting is only in the panel.

## Settings

In the panel under Settings, saved on the bar entry: daily goal (minutes, 0 is off), goal notification, break reminder (minutes, 0 is off), away after (1–30 min), games count while away, name what runs in terminals, total in the bar. Category changes are made per app in its own view.

## How it works

- `bridge/screentime.py` (Python standard library only) is one long-running daemon, owned by the plugin's Service. The Service restarts it with backoff (1, 2, 4 … 60 s) and sends one notification if it keeps failing. Only one daemon can run at a time (a lock file).
- The daemon reads `$XDG_RUNTIME_DIR/hypr/$HYPRLAND_INSTANCE_SIGNATURE/.socket2.sock` (`activewindowv2`, `windowtitlev2`, `closewindow`, `fullscreen`, `focusedmon`) and asks `.socket.sock` for `j/activewindow` (what `hyprctl -j activewindow` answers) when focus settles. It doesn't run hyprctl or any other program.
- The Service tells the daemon, over its stdin, what only the shell can see: idle (Quickshell `IdleMonitor`, respecting inhibitors), media (Quickshell MPRIS, matched to the focused window by the browser's pid in the bus name, or by desktop entry and identity), the lock (`omarchy-shell lock isLocked`, asked only on return from idle and while locked), and the settings.
- Cost at rest: no timers or processes while you work. The daemon wakes on focus events and every 20 s while counting, once a minute while you're away with an app in focus (to see whether it started keeping the screen awake), and once an hour otherwise. About 18 MB RSS and well under 1 % CPU.

## Tests

```
python3 -I tests/test_bridge.py      # fake Hyprland sockets, fake /proc, fake desktop files and Steam library
python3 -I tests/test_hardening.py   # plain-text QML, absolute argv, no shell, no network, parameterised SQL
node tests/test_screen.js            # formatting, donut segments, week bars, heatmap levels, goal, media matching
```

## Removing

```
omarchy plugin remove auxxed.screentime
rm -r ~/.local/share/auxxed.screentime     # the history, if you don't want it kept
```

## License

MIT
