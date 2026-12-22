#!/usr/bin/python3 -I
"""Screen time bridge for the bar widget. Standard library only.

    screentime.py daemon     long-running: follows Hyprland's focus and counts
                             time per app into the database; reads commands
                             as JSON lines on stdin, writes JSON lines on stdout
    screentime.py report     one report as one JSON object (what the panel
                             shows), read from the database
    screentime.py resolve    the focused window's app name and category, as
                             the daemon would count it (for checking names)

Nothing polls the compositor. Hyprland announces every focus change on its
event socket (.socket2.sock); only then is the focused window asked for once
on the request socket (.socket.sock, the same answer `hyprctl -j
activewindow` gives). A write happens every 20 s while time is counting, so a
crash loses at most that.

What is stored: per local day and hour, per app name, the seconds it was
focused, and its category. Window titles are never stored, and never kept:
the app name comes from the window class, the desktop file, the command in
the foreground of a terminal (a short whitelist; anything else counts as
the terminal), a Steam game's app manifest, or the name a game was given in
the Lutris library or, for a non-Steam game, the Steam library (one that has
none there counts generically as "Steam game"; its program and folders are
never read). Browsers and browser web-app
windows count as the browser (or "Web App"), never per site.

The daemon's stdin commands (one JSON object per line):

    {"cmd": "idle", "idle": true, "since": 1790000000}   idle since then
    {"cmd": "idle", "idle": false}
    {"cmd": "media", "playing": true}     media plays in the focused app
    {"cmd": "lock", "locked": true}
    {"cmd": "pause", "paused": true}
    {"cmd": "config", "gamesIdle": true, "terminals": true,
     "overrides": {"Obsidian": "Code"}}
    {"cmd": "report", "app": "Discord"}   the app's own week too (optional)
    {"cmd": "forget", "what": "today" | "hour"}

and what it says (one JSON object per line): {"ev": "ready"}, {"ev": "live",
...} on every change and every write while counting, {"ev": "report", ...},
{"ev": "forgot", ...} and {"ev": "error", "message": ...}.
"""

import datetime
import errno
import fcntl
import json
import math
import os
import re
import select
import signal
import socket
import sqlite3
import stat
import sys
import time

# Nothing may be written into the plugin folder: the shell reloads the
# plugin whenever it changes.
sys.dont_write_bytecode = True

VERSION = 1
FLUSH_EVERY = 20.0
JUMP = 5.0
JOURNAL_SPAN = 65 * 60
KEEP_DAYS = 800
RESUME_GAP = 45.0
TITLE_SETTLE = 1.0
FOCUS_SETTLE = 0.1
LINE_MAX = 64 * 1024
REPLY_MAX = 4 << 20
HYPR_TIMEOUT = 2.0
FILE_MAX = 256 * 1024
NAME_MAX = 40
APPS_MAX = 60
DESKTOP_MAX = 4000
RESCAN_EVERY = 30.0
IDLE_LOOK_EVERY = 60.0

CATEGORIES = ("Games", "Code", "Web", "Chat", "Media", "Other")
CONTROLS = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff<>&]")
DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
ADDRESS_RE = re.compile(r"(?:0x)?[0-9a-fA-F]{1,16}")


def clean(value, limit=NAME_MAX):
    """value as a short display name: no controls, bidi marks or markup."""
    if not isinstance(value, str):
        return ""
    return " ".join(CONTROLS.sub("", value).split())[:limit].strip()


def emit(obj, out=None):
    out = out or sys.stdout
    try:
        out.write(json.dumps(obj, separators=(",", ":")) + "\n")
        out.flush()
    except (BrokenPipeError, ValueError):
        raise SystemExit(0)


def day_hour(wall):
    t = time.localtime(wall)
    return "%04d-%02d-%02d" % (t.tm_year, t.tm_mon, t.tm_mday), t.tm_hour


def next_hour(wall):
    """The first local hour boundary after wall."""
    t = time.localtime(wall)
    return math.floor(wall) - t.tm_min * 60 - t.tm_sec + 3600


def day_key(wall):
    return day_hour(wall)[0]


def shift_day(day, delta):
    """day plus delta calendar days via exact Gregorian date arithmetic."""
    return (datetime.date.fromisoformat(day) + datetime.timedelta(days=delta)).isoformat()


# ------------------------------------------------------------------ names

# Terminals, by the process that owns the window.
TERMINAL_COMMS = {
    "foot", "footclient", "alacritty", "kitty", "ghostty", "wezterm-gui", "wezterm", "konsole",
    "xterm", "urxvt", "st", "rio", "tilix", "terminator", "gnome-terminal-", "gnome-terminal-server",
    "kgx", "contour", "blackbox", "ptyxis", "xfce4-terminal", "termite", "sakura", "lxterminal",
    "mate-terminal", "terminology", "waveterm", "warp",
}
TERMINAL_CLASSES = {
    "foot", "footclient", "alacritty", "kitty", "ghostty", "com.mitchellh.ghostty", "org.wezfurlong.wezterm",
    "wezterm", "org.kde.konsole", "konsole", "xterm", "urxvt", "st", "rio", "org.gnome.console",
    "org.gnome.terminal", "org.gnome.ptyxis", "com.raggesilver.blackbox", "org.omarchy.terminal", "kgx",
}
TERMINAL_NAMES = {
    "foot": "Foot", "footclient": "Foot", "alacritty": "Alacritty", "kitty": "kitty", "ghostty": "Ghostty",
    "wezterm-gui": "WezTerm", "wezterm": "WezTerm", "konsole": "Konsole", "xterm": "XTerm", "rio": "Rio",
}

# What runs in a terminal's foreground, by command name: the only commands
# that get their own name. Anything else counts as the terminal itself.
COMMANDS = {
    "claude": ("Claude Code", "Code"), "codex": ("Codex", "Code"), "opencode": ("OpenCode", "Code"),
    "gemini": ("Gemini CLI", "Code"), "aider": ("Aider", "Code"), "crush": ("Crush", "Code"),
    "copilot": ("Copilot CLI", "Code"), "cursor-agent": ("Cursor Agent", "Code"), "goose": ("Goose", "Code"),
    "amp": ("Amp", "Code"), "grok": ("Grok CLI", "Code"), "qwen": ("Qwen Code", "Code"),
    "nvim": ("Neovim", "Code"), "vim": ("Vim", "Code"), "vi": ("Vim", "Code"), "hx": ("Helix", "Code"),
    "helix": ("Helix", "Code"), "nano": ("Nano", "Code"), "micro": ("Micro", "Code"), "emacs": ("Emacs", "Code"),
    "kak": ("Kakoune", "Code"),
    "ssh": ("SSH", "Code"), "mosh": ("SSH", "Code"), "mosh-client": ("SSH", "Code"),
    "lazygit": ("Lazygit", "Code"), "gitui": ("GitUI", "Code"), "tig": ("tig", "Code"), "git": ("Git", "Code"),
    "lazydocker": ("Lazydocker", "Code"), "docker": ("Docker", "Code"), "k9s": ("k9s", "Code"),
    "python": ("Python", "Code"), "python3": ("Python", "Code"), "ipython": ("Python", "Code"),
    "node": ("Node.js", "Code"), "bun": ("Bun", "Code"), "deno": ("Deno", "Code"), "cargo": ("Cargo", "Code"),
    "make": ("make", "Code"), "npm": ("npm", "Code"), "pnpm": ("pnpm", "Code"), "uv": ("uv", "Code"),
    "go": ("Go", "Code"), "gdb": ("GDB", "Code"), "sqlite3": ("SQLite", "Code"), "psql": ("psql", "Code"),
    "man": ("man", "Code"), "tmux": ("tmux", "Code"), "zellij": ("Zellij", "Code"),
    "btop": ("btop", "Other"), "htop": ("htop", "Other"), "top": ("top", "Other"), "nvtop": ("nvtop", "Other"),
    "yazi": ("Yazi", "Other"), "ranger": ("ranger", "Other"), "lf": ("lf", "Other"), "nnn": ("nnn", "Other"),
    "mc": ("Midnight Commander", "Other"), "impala": ("Impala", "Other"), "bluetui": ("bluetui", "Other"),
    "wiremix": ("Wiremix", "Other"),
    "ncspot": ("ncspot", "Media"), "spotify_player": ("spotify_player", "Media"), "cmus": ("cmus", "Media"),
    "ncmpcpp": ("ncmpcpp", "Media"), "mpv": ("mpv", "Media"), "cava": ("cava", "Media"),
    "weechat": ("WeeChat", "Chat"), "irssi": ("Irssi", "Chat"), "aerc": ("aerc", "Chat"),
    "neomutt": ("NeoMutt", "Chat"), "newsboat": ("Newsboat", "Web"), "w3m": ("w3m", "Web"),
}
SHELLS = {"bash", "zsh", "fish", "sh", "dash", "nu", "ksh", "tcsh", "csh", "xonsh", "elvish", "osh", "ysh"}
INTERPRETERS = {"node", "nodejs", "python", "python3", "ruby", "perl", "deno", "bun"}

# Browsers and browser --app / PWA windows count as the browser, never per site.
BROWSERS = (
    ("brave", "Brave"), ("chromium", "Chromium"), ("ungoogled-chromium", "Chromium"),
    ("google-chrome", "Chrome"), ("chrome", "Chrome"),
    ("firefox", "Firefox"), ("org.mozilla.firefox", "Firefox"), ("zen", "Zen"), ("librewolf", "LibreWolf"),
    ("microsoft-edge", "Edge"), ("msedge", "Edge"), ("vivaldi", "Vivaldi"), ("helium", "Helium"),
    ("thorium", "Thorium"), ("opera", "Opera"), ("floorp", "Floorp"), ("waterfox", "Waterfox"),
    ("qutebrowser", "qutebrowser"), ("org.gnome.epiphany", "Web"), ("epiphany", "Web"),
)
# Chromium --app / generic webapp classes that didn't match a known browser
# prefix still collapse to "Web App" so hostnames never leak as app labels.
WEBAPP_CLASS_RE = re.compile(r"(?:^|[-._])webapp(?:$|[-._])|__|://", re.IGNORECASE)

LABELS = {
    "Steam": "Games", "Lutris": "Games", "Heroic Games Launcher": "Games", "RetroArch": "Games",
    "Moonlight": "Games", "GeForce NOW": "Games", "Discord": "Chat", "Vesktop": "Chat", "Signal": "Chat",
    "Telegram": "Chat", "Telegram Desktop": "Chat", "Slack": "Chat", "Element": "Chat", "WhatsApp": "Chat",
    "Spotify": "Media", "YouTube": "Media", "mpv Media Player": "Media", "Media Player": "Media", "VLC media player": "Media",
    "OBS Studio": "Media", "Visual Studio Code": "Code", "Code": "Code", "Cursor": "Code", "Zed": "Code",
    "Neovim": "Code", "Claude Code": "Code",
}

DESKTOP_CATEGORIES = (
    ("Game", "Games"), ("Development", "Code"), ("IDE", "Code"), ("TextEditor", "Code"),
    ("TerminalEmulator", "Code"), ("WebBrowser", "Web"), ("InstantMessaging", "Chat"), ("Chat", "Chat"),
    ("IRCClient", "Chat"), ("Email", "Chat"), ("VideoConference", "Chat"), ("AudioVideo", "Media"),
    ("Video", "Media"), ("Audio", "Media"), ("Music", "Media"), ("Player", "Media"),
)

# Windows that are not time spent in an app.
IGNORED = re.compile(r"(?:org\.omarchy\.screensaver|xdg-desktop-portal.*|hyprland-share-picker|"
                     r"org\.omarchy\.lock.*|polkit.*|hyprpolkitagent|(?:org\.)?quickshell)$", re.IGNORECASE)

STEAM_CLASS = re.compile(r"steam_app_(\d{1,10})$", re.IGNORECASE)
# What installers and redistributables call their windows: time spent, but
# neither a game nor an app of its own.
INSTALLER = re.compile(r"is-[0-9a-z]{5}\.tmp|setup\.tmp|\{[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\}"
                       r"|vc_?redist[\w.]{0,20}\.exe|dx(?:web|w)?setup\.exe", re.IGNORECASE)
ACF_NAME = re.compile(r'"name"\s+"([^"\n]{1,200})"')
# Steam makes up ids from here up for games added to the library by hand and
# keeps their names in shortcuts.vdf. Only the id and the name are read.
SHORTCUT_FROM = 1 << 31
SHORTCUT = re.compile(rb"\x02appid\x00(.{4})\x01appname\x00([^\x00]{1,400})\x00", re.IGNORECASE | re.DOTALL)
# How long a game's name that was not found stays not found.
NAME_RETRY = 120.0
LIBRARY_PATH = re.compile(r'"path"\s+"([^"\n]{1,512})"')


# How an application id starts, the parts of one that do not name the app,
# and the processes that run somebody else's program.
ID_PREFIXES = ("org", "com", "io", "net", "dev", "app", "de", "fr", "info", "me", "page")
JVM_PREFIXES = ("org", "com", "io", "net", "dev")
GENERIC_PARTS = {"main", "app", "application", "launcher", "client", "desktop", "gui", "ui", "linux"}
RUNTIMES = {"java", "python", "python3", "node", "electron", "bwrap", "flatpak", "wine", "wine64", "wineserver",
            "wine-preloader", "wine64-preloader", "sh", "bash", "gjs", "perl", "ruby", "mono", "dotnet", "apprun"}


def legacy_class_name(cls):
    """What 1.0.0 called a window no desktop entry names. Kept only to find
    the history rows that belong under the name such a window has now."""
    name = clean(cls, 80)
    if not name or "/" in name or "\\" in name or "://" in name:
        return ""
    if "." in name:
        parts = [p for p in name.split(".") if p]
        if len(parts) >= 2 and parts[0].lower() in ID_PREFIXES:
            name = parts[-1]
    name = name.replace("_", " ").replace("-", " ").strip()
    if not name:
        return ""
    return clean(name[0].upper() + name[1:])


def pretty_class(cls):
    """A readable name from a bare window class: io.github.lgse.Strata reads
    as Strata, org.telegram.desktop as Telegram, yad as Yad, and a JVM app's
    main class (com-nuvio-app-MainKt) as Nuvio. Path-like or URL-like classes
    are rejected so directory names, filenames, and sites never leak."""
    name = clean(cls, 80)
    if not name or "/" in name or "\\" in name or "://" in name:
        return ""
    parts = [p for p in name.split(".") if p]
    hyphens = [p for p in name.split("-") if p]
    if "." not in name and len(hyphens) >= 3 and hyphens[0].lower() in JVM_PREFIXES:
        parts = hyphens
    if len(parts) >= 2 and parts[0].lower() in ID_PREFIXES:
        name = parts[-1]
        for part in reversed(parts[1:]):
            # MainKt is what Kotlin calls the class around a file's main().
            stem = part[:-2] if part.endswith("Kt") and len(part) > 2 else part
            if stem.lower() not in GENERIC_PARTS:
                name = stem
                break
    name = name.replace("_", " ").replace("-", " ").strip()
    if not name:
        return ""
    return clean(name[0].upper() + name[1:])


def command_label(name):
    """(label, category) for a terminal's foreground command, or None."""
    return COMMANDS.get(name)


def process_name(args, comm):
    """The command name for a process: /usr/bin/nvim is nvim, -bash is bash,
    and an interpreter given a script (node /usr/bin/claude) is the script."""
    args = [a for a in args if a]
    if not args:
        return comm
    first = os.path.basename(args[0]).lstrip("-")
    if first in INTERPRETERS or re.fullmatch(r"python3(?:\.\d+)?", first):
        rest = args[1:]
        if len(rest) >= 2 and rest[0] == "-m":
            return rest[1].split(".")[0]
        if rest and not rest[0].startswith("-"):
            return re.sub(r"\.(?:js|mjs|cjs|py|rb|pl)$", "", os.path.basename(rest[0])) or first
        return "python" if first.startswith("python") else first
    return first or comm


def browser_name(cls):
    low = (cls or "").lower()
    for prefix, name in BROWSERS:
        if low == prefix or low.startswith(prefix + "-") or low.startswith(prefix + "."):
            return name
    return None


def is_webapp_class(cls):
    """Whether a window class looks like a browser --app / PWA / webapp window."""
    return bool(cls and WEBAPP_CLASS_RE.search(cls))


def desktop_category(categories):
    for key, cat in DESKTOP_CATEGORIES:
        if key in categories:
            return cat
    return None


def parse_desktop(text):
    """The [Desktop Entry] fields this needs: Name, StartupWMClass,
    Categories, Exec, and whether it is hidden."""
    out = {"name": "", "wmclass": "", "categories": [], "exec": "", "hidden": False, "type": ""}
    section = False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line == "[Desktop Entry]"
            continue
        if not section or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if key == "Name" and not out["name"]:
            out["name"] = clean(value)
        elif key == "StartupWMClass":
            out["wmclass"] = value
        elif key == "Categories":
            out["categories"] = [c for c in value.split(";") if c]
        elif key == "Exec":
            out["exec"] = value
        elif key == "Type":
            out["type"] = value
        elif key == "Hidden" and value.lower() == "true":
            out["hidden"] = True
    return out


def parse_acf_name(text):
    m = ACF_NAME.search(text or "")
    return clean(m.group(1)) if m else ""


def read_small(path, limit=FILE_MAX):
    try:
        with open(path, "rb") as fh:
            data = fh.read(limit + 1)
    except OSError:
        return None
    if len(data) > limit:
        return None
    return data


class Desktop:
    """Desktop entries, by window class and by desktop id. Read once, again
    only when a folder changed."""

    def __init__(self, dirs):
        self.dirs = list(dirs)
        self.by_class = {}
        self.by_id = {}
        self.stamp = None
        self.checked = -1e9

    def _stamp(self):
        out = []
        for d in self.dirs:
            try:
                out.append(os.stat(d).st_mtime_ns)
            except OSError:
                out.append(0)
        return tuple(out)

    def refresh(self, now=None):
        now = time.monotonic() if now is None else now
        if self.stamp is not None and now - self.checked < RESCAN_EVERY:
            return
        self.checked = now
        stamp = self._stamp()
        if stamp == self.stamp:
            return
        self.stamp = stamp
        self.by_class, self.by_id = {}, {}
        seen = 0
        for d in self.dirs:
            try:
                names = sorted(os.listdir(d))
            except OSError:
                continue
            for fname in names:
                if not fname.endswith(".desktop") or seen >= DESKTOP_MAX:
                    continue
                seen += 1
                data = read_small(os.path.join(d, fname), 64 * 1024)
                if data is None:
                    continue
                entry = parse_desktop(data.decode("utf-8", "replace"))
                if not entry["name"] or entry["hidden"] or (entry["type"] and entry["type"] != "Application"):
                    continue
                ident = fname[:-8].lower()
                self.by_id.setdefault(ident, entry)
                if "." in ident:
                    self.by_id.setdefault("." + ident.rsplit(".", 1)[-1], entry)
                if entry["wmclass"]:
                    self.by_class.setdefault(entry["wmclass"].lower(), entry)

    def lookup(self, cls):
        self.refresh()
        low = (cls or "").lower()
        if not low:
            return None
        return (self.by_class.get(low) or self.by_id.get(low)
                or (self.by_id.get("." + low.rsplit(".", 1)[-1]) if "." in low else None))


class Proc:
    """The few /proc facts the names need, from a root that tests can fake."""

    def __init__(self, root="/proc", dev="/dev"):
        self.root = root
        self.dev = dev

    def stat(self, pid):
        """(comm, ppid, tty_nr, tpgid) or None."""
        data = read_small(os.path.join(self.root, str(pid), "stat"), 4096)
        if not data:
            return None
        text = data.decode("utf-8", "replace")
        try:
            comm = text[text.index("(") + 1:text.rindex(")")]
            fields = text[text.rindex(")") + 1:].split()
            return comm, int(fields[1]), int(fields[4]), int(fields[5])
        except (ValueError, IndexError):
            return None

    def comm(self, pid):
        data = read_small(os.path.join(self.root, str(pid), "comm"), 256)
        return data.decode("utf-8", "replace").strip() if data else ""

    def cmdline(self, pid):
        data = read_small(os.path.join(self.root, str(pid), "cmdline"), 64 * 1024)
        return data.decode("utf-8", "replace").split("\0") if data else []

    def environ_value(self, pid, keys):
        """The first of keys set in the process environment; nothing else of
        the environment is kept."""
        data = read_small(os.path.join(self.root, str(pid), "environ"), FILE_MAX)
        if not data:
            return ""
        found = {}
        for item in data.split(b"\0"):
            key, sep, value = item.partition(b"=")
            if sep and key.decode("ascii", "replace") in keys:
                found[key.decode("ascii")] = value.decode("utf-8", "replace")
        for key in keys:
            if found.get(key):
                return found[key]
        return ""

    def children(self, pid):
        out = []
        tasks = os.path.join(self.root, str(pid), "task")
        try:
            tids = os.listdir(tasks)
        except OSError:
            return out
        for tid in tids[:512]:
            data = read_small(os.path.join(tasks, tid, "children"), 64 * 1024)
            if data:
                out.extend(int(x) for x in data.split() if x.isdigit())
        return out

    def descendants(self, pid, depth=4, limit=400):
        found, frontier = [], [pid]
        for _ in range(depth):
            nxt = []
            for p in frontier:
                nxt.extend(self.children(p))
            if not nxt:
                break
            found.extend(nxt)
            frontier = nxt
            if len(found) > limit:
                break
        return found[:limit]

    def pty_seen(self, tty_nr):
        """When the pty was last read from (its device's atime): the window
        typed into last."""
        major = (tty_nr >> 8) & 0xFFF
        minor = (tty_nr & 0xFF) | ((tty_nr >> 12) & 0xFFF00)
        try:
            return os.stat(os.path.join(self.dev, "pts", str((major - 136) * 256 + minor))).st_atime
        except OSError:
            return 0.0

    def foreground(self, pid):
        """The command name in the foreground of the terminal process pid,
        or "" when it cannot be told."""
        ptys = {}
        for child in self.descendants(pid):
            st = self.stat(child)
            if not st:
                continue
            _comm, _ppid, tty, tpgid = st
            # Only ptys (majors 136-143).
            if tty and tpgid > 0 and 136 <= ((tty >> 8) & 0xFFF) <= 143:
                ptys.setdefault(tty, tpgid)
        if not ptys:
            return ""
        tty = max(ptys, key=lambda t: (self.pty_seen(t), -t)) if len(ptys) > 1 else next(iter(ptys))
        lead = ptys[tty]
        return process_name(self.cmdline(lead), self.comm(lead))


class Resolver:
    """Window -> (app name, category, kind)."""

    def __init__(self, proc, desktop, steam_roots):
        self.proc = proc
        self.desktop = desktop
        self.steam_roots = list(steam_roots)
        self.terminals = True
        self.cache = {}
        self.games = {}
        self.missed = {}

    def forget(self, address):
        self.cache.pop(address, None)

    def shortcut_name(self, appid):
        """The name a non-Steam game has in the Steam library."""
        want = int(appid).to_bytes(4, "little")
        for root in self.steam_roots:
            base = os.path.join(os.path.dirname(root), "userdata")
            try:
                users = sorted(os.listdir(base))[:32]
            except OSError:
                continue
            for user in users:
                if not user.isdigit():
                    continue
                data = read_small(os.path.join(base, user, "config", "shortcuts.vdf")) or b""
                for found, name in SHORTCUT.findall(data):
                    if found == want:
                        return clean(name.decode("utf-8", "replace"))
        return ""

    def steam_name(self, appid):
        """A game's name in the Steam library, or "". One that is not there
        is looked for again later: the daemon outlives an install."""
        if self.games.get(appid):
            return self.games[appid]
        if appid in self.missed and time.monotonic() - self.missed[appid] < NAME_RETRY:
            return ""
        name = self.shortcut_name(appid) if SHORTCUT_FROM <= int(appid) < 1 << 32 else self.manifest_name(appid)
        if name:
            self.games[appid] = name
        else:
            self.missed[appid] = time.monotonic()
        return name

    def manifest_name(self, appid):
        roots = list(self.steam_roots)
        for root in list(roots):
            data = read_small(os.path.join(root, "libraryfolders.vdf"))
            if data:
                for path in LIBRARY_PATH.findall(data.decode("utf-8", "replace")):
                    extra = os.path.join(path, "steamapps")
                    if extra not in roots:
                        roots.append(extra)
        name = ""
        for root in roots:
            data = read_small(os.path.join(root, "appmanifest_%s.acf" % appid))
            if data:
                name = parse_acf_name(data.decode("utf-8", "replace"))
                if name:
                    break
        return name

    def lutris_game(self, pid):
        """A game Lutris started: the name it has in the Lutris library, which
        Lutris puts in the game's environment. Its folders are not read."""
        if pid <= 0 or not self.proc.environ_value(pid, ("LUTRIS_GAME_UUID",)):
            return None
        name = clean(self.proc.environ_value(pid, ("GAME_NAME",)))
        return {"app": name, "category": "Games", "kind": "game"} if name else None

    def resolve(self, win, fresh=False):
        if not win or not win.get("cls"):
            return None
        key = win.get("address", "")
        if not fresh and key in self.cache and self.cache[key][0] == (win["cls"], win.get("pid", 0)):
            return self.cache[key][1]
        out = self._resolve(win)
        if key:
            self.cache[key] = ((win["cls"], win.get("pid", 0)), out)
            if len(self.cache) > 256:
                self.cache.pop(next(iter(self.cache)))
        return out

    def _resolve(self, win):
        cls = win["cls"]
        pid = win.get("pid", 0)
        if IGNORED.match(cls):
            return None
        m = STEAM_CLASS.match(cls)
        if m:
            name = self.steam_name(m.group(1))
            return {"app": name or "Steam game", "category": "Games", "kind": "game"}
        if cls.lower().startswith("steam_app_"):
            # A non-Steam Proton shortcut has no Steam app id: count it
            # generically rather than reading executable paths or folders.
            return self.lutris_game(pid) or {"app": "Steam game", "category": "Games", "kind": "game"}
        browser = browser_name(cls)
        if browser:
            return {"app": browser, "category": "Web", "kind": "browser"}
        if is_webapp_class(cls):
            return {"app": "Web App", "category": "Web", "kind": "browser"}
        if INSTALLER.fullmatch(cls):
            return {"app": "Installer", "category": "Other", "kind": "app"}
        comm = self.proc.comm(pid) if pid > 0 else ""
        entry = self.desktop.lookup(cls)
        if comm in TERMINAL_COMMS or cls.lower() in TERMINAL_CLASSES:
            term = (entry["name"] if entry and cls.lower() in TERMINAL_CLASSES else "") \
                or TERMINAL_NAMES.get(comm) or (self.desktop.lookup(comm) or {}).get("name") or pretty_class(cls)
            if self.terminals and pid > 0:
                found = command_label(self.proc.foreground(pid))
                if found:
                    return {"app": found[0], "category": found[1], "kind": "terminal"}
            return {"app": term, "category": "Code", "kind": "terminal"}
        if pid > 0 and not entry:
            lutris = self.lutris_game(pid)
            if lutris:
                return lutris
            appid = self.proc.environ_value(pid, ("SteamAppId", "SteamGameId"))
            if appid.isdigit() and appid != "0":
                name = self.steam_name(appid) if len(appid) <= 10 else ""
                return {"app": name or pretty_class(cls) or "Steam game", "category": "Games", "kind": "game"}
            # A non-Steam game's own id is the top half of its SteamGameId.
            gameid = self.proc.environ_value(pid, ("SteamGameId",))
            if gameid.isdigit() and 10 < len(gameid) <= 20:
                name = self.steam_name(str(int(gameid) >> 32))
                if name:
                    return {"app": name, "category": "Games", "kind": "game"}
        named_by_class = entry is not None
        if not entry and comm and comm.lower() not in RUNTIMES:
            # No desktop entry claims this class (a JVM app's is its main
            # class), but the process may be named like one: Nuvio, nuvio.desktop.
            entry = self.desktop.lookup(comm)
        if entry:
            name = entry["name"]
            out = {"app": name, "category": LABELS.get(name) or desktop_category(entry["categories"]) or "Other",
                   "kind": "app"}
        else:
            name = pretty_class(cls)
            if not name:
                return None
            out = {"app": name, "category": LABELS.get(name, "Other"), "kind": "app"}
        was = "" if named_by_class else legacy_class_name(cls)
        if was and was != out["app"]:
            # History counted under the old name reads under this one.
            out["was"] = was
        return out


def holds_idle_inhibitor(proc, root, pid):
    """Whether pid, or a process below it, holds a logind idle inhibitor.
    A player with no Wayland inhibitor of its own keeps the screen awake
    this way (systemd-inhibit --what=idle), and Hyprland never hears of it."""
    try:
        names = os.listdir(root)
    except OSError:
        return False
    for name in names[:256]:
        if not name.isdigit():
            continue
        data = read_small(os.path.join(root, name), 4096)
        if not data:
            continue
        fields = {}
        for line in data.decode("utf-8", "replace").splitlines():
            key, sep, value = line.partition("=")
            if sep:
                fields[key] = value.strip().strip('"')
        if fields.get("MODE") != "block" or "idle" not in fields.get("WHAT", "").split(":"):
            continue
        holder = fields.get("PID", "")
        at = int(holder) if holder.isdigit() and len(holder) <= 8 else 0
        for _ in range(8):
            if at <= 1:
                break
            if at == pid:
                return True
            st = proc.stat(at)
            if not st:
                break
            at = st[1]
    return False


# ---------------------------------------------------------------- hyprland

def hypr_dir():
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
    if not runtime or not sig or "/" in sig:
        return ""
    return os.path.join(runtime, "hypr", sig)


class Hypr:
    def __init__(self, directory):
        self.dir = directory

    def request(self, command):
        """One request-socket call, parsed as JSON, or None."""
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(HYPR_TIMEOUT)
        try:
            sock.connect(os.path.join(self.dir, ".socket.sock"))
            sock.sendall(command.encode("ascii"))
            data = bytearray()
            deadline = time.monotonic() + HYPR_TIMEOUT
            while time.monotonic() < deadline:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                data += chunk
                if len(data) > REPLY_MAX:
                    return None
            return json.loads(data.decode("utf-8", "replace"))
        except (OSError, ValueError, RecursionError):
            return None
        finally:
            sock.close()

    def active(self):
        raw = self.request("j/activewindow")
        return window_from(raw)

    def events(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.connect(os.path.join(self.dir, ".socket2.sock"))
        sock.setblocking(False)
        return sock


def window_from(raw):
    """The fields of a Hyprland client that matter here. The title is not
    one of them."""
    if not isinstance(raw, dict):
        return None
    cls = raw.get("class") if isinstance(raw.get("class"), str) else ""
    if not cls:
        cls = raw.get("initialClass") if isinstance(raw.get("initialClass"), str) else ""
    if not cls:
        return None
    pid = raw.get("pid")
    address = raw.get("address") if isinstance(raw.get("address"), str) else ""
    content = raw.get("contentType") if raw.get("contentType") in ("none", "photo", "video", "game") else "none"
    return {
        "address": address if ADDRESS_RE.fullmatch(address) else "",
        "cls": cls[:200],
        "pid": pid if isinstance(pid, int) and not isinstance(pid, bool) and 0 < pid < 1 << 22 else 0,
        "content": content,
        "inhibit": raw.get("inhibitingIdle") is True,
        "fullscreen": raw.get("fullscreen") not in (0, False, None),
    }


# ----------------------------------------------------------------- storage

SCHEMA = """
CREATE TABLE IF NOT EXISTS usage (
  day TEXT NOT NULL,
  hour INTEGER NOT NULL,
  app TEXT NOT NULL,
  category TEXT NOT NULL,
  seconds INTEGER NOT NULL,
  PRIMARY KEY (day, hour, app)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS state (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS alias (
  old TEXT PRIMARY KEY,
  name TEXT NOT NULL
) WITHOUT ROWID;
"""


DB_SIDECARS = ("-wal", "-shm", "-journal")


def open_private_dir(directory):
    """Ensure directory exists, is not a symlink, is owned by the current user,
    and has mode 0700. Returns an open O_DIRECTORY file descriptor."""
    target = directory.rstrip("/") or "/"
    try:
        os.lstat(target)
    except FileNotFoundError:
        parent = os.path.dirname(target)
        if parent and parent != target:
            os.makedirs(parent, exist_ok=True)
        old = os.umask(0o077)
        try:
            os.mkdir(target, 0o700)
        except FileExistsError:
            pass
        finally:
            os.umask(old)
    dfd = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        st = os.fstat(dfd)
        if not stat.S_ISDIR(st.st_mode):
            raise OSError(errno.ENOTDIR, "Not a directory", target)
        if st.st_uid != os.geteuid():
            raise PermissionError(errno.EPERM, "Data directory is not owned by the current user", target)
        os.fchmod(dfd, 0o700)
    except BaseException:
        os.close(dfd)
        raise
    return dfd


def secure_private_file(dfd, name, create=False):
    """Open name inside dir_fd dfd without following symlinks, verify it is a
    regular file owned by the current user, tighten its mode to 0600, and
    return the open file descriptor (or None if create is False and missing)."""
    flags = os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    if create:
        flags |= os.O_RDWR | os.O_CREAT
    else:
        flags |= os.O_RDONLY
    old = os.umask(0o077) if create else None
    try:
        fd = os.open(name, flags, 0o600, dir_fd=dfd)
    except FileNotFoundError:
        if not create:
            return None
        raise
    finally:
        if old is not None:
            os.umask(old)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(errno.EINVAL, "Not a regular file", name)
        if st.st_uid != os.geteuid():
            raise PermissionError(errno.EPERM, "File is not owned by the current user", name)
        os.fchmod(fd, 0o600)
    except BaseException:
        os.close(fd)
        raise
    return fd


class Store:
    """Seconds per (local day, hour, app). One small row per app per hour."""

    def __init__(self, path):
        self.path = path
        self.db = None
        directory = os.path.dirname(path)
        name = os.path.basename(path)
        if not name:
            raise OSError(errno.EINVAL, "Invalid database path", path)
        dfd = open_private_dir(directory) if directory else os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            fd = secure_private_file(dfd, name, create=True)
            os.close(fd)
            for suffix in DB_SIDECARS:
                sfd = secure_private_file(dfd, name + suffix, create=False)
                if sfd is not None:
                    os.close(sfd)
            old_umask = os.umask(0o077)
            try:
                self.db = sqlite3.connect(path, timeout=5, isolation_level=None)
                self.db.execute("PRAGMA journal_mode=WAL")
                self.db.execute("PRAGMA synchronous=NORMAL")
                self.db.executescript(SCHEMA)
            except BaseException:
                if self.db is not None:
                    self.close()
                raise
            finally:
                os.umask(old_umask)
            for suffix in ("",) + DB_SIDECARS:
                sfd = secure_private_file(dfd, name + suffix, create=False)
                if sfd is not None:
                    os.close(sfd)
        finally:
            os.close(dfd)

    def close(self):
        try:
            self.db.close()
        except sqlite3.Error:
            pass

    def gone(self):
        """Whether the database file was deleted or replaced under the open
        handle (writes would then go nowhere)."""
        try:
            return not stat.S_ISREG(os.lstat(self.path).st_mode)
        except OSError:
            return True

    def add(self, day, hour, app, category, seconds):
        if seconds <= 0:
            return
        self.db.execute(
            "INSERT INTO usage(day, hour, app, category, seconds) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(day, hour, app) DO UPDATE SET seconds = seconds + excluded.seconds, "
            "category = excluded.category",
            (day, hour, app, category, int(seconds)))

    def take(self, day, hour, app, seconds):
        if seconds <= 0:
            return
        self.db.execute("UPDATE usage SET seconds = MAX(0, seconds - ?) WHERE day = ? AND hour = ? AND app = ?",
                        (int(seconds), day, hour, app))
        self.db.execute("DELETE FROM usage WHERE day = ? AND hour = ? AND app = ? AND seconds <= 0",
                        (day, hour, app))

    def set_state(self, key, value):
        self.db.execute("INSERT INTO state(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (key, json.dumps(value)))

    def get_state(self, key):
        row = self.db.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
        if not row or len(row[0]) > 4096:
            return None
        try:
            value = json.loads(row[0])
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    def set_alias(self, old, name):
        """Rows counted under old belong to name from now on. Flattens
        transitive chains (a -> old -> name becomes a -> name) and forbids cycles."""
        if not old or not name or old == name:
            return
        self.db.execute("DELETE FROM alias WHERE old = ?", (name,))
        self.db.execute("UPDATE alias SET name = ? WHERE name = ?", (name, old))
        self.db.execute("DELETE FROM alias WHERE old = name")
        self.db.execute("INSERT INTO alias(old, name) VALUES (?, ?) "
                        "ON CONFLICT(old) DO UPDATE SET name = excluded.name", (old, name))

    def aliases(self):
        return dict(self.db.execute("SELECT old, name FROM alias LIMIT 2000").fetchall())

    def merged(self, rows, names=None):
        """(app, category, seconds) rows with old names folded into the
        names they have now, the most time first."""
        names = self.aliases() if names is None else names
        out = {}
        for app, category, seconds in rows:
            now = names.get(app, app)
            entry = out.setdefault(now, [now, category, 0])
            if app == now:
                entry[1] = category
            entry[2] += int(seconds)
        return sorted(out.values(), key=lambda e: (-e[2], e[0]))

    def forget_day(self, day):
        self.db.execute("DELETE FROM usage WHERE day = ?", (day,))

    def prune(self, today, keep=KEEP_DAYS):
        self.db.execute("DELETE FROM usage WHERE day < ?", (shift_day(today, -keep),))

    def day_apps(self, day):
        return self.merged(self.db.execute("SELECT app, category, SUM(seconds) FROM usage WHERE day = ? "
                                           "GROUP BY app", (day,)).fetchall())

    def report(self, today, overrides=None, app=None):
        overrides = overrides or {}
        names = self.aliases()

        def cat(name, stored):
            over = overrides.get(name)
            return over if over in CATEGORIES else stored

        out = {"today": today}
        rows = self.db.execute("SELECT hour, app, category, seconds FROM usage WHERE day = ?", (today,)).fetchall()
        hours = [0] * 24
        apps = {}
        for hour, raw, stored, secs in rows:
            if 0 <= hour < 24:
                hours[hour] += secs
            name = names.get(raw, raw)
            entry = apps.setdefault(name, [name, cat(name, stored), 0])
            if raw == name:
                entry[1] = cat(name, stored)
            entry[2] += secs
        day_list = sorted(apps.values(), key=lambda e: (-e[2], e[0]))[:APPS_MAX]
        out["day"] = {"total": sum(hours), "hours": hours, "apps": day_list}

        week_first = shift_day(today, -6)
        avg_first = shift_day(today, -7)
        days = [shift_day(today, -i) for i in range(6, -1, -1)]
        per = {d: {"day": d, "total": 0, "categories": {}} for d in days}
        week_rows = self.db.execute(
            "SELECT day, app, category, SUM(seconds) FROM usage WHERE day >= ? AND day <= ? GROUP BY day, app",
            (week_first, today)).fetchall()
        # Resolve canonical category per app across the week so aliased rows match week.apps
        week_apps = {}
        for _d, raw, stored, secs in week_rows:
            canon = names.get(raw, raw)
            entry = week_apps.setdefault(canon, [canon, stored, 0])
            if raw == canon:
                entry[1] = stored
            entry[2] += int(secs)
        for d, raw, stored, secs in week_rows:
            if d in per:
                canon = names.get(raw, raw)
                c = cat(canon, week_apps[canon][1])
                per[d]["total"] += secs
                per[d]["categories"][c] = per[d]["categories"].get(c, 0) + secs
        week_app_list = [[a, cat(a, c), s] for a, c, s in sorted(week_apps.values(), key=lambda e: (-e[2], e[0]))[:APPS_MAX]]
        out["week"] = {"days": [per[d] for d in days], "apps": week_app_list}

        year_first = shift_day(today, -370)
        year_app_first = shift_day(today, -364)
        year = self.db.execute("SELECT day, SUM(seconds) FROM usage WHERE day >= ? AND day <= ? GROUP BY day "
                               "ORDER BY day", (year_first, today)).fetchall()
        used = [int(s) for d, s in year if avg_first <= d < today and s > 0]
        out["avg7"] = int(round(sum(used) / len(used))) if used else 0
        out["avgDays"] = len(used)
        year_app_rows = self.db.execute(
            "SELECT app, category, SUM(seconds) FROM usage WHERE day >= ? AND day <= ? GROUP BY app",
            (year_app_first, today)).fetchall()
        out["year"] = {"first": year_first, "days": [[d, int(s)] for d, s in year if s > 0],
                       "apps": [[a, cat(a, c), s] for a, c, s in self.merged(year_app_rows, names)[:12]]}
        first = self.db.execute("SELECT MIN(day) FROM usage").fetchone()[0]
        out["firstDay"] = first or ""

        if app:
            rows = self.db.execute("SELECT day, category, SUM(seconds) FROM usage WHERE (app = ? OR app IN "
                                   "(SELECT old FROM alias WHERE name = ?)) AND day >= ? AND day <= ? "
                                   "GROUP BY day ORDER BY day", (app, app, shift_day(today, -29), today)).fetchall()
            by_day = {d: s for d, _c, s in rows}
            own = self.db.execute("SELECT category FROM usage WHERE app = ? ORDER BY day DESC, hour DESC LIMIT 1",
                                  (app,)).fetchone()
            stored = own[0] if own else (rows[-1][1] if rows else "Other")
            hours_today = [0] * 24
            for hour, secs in self.db.execute("SELECT hour, seconds FROM usage WHERE day = ? AND (app = ? OR app IN "
                                              "(SELECT old FROM alias WHERE name = ?))", (today, app, app)):
                if 0 <= hour < 24:
                    hours_today[hour] += secs
            out["app"] = {
                "name": app,
                "category": cat(app, stored),
                "natural": stored,
                "days": [[d, int(by_day.get(d, 0))] for d in days],
                "week": int(sum(by_day.get(d, 0) for d in days)),
                "month": int(sum(by_day.values())),
                "hours": hours_today,
            }
        return out


# ----------------------------------------------------------------- tracker

class Tracker:
    """Decides whether time counts, and writes it.

    Time counts while an app has focus and nothing stops it: paused, the
    session locked, or the user idle (unless media plays in the focused
    app, it shows a video or game, it holds an idle inhibitor, or it is a
    game and games count while idle). Elapsed time is measured on the
    monotonic clock, which stands still while the machine sleeps."""

    def __init__(self, store, clock=None):
        self.store = store
        self.clock = clock or (lambda: (time.time(), time.monotonic()))
        self.paused = False
        self.locked = False
        self.idle = False
        self.media = False
        self.games_idle = True
        self.overrides = {}
        self.window = None
        self.app = None
        self.span = None
        self.journal = []
        self.boot = ""

    def category(self, app=None):
        app = app or self.app
        if not app:
            return ""
        over = self.overrides.get(app["app"])
        return over if over in CATEGORIES else app["category"]

    def keep_awake(self):
        w = self.window or {}
        return bool(self.media or w.get("content") in ("video", "game") or w.get("inhibit")
                    or (self.games_idle and self.app and self.category() == "Games"))

    def reason(self):
        if self.paused:
            return "paused"
        if self.locked:
            return "locked"
        if not self.app:
            return "nothing"
        if self.idle and not self.keep_awake():
            return "idle"
        return ""

    def counting(self):
        return self.reason() == ""

    def sync(self):
        wall, mono = self.clock()
        want = self.app["app"] if self.counting() else None
        if self.span and (want is None or want != self.span["app"] or self.category() != self.span["category"]):
            self.close(wall, mono)
        if want and not self.span:
            self.span = {"app": want, "category": self.category(), "wall": wall, "mono": mono, "carry": 0.0}

    def set_focus(self, window, app):
        self.window = window
        self.app = app
        self.sync()

    def flush(self):
        """Write what has counted since the last write."""
        if not self.span:
            return
        wall, mono = self.clock()
        self._write(wall, mono)

    def credit(self, app, category, start, seconds):
        """Count seconds for app from wall time start, split at the hours."""
        at = start
        left = int(seconds)
        while left > 0:
            edge = next_hour(at)
            part = min(left, max(1, int(edge - at)))
            day, hour = day_hour(at)
            self.store.add(day, hour, app, category, part)
            self.journal.append((day, hour, app, at, at + part))
            at += part
            left -= part

    def _write(self, wall, mono):
        s = self.span
        elapsed = max(0.0, mono - s["mono"]) + s["carry"]
        whole = math.floor(elapsed)
        start = s["wall"]
        self.credit(s["app"], s["category"], start, whole)
        s["carry"] = elapsed - whole
        s["mono"] = mono
        # The wall clock moved more than the time that counted: the machine
        # slept, or the clock was set. Carry on from now.
        s["wall"] = wall if abs(wall - (start + elapsed)) > JUMP else start + whole
        cutoff = wall - JOURNAL_SPAN
        if self.journal and self.journal[0][4] < cutoff:
            self.journal = [j for j in self.journal if j[4] >= cutoff]
        # Where counting stands, so a daemon killed without warning (a shell
        # reload kills it outright) can be picked up by the next one.
        self.store.set_state("span", {"app": s["app"], "category": s["category"], "wall": s["wall"],
                                      "counting": True, "boot": self.boot})

    def close(self, wall=None, mono=None):
        if not self.span:
            return
        if wall is None:
            wall, mono = self.clock()
        self._write(wall, mono)
        self.span = None
        self.store.set_state("span", {"counting": False, "wall": wall, "boot": self.boot})

    def resume(self, boot):
        """Count the gap a killed daemon left, if the shell was only
        reloaded: the last daemon was counting, on this boot, moments ago,
        and the same app still has focus."""
        prev = self.store.get_state("span")
        self.store.set_state("span", {"counting": False, "wall": self.clock()[0], "boot": boot})
        if not prev or prev.get("counting") is not True or not boot or prev.get("boot") != boot:
            return 0
        if not self.span or prev.get("app") != self.span["app"]:
            return 0
        start = prev.get("wall")
        if not isinstance(start, (int, float)) or isinstance(start, bool):
            return 0
        wall = self.span["wall"]
        gap = wall - start
        if not 0 < gap <= RESUME_GAP:
            return 0
        self.credit(self.span["app"], self.span["category"], start, int(gap))
        # The fraction carries into the new span rather than being lost.
        self.span["carry"] += gap - int(gap)
        return int(gap)

    def take_back(self, cut):
        """Un-count everything after wall time cut (idle since then), preserving
        exact integer-second conservation between journal and store."""
        self.flush()
        keep = []
        for day, hour, app, start, end in self.journal:
            if end > cut:
                removed = int(end - max(start, cut))
                if removed > 0:
                    self.store.take(day, hour, app, removed)
                    new_end = end - removed
                    if new_end > start:
                        keep.append((day, hour, app, start, new_end))
                else:
                    keep.append((day, hour, app, start, end))
            else:
                keep.append((day, hour, app, start, end))
        self.journal = keep
        if self.span:
            self.span["wall"] = max(self.span["wall"], cut)

    def set_idle(self, idle, since=None):
        wall, _mono = self.clock()
        was = self.counting()
        self.idle = bool(idle)
        if self.idle and was and not self.keep_awake() and since is not None and since < wall:
            self.take_back(max(since, wall - JOURNAL_SPAN + 60))
        self.sync()

    def forget_today(self):
        wall, mono = self.clock()
        self.close(wall, mono)
        day = day_key(wall)
        self.store.forget_day(day)
        self.journal = [j for j in self.journal if j[0] != day]
        self.sync()

    def forget_hour(self):
        wall, _mono = self.clock()
        self.take_back(wall - 3600)

    def live(self):
        wall, _mono = self.clock()
        self.flush()
        day = day_key(wall)
        apps = self.store.day_apps(day)
        total = sum(int(s) for _a, _c, s in apps)
        top = [[a, self.overrides.get(a) if self.overrides.get(a) in CATEGORIES else c, int(s)] for a, c, s in apps[:3]]
        w = self.window or {}
        return {
            "ev": "live",
            "day": day,
            "today": total,
            "top": top,
            "app": self.app["app"] if self.app else "",
            "category": self.category(),
            "kind": self.app["kind"] if self.app else "",
            "counting": self.counting(),
            "reason": self.reason(),
            "keepAwake": self.keep_awake(),
            "cls": w.get("cls", "") if self.app else "",
            "pid": w.get("pid", 0) if self.app else 0,
        }


# ------------------------------------------------------------------ daemon

def lock_dir(path):
    directory = os.path.dirname(path)
    name = os.path.basename(path)
    if not name:
        raise OSError(errno.EINVAL, "Invalid lock path", path)
    dfd = open_private_dir(directory) if directory else os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        fd = secure_private_file(dfd, name, create=True)
    finally:
        os.close(dfd)
    for _ in range(20):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            time.sleep(0.25)
    os.close(fd)
    return None


class Daemon:
    def __init__(self, opts, out=None):
        self.opts = opts
        self.out = out or sys.stdout
        self.store = Store(opts["db"])
        self.hypr = Hypr(opts["hypr"])
        self.resolver = Resolver(Proc(opts["proc"], opts["dev"]), Desktop(opts["apps"]), opts["steam"])
        self.tracker = Tracker(self.store)
        self.events = None
        self.buf = b""
        self.inbuf = b""
        self.title_due = None
        self.focus_due = None
        self.next_flush = None
        self.last_live = None
        self.last_day = None
        self.stop = False
        self.aliased = {}
        self.next_idle_look = None

    def say(self, obj):
        emit(obj, self.out)

    def live(self, force=False):
        self.ensure_store()
        msg = self.tracker.live()
        key = json.dumps(msg, sort_keys=True)
        if force or key != self.last_live:
            self.last_live = key
            self.last_day = msg["day"]
            self.say(msg)

    def boot_id(self):
        data = read_small(os.path.join(self.opts["proc"], "sys", "kernel", "random", "boot_id"), 128)
        text = data.decode("ascii", "replace").strip() if data else ""
        return text if re.fullmatch(r"[0-9a-f-]{8,64}", text) else ""

    def ensure_store(self):
        if self.store.gone():
            # Deleted by hand: start a fresh one rather than write into the void.
            self.tracker.span = None
            self.tracker.journal = []
            self.store.close()
            self.store = Store(self.opts["db"])
            self.tracker.store = self.store
            self.aliased = {}
            self.tracker.sync()

    def focus(self, fresh=False):
        win = self.hypr.active()
        app = self.resolver.resolve(win, fresh=fresh) if win else None
        if app and app.get("was") and self.aliased.get(app["was"]) != app["app"]:
            self.store.set_alias(app["was"], app["app"])
            self.aliased[app["was"]] = app["app"]
        if app and win["pid"] > 0 and not win["inhibit"]:
            win["inhibit"] = holds_idle_inhibitor(self.resolver.proc, self.opts["inhibit"], win["pid"])
        self.tracker.set_focus(win, app)

    def command(self, msg):
        cmd = msg.get("cmd")
        self.ensure_store()
        t = self.tracker
        if cmd == "idle":
            since = msg.get("since")
            since = float(since) if isinstance(since, (int, float)) and not isinstance(since, bool) else None
            if msg.get("idle") is True and since is not None:
                # What the focused window shows now decides whether idle counts.
                self.focus()
            t.set_idle(msg.get("idle") is True, since)
        elif cmd == "media":
            t.media = msg.get("playing") is True
            t.sync()
        elif cmd == "lock":
            t.locked = msg.get("locked") is True
            t.sync()
        elif cmd == "pause":
            t.paused = msg.get("paused") is True
            t.sync()
        elif cmd == "config":
            if isinstance(msg.get("gamesIdle"), bool):
                t.games_idle = msg["gamesIdle"]
            if isinstance(msg.get("terminals"), bool) and msg["terminals"] != self.resolver.terminals:
                self.resolver.terminals = msg["terminals"]
                self.resolver.cache.clear()
                self.focus(fresh=True)
            over = msg.get("overrides")
            if isinstance(over, dict):
                t.overrides = {clean(k): v for k, v in list(over.items())[:500]
                               if isinstance(k, str) and v in CATEGORIES}
            t.sync()
        elif cmd == "report":
            app = msg.get("app")
            app = clean(app) if isinstance(app, str) else ""
            t.flush()
            wall, _mono = t.clock()
            started = time.monotonic()
            rep = self.store.report(day_key(wall), t.overrides, app or None)
            rep["ev"] = "report"
            rep["ms"] = int((time.monotonic() - started) * 1000)
            self.say(rep)
        elif cmd == "forget":
            what = msg.get("what")
            if what == "today":
                t.forget_today()
            elif what == "hour":
                t.forget_hour()
            else:
                return
            self.say({"ev": "forgot", "what": what})
            self.live(force=True)
            return
        elif cmd == "flush":
            t.flush()
        self.live()

    def on_event(self, line):
        name, _sep, payload = line.partition(">>")
        if name in ("activewindowv2", "fullscreen", "focusedmon"):
            # A burst of focus changes (an alt-tab storm) asks Hyprland once,
            # when it settles.
            self.focus_due = time.monotonic() + FOCUS_SETTLE
            self.title_due = None
            return
        elif name == "closewindow":
            self.resolver.forget("0x" + payload.strip().lower().replace("0x", ""))
        elif name == "windowtitlev2":
            # Only the address is looked at: a terminal's title changes when
            # its command does, so this is when to look at the command again.
            address = payload.split(",", 1)[0].strip().lower().replace("0x", "")
            w = self.tracker.window or {}
            if (self.tracker.app or {}).get("kind") == "terminal" and w.get("address", "").lower().replace("0x", "") == address:
                self.title_due = time.monotonic() + TITLE_SETTLE
        return

    def read_events(self):
        try:
            data = self.events.recv(65536)
        except BlockingIOError:
            return True
        except OSError:
            return False
        if not data:
            return False
        self.buf += data
        if len(self.buf) > 1 << 20:
            self.buf = self.buf[-65536:]
        while b"\n" in self.buf:
            raw, self.buf = self.buf.split(b"\n", 1)
            if len(raw) <= LINE_MAX:
                self.on_event(raw.decode("utf-8", "replace"))
        return True

    def read_stdin(self):
        try:
            data = os.read(sys.stdin.fileno(), 65536)
        except OSError:
            return False
        if not data:
            return False
        self.inbuf += data
        if len(self.inbuf) > 1 << 20:
            self.inbuf = b""
        while b"\n" in self.inbuf:
            raw, self.inbuf = self.inbuf.split(b"\n", 1)
            if not raw.strip() or len(raw) > LINE_MAX:
                continue
            try:
                msg = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(msg, dict):
                self.command(msg)
        return True

    def run(self):
        try:
            self.events = self.hypr.events()
        except OSError:
            self.say({"ev": "error", "message": "Hyprland's event socket is not there"})
            return 3
        wall, _mono = self.tracker.clock()
        self.store.prune(day_key(wall))
        self.say({"ev": "ready", "version": VERSION})
        self.tracker.boot = self.boot_id()
        self.focus()
        self.tracker.resume(self.tracker.boot)
        self.live(force=True)
        stdin = sys.stdin.fileno()
        while not self.stop:
            now = time.monotonic()
            wall = time.time()
            waits = [max(0.05, next_hour(wall) - wall + 0.5)]
            if self.tracker.span:
                if self.next_flush is None:
                    self.next_flush = now + FLUSH_EVERY
                waits.append(max(0.0, self.next_flush - now))
            else:
                self.next_flush = None
            if self.title_due is not None:
                waits.append(max(0.0, self.title_due - now))
            if self.focus_due is not None:
                waits.append(max(0.0, self.focus_due - now))
            t = self.tracker
            if t.idle and t.app and not t.span and not t.paused and not t.locked:
                # Away with an app in focus: once a minute, see whether it
                # has started keeping the screen awake (the next episode).
                if self.next_idle_look is None:
                    self.next_idle_look = now + IDLE_LOOK_EVERY
                waits.append(max(0.0, self.next_idle_look - now))
            else:
                self.next_idle_look = None
            try:
                ready, _w, _x = select.select([self.events, stdin], [], [], min(waits))
            except InterruptedError:
                continue
            if self.events in ready and not self.read_events():
                self.say({"ev": "error", "message": "Hyprland closed its event socket"})
                return 3
            if stdin in ready and not self.read_stdin():
                return 0
            now = time.monotonic()
            if self.focus_due is not None and now >= self.focus_due:
                self.focus_due = None
                self.focus()
                self.live()
            if self.title_due is not None and now >= self.title_due:
                self.title_due = None
                self.focus(fresh=True)
                self.live()
            if self.next_idle_look is not None and now >= self.next_idle_look:
                self.next_idle_look = None
                self.focus()
                self.live()
            if self.next_flush is not None and now >= self.next_flush:
                self.next_flush = now + FLUSH_EVERY
                if (self.tracker.app or {}).get("kind") == "terminal":
                    self.focus(fresh=True)
                elif self.tracker.idle:
                    # Counting while away: is what keeps it awake still there?
                    self.focus()
                self.live(force=True)
            elif day_key(time.time()) != self.last_day:
                self.live(force=True)
        return 0

    def shutdown(self):
        if self.events is not None:
            try:
                self.events.close()
            except OSError:
                pass
            self.events = None
        try:
            self.tracker.close()
        except sqlite3.Error:
            pass
        self.store.close()


# --------------------------------------------------------------------- cli

def options(argv):
    home = os.path.expanduser("~")
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    opts = {
        "db": os.path.join(data_home, "auxxed.screentime", "usage.db"),
        "hypr": hypr_dir(),
        "proc": "/proc",
        "dev": "/dev",
        "inhibit": "/run/systemd/inhibit",
        "apps": [os.path.join(data_home, "applications"),
                 os.path.join(data_home, "flatpak", "exports", "share", "applications"),
                 "/var/lib/flatpak/exports/share/applications",
                 "/usr/local/share/applications", "/usr/share/applications"],
        "steam": [os.path.join(data_home, "Steam", "steamapps"), os.path.join(home, ".steam", "steam", "steamapps"),
                  os.path.join(home, ".var", "app", "com.valvesoftware.Steam", ".local", "share", "Steam", "steamapps")],
        "overrides": {},
        "app": "",
        "command": "",
    }
    args = list(argv)
    while args:
        a = args.pop(0)
        if a in ("--db", "--hypr", "--proc", "--dev", "--app", "--inhibit") and args:
            opts[a[2:]] = args.pop(0)
        elif a in ("--apps", "--steam") and args:
            opts[a[2:]] = [p for p in args.pop(0).split(":") if p]
        elif a == "--overrides" and args:
            try:
                over = json.loads(args.pop(0))
            except ValueError:
                over = {}
            opts["overrides"] = over if isinstance(over, dict) else {}
        elif not a.startswith("-") and not opts["command"]:
            opts["command"] = a
        else:
            return None
    return opts


def main(argv):
    opts = options(argv)
    if not opts or opts["command"] not in ("daemon", "report", "resolve"):
        emit({"ok": False, "error": "usage: screentime.py daemon|report|resolve [--db PATH]"})
        return 2
    if opts["command"] == "resolve":
        hypr = Hypr(opts["hypr"])
        win = hypr.active()
        app = Resolver(Proc(opts["proc"], opts["dev"]), Desktop(opts["apps"]), opts["steam"]).resolve(win)
        emit({"ok": True, "cls": (win or {}).get("cls", ""), "app": app})
        return 0
    if opts["command"] == "report":
        try:
            store = Store(opts["db"])
            rep = store.report(day_key(time.time()), opts["overrides"], opts["app"] or None)
            store.close()
        except (OSError, sqlite3.Error) as exc:
            emit({"ok": False, "error": "The database could not be read: %s" % clean(str(exc), 200)})
            return 1
        rep["ok"] = True
        emit(rep)
        return 0

    if not opts["hypr"]:
        emit({"ev": "error", "message": "Not running under Hyprland"})
        return 3
    try:
        lock = lock_dir(opts["db"] + ".lock")
    except OSError as exc:
        emit({"ev": "error", "message": "The data folder is not writable: %s" % clean(str(exc), 200)})
        return 1
    if lock is None:
        emit({"ev": "error", "message": "Another screen time daemon is running"})
        return 4
    try:
        daemon = Daemon(opts)
    except (OSError, sqlite3.Error) as exc:
        try:
            os.close(lock)
        except OSError:
            pass
        emit({"ev": "error", "message": "The database could not be opened: %s" % clean(str(exc), 200)})
        return 1

    def stop(_signum, _frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    signal.signal(signal.SIGINT, stop)
    code = 0
    try:
        code = daemon.run()
    except sqlite3.Error as exc:
        emit({"ev": "error", "message": "Database error: %s" % clean(str(exc), 200)})
        code = 1
    finally:
        daemon.shutdown()
        try:
            os.close(lock)
        except OSError:
            pass
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
