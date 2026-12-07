import sys

sys.dont_write_bytecode = True

import importlib.util
import os
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("screentime", ROOT / "bridge" / "screentime.py")
st = importlib.util.module_from_spec(spec)
spec.loader.exec_module(st)


def main():
    with tempfile.TemporaryDirectory() as td:
        db_path = os.path.join(td, "usage.db")
        store = st.Store(db_path)
        today = "2026-10-20"
        apps = [
            ("Claude Code", "Code"), ("Neovim", "Code"), ("Brave", "Web"),
            ("Discord", "Chat"), ("Spotify", "Media"), ("Steam", "Games"),
            ("Foot", "Code"), ("Obsidian", "Other"), ("mpv", "Media"), ("Zed", "Code"),
        ]
        # Seed 365 days x 8 hours x 8 apps (~23,360 rows)
        rows = []
        for back in range(365):
            day = st.shift_day(today, -back)
            for h in range(9, 17):
                a, c = apps[(back + h) % len(apps)]
                rows.append((day, h, a, c, 300 + ((back * 37 + h * 19) % 1800)))
                a2, c2 = apps[(back + h + 3) % len(apps)]
                rows.append((day, h, a2, c2, 120 + ((back * 13 + h * 7) % 900)))
        store.db.executemany(
            "INSERT OR REPLACE INTO usage(day, hour, app, category, seconds) VALUES (?, ?, ?, ?, ?)",
            rows,
        )
        store.set_alias("OldNuvio", "Nuvio")
        store.set_alias("Com nuvio", "Nuvio")

        # Warmup
        for _ in range(3):
            store.report(today, {"Obsidian": "Code"}, "Claude Code")

        iters = 30
        t0 = time.perf_counter()
        sink = 0
        for _ in range(iters):
            r = store.report(today, {"Obsidian": "Code"}, "Claude Code")
            sink += r["day"]["total"] + len(r["year"]["days"])
        dt_ms = (time.perf_counter() - t0) * 1000
        print(f"Store.report (365d, ~5.8k rows): {dt_ms:.2f} ms total ({dt_ms / iters:.2f} ms/op, sink={sink})")

        iters_sd = 20000
        t0 = time.perf_counter()
        last = ""
        for i in range(iters_sd):
            last = st.shift_day(today, -(i % 400))
        dt_sd = (time.perf_counter() - t0) * 1000
        print(f"shift_day (20k calls): {dt_sd:.2f} ms total ({dt_sd * 1000 / iters_sd:.2f} us/op, last={last})")
        store.close()


if __name__ == "__main__":
    main()
