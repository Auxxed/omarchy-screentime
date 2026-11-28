#!/usr/bin/python3 -I
"""Static checks that keep the plugin inside the marketplace's security
rules: plain-text QML sinks, absolute argv-only processes, no shell strings,
no invisible characters, no network at all in the bridge, parameterised SQL,
a data folder outside the plugin, a fixed IPC surface, a valid manifest.

    python3 -I tests/test_hardening.py
"""

import json
import pathlib
import re
import sys
import unittest

sys.dont_write_bytecode = True

ROOT = pathlib.Path(__file__).resolve().parents[1]
SKIP = {".git", "__pycache__", "node_modules"}


def sources(*suffixes, tests=True):
    for path in sorted(ROOT.rglob("*")):
        parts = set(path.relative_to(ROOT).parts)
        if not path.is_file() or path.suffix not in suffixes or SKIP & parts:
            continue
        if tests or "tests" not in parts:
            yield path


def blocks(text, type_name):
    """The body of every `TypeName {` block, braces matched."""
    for match in re.finditer(r"(?<![\w.])" + type_name + r"\s*\{", text):
        depth, i = 1, match.end()
        while depth and i < len(text):
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        yield text.count("\n", 0, match.start()) + 1, text[match.end():i - 1]


def own_properties(body):
    """The block's text with nested child blocks removed."""
    out, depth = [], 0
    for ch in body:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif depth == 0:
            out.append(ch)
    return "".join(out)


# Built from code points so this file holds none of them itself.
INVISIBLE = re.compile("[%s]" % "".join(
    "%s-%s" % (chr(a), chr(b)) for a, b in (
        (0x061C, 0x061C), (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x2069), (0xFEFF, 0xFEFF),
        (0xE000, 0xF8FF), (0xF0000, 0x10FFFF),
    )
))


class Hardening(unittest.TestCase):
    def test_every_text_is_plain(self):
        missing = []
        for path in sources(".qml"):
            text = path.read_text()
            for line, body in blocks(text, "Text"):
                if "textFormat: Text.PlainText" not in own_properties(body):
                    missing.append(f"{path.relative_to(ROOT)}:{line}")
        self.assertEqual(missing, [], "Text without textFormat: Text.PlainText")

    def test_no_whole_output_collectors_or_shell_strings(self):
        for path in sources(".qml"):
            text = path.read_text()
            self.assertNotIn("StdioCollector", text, path.name)
            self.assertIsNone(re.search(r'"(?:ba)?sh"\s*,\s*"-l?c"', text), path.name)
            self.assertNotIn("bar.run(", text, path.name)

    def test_processes_start_absolute_programs(self):
        for path in sources(".qml"):
            text = path.read_text()
            for match in re.finditer(r"(?:command\s*[:=]|execDetached\()\s*\[\s*([^\],\s]+)", text):
                first = match.group(1)
                line = text.count("\n", 0, match.start()) + 1
                self.assertTrue(first.startswith('"/'), f"{path.name}:{line} starts with {first}")

    def test_python_never_uses_a_shell(self):
        for path in sources(".py", tests=False):
            text = path.read_text()
            self.assertNotIn("shell=True", text, path.name)
            self.assertNotIn("os.system(", text, path.name)
            self.assertNotIn("os.popen(", text, path.name)
            self.assertNotIn("subprocess", text, path.name)

    def test_helpers_run_isolated(self):
        for path in sources(".py", tests=False):
            first = path.read_text().splitlines()[0]
            if first.startswith("#!"):
                self.assertIn(" -I", first, path.name)

    def test_no_invisible_characters_in_code(self):
        found = []
        for path in sources(".qml", ".js", ".py", ".sh", ".mjs"):
            for n, line in enumerate(path.read_text().splitlines(), 1):
                if INVISIBLE.search(line):
                    found.append(f"{path.relative_to(ROOT)}:{n}")
        self.assertEqual(found, [], "write glyphs and controls as escapes")

    def test_bridge_never_writes_into_the_plugin(self):
        text = (ROOT / "bridge" / "screentime.py").read_text()
        self.assertIn("sys.dont_write_bytecode = True", text)
        # The database lives under the XDG data home, never beside the code.
        self.assertIn('"auxxed.screentime", "usage.db"', text)
        self.assertNotIn("__file__", text)

    def test_bridge_has_no_network(self):
        text = (ROOT / "bridge" / "screentime.py").read_text()
        for banned in ("AF_INET", "http.client", "urllib", "import requests", "create_connection", "subprocess"):
            self.assertFalse(banned in text, banned)
        self.assertEqual(text.count("socket.socket("), 2)
        self.assertEqual(text.count("socket.AF_UNIX"), 2)

    def test_sql_is_parameterised(self):
        text = (ROOT / "bridge" / "screentime.py").read_text()
        for match in re.finditer(r"\.execute(?:many|script)?\(", text):
            depth, i = 1, match.end()
            while depth and i < len(text):
                depth += {"(": 1, ")": -1}.get(text[i], 0)
                i += 1
            call = text[match.end():i - 1]
            line = text.count("\n", 0, match.start()) + 1
            self.assertNotRegex(call, r'%\s*\(|"\s*\+|\+\s*"|\bf"|\.format\(', f"screentime.py:{line}")

    def test_ipc_surface(self):
        text = (ROOT / "Panel.qml").read_text()
        handlers = list(blocks(text, "IpcHandler"))
        self.assertEqual(len(handlers), 1)
        methods = re.findall(r"function (\w+)\(", handlers[0][1])
        # pause and resume only stop or restart counting: nothing is lost or
        # deleted through IPC.
        self.assertEqual(sorted(methods), ["close", "open", "pause", "resume", "status", "today", "toggle"])
        self.assertNotIn("forget", handlers[0][1])
        # Only the leader answers, so three monitors never register three.
        self.assertRegex(text, r"Loader \{\s*active: root\.leader\s*sourceComponent: IpcHandler")

    def test_side_effects_live_in_the_service_or_the_leader(self):
        text = (ROOT / "Panel.qml").read_text()
        self.assertNotIn("Process {", text)
        for line_no, line in enumerate(text.splitlines(), 1):
            if "execDetached(" in line and "wl-copy" not in line:
                # Notifications are sent from one function, gated on the leader.
                self.assertIn("sendNotice", "".join(text.splitlines()[max(0, line_no - 6):line_no]), line_no)
        self.assertIn("if (!root.leader", text)

    def test_manifest(self):
        manifest = json.loads((ROOT / "manifest.json").read_text())
        self.assertRegex(manifest["version"], r"^\d+\.\d+\.\d+$")
        self.assertEqual(manifest["id"], "auxxed.screentime")
        self.assertEqual(manifest["barWidget"]["allowMultiple"], False)
        self.assertEqual(sorted(manifest["kinds"]), ["bar-widget", "service"])
        for entry in manifest["entryPoints"].values():
            self.assertTrue((ROOT / entry).is_file(), entry)
        panel = (ROOT / "Panel.qml").read_text()
        self.assertIn('moduleName: "' + manifest["id"] + '"', panel)

    def test_no_agent_files_or_dev_junk(self):
        for name in ("AGENTS.md", "CLAUDE.md", ".claude", ".codex", ".agents", ".gemini", "__pycache__"):
            self.assertFalse((ROOT / name).exists(), name)
        for path in ROOT.rglob("*"):
            if ".git" in path.relative_to(ROOT).parts or not path.is_file():
                continue
            self.assertLess(path.stat().st_size, 512 * 1024, path.name)
            self.assertFalse(path.name.endswith((".db", ".db-wal", ".db-shm", ".lock")), path.name)

    def test_settings_defaults_agree(self):
        manifest = json.loads((ROOT / "manifest.json").read_text())
        defaults = manifest["barWidget"]["defaults"]
        schema = {s["key"]: s for s in manifest["barWidget"]["schema"]}
        panel = (ROOT / "Panel.qml").read_text()
        for key, value in defaults.items():
            if key in schema:
                self.assertEqual(schema[key]["defaultValue"], value, key)
            if isinstance(value, bool):
                self.assertRegex(panel, r'setting\("%s", %s\)' % (key, "true" if value else "false"), key)
            elif isinstance(value, (int, str)):
                self.assertRegex(panel, r'setting\("%s", %s\)' % (key, json.dumps(value)), key)

    def test_no_bare_color_or_duration_literals(self):
        bare_color = []
        bare_duration = []
        for path in sources(".qml"):
            text = path.read_text()
            for n, line in enumerate(text.splitlines(), 1):
                code = line.split("//", 1)[0]
                if re.search(r"(?<![\w.])Color\.[a-z]", code):
                    bare_color.append(f"{path.relative_to(ROOT)}:{n}")
                if re.search(r"\bduration\s*:\s*\d+\b", code):
                    bare_duration.append(f"{path.relative_to(ROOT)}:{n}")
        self.assertEqual(bare_color, [], "qualify Color.* with Commons.Color.* for Qt 6.12")
        self.assertEqual(bare_duration, [], "wrap animation durations in Style.duration(...)")


if __name__ == "__main__":
    unittest.main()
