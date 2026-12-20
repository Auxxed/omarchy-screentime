import sys

sys.dont_write_bytecode = True

import datetime
import importlib.util
import os
import tempfile
from pathlib import Path

from hypothesis import given, settings, strategies as st

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("screentime", ROOT / "bridge" / "screentime.py")
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)


# 1. Historical bug fix (commit d94dbe9): carry sub-second fractions across reload
@given(
    gap=st.floats(min_value=0.01, max_value=sc.RESUME_GAP, allow_nan=False, allow_infinity=False),
    extra=st.floats(min_value=0.0, max_value=10.0, allow_nan=False, allow_infinity=False),
)
@settings(max_examples=80, deadline=None)
def test_resume_carries_fractions_d94dbe9(gap, extra):
    with tempfile.TemporaryDirectory() as td:
        store = sc.Store(os.path.join(td, "u.db"))
        now = [1760950000.0, 100.0]
        t = sc.Tracker(store, clock=lambda: (now[0], now[1]))
        t.boot = "boot-abc12345"
        t.set_focus({"cls": "foot", "pid": 1}, {"app": "Foot", "category": "Code", "kind": "terminal"})
        t.flush()
        # Simulate daemon kill and reload after `gap` seconds
        base_wall = now[0]
        now[0] += gap
        now[1] += gap
        actual_gap = now[0] - base_wall
        if not (0 < actual_gap <= sc.RESUME_GAP):
            store.close()
            return
        t2 = sc.Tracker(store, clock=lambda: (now[0], now[1]))
        t2.boot = "boot-abc12345"
        t2.set_focus({"cls": "foot", "pid": 1}, {"app": "Foot", "category": "Code", "kind": "terminal"})
        credited = t2.resume("boot-abc12345")
        assert credited == int(actual_gap)
        assert abs(t2.span["carry"] - (actual_gap - int(actual_gap))) < 1e-6
        mono_before = now[1]
        now[0] += extra
        now[1] += extra
        actual_extra = now[1] - mono_before
        t2.close()
        total = sum(s for _a, _c, s in store.day_apps(sc.day_key(now[0])))
        assert abs(total - int(actual_gap + actual_extra)) <= 1
        store.close()


# 2. Historical bug fix (commit d4a0caa) + transitive alias flatness + week.days consistency
@given(
    prefix=st.sampled_from(sc.JVM_PREFIXES),
    brand=st.from_regex(r"[A-Za-z][a-z]{2,12}", fullmatch=True).filter(lambda x: x.lower() not in sc.GENERIC_PARTS),
    suffix=st.sampled_from(["MainKt", "AppKt", "Application", "Desktop", "Client"]),
)
@settings(max_examples=60, deadline=None)
def test_pretty_class_jvm_d4a0caa(prefix, brand, suffix):
    cls = f"{prefix}-{brand.lower()}-app-{suffix}"
    out = sc.pretty_class(cls)
    assert out.lower() == brand.lower(), f"pretty_class({cls!r}) -> {out!r}"
    assert out.lower() not in sc.GENERIC_PARTS


@given(
    s1=st.integers(min_value=1, max_value=3600),
    s2=st.integers(min_value=1, max_value=3600),
    s3=st.integers(min_value=1, max_value=3600),
)
@settings(max_examples=40, deadline=None)
def test_transitive_alias_and_week_category_consistency(s1, s2, s3):
    with tempfile.TemporaryDirectory() as td:
        store = sc.Store(os.path.join(td, "u.db"))
        today = "2026-10-20"
        store.add(today, 10, "Old1", "Other", s1)
        store.add(today, 11, "Mid2", "Web", s2)
        store.add(today, 12, "Final3", "Code", s3)
        store.set_alias("Old1", "Mid2")
        store.set_alias("Mid2", "Final3")
        aliases = store.aliases()
        # Depth <= 1: Old1 must point directly to Final3, no cycles
        assert aliases.get("Old1") == "Final3"
        assert aliases.get("Mid2") == "Final3"
        assert "Final3" not in aliases
        rep = store.report(today)
        assert rep["day"]["apps"] == [["Final3", "Code", s1 + s2 + s3]]
        assert rep["week"]["apps"] == [["Final3", "Code", s1 + s2 + s3]]
        today_bar = [d for d in rep["week"]["days"] if d["day"] == today][0]
        assert today_bar["categories"] == {"Code": s1 + s2 + s3}
        store.close()


# 3. Privacy invariant: private directories, filenames, and website hosts never leak
@given(
    secret=st.from_regex(r"[A-Za-z][A-Za-z0-9]{4,16}", fullmatch=True),
    tld=st.sampled_from(["com", "org", "net", "io", "example"]),
    prefix=st.sampled_from(["brave", "chrome", "chromium", "thorium", "custombrowser"]),
)
@settings(max_examples=60, deadline=None)
def test_resolver_never_leaks_paths_or_sites(secret, tld, prefix):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        proc_dir = root / "proc"
        dev_dir = root / "dev"
        apps_dir = root / "apps"
        steam_dir = root / "steam"
        for d in (proc_dir, dev_dir / "pts", apps_dir, steam_dir):
            d.mkdir(parents=True)
        pdir = proc_dir / "4242"
        (pdir / "task" / "4242").mkdir(parents=True)
        (pdir / "comm").write_text(f"{secret}.exe\n")
        (pdir / "cmdline").write_bytes(f"/home/user/{secret}/{secret}.exe\0".encode())
        r = sc.Resolver(sc.Proc(str(proc_dir), str(dev_dir)), sc.Desktop([str(apps_dir)]), [str(steam_dir)])
        game = r.resolve({"address": "0x1", "cls": "steam_app_default", "pid": 4242})
        assert game == {"app": "Steam game", "category": "Games", "kind": "game"}
        web = r.resolve({"address": "0x2", "cls": f"{prefix}-{secret.lower()}.{tld}__path-Default", "pid": 0})
        assert web["category"] == "Web"
        assert web["kind"] == "browser"
        assert secret.lower() not in web["app"].lower()
        assert sc.pretty_class(f"/home/user/{secret}/app") == ""


# 4. Bug fix: Tracker.take_back exact conservation across repeated float cuts
@given(
    total_secs=st.integers(min_value=1, max_value=500),
    cuts=st.lists(st.floats(min_value=0.0, max_value=520.0, allow_nan=False, allow_infinity=False), min_size=1, max_size=6),
)
@settings(max_examples=60, deadline=None)
def test_take_back_exact_conservation(total_secs, cuts):
    with tempfile.TemporaryDirectory() as td:
        store = sc.Store(os.path.join(td, "u.db"))
        base = 1760950000.0
        now = [base, 10.0]
        t = sc.Tracker(store, clock=lambda: (now[0], now[1]))
        t.set_focus({"cls": "foot", "pid": 1}, {"app": "Foot", "category": "Code", "kind": "terminal"})
        now[0] += total_secs
        now[1] += total_secs
        t.flush()
        for offset in cuts:
            t.take_back(base + offset)
            j_sum = sum(int(e - s) for _d, _h, _a, s, e in t.journal)
            db_sum = store.db.execute("SELECT COALESCE(SUM(seconds), 0) FROM usage").fetchone()[0]
            assert j_sum == db_sum, f"journal={j_sum} != db={db_sum}"
        # Taking back everything from base must leave 0 ghost seconds
        t.take_back(base)
        assert store.db.execute("SELECT COALESCE(SUM(seconds), 0) FROM usage").fetchone()[0] == 0
        assert t.journal == []
        store.close()


# 5. Calendar shift_day exact roundtrip
@given(
    d=st.dates(min_value=datetime.date(1970, 1, 1), max_value=datetime.date(2099, 12, 31)),
    delta=st.integers(min_value=-1000, max_value=1000),
)
@settings(max_examples=100, deadline=None)
def test_shift_day_roundtrip(d, delta):
    iso = d.isoformat()
    shifted = sc.shift_day(iso, delta)
    assert sc.shift_day(shifted, -delta) == iso


if __name__ == "__main__":
    test_resume_carries_fractions_d94dbe9()
    test_pretty_class_jvm_d4a0caa()
    test_transitive_alias_and_week_category_consistency()
    test_resolver_never_leaks_paths_or_sites()
    test_take_back_exact_conservation()
    test_shift_day_roundtrip()
    print("ALL 6 HYPOTHESIS PROPERTY SUITES PASSED.")
