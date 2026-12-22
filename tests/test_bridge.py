#!/usr/bin/python3 -I
"""Unit tests for bridge/screentime.py. A fake Hyprland (both sockets), a
fake /proc, fake desktop files and a fake Steam library stand in for the
real ones; nothing here touches the live session or the real database.

    python3 -I tests/test_bridge.py
"""

import importlib.util
import json
import os
import pathlib
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest

# The shell reloads the plugin whenever its folder changes.
sys.dont_write_bytecode = True

os.environ["TZ"] = "UTC"
time.tzset()

ROOT = pathlib.Path(__file__).resolve().parents[1]
BRIDGE = ROOT / "bridge" / "screentime.py"


def load():
    spec = importlib.util.spec_from_file_location("screentime_bridge", BRIDGE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


st = load()

# 2026-10-20 10:00:00 UTC
T0 = 1792490400.0


class Clock:
    def __init__(self, wall=T0, mono=1000.0):
        self.wall = wall
        self.mono = mono

    def __call__(self):
        return self.wall, self.mono

    def tick(self, seconds):
        self.wall += seconds
        self.mono += seconds

    def sleep(self, seconds):
        """Suspend: the wall clock moves, the monotonic one does not."""
        self.wall += seconds


# ------------------------------------------------------------ fake world

class World:
    """A temp folder holding a fake /proc, /dev/pts, desktop files and a
    Steam library."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.proc = self.root / "proc"
        self.dev = self.root / "dev"
        self.apps = self.root / "apps"
        self.steam = self.root / "steam" / "steamapps"
        self.lib2 = self.root / "games2"
        for d in (self.proc, self.dev / "pts", self.apps, self.steam, self.lib2 / "steamapps",
                  self.proc / "sys" / "kernel" / "random"):
            d.mkdir(parents=True)
        (self.proc / "sys" / "kernel" / "random" / "boot_id").write_text("1b2c3d4e-0000-4000-8000-123456789abc\n")
        (self.steam / "appmanifest_1422450.acf").write_text('"AppState"\n{\n\t"appid"\t\t"1422450"\n\t"name"\t\t"Deadlock"\n}\n')
        (self.steam / "libraryfolders.vdf").write_text('"libraryfolders"\n{\n\t"1"\n\t{\n\t\t"path"\t\t"%s"\n\t}\n}\n' % self.lib2)
        (self.lib2 / "steamapps" / "appmanifest_570.acf").write_text('"AppState"\n{\n\t"name"\t\t"Dota 2"\n}\n')
        self.desktop("foot.desktop", "Foot", "System;TerminalEmulator;", "foot", wmclass="foot")
        self.desktop("Discord.desktop", "Discord", "", "omarchy-launch-webapp https://discord.com/channels/@me")
        self.desktop("YouTube.desktop", "YouTube", "", "omarchy-launch-webapp https://www.youtube.com/")
        self.desktop("spotify.desktop", "Spotify", "Audio;Music;Player;AudioVideo;", "spotify", wmclass="spotify")
        self.desktop("io.github.lgse.Strata.desktop", "Strata", "Utility;FileManager;", "strata")
        self.desktop("obsidian.desktop", "Obsidian", "Office;", "obsidian", wmclass="md.obsidian.Obsidian")
        self.desktop("hidden.desktop", "Hidden", "", "x", wmclass="hiddenapp", extra="Hidden=true\n")

    def desktop(self, name, title, cats, exe, wmclass="", extra=""):
        text = "[Desktop Entry]\nType=Application\nName=%s\nName[de]=Anders\nExec=%s\nCategories=%s\n%s%s" % (
            title, exe, cats, "StartupWMClass=%s\n" % wmclass if wmclass else "", extra)
        text += "[Desktop Action new]\nName=Should not win\n"
        (self.apps / name).write_text(text)

    def process(self, pid, comm, ppid=1, tty=0, tpgid=-1, args=None, env=None, children=()):
        d = self.proc / str(pid)
        (d / "task" / str(pid)).mkdir(parents=True, exist_ok=True)
        (d / "stat").write_text("%d (%s) S %d %d %d %d %d 4194304 0 0\n" % (pid, comm, ppid, pid, pid, tty, tpgid))
        (d / "comm").write_text(comm + "\n")
        (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in (args or [comm])) + b"\0")
        (d / "environ").write_bytes(b"\0".join(("%s=%s" % kv).encode() for kv in (env or {}).items()) + b"\0")
        (d / "task" / str(pid) / "children").write_text(" ".join(str(c) for c in children) + (" " if children else ""))

    def inhibitor(self, n, pid, what, mode="block"):
        """A logind inhibitor as /run/systemd/inhibit holds it; the folder."""
        d = self.root / "inhibit"
        d.mkdir(exist_ok=True)
        (d / str(n)).write_text("# This is private data. Do not parse.\nWHAT=%s\nMODE=%s\nUID=1000\nPID=%d\n"
                                "WHO=Player\nWHY=\"Media playback\"\n" % (what, mode, pid))
        return str(d)

    def pts(self, n, atime):
        p = self.dev / "pts" / str(n)
        p.write_text("")
        os.utime(p, (atime, atime))

    def resolver(self):
        return st.Resolver(st.Proc(str(self.proc), str(self.dev)), st.Desktop([str(self.apps)]), [str(self.steam)])

    def close(self):
        self.tmp.cleanup()


def tty(n):
    """tty_nr of /dev/pts/n."""
    return (136 << 8) | n


def win(cls, pid=0, address="0x1", **kw):
    w = {"address": address, "cls": cls, "pid": pid, "content": "none", "inhibit": False, "fullscreen": False}
    w.update(kw)
    return w


class FakeHypr:
    """Hyprland's two sockets in a temp folder. The request socket answers
    j/activewindow and j/clients from `active`; the event socket sends what
    `push` is given."""

    def __init__(self, directory):
        self.dir = directory
        self.active = {}
        self.requests = []
        self.clients = []
        self.lock = threading.Lock()
        self.req = socket.socket(socket.AF_UNIX)
        self.req.bind(os.path.join(directory, ".socket.sock"))
        self.req.listen(8)
        self.ev = socket.socket(socket.AF_UNIX)
        self.ev.bind(os.path.join(directory, ".socket2.sock"))
        self.ev.listen(8)
        self.running = True
        threading.Thread(target=self.serve_requests, daemon=True).start()
        threading.Thread(target=self.serve_events, daemon=True).start()

    def serve_requests(self):
        while self.running:
            try:
                conn, _ = self.req.accept()
            except OSError:
                return
            with conn:
                cmd = conn.recv(1024).decode()
                self.requests.append(cmd)
                if cmd == "j/activewindow":
                    conn.sendall(json.dumps(self.active).encode())
                else:
                    conn.sendall(b"[]")

    def serve_events(self):
        while self.running:
            try:
                conn, _ = self.ev.accept()
            except OSError:
                return
            with self.lock:
                self.clients.append(conn)

    def wait_client(self):
        deadline = time.time() + 5
        while time.time() < deadline:
            with self.lock:
                if self.clients:
                    return
            time.sleep(0.02)
        raise AssertionError("the daemon never connected to socket2")

    def push(self, line):
        with self.lock:
            for c in self.clients:
                c.sendall((line + "\n").encode())

    def drop(self):
        with self.lock:
            for c in self.clients:
                c.close()
            self.clients = []

    def close(self):
        self.running = False
        self.drop()
        self.req.close()
        self.ev.close()


def client(cls, pid, address="0x55aa01", title="secret title", **kw):
    raw = {"address": address, "class": cls, "initialClass": cls, "title": title, "initialTitle": title,
           "pid": pid, "contentType": "none", "inhibitingIdle": False, "fullscreen": 0, "xwayland": False}
    raw.update(kw)
    return raw


# ------------------------------------------------------------------ names

class Names(unittest.TestCase):
    def test_pretty_class(self):
        self.assertEqual(st.pretty_class("io.github.lgse.Strata"), "Strata")
        self.assertEqual(st.pretty_class("org.gnome.Nautilus"), "Nautilus")
        self.assertEqual(st.pretty_class("yad"), "Yad")
        self.assertEqual(st.pretty_class("some_app-name"), "Some app name")
        self.assertEqual(st.pretty_class("<b>\u202e"), "B")
        self.assertEqual(st.pretty_class(""), "")
        # A JVM app's class is its main class; the generic ends are skipped.
        self.assertEqual(st.pretty_class("com-nuvio-app-MainKt"), "Nuvio")
        self.assertEqual(st.pretty_class("net-runelite-client-RuneLite"), "RuneLite")
        self.assertEqual(st.pretty_class("org.telegram.desktop"), "Telegram")
        self.assertEqual(st.pretty_class("org.omarchy.agent"), "Agent")
        self.assertEqual(st.pretty_class("virt-manager"), "Virt manager")
        self.assertEqual(st.pretty_class("app-image-launcher"), "App image launcher")
        self.assertEqual(st.legacy_class_name("com-nuvio-app-MainKt"), "Com nuvio app MainKt")
        # Path-like and URL-like classes never leak directory names, filenames, or sites.
        self.assertEqual(st.pretty_class("/home/alice/PrivateDir/mytool"), "")
        self.assertEqual(st.pretty_class("C:\\Users\\alice\\SecretProject\\game.exe"), "")
        self.assertEqual(st.pretty_class("https://private.example/dashboard"), "")
        self.assertEqual(st.legacy_class_name("/home/alice/PrivateDir/mytool"), "")

    def test_process_name(self):
        self.assertEqual(st.process_name(["/usr/bin/nvim", "file.txt"], "nvim"), "nvim")
        self.assertEqual(st.process_name(["-bash"], "bash"), "bash")
        self.assertEqual(st.process_name(["node", "/usr/bin/claude", "--resume"], "node"), "claude")
        self.assertEqual(st.process_name(["python3.12", "-m", "http.server"], "python3"), "http")
        self.assertEqual(st.process_name(["python3", "tool.py"], "python3"), "tool")
        self.assertEqual(st.process_name(["python3"], "python3"), "python")
        self.assertEqual(st.process_name(["node", "--inspect"], "node"), "node")
        self.assertEqual(st.process_name([], "btop"), "btop")

    def test_webapp_class_detection(self):
        self.assertTrue(st.is_webapp_class("evil-discord.com__x"))
        self.assertTrue(st.is_webapp_class("custombrowser-private.example__-Default"))
        self.assertTrue(st.is_webapp_class("omarchy-webapp-secret.example"))
        self.assertTrue(st.is_webapp_class("org.gnome.Epiphany.WebApp_1234"))
        self.assertTrue(st.is_webapp_class("https://private.example/app"))
        self.assertFalse(st.is_webapp_class("io.github.lgse.Strata"))
        self.assertFalse(st.is_webapp_class("com-nuvio-app-MainKt"))
        self.assertFalse(st.is_webapp_class("steam_app_1422450"))
        self.assertFalse(st.is_webapp_class("foot"))

    def test_browser_name(self):
        self.assertEqual(st.browser_name("brave-browser"), "Brave")
        self.assertEqual(st.browser_name("brave-origin"), "Brave")
        self.assertEqual(st.browser_name("brave-discord.com__channels_@me-Default"), "Brave")
        self.assertEqual(st.browser_name("brave-origin-web.whatsapp.com__-Default"), "Brave")
        self.assertEqual(st.browser_name("chrome-www.youtube.com__-Default"), "Chrome")
        self.assertEqual(st.browser_name("chromium-app.zoom.us__wc_home-Profile_1"), "Chromium")
        self.assertEqual(st.browser_name("thorium-private.example__-Default"), "Thorium")
        self.assertEqual(st.browser_name("firefox"), "Firefox")
        self.assertEqual(st.browser_name("Chromium"), "Chromium")
        self.assertIsNone(st.browser_name("foot"))
        self.assertIsNone(st.browser_name("zenity"))

    def test_desktop_parsing(self):
        d = st.parse_desktop("[Desktop Entry]\nName=Files\nName[fr]=Fichiers\nCategories=GNOME;FileManager;\n"
                             "StartupWMClass=org.gnome.Nautilus\n[Desktop Action x]\nName=Other\n")
        self.assertEqual(d["name"], "Files")
        self.assertEqual(d["wmclass"], "org.gnome.Nautilus")
        self.assertEqual(d["categories"], ["GNOME", "FileManager"])
        self.assertEqual(st.parse_acf_name('"AppState"\n{\n"name"\t\t"Counter-Strike 2"\n}'), "Counter-Strike 2")

    def test_window_fields_never_keep_the_title(self):
        w = st.window_from(client("foot", 42, title="password reset"))
        self.assertNotIn("title", json.dumps(w))
        self.assertNotIn("password", json.dumps(w))
        self.assertEqual(w["cls"], "foot")
        self.assertEqual(w["pid"], 42)
        self.assertIsNone(st.window_from({}))
        self.assertIsNone(st.window_from([]))
        self.assertEqual(st.window_from(client("x", True))["pid"], 0)
        self.assertEqual(st.window_from(client("x", 1, contentType="<b>"))["content"], "none")
        self.assertEqual(st.window_from(client("x", 1, contentType="video"))["content"], "video")


class Resolving(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.r = self.w.resolver()

    def tearDown(self):
        self.w.close()

    def test_terminal_names_its_foreground_command(self):
        self.w.process(100, "foot", children=[101])
        self.w.process(101, "bash", ppid=100, tty=tty(3), tpgid=102, children=[102])
        self.w.process(102, "claude", ppid=101, tty=tty(3), tpgid=102, args=["claude", "--resume", "secret"])
        self.assertEqual(self.r.resolve(win("foot", 100)), {"app": "Claude Code", "category": "Code", "kind": "terminal"})

    def test_terminal_at_the_prompt_is_the_terminal(self):
        self.w.process(100, "foot", children=[101])
        self.w.process(101, "bash", ppid=100, tty=tty(3), tpgid=101)
        self.assertEqual(self.r.resolve(win("foot", 100))["app"], "Foot")

    def test_unknown_commands_never_leak_their_name(self):
        self.w.process(100, "foot", children=[101])
        self.w.process(101, "bash", ppid=100, tty=tty(3), tpgid=102, children=[102])
        self.w.process(102, "secret-project", ppid=101, tty=tty(3), tpgid=102)
        self.assertEqual(self.r.resolve(win("foot", 100))["app"], "Foot")

    def test_terminal_found_by_its_process_not_its_class(self):
        self.w.process(200, "foot", children=[201])
        self.w.process(201, "nvim", ppid=200, tty=tty(5), tpgid=201)
        self.assertEqual(self.r.resolve(win("org.omarchy.agent", 200))["app"], "Neovim")

    def test_terminal_with_many_windows_picks_the_pty_typed_into_last(self):
        self.w.process(300, "ghostty", children=[301, 302])
        self.w.process(301, "btop", ppid=300, tty=tty(7), tpgid=301)
        self.w.process(302, "ssh", ppid=300, tty=tty(8), tpgid=302, args=["ssh", "user@host.example"])
        self.w.pts(7, T0 - 100)
        self.w.pts(8, T0)
        out = self.r.resolve(win("com.mitchellh.ghostty", 300))
        self.assertEqual(out["app"], "SSH")
        self.assertNotIn("host.example", json.dumps(out))

    def test_terminal_names_can_be_turned_off(self):
        self.w.process(100, "foot", children=[101])
        self.w.process(101, "nvim", ppid=100, tty=tty(3), tpgid=101)
        self.r.terminals = False
        self.assertEqual(self.r.resolve(win("foot", 100))["app"], "Foot")

    def test_cache_until_fresh(self):
        self.w.process(100, "foot", children=[101])
        self.w.process(101, "bash", ppid=100, tty=tty(3), tpgid=101)
        w = win("foot", 100)
        self.assertEqual(self.r.resolve(w)["app"], "Foot")
        self.w.process(101, "bash", ppid=100, tty=tty(3), tpgid=102, children=[102])
        self.w.process(102, "nvim", ppid=101, tty=tty(3), tpgid=102)
        self.assertEqual(self.r.resolve(w)["app"], "Foot")
        self.assertEqual(self.r.resolve(w, fresh=True)["app"], "Neovim")

    def test_steam_games_by_class_and_library(self):
        self.assertEqual(self.r.resolve(win("steam_app_1422450", 0)), {"app": "Deadlock", "category": "Games", "kind": "game"})
        self.assertEqual(self.r.resolve(win("steam_app_570", 0, address="0x2"))["app"], "Dota 2")
        self.assertEqual(self.r.resolve(win("steam_app_99", 0, address="0x3"))["app"], "Steam game")

    def test_non_steam_games_never_leak_paths_or_filenames(self):
        self.w.process(450, "sp26-cod.exe", args=["S:\\PrivateClient\\SecretGame\\sp26-cod.exe", "-token"],
                       env={"SteamAppId": "default"})
        out = self.r.resolve(win("steam_app_default", 450))
        self.assertEqual(out, {"app": "Steam game", "category": "Games", "kind": "game"})
        for secret in ("PrivateClient", "SecretGame", "sp26", "token"):
            self.assertNotIn(secret, json.dumps(out))
        self.w.process(451, "mygame.x86_64", args=["/home/alice/PrivateDir/mygame.x86_64"])
        self.assertEqual(self.r.resolve(win("steam_app_default", 451, address="0x2")),
                         {"app": "Steam game", "category": "Games", "kind": "game"})
        self.assertEqual(self.r.resolve(win("steam_app_default", 0, address="0x3"))["app"], "Steam game")
        # Path-like window classes never leak directory or file names either.
        self.assertIsNone(self.r.resolve(win("/home/alice/PrivateDir/secret-tool", 0, address="0x4")))
        self.w.process(452, "tool.exe", env={"SteamAppId": "999999"})
        self.assertEqual(self.r.resolve(win("Z:\\PrivateDir\\secret.exe", 452, address="0x5")),
                         {"app": "Steam game", "category": "Games", "kind": "game"})

    def shortcuts(self, *entries):
        folder = self.w.root / "steam" / "userdata" / "42" / "config"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "shortcuts.vdf").write_bytes(b"\0shortcuts\0" + b"".join(
            b"\0%d\0\x02appid\0" % i + appid.to_bytes(4, "little") + b"\x01AppName\0" + name.encode()
            + b'\0\x01Exe\0"/home/alice/PrivateDir/run.sh"\0\x08' for i, (appid, name) in enumerate(entries)) + b"\x08\x08")

    def test_non_steam_games_have_their_library_name_and_nothing_else(self):
        self.shortcuts((2491483730, "Phantom Blade Zero"), (3385418493, "CONTROL Resonant"))
        out = self.r.resolve(win("steam_app_3385418493", 0))
        self.assertEqual(out, {"app": "CONTROL Resonant", "category": "Games", "kind": "game"})
        self.assertEqual(self.r.resolve(win("steam_app_4005811663", 0, address="0x2"))["app"], "Steam game")
        # A native one has only the 64-bit id.
        self.w.process(460, "run.sh", env={"SteamAppId": "0", "SteamGameId": str(2491483730 << 32 | 0x02000000)})
        self.assertEqual(self.r.resolve(win("rungame", 460, address="0x3"))["app"], "Phantom Blade Zero")
        self.w.process(461, "run.sh", env={"SteamAppId": "0", "SteamGameId": str(2491483731 << 32 | 0x02000000)})
        self.assertEqual(self.r.resolve(win("rungame", 461, address="0x4"))["category"], "Other")

    def test_a_game_added_later_gets_its_name(self):
        w = win("steam_app_2491483730", 0)
        self.assertEqual(self.r.resolve(w)["app"], "Steam game")
        self.shortcuts((2491483730, "Phantom Blade Zero"))
        self.assertEqual(self.r.resolve(w, fresh=True)["app"], "Steam game")
        self.r.missed["2491483730"] -= st.NAME_RETRY + 1
        self.assertEqual(self.r.resolve(w, fresh=True)["app"], "Phantom Blade Zero")

    def test_a_broken_shortcut_file_names_nothing(self):
        self.shortcuts((2491483730, "x"))
        path = self.w.root / "steam" / "userdata" / "42" / "config" / "shortcuts.vdf"
        for blob in (b"", b"\x02appid\0", b"\x02appid\0\x01" * 9000, os.urandom(4096)):
            path.write_bytes(blob)
            self.assertEqual(self.r.shortcut_name("2491483730"), "")

    def test_lutris_games_have_their_library_name_and_nothing_else(self):
        lutris = {"LUTRIS_GAME_UUID": "1b2c", "GAME_NAME": "Pok\u00e9mon <b>Dawn</b>", "SteamAppId": "default",
                  "GAME_DIRECTORY": "/home/alice/PrivateDir"}
        self.w.process(470, "Dawnwalker.exe", args=["S:\\PrivateDir\\Dawnwalker.exe"], env=lutris)
        for address, cls in (("0x1", "Dawnwalker.exe"), ("0x2", "steam_app_default")):
            out = self.r.resolve(win(cls, 470, address=address))
            self.assertEqual(out, {"app": "Pok\u00e9mon bDawn/b", "category": "Games", "kind": "game"})
        # A GAME_NAME without Lutris's own mark is not Lutris's.
        self.w.process(471, "tool.exe", env={"GAME_NAME": "secret"})
        self.assertEqual(self.r.resolve(win("Tool.exe", 471, address="0x3"))["app"], "Tool.exe")
        # An app with a desktop entry keeps its own name.
        self.w.process(472, "spotify", env=lutris)
        self.assertEqual(self.r.resolve(win("spotify", 472, address="0x4"))["app"], "Spotify")

    def test_installers_are_one_row_and_not_games(self):
        self.w.process(480, "setup", env={"SteamAppId": "1422450"})
        for i, cls in enumerate(("is-IL1G6.tmp", "Setup.tmp", "{1DE47509-AD44-46DA-B7DF-5E75F34BE8D7}",
                                 "vc_redist.x64.exe", "dxwsetup.exe")):
            self.assertEqual(self.r.resolve(win(cls, 480, address="0x%d" % (i + 1))),
                             {"app": "Installer", "category": "Other", "kind": "app"}, cls)

    def test_steam_games_by_environment(self):
        self.w.process(400, "hl2_linux", env={"HOME": "/x", "SteamAppId": "1422450", "SECRET": "no"})
        out = self.r.resolve(win("hl2_linux", 400))
        self.assertEqual(out, {"app": "Deadlock", "category": "Games", "kind": "game"})
        self.w.process(401, "tool", env={"SteamAppId": "0"})
        self.assertEqual(self.r.resolve(win("tool", 401, address="0x9"))["category"], "Other")

    def test_web_apps_never_identify_sites(self):
        self.assertEqual(self.r.resolve(win("brave-discord.com__channels_@me-Default")),
                         {"app": "Brave", "category": "Web", "kind": "browser"})
        self.assertEqual(self.r.resolve(win("brave-www.youtube.com__-Default", address="0x2")),
                         {"app": "Brave", "category": "Web", "kind": "browser"})
        self.assertEqual(self.r.resolve(win("brave-launchpad.37signals.com__-Default", address="0x3")),
                         {"app": "Brave", "category": "Web", "kind": "browser"})
        self.assertEqual(self.r.resolve(win("chrome-private.bank.example__login-Default", address="0x4")),
                         {"app": "Chrome", "category": "Web", "kind": "browser"})
        self.assertEqual(self.r.resolve(win("chromium-app.zoom.us__wc_home-Profile_1", address="0x5")),
                         {"app": "Chromium", "category": "Web", "kind": "browser"})
        self.assertEqual(self.r.resolve(win("thorium-secret-health.example__-Default", address="0x6")),
                         {"app": "Thorium", "category": "Web", "kind": "browser"})
        self.assertEqual(self.r.resolve(win("custombrowser-private-site.example__-Default", address="0x7")),
                         {"app": "Web App", "category": "Web", "kind": "browser"})
        self.assertEqual(self.r.resolve(win("omarchy-webapp-secret.example", address="0x8")),
                         {"app": "Web App", "category": "Web", "kind": "browser"})
        self.assertEqual(self.r.resolve(win("https://private.example/account", address="0x9")),
                         {"app": "Web App", "category": "Web", "kind": "browser"})

    def test_browsers_never_count_per_site(self):
        self.assertEqual(self.r.resolve(win("brave-origin")), {"app": "Brave", "category": "Web", "kind": "browser"})
        self.assertEqual(self.r.resolve(win("firefox", address="0x2"))["app"], "Firefox")

    def test_desktop_files_name_everything_else(self):
        self.assertEqual(self.r.resolve(win("spotify")), {"app": "Spotify", "category": "Media", "kind": "app"})
        self.assertEqual(self.r.resolve(win("io.github.lgse.Strata", address="0x2"))["app"], "Strata")
        self.assertEqual(self.r.resolve(win("md.obsidian.Obsidian", address="0x3"))["app"], "Obsidian")
        self.assertEqual(self.r.resolve(win("hiddenapp", address="0x4"))["app"], "Hiddenapp")
        self.assertEqual(self.r.resolve(win("org.example.NoDesktop", address="0x5"))["app"], "NoDesktop")

    def test_a_jvm_app_takes_its_desktop_name_through_its_process(self):
        # The entry has no StartupWMClass; the process is named like it.
        self.w.desktop("nuvio.desktop", "Nuvio", "AudioVideo;Video;Player;", "/opt/Nuvio.AppImage %U")
        self.w.process(600, "Nuvio", args=["/tmp/.mount_Nuvio/bin/Nuvio"])
        self.assertEqual(self.r.resolve(win("com-nuvio-app-MainKt", 600)),
                         {"app": "Nuvio", "category": "Media", "kind": "app", "was": "Com nuvio app MainKt"})
        # Without the process the class alone still reads well.
        self.assertEqual(self.r.resolve(win("com-nuvio-app-MainKt", 0, address="0x2")),
                         {"app": "Nuvio", "category": "Other", "kind": "app", "was": "Com nuvio app MainKt"})
        # A runtime's name is nobody's desktop entry.
        self.w.desktop("java.desktop", "Java Console", "", "java")
        self.w.process(601, "java", args=["java", "-jar", "x.jar"])
        self.assertEqual(self.r.resolve(win("net-runelite-client-RuneLite", 601, address="0x3"))["app"], "RuneLite")
        # A name that did not change leaves history alone.
        self.assertNotIn("was", self.r.resolve(win("org.example.NoDesktop", address="0x4")))
        self.assertNotIn("was", self.r.resolve(win("spotify", address="0x5")))

    def test_logind_idle_inhibitors_belong_to_the_window_that_started_them(self):
        proc = st.Proc(str(self.w.proc), str(self.w.dev))
        root = self.w.inhibitor(27, 701, "sleep:idle")
        self.w.inhibitor(4, 900, "sleep", mode="delay")
        self.w.inhibitor(5, 901, "idle", mode="delay")
        (self.w.root / "inhibit" / "27.ref").write_text("")
        (self.w.root / "inhibit" / "9").write_bytes(b"\xff\x00garbage")
        self.w.process(700, "Nuvio", children=[701])
        self.w.process(701, "systemd-inhibit", ppid=700)
        self.w.process(900, "other")
        self.w.process(901, "other")
        self.assertTrue(st.holds_idle_inhibitor(proc, root, 700))
        self.assertTrue(st.holds_idle_inhibitor(proc, root, 701))
        self.assertFalse(st.holds_idle_inhibitor(proc, root, 900))
        self.assertFalse(st.holds_idle_inhibitor(proc, root, 901))
        self.assertFalse(st.holds_idle_inhibitor(proc, str(self.w.root / "nowhere"), 700))

    def test_screensaver_and_portals_do_not_count(self):
        self.assertIsNone(self.r.resolve(win("org.omarchy.screensaver")))
        self.assertIsNone(self.r.resolve(win("xdg-desktop-portal-gtk", address="0x2")))
        self.assertIsNone(self.r.resolve(win("org.quickshell", address="0x3")))
        self.assertIsNone(self.r.resolve(None))
        self.assertIsNone(self.r.resolve(win("")))

    def test_hostile_proc_files_are_survived(self):
        d = self.w.proc / "500"
        (d / "task" / "500").mkdir(parents=True)
        (d / "stat").write_text("garbage")
        (d / "comm").write_bytes(b"foot\n")
        (d / "task" / "500" / "children").write_text("abc 999999 501")
        (self.w.proc / "501").mkdir()
        (self.w.proc / "501" / "stat").write_bytes(b"\xff" * 5000)
        self.assertEqual(self.r.resolve(win("foot", 500))["app"], "Foot")


# ---------------------------------------------------------------- tracking

class Tracking(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = st.Store(os.path.join(self.tmp.name, "data", "usage.db"))
        self.clock = Clock()
        self.t = st.Tracker(self.store, self.clock)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def app(self, name, cat="Other", kind="app"):
        return {"app": name, "category": cat, "kind": kind}

    def totals(self, day="2026-10-20"):
        self.t.flush()
        return {a: s for a, _c, s in self.store.day_apps(day)}

    def test_counts_the_focused_app(self):
        self.t.set_focus(win("foot"), self.app("Foot", "Code"))
        self.clock.tick(90)
        self.t.set_focus(win("spotify"), self.app("Spotify", "Media"))
        self.clock.tick(30)
        self.assertEqual(self.totals(), {"Foot": 90, "Spotify": 30})
        live = self.t.live()
        self.assertEqual(live["today"], 120)
        self.assertEqual(live["top"][0], ["Foot", "Code", 90])
        self.assertTrue(live["counting"])

    def test_nothing_focused_counts_nothing(self):
        self.t.set_focus(None, None)
        self.clock.tick(60)
        self.assertEqual(self.totals(), {})
        self.assertEqual(self.t.reason(), "nothing")

    def test_idle_stops_and_takes_back_the_wait(self):
        self.t.set_focus(win("foot"), self.app("Foot"))
        self.clock.tick(600)
        # Idle for 120 s by the time the monitor says so.
        self.t.set_idle(True, self.clock.wall - 120)
        self.clock.tick(300)
        self.assertEqual(self.totals(), {"Foot": 480})
        self.assertEqual(self.t.reason(), "idle")
        self.t.set_idle(False)
        self.clock.tick(60)
        self.assertEqual(self.totals(), {"Foot": 540})

    def test_take_back_reaches_across_apps_and_hours(self):
        self.clock.wall = T0 + 3600 - 50  # 10:59:10
        self.t.set_focus(win("a"), self.app("A"))
        self.clock.tick(30)
        self.t.flush()
        self.t.set_focus(win("b"), self.app("B"))
        self.clock.tick(60)  # crosses 11:00
        self.t.set_idle(True, self.clock.wall - 70)
        self.assertEqual(self.totals(), {"A": 20})
        rows = self.store.db.execute("SELECT hour, app, seconds FROM usage").fetchall()
        self.assertEqual(rows, [(10, "A", 20)])

    def test_media_keeps_counting_while_idle(self):
        self.t.set_focus(win("mpv"), self.app("mpv", "Media"))
        self.t.media = True
        self.t.set_idle(True, self.clock.wall - 120)
        self.clock.tick(300)
        self.assertEqual(self.totals(), {"mpv": 300})
        self.assertTrue(self.t.live()["keepAwake"])

    def test_video_content_or_an_inhibitor_keeps_counting(self):
        self.t.set_focus(win("x", content="video"), self.app("Player"))
        self.t.set_idle(True, self.clock.wall - 60)
        self.clock.tick(100)
        self.t.set_focus(win("y", inhibit=True), self.app("Other app"))
        self.clock.tick(50)
        self.assertEqual(self.totals(), {"Player": 100, "Other app": 50})

    def test_games_count_while_idle_unless_turned_off(self):
        self.t.set_focus(win("steam_app_1"), self.app("Deadlock", "Games", "game"))
        self.t.set_idle(True, self.clock.wall - 60)
        self.clock.tick(100)
        self.assertEqual(self.totals(), {"Deadlock": 100})
        self.t.games_idle = False
        self.t.sync()
        self.clock.tick(100)
        self.assertEqual(self.totals(), {"Deadlock": 100})

    def test_locked_and_paused_never_count(self):
        self.t.set_focus(win("foot"), self.app("Foot"))
        self.t.locked = True
        self.t.sync()
        self.clock.tick(100)
        self.assertEqual(self.t.reason(), "locked")
        self.t.locked = False
        self.t.paused = True
        self.t.sync()
        self.clock.tick(100)
        self.assertEqual(self.t.reason(), "paused")
        self.assertEqual(self.totals(), {})
        self.t.paused = False
        self.t.sync()
        self.clock.tick(5)
        self.assertEqual(self.totals(), {"Foot": 5})

    def test_sleep_never_counts(self):
        self.t.set_focus(win("foot"), self.app("Foot"))
        self.clock.tick(40)
        self.t.flush()
        self.clock.sleep(3 * 3600)
        # The first write after waking cannot tell the seconds before the
        # sleep from those after; they stay where counting was. Later ones
        # land at the new time.
        self.clock.tick(20)
        self.t.flush()
        self.clock.tick(30)
        self.assertEqual(self.totals(), {"Foot": 90})
        hours = dict(self.store.db.execute("SELECT hour, seconds FROM usage").fetchall())
        self.assertEqual(hours, {10: 60, 13: 30})

    def test_clock_set_back_never_counts_twice_or_negative(self):
        self.t.set_focus(win("foot"), self.app("Foot"))
        self.clock.tick(30)
        self.t.flush()
        self.clock.wall -= 3600  # back to 09:00
        self.clock.tick(30)
        self.t.flush()
        self.clock.tick(30)
        self.assertEqual(self.totals(), {"Foot": 90})
        hours = dict(self.store.db.execute("SELECT hour, seconds FROM usage").fetchall())
        self.assertEqual(hours, {10: 60, 9: 30})

    def test_dst_day_has_25_hours(self):
        os.environ["TZ"] = "Europe/Berlin"
        time.tzset()
        try:
            # 2026-10-25 02:30 CEST, an hour before the clocks go back.
            self.clock.wall = 1792888200.0
            self.t.set_focus(win("foot"), self.app("Foot"))
            for _ in range(180):
                self.clock.tick(40)
                self.t.flush()
            self.assertEqual(self.totals("2026-10-25"), {"Foot": 7200})
            hours = dict(self.store.db.execute("SELECT hour, SUM(seconds) FROM usage GROUP BY hour").fetchall())
            # 02:00-03:00 happens twice; both land on hour 2.
            self.assertEqual(hours, {2: 5400, 3: 1800})
        finally:
            os.environ["TZ"] = "UTC"
            time.tzset()

    def test_hours_split_at_the_boundary(self):
        self.clock.wall = T0 + 3600 - 30
        self.t.set_focus(win("foot"), self.app("Foot"))
        self.clock.tick(90)
        self.t.flush()
        hours = dict(self.store.db.execute("SELECT hour, seconds FROM usage").fetchall())
        self.assertEqual(hours, {10: 30, 11: 60})

    def test_midnight_starts_a_new_day(self):
        self.clock.wall = T0 + 14 * 3600 - 10  # 23:59:50
        self.t.set_focus(win("foot"), self.app("Foot"))
        self.clock.tick(30)
        self.assertEqual(self.totals("2026-10-20"), {"Foot": 10})
        self.assertEqual(self.totals("2026-10-21"), {"Foot": 20})
        self.assertEqual(self.t.live()["day"], "2026-10-21")

    def test_fractions_carry(self):
        self.t.set_focus(win("foot"), self.app("Foot"))
        for _ in range(10):
            self.clock.tick(0.5)
            self.t.flush()
        self.assertEqual(self.totals(), {"Foot": 5})

    def test_forget_today_and_the_last_hour(self):
        self.t.set_focus(win("foot"), self.app("Foot"))
        self.clock.tick(3000)
        self.t.forget_hour()
        self.assertEqual(self.totals(), {})
        self.clock.tick(4000)
        self.t.forget_hour()
        self.assertEqual(self.totals(), {"Foot": 400})
        self.t.forget_today()
        self.assertEqual(self.totals(), {})
        self.clock.tick(10)
        self.assertEqual(self.totals(), {"Foot": 10})

    def test_a_killed_daemon_is_picked_up_after_a_reload(self):
        self.t.boot = "boot-a"
        self.t.set_focus(win("foot"), self.app("Foot"))
        self.clock.tick(30)
        self.t.flush()
        self.clock.tick(15)  # then killed outright: these 15 s were never written
        self.clock.tick(2)   # the shell reloads
        self.t.span = None
        nxt = st.Tracker(self.store, self.clock)
        nxt.boot = "boot-a"
        nxt.set_focus(win("foot"), self.app("Foot"))
        self.assertEqual(nxt.resume("boot-a"), 17)
        self.clock.tick(10)
        nxt.flush()
        self.assertEqual(self.totals(), {"Foot": 57})
        # Only once.
        self.assertEqual(st.Tracker(self.store, self.clock).resume("boot-a"), 0)

    def test_no_pick_up_after_a_long_gap_another_boot_or_another_app(self):
        for gap, boot, app, closed in ((300, "boot-a", "Foot", False), (5, "boot-b", "Foot", False),
                                       (5, "boot-a", "Spotify", False), (5, "boot-a", "Foot", True)):
            self.store.forget_day("2026-10-20")
            first = st.Tracker(self.store, self.clock)
            first.boot = "boot-a"
            first.set_focus(win("foot"), self.app("Foot"))
            self.clock.tick(20)
            if closed:
                first.close()
            else:
                first.flush()
            self.clock.tick(gap)
            nxt = st.Tracker(self.store, self.clock)
            nxt.set_focus(win("x"), self.app(app))
            self.assertEqual(nxt.resume(boot), 0, (gap, boot, app, closed))

    def test_category_overrides(self):
        self.t.overrides = {"Obsidian": "Code"}
        self.t.set_focus(win("o"), self.app("Obsidian", "Other"))
        self.clock.tick(10)
        live = self.t.live()
        self.assertEqual(live["category"], "Code")
        self.assertEqual(live["top"], [["Obsidian", "Code", 10]])
        rep = self.store.report("2026-10-20", {"Obsidian": "Chat"})
        self.assertEqual(rep["day"]["apps"], [["Obsidian", "Chat", 10]])


# ----------------------------------------------------------------- reports

class Reports(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = st.Store(os.path.join(self.tmp.name, "usage.db"))

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_report_shape(self):
        s = self.store
        s.add("2026-10-20", 9, "Foot", "Code", 1800)
        s.add("2026-10-20", 10, "Foot", "Code", 600)
        s.add("2026-10-20", 10, "Discord", "Chat", 1200)
        s.add("2026-10-19", 22, "Deadlock", "Games", 7200)
        s.add("2026-10-15", 12, "Foot", "Code", 3600)
        s.add("2026-10-13", 12, "Foot", "Code", 999)  # 7 days back: in the average, not the week
        s.add("2025-10-01", 12, "Foot", "Code", 50)   # out of the year
        rep = s.report("2026-10-20", {}, "Foot")
        self.assertEqual(rep["day"]["total"], 3600)
        self.assertEqual(rep["day"]["hours"][9], 1800)
        self.assertEqual(rep["day"]["hours"][10], 1800)
        self.assertEqual(rep["day"]["apps"], [["Foot", "Code", 2400], ["Discord", "Chat", 1200]])
        days = rep["week"]["days"]
        self.assertEqual([d["day"] for d in days][0], "2026-10-14")
        self.assertEqual(days[-1]["categories"], {"Code": 2400, "Chat": 1200})
        self.assertEqual(days[-2]["total"], 7200)
        self.assertEqual(rep["week"]["apps"][0], ["Deadlock", "Games", 7200])
        self.assertEqual(rep["avg7"], round((7200 + 3600 + 999) / 3))
        self.assertEqual(rep["avgDays"], 3)
        self.assertEqual(rep["year"]["days"][0], ["2026-10-13", 999])
        self.assertEqual(rep["firstDay"], "2025-10-01")
        self.assertEqual(rep["app"]["week"], 2400 + 3600)
        self.assertEqual(rep["app"]["days"][-1], ["2026-10-20", 2400])
        self.assertEqual(rep["app"]["hours"][9], 1800)

    def test_history_under_an_old_name_reads_under_the_new_one(self):
        s = self.store
        s.add("2026-10-19", 20, "Com nuvio app MainKt", "Other", 3000)
        s.add("2026-10-20", 9, "Com nuvio app MainKt", "Other", 600)
        s.add("2026-10-20", 10, "Nuvio", "Media", 300)
        s.add("2026-10-20", 10, "Foot", "Code", 700)
        before = s.db.execute("SELECT * FROM usage ORDER BY day, hour, app").fetchall()
        s.set_alias("Com nuvio app MainKt", "Nuvio")
        s.set_alias("Nuvio", "Nuvio")
        rep = s.report("2026-10-20", {}, "Nuvio")
        self.assertEqual(rep["day"]["apps"], [["Nuvio", "Media", 900], ["Foot", "Code", 700]])
        self.assertEqual(rep["week"]["apps"][0], ["Nuvio", "Media", 3900])
        self.assertEqual(rep["year"]["apps"][0], ["Nuvio", "Media", 3900])
        self.assertEqual(rep["app"]["week"], 3900)
        self.assertEqual(rep["app"]["days"][-1], ["2026-10-20", 900])
        self.assertEqual(rep["app"]["hours"][9], 600)
        self.assertEqual(rep["app"]["natural"], "Media")
        self.assertEqual(s.day_apps("2026-10-20"), [["Nuvio", "Media", 900], ["Foot", "Code", 700]])
        self.assertEqual(s.report("2026-10-20", {"Nuvio": "Games"})["day"]["apps"][0], ["Nuvio", "Games", 900])
        # A display-time mapping: not one stored row changed.
        self.assertEqual(s.db.execute("SELECT * FROM usage ORDER BY day, hour, app").fetchall(), before)
        # Only old rows, nothing under the new name yet.
        s.add("2026-10-20", 11, "Old thing", "Other", 50)
        s.set_alias("Old thing", "New Thing")
        self.assertIn(["New Thing", "Other", 50], s.report("2026-10-20")["day"]["apps"])

    def test_a_database_from_1_0_0_gains_the_alias_table(self):
        path = os.path.join(self.tmp.name, "old.db")
        db = sqlite3.connect(path)
        db.executescript("CREATE TABLE usage (day TEXT NOT NULL, hour INTEGER NOT NULL, app TEXT NOT NULL, "
                         "category TEXT NOT NULL, seconds INTEGER NOT NULL, PRIMARY KEY (day, hour, app)) WITHOUT ROWID;"
                         "CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
                         "INSERT INTO usage VALUES ('2026-10-20', 9, 'Com nuvio app MainKt', 'Other', 60);")
        db.commit()
        db.close()
        old = st.Store(path)
        self.assertEqual(old.report("2026-10-20")["day"]["apps"], [["Com nuvio app MainKt", "Other", 60]])
        old.set_alias("Com nuvio app MainKt", "Nuvio")
        self.assertEqual(old.report("2026-10-20")["day"]["apps"], [["Nuvio", "Other", 60]])
        old.close()

    def test_prune_keeps_two_years(self):
        self.store.add("2020-01-01", 1, "Old", "Other", 5)
        self.store.add("2026-01-01", 1, "New", "Other", 5)
        self.store.prune("2026-10-20")
        self.assertEqual([r[0] for r in self.store.db.execute("SELECT app FROM usage")], ["New"])

    def test_a_year_of_heavy_use_reports_fast_and_stays_small(self):
        apps = ["App %d" % i for i in range(40)]
        day = "2026-10-20"
        rows = []
        for back in range(400):
            d = st.shift_day(day, -back)
            for hour in range(8, 24):
                for a in apps[(back + hour) % 7::5][:6]:
                    rows.append((d, hour, a, "Other", 300))
        self.store.db.execute("BEGIN")
        self.store.db.executemany("INSERT OR IGNORE INTO usage VALUES (?, ?, ?, ?, ?)", rows)
        self.store.db.execute("COMMIT")
        self.store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        started = time.monotonic()
        rep = self.store.report(day, {"App 1": "Code"}, "App 3")
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 0.1, "report took %.0f ms" % (elapsed * 1000))
        self.assertEqual(len(rep["year"]["days"]), 371)
        size = os.path.getsize(self.store.path)
        self.assertLess(size, 6 << 20, "%d rows took %d bytes" % (len(rows), size))

    def test_shift_day_handles_months_and_leap_years(self):
        self.assertEqual(st.shift_day("2024-03-01", -1), "2024-02-29")
        self.assertEqual(st.shift_day("2026-12-31", 1), "2027-01-01")
        self.assertEqual(st.shift_day("2026-10-20", -370), "2025-10-15")

    def test_database_is_private(self):
        self.assertEqual(os.stat(self.store.path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(os.path.dirname(self.store.path)).st_mode & 0o777, 0o700)
        for suffix in ("-wal", "-shm"):
            p = self.store.path + suffix
            if os.path.exists(p):
                self.assertEqual(os.stat(p).st_mode & 0o777, 0o600, p)

    def test_database_tightens_preexisting_permissive_modes(self):
        d = os.path.join(self.tmp.name, "permissive")
        os.mkdir(d, 0o755)
        os.chmod(d, 0o755)
        db_path = os.path.join(d, "usage.db")
        # Create valid db + sidecar files with world-readable permissions.
        db = sqlite3.connect(db_path)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE t (x INTEGER)")
        db.commit()
        db.close()
        for suffix in ("", "-wal", "-shm", "-journal", ".lock"):
            p = db_path + suffix
            if not os.path.exists(p):
                with open(p, "wb") as fh:
                    fh.write(b"")
            os.chmod(p, 0o644)
        store = st.Store(db_path)
        lock = st.lock_dir(db_path + ".lock")
        try:
            self.assertEqual(os.stat(d).st_mode & 0o777, 0o700)
            for suffix in ("", "-wal", "-shm", "-journal", ".lock"):
                p = db_path + suffix
                if os.path.exists(p):
                    self.assertEqual(os.stat(p).st_mode & 0o777, 0o600, p)
        finally:
            if lock is not None:
                os.close(lock)
            store.close()

    def test_database_refuses_symlink_directory(self):
        real_dir = os.path.join(self.tmp.name, "real_dir")
        os.mkdir(real_dir, 0o755)
        os.chmod(real_dir, 0o755)
        link_dir = os.path.join(self.tmp.name, "link_dir")
        os.symlink(real_dir, link_dir)
        with self.assertRaises(OSError):
            st.Store(os.path.join(link_dir, "usage.db"))
        with self.assertRaises(OSError):
            st.lock_dir(os.path.join(link_dir, "usage.db.lock"))
        # Target directory permissions were never altered and no db was created inside.
        self.assertEqual(os.stat(real_dir).st_mode & 0o777, 0o755)
        self.assertEqual(os.listdir(real_dir), [])
        # Dangling directory symlink is also refused.
        dangling = os.path.join(self.tmp.name, "dangling_dir")
        os.symlink(os.path.join(self.tmp.name, "nowhere"), dangling)
        with self.assertRaises(OSError):
            st.Store(os.path.join(dangling, "usage.db"))

    def test_database_refuses_symlink_db_and_sidecars(self):
        outside = os.path.join(self.tmp.name, "outside.dat")
        with open(outside, "wb") as fh:
            fh.write(b"keep")
        os.chmod(outside, 0o644)
        # Symlinked database file (live and dangling).
        d1 = os.path.join(self.tmp.name, "sym_db")
        os.mkdir(d1, 0o700)
        os.symlink(outside, os.path.join(d1, "usage.db"))
        with self.assertRaises(OSError):
            st.Store(os.path.join(d1, "usage.db"))
        self.assertEqual(os.stat(outside).st_mode & 0o777, 0o644)
        os.unlink(os.path.join(d1, "usage.db"))
        os.symlink(os.path.join(self.tmp.name, "missing"), os.path.join(d1, "usage.db"))
        with self.assertRaises(OSError):
            st.Store(os.path.join(d1, "usage.db"))
        # Symlinked lock file.
        os.symlink(outside, os.path.join(d1, "usage.db.lock"))
        with self.assertRaises(OSError):
            st.lock_dir(os.path.join(d1, "usage.db.lock"))
        # Symlinked SQLite sidecars (-wal, -shm, -journal).
        for suffix in ("-wal", "-shm", "-journal"):
            d2 = os.path.join(self.tmp.name, "sym_" + suffix.lstrip("-"))
            os.mkdir(d2, 0o700)
            db_path = os.path.join(d2, "usage.db")
            os.symlink(outside, db_path + suffix)
            with self.assertRaises(OSError):
                st.Store(db_path)
            self.assertEqual(os.stat(outside).st_mode & 0o777, 0o644)
            os.unlink(db_path + suffix)
            os.symlink(os.path.join(self.tmp.name, "missing"), db_path + suffix)
            with self.assertRaises(OSError):
                st.Store(db_path)

    def test_database_refuses_non_regular_files(self):
        d = os.path.join(self.tmp.name, "fifo_dir")
        os.mkdir(d, 0o700)
        fifo = os.path.join(d, "usage.db")
        os.mkfifo(fifo, 0o600)
        with self.assertRaises(OSError):
            st.Store(fifo)
        os.unlink(fifo)
        os.mkfifo(fifo + "-wal", 0o600)
        with self.assertRaises(OSError):
            st.Store(fifo)


# ------------------------------------------------------------------ daemon

class Daemon(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.world = World()
        self.hypr = FakeHypr(self.dir)
        self.db = os.path.join(self.dir, "share", "usage.db")
        self.world.process(100, "foot", children=[101])
        self.world.process(101, "bash", ppid=100, tty=tty(3), tpgid=102, children=[102])
        self.world.process(102, "claude", ppid=101, tty=tty(3), tpgid=102)
        self.hypr.active = client("foot", 100, title="secret-window-title")
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait()
            p.stdout.close()
            p.stdin.close()
            p.stderr.close()
        self.hypr.close()
        self.world.close()
        self.tmp.cleanup()

    def argv(self, *cmd):
        return [sys.executable, "-I", "-S", str(BRIDGE), *cmd, "--db", self.db, "--hypr", self.dir,
                "--proc", str(self.world.proc), "--dev", str(self.world.dev), "--apps", str(self.world.apps),
                "--steam", str(self.world.steam), "--inhibit", str(self.world.root / "inhibit")]

    def start(self):
        p = subprocess.Popen(self.argv("daemon"), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, env=dict(os.environ, TZ="UTC"))
        self.procs.append(p)
        return p

    def read(self, p, ev, timeout=5):
        """The next message of kind ev, skipping others."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            line = p.stdout.readline()
            if not line:
                raise AssertionError("the daemon ended: " + p.stderr.read().decode())
            msg = json.loads(line)
            if msg.get("ev") == ev:
                return msg
        raise AssertionError("no " + ev)

    def send(self, p, **msg):
        p.stdin.write((json.dumps(msg) + "\n").encode())
        p.stdin.flush()

    def test_follows_focus_counts_and_reports(self):
        p = self.start()
        self.assertEqual(self.read(p, "ready")["version"], 1)
        live = self.read(p, "live")
        self.assertEqual(live["app"], "Claude Code")
        self.assertTrue(live["counting"])
        self.hypr.wait_client()
        time.sleep(1.2)
        self.hypr.active = client("brave-discord.com__channels_@me-Default", 0, address="0x55aa02", title="DM with someone")
        self.hypr.push("activewindow>>brave-discord.com__channels_@me-Default,DM with someone")
        self.hypr.push("activewindowv2>>55aa02")
        live = self.read(p, "live")
        self.assertEqual((live["app"], live["category"]), ("Brave", "Web"))
        time.sleep(1.1)
        self.send(p, cmd="report", app="Claude Code")
        rep = self.read(p, "report")
        apps = {a: s for a, _c, s in rep["day"]["apps"]}
        self.assertGreaterEqual(apps["Claude Code"], 1)
        self.assertGreaterEqual(apps["Brave"], 1)
        self.assertNotIn("Discord", apps)
        self.assertEqual(rep["app"]["name"], "Claude Code")
        self.assertLess(rep["ms"], 100)
        p.stdin.close()
        self.assertEqual(p.wait(5), 0)
        self.assertEqual(p.stderr.read(), b"")
        # Titles and website identifiers never reach the disk.
        for name in os.listdir(os.path.dirname(self.db)):
            data = pathlib.Path(os.path.dirname(self.db), name).read_bytes()
            for secret in (b"secret-window-title", b"DM with someone", b"channels", b"discord.com", b"Discord"):
                self.assertNotIn(secret, data, name)

    def test_only_asks_hyprland_on_change(self):
        p = self.start()
        self.read(p, "live")
        self.hypr.wait_client()
        asked = len(self.hypr.requests)
        time.sleep(1.5)
        self.assertEqual(len(self.hypr.requests), asked)
        self.hypr.push("workspace>>3")
        self.hypr.push("openlayer>>notifications")
        self.hypr.push("activewindowv2>>55aa01")
        time.sleep(0.4)
        self.assertEqual(self.hypr.requests[asked:], ["j/activewindow"])

    def test_a_focus_storm_asks_hyprland_once(self):
        p = self.start()
        self.read(p, "live")
        self.hypr.wait_client()
        asked = len(self.hypr.requests)
        for i in range(40):
            self.hypr.push("activewindowv2>>55aa0%d" % (i % 3))
        time.sleep(0.6)
        self.assertEqual(self.hypr.requests[asked:], ["j/activewindow"])

    def test_a_deleted_database_is_made_again(self):
        p = self.start()
        self.read(p, "live")
        for name in os.listdir(os.path.dirname(self.db)):
            if name.startswith("usage.db") and not name.endswith(".lock"):
                os.unlink(os.path.join(os.path.dirname(self.db), name))
        self.send(p, cmd="report")
        self.read(p, "report")
        time.sleep(1.1)
        p.stdin.close()
        self.assertEqual(p.wait(5), 0)
        db = sqlite3.connect(self.db)
        self.assertGreaterEqual(db.execute("SELECT SUM(seconds) FROM usage").fetchone()[0], 1)
        db.close()

    def test_kill_9_loses_nothing_across_a_restart(self):
        p = self.start()
        self.read(p, "live")
        time.sleep(1.5)
        self.send(p, cmd="flush")
        time.sleep(1.5)
        p.kill()
        p.wait(5)
        q = self.start()
        self.read(q, "live")
        q.stdin.close()
        self.assertEqual(q.wait(5), 0)
        db = sqlite3.connect(self.db)
        total = db.execute("SELECT SUM(seconds) FROM usage").fetchone()[0]
        db.close()
        self.assertGreaterEqual(total, 3)

    def test_terminal_title_change_looks_again(self):
        p = self.start()
        self.read(p, "live")
        self.hypr.wait_client()
        self.world.process(101, "bash", ppid=100, tty=tty(3), tpgid=103, children=[103])
        self.world.process(103, "nvim", ppid=101, tty=tty(3), tpgid=103)
        self.hypr.push("windowtitlev2>>55aa01,nvim secret.txt")
        live = self.read(p, "live", timeout=4)
        self.assertEqual(live["app"], "Neovim")

    def test_commands_pause_idle_media_lock(self):
        p = self.start()
        self.read(p, "live")
        self.send(p, cmd="pause", paused=True)
        self.assertEqual(self.read(p, "live")["reason"], "paused")
        self.send(p, cmd="pause", paused=False)
        self.assertEqual(self.read(p, "live")["reason"], "")
        self.send(p, cmd="idle", idle=True, since=time.time() - 30)
        self.assertEqual(self.read(p, "live")["reason"], "idle")
        self.send(p, cmd="media", playing=True)
        self.assertEqual(self.read(p, "live")["reason"], "")
        self.send(p, cmd="lock", locked=True)
        self.assertEqual(self.read(p, "live")["reason"], "locked")
        self.send(p, cmd="config", overrides={"Claude Code": "Other", "x": "bogus"}, gamesIdle=False)
        self.send(p, cmd="lock", locked=False)
        live = self.read(p, "live")
        self.assertEqual(live["category"], "Other")
        p.stdin.write(b"not json\n" + b"x" * 70000 + b"\n[1,2]\n")
        p.stdin.flush()
        self.send(p, cmd="forget", what="today")
        self.assertEqual(self.read(p, "forgot")["what"], "today")
        self.assertEqual(self.read(p, "live")["today"], 0)

    def test_a_player_holding_a_logind_inhibitor_counts_while_away_under_its_new_name(self):
        # A JVM player: its class is a main class, its history is under the
        # old name, and it keeps the screen awake through systemd-inhibit.
        old = st.Store(self.db)
        old.add(st.day_key(time.time()), 0, "Com nuvio app MainKt", "Other", 120)
        old.close()
        self.world.desktop("nuvio.desktop", "Nuvio", "AudioVideo;Video;", "/opt/Nuvio.AppImage")
        self.world.process(700, "Nuvio", children=[701])
        self.world.process(701, "systemd-inhibit", ppid=700)
        self.world.inhibitor(27, 701, "sleep:idle")
        self.hypr.active = client("com-nuvio-app-MainKt", 700, address="0x55aa07")
        p = self.start()
        live = self.read(p, "live")
        self.assertEqual((live["app"], live["category"]), ("Nuvio", "Media"))
        self.assertGreaterEqual(live["today"], 120)
        self.assertEqual(live["top"][0][0], "Nuvio")
        self.send(p, cmd="idle", idle=True, since=time.time() - 300)
        self.send(p, cmd="pause", paused=True)
        self.assertEqual(self.read(p, "live")["reason"], "paused")
        self.send(p, cmd="pause", paused=False)
        live = self.read(p, "live")
        self.assertEqual((live["reason"], live["counting"], live["keepAwake"]), ("", True, True))
        # The film ends: the inhibitor goes, and the next look stops counting.
        os.unlink(self.world.root / "inhibit" / "27")
        self.send(p, cmd="idle", idle=True, since=time.time() - 300)
        self.assertEqual(self.read(p, "live")["reason"], "idle")
        p.stdin.close()
        self.assertEqual(p.wait(5), 0)
        db = sqlite3.connect(self.db)
        self.assertEqual(db.execute("SELECT name FROM alias WHERE old = 'Com nuvio app MainKt'").fetchone(), ("Nuvio",))
        self.assertEqual(db.execute("SELECT seconds FROM usage WHERE app = 'Com nuvio app MainKt'").fetchone(), (120,))
        db.close()

    def test_screensaver_focus_stops_counting(self):
        p = self.start()
        self.read(p, "live")
        self.hypr.wait_client()
        self.hypr.active = client("org.omarchy.screensaver", 77, address="0x55aa09")
        self.hypr.push("activewindowv2>>55aa09")
        live = self.read(p, "live")
        self.assertEqual((live["app"], live["counting"], live["reason"]), ("", False, "nothing"))

    def test_hyprland_going_away_ends_the_daemon(self):
        p = self.start()
        self.read(p, "live")
        self.hypr.wait_client()
        self.hypr.drop()
        self.assertEqual(self.read(p, "error")["message"], "Hyprland closed its event socket")
        self.assertEqual(p.wait(5), 3)

    def test_no_hyprland(self):
        os.unlink(os.path.join(self.dir, ".socket2.sock"))
        p = self.start()
        self.assertIn("event socket", self.read(p, "error")["message"])
        self.assertEqual(p.wait(5), 3)

    def test_one_daemon_at_a_time(self):
        p = self.start()
        self.read(p, "live")
        q = self.start()
        self.assertIn("Another", self.read(q, "error", timeout=10)["message"])
        self.assertEqual(q.wait(10), 4)

    def test_sigterm_writes_and_exits(self):
        p = self.start()
        self.read(p, "live")
        time.sleep(1.2)
        p.terminate()
        self.assertEqual(p.wait(5), 0)
        db = sqlite3.connect(self.db)
        total = db.execute("SELECT SUM(seconds) FROM usage").fetchone()[0]
        db.close()
        self.assertGreaterEqual(total, 1)

    def test_report_command_line(self):
        store = st.Store(self.db)
        store.add(st.day_key(time.time()), 9, "Foot", "Code", 60)
        store.close()
        out = subprocess.run(self.argv("report") + ["--app", "Foot", "--overrides", '{"Foot": "Chat"}'],
                             capture_output=True, env=dict(os.environ, TZ="UTC"), timeout=10)
        self.assertEqual(out.stderr, b"")
        rep = json.loads(out.stdout)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["day"]["apps"], [["Foot", "Chat", 60]])
        bad = subprocess.run([sys.executable, "-I", "-S", str(BRIDGE), "nope"], capture_output=True, timeout=10)
        self.assertEqual(bad.returncode, 2)
        self.assertFalse(json.loads(bad.stdout)["ok"])

    def test_daemon_rejects_symlink_database(self):
        os.makedirs(os.path.dirname(self.db), mode=0o700, exist_ok=True)
        outside = os.path.join(self.dir, "outside.db")
        with open(outside, "wb") as fh:
            fh.write(b"")
        os.symlink(outside, self.db)
        p = self.start()
        err = self.read(p, "error")
        self.assertIn("database", err["message"].lower())
        self.assertEqual(p.wait(5), 1)


if __name__ == "__main__":
    unittest.main()
