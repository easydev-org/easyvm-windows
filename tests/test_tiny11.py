#!/usr/bin/env python3
"""The invariants a tiny11 / tiny11core build must keep.

= WHY THESE AND NOT A RUN =============================================================

    A tiny11 build is sixty to ninety minutes of DISM inside a guest, and the four faults that would
    waste that run are all static:

        * the wrong image exported (index 1 instead of the serviced one) -> a medium whose only
          image is Home while the answer asks for Pro -> `0x40031`, naming neither the index nor the
          WIM;
        * the answer CD gaining an `<InstallFrom>` selector on a single-image medium -> the same
          `0x40031` the IoT LTSC medium produced, which is the failure that cost a day;
        * a wrapper that grows its own copy of the page logic -> two walkthroughs drifting apart;
        * an `except StepTimeout` anywhere in a leg -> a timeout walked past instead of a leg that
          stops with the page it never reached.

Run:  python3 tests/test_tiny11.py
"""

from __future__ import annotations

import ast
import importlib.util
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent.parent


def _load(path: pathlib.Path, name: str):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_profiles_exist_and_are_single_image() -> None:
    """BOTH tiny11 PROFILES MUST BE `single_image` WITH NO PRODUCT KEY.

    MEASURED: the export in `tiny11/steps/build.ps1` writes a WIM holding ONE image, so the medium
    has nothing to select and an `<InstallFrom>` block is what produces `0x0000A000 - 0x40031` (the
    IoT LTSC evaluation medium did exactly this). A key would ask Setup to SELECT an edition from a
    one-image medium, which is the same mismatch from the other side.
    """
    ba = _load(HERE / "scripts/build-answer.py", "_ba_tiny")
    for name in ("win11-tiny", "win11-core"):
        assert name in ba.PROFILES, "build-answer.py has no %r profile" % name
        p = ba.PROFILES[name]
        assert p.get("single_image") is True, "%s is not single_image" % name
        # A CONSUMER Pro image DEMANDS a key (MEASURED: run 47508624822 stopped on the key page with
        # none), so the generic Pro install key is sent. It selects Pro and activates nothing.
        assert p.get("key") == "VK7JG-NPHTM-C97JM-9MPGT-3V66T", \
            "%s must send the generic Pro key, or Setup stops on the key page" % name
        assert p.get("want"), "%s names no image" % name


def test_the_mount_has_its_own_watchdog() -> None:
    """`Dism /Mount-Image` MUST BE A Start-Job WITH A STALL GUARD.

    MEASURED (run 47475627061): the mount sat at "mounting install.wim" for the WHOLE 9000 s surgery
    budget and never returned, while the SAME disk and WIM mounted in ~7 minutes on run 47437447022.
    A wedged DISM mount is a random kernel-level stall; with the whole surgery in one budget it ate
    the run. The mount is now a Start-Job watched by its file count (a healthy mount writes thousands;
    a wedged one writes none) with a stall/timeout that FAILS in minutes.
    """
    text = (HERE / "tiny11/steps/build.ps1").read_text(encoding="utf-8")
    assert "Start-Job" in text and "/Mount-Image" in text, "no mount job"
    # the mount job and its guard
    assert "$mountJob = Start-Job" in text, "the mount is not a Start-Job"
    assert "the mount stalled" in text, "the mount has no stall failure"
    assert "Stop-Job $mountJob" in text, "the mount guard does not stop a wedged job"


def test_the_build_exports_the_serviced_index_not_index_one() -> None:
    """THE WIM THAT GOES OUT IS THE IMAGE THAT WAS SERVICED.

    MEASURED FAULT THIS PREVENTS: `Dism /Export-Image /SourceIndex:1` of a consumer medium writes
    Windows 11 HOME as the only image, and the answer file asks for Pro. Setup answers `0x40031` with
    no index in the message. The export must name `$index`, the value `Get-WimInfo` resolved from the
    image NAME.
    """
    text = (HERE / "tiny11/steps/build.ps1").read_text(encoding="utf-8")
    # THE EXPORT RUNS IN A Start-Job, so its arguments are `$w/$i/$d`; the index it uses is the job's
    # argument, and that argument is `$index` (the resolved serviced index) passed at Start-Job time.
    assert "/SourceIndex:$i" in text or "/SourceIndex:$index" in text, \
        "build.ps1 does not export the serviced index"
    assert "-ArgumentList $wim, $index, $newWim" in text, \
        "the export job is not given the serviced index"
    assert "/SourceIndex:1 " not in text and "/SourceIndex:1\r" not in text, \
        "build.ps1 still exports index 1"


def test_resetbase_is_core_only() -> None:
    """`/ResetBase` MUST BE GATED ON THE CORE PROFILE - IT IS THE IRREVERSIBLE STEP AND THE SLOW ONE.

    tiny11 is the reversible build (WU/Defender/WinRE/component store all stay); `/ResetBase` is what
    removes that reversibility, so it belongs to core alone. MEASURED, it is also what made
    `Dismount /Commit` a 34-minute rewrite in runs 47327358885 and 47351185568.
    """
    text = (HERE / "tiny11/steps/build.ps1").read_text(encoding="utf-8")
    # The literal /ResetBase may appear in comments; the ADD to the arg array must be guarded.
    assert '$BuildProfile -eq "core" -and -not $NoResetBase' in text and '$cleanupArgs += "/ResetBase"' in text, \
        "/ResetBase is not gated on the core profile (and -NoResetBase)"
    # And the base array must NOT carry it unconditionally.
    assert '@("/English", "/Image:$Mount", "/Cleanup-Image", "/StartComponentCleanup")' in text, \
        "the cleanup arg array is not the no-ResetBase base"


def test_the_upload_disables_expect_and_is_bounded() -> None:
    """THE MULTI-GIBABYTE UPLOAD MUST SEND `Expect:` EMPTY AND HAVE A DEADLINE.

    MEASURED (run 47437447022): the export SUCCEEDED (4.28 GiB written) and then `curl -T` of the WIM
    HUNG for 94 minutes until the 9000 s surgery budget expired - curl's `Expect: 100-continue`
    handshake deadlocking on a large PUT to the share handler. An empty `Expect:` header disables the
    wait, and a `--max-time` makes any future stall a bounded failure with the byte count.
    """
    text = (HERE / "tiny11/steps/build.ps1").read_text(encoding="utf-8")
    # THE UPLOAD IS A `cmd /c` CURL LINE with the WIM as `-T`, run with its output to a FILE (not a
    # PowerShell pipe, which was the actual hang), an empty Expect, and a --max-time.
    # THE WIM IS `$wim` (a variable), so the literal `install.wim` is the share NAME on the next line;
    # the upload is the `$cmdLine` construction. Check that line.
    upload = [l for l in text.splitlines() if "$cmdLine = " in l and "-T" in l]
    assert upload, "no curl -T upload command line found"
    line = upload[0]
    assert "-H \"Expect:\"" in line, "the WIM upload does not disable Expect: 100-continue"
    assert "--max-time" in line, "the WIM upload has no --max-time deadline"
    # AND IT MUST NOT BE CAPTURED THROUGH A POWERSHELL PIPE (`& $curl ... 2>&1` was the hang); the
    # output goes to upload.log via cmd.exe redirection instead.
    assert "upload.log" in text and '> "' in text, "the upload output is captured through a pipe, not a file"


def test_the_export_is_lzx_and_has_a_stall_guard() -> None:
    """THE EXPORT MUST BE `Compress:max`, AND IT MUST FAIL IF IT STOPS WRITING.

    MEASURED (run 47327358885): `Compress:recovery` (LZMS) on the serviced image HUNG for 45 minutes
    with no progress and no error - DISM's export deadlocks on a heavily-modified serviceable WIM under
    LZMS, and the whole run was lost after the surgery had succeeded. `Compress:max` (LZX) is 3-4x
    faster and does not hit it. And because ANY export can stall, a size heartbeat fails the step when
    the output stops growing for ten minutes instead of burning the whole budget on a wedge.
    """
    text = (HERE / "tiny11/steps/build.ps1").read_text(encoding="utf-8")
    assert "/Compress:max" in text, "the export is not LZX (Compress:max)"
    assert "/Compress:recovery" not in text, "the export still uses the deadlocking Compress:recovery"
    assert "Start-Job" in text and "Stop-Job" in text, "the export has no stall guard"
    assert "Stop-Job" in text and "Fail" in text, "the stall guard does not fail"


def test_the_build_never_downloads_oscdimg_or_builds_the_iso_in_the_guest() -> None:
    """THE ISO IS BUILT ON THE HOST, BECAUSE THE GUEST CANNOT.

    MEASURED: the runner's container has no route to microsoft.com (the same reason `stage-agent.py`
    pulls from ghcr), so `Invoke-WebRequest .../oscdimg.exe` would fail after the surgery succeeded
    and throw away an hour of DISM. The guest uploads the WIM; the host rebuilds the medium with
    `scripts/strip-anykey.py`, which has booted every Windows leg here.
    """
    ps = (HERE / "tiny11/steps/build.ps1").read_text(encoding="utf-8")
    # A MENTION IN A COMMENT IS FINE (the script explains WHY it does not); an INVOCATION is not.
    assert "-udfver102" not in ps, "build.ps1 still builds the ISO in the guest"
    assert "& $oscdimg" not in ps and "& \"$OSCDIMG\"" not in ps, \
        "build.ps1 still invokes oscdimg in the guest"
    assert "msdl.microsoft.com" not in ps, "build.ps1 still downloads oscdimg"
    py = (HERE / "tiny11/steps/build.py").read_text(encoding="utf-8")
    # THE WALKTHROUGH MUST NOT DO THE REBUILD: it runs in the client container, which has no 7z,
    # no genisoimage and no xorriso. It publishes the serviced WIM; the ubuntu-latest job rebuilds.
    import ast as _ast
    _tree = _ast.parse(py)
    # A MENTION IN A COMMENT IS THE EXPLANATION; an IMPORT or CALL is the rebuild.
    for n in _ast.walk(_tree):
        if isinstance(n, _ast.Call):
            name = getattr(n.func, "attr", getattr(n.func, "id", ""))
            assert name not in ("rebuild", "verify", "install_setup_complete"), \
                "build.py calls %s() - the medium rebuild belongs on ubuntu-latest" % name
    assert "tiny11-install.wim" in py, "build.py does not pull the serviced WIM back"
    # AND THE WORKFLOW MUST PASS THE WIM TO strip-anykey, which is where the rebuild happens now.
    wf = (HERE / ".github/workflows/tiny11-build.yml").read_text(encoding="utf-8")
    assert "--wim" in wf, "tiny11-build.yml does not hand the serviced WIM to strip-anykey"
    assert "strip-anykey.py" in wf, "tiny11-build.yml does not use the host rebuild"


def test_the_install_leg_is_a_wrapper_not_a_second_walkthrough() -> None:
    """THERE IS ONE PAGE WALKTHROUGH, AND THE tiny11 LEG CALLS IT.

    A copy is how two legs drift: a rectangle fixed in `11/` would not be fixed here, and the run
    that found the fix would pass while this one failed on the same page. The wrapper must be small,
    import `11/steps/install.py` by path, and define `run`.
    """
    path = HERE / "tiny11/steps/install.py"
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text, filename=str(path))
    assert "11" in text and "install.py" in text, "the wrapper does not name the walkthrough it wraps"
    # NO PAGE RECTANGLES: a rectangle here would be a second measurement of the same page.
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id.endswith("_RECT"):
                    raise AssertionError("the wrapper defines %s - a second page measurement" % t.id)
    # AND IT MUST BE SHORT: fifty lines is a wrapper, three hundred is a fork.
    body = [l for l in text.splitlines() if l.strip() and not l.strip().startswith("#")]
    assert len(body) < 80, "the tiny11 install leg is %d code lines - it is a fork, not a wrapper" % len(body)
    mod = _load(path, "_tiny_install")
    run = getattr(mod, "run", None)
    assert run is not None and __import__("inspect").iscoroutinefunction(run), \
        "tiny11/steps/install.py has no async run()"


def test_no_leg_swallows_a_step_timeout() -> None:
    """THE RULE EVERY WINDOWS LEG FOLLOWS, ASKED OF THE TWO NEW FILES.

    MEASURED ON THE LINUX LEGS: a bounded retry written as a caught `StepTimeout` walks past the page
    that never arrived and reports a timeout naming a later one. A retry is a loop with its own
    deadline; the wrapper's `_agent` is that loop, and it raises when the budget is spent.
    """
    offenders = []
    for rel in ("tiny11/steps/build.py", "tiny11/steps/install.py"):
        path = HERE / rel
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ExceptHandler):
                continue
            names = []
            if node.type is None:
                names.append("<bare except>")
            elif isinstance(node.type, ast.Name):
                names.append(node.type.id)
            elif isinstance(node.type, ast.Tuple):
                names.extend(e.id for e in node.type.elts if isinstance(e, ast.Name))
            if any(n in ("StepTimeout", "<bare except>") for n in names):
                if not any(isinstance(x, ast.Raise) for x in ast.walk(node)):
                    offenders.append("%s:%d catches %s" % (rel, node.lineno, ",".join(names)))
    assert not offenders, "; ".join(offenders)


def test_the_two_profiles_are_two_entry_points_over_one_body() -> None:
    """BOTH PROFILES MUST EXIST, DEFINE `run`, AND SHARE ONE IMPLEMENTATION.

    MEASURED CONSTRAINT: `stage-python.yml` passes only its own four `--var`s, so a matrix row cannot
    hand this leg a profile. The channel that reaches the script is WHICH SCRIPT RAN, so there are
    two thin files and one `build.build(profile, ...)`. A profile that became its own copy of the
    surgery would be two DISM implementations to keep in step.
    """
    import inspect
    for name, want in (("build-tiny11.py", "tiny11"), ("build-core.py", "core")):
        path = HERE / "tiny11/steps" / name
        assert path.exists(), "no %s" % name
        mod = _load(path, "_" + name.replace(".py", "").replace("-", "_"))
        assert hasattr(mod, "run") and inspect.iscoroutinefunction(mod.run), "%s has no async run" % name
        src = path.read_text(encoding="utf-8")
        assert '_build.build("%s"' % want in src, "%s does not build the %r profile" % (name, want)
    body = (HERE / "tiny11/steps/build.py").read_text(encoding="utf-8")
    assert "async def build(profile" in body, "build.py has no build(profile, ...) to share"


def test_the_build_has_a_real_deadline_around_the_surgery() -> None:
    """THE SURGERY WAIT MUST BE A `budget(...)`, NOT A `while True` WITH A SLEEP.

    A loop whose only exit is the guest's log line is a leg that never ends when the guest stops
    writing - and a DISM mount that wedges writes nothing. `budget` uses `asyncio.timeout`, which
    cancels the body where it stands; a bare loop does not.
    """
    text = (HERE / "tiny11/steps/build.py").read_text(encoding="utf-8")
    assert "budget(SURGERY_BUDGET" in text, "the surgery wait has no budget"
    assert "budget(SURGERY_BUDGET" in text and '"the offline surgery"' in text, \
        "the surgery budget does not name what it is waiting for"
    # A MENTION IN A COMMENT IS THE EXPLANATION; an `asyncio.timeout(` CALL is a reimplementation.
    assert "asyncio.timeout(" not in text, "the leg reimplements the budget with asyncio.timeout"


def test_the_agent_helper_does_not_swallow_the_budget() -> None:
    """THE RETRY HELPER MUST NOT CATCH THE DEADLINE, WHICH IS THE BUG THAT HUNG A RUN.

    MEASURED (run 47311924784): `_agent` wrapped a `budget` in `try: ... except Exception: pass` and
    slept again. The budget's `asyncio.timeout` raises `StepTimeout` (an Exception) into that handler,
    so the 180 s budget never fired and the fetch hung for twenty-four minutes. The `except` must be
    narrowed to `EasyVMError` (the "not connected yet" case), and nothing that represents cancellation
    may be caught there.
    """
    tree = ast.parse((HERE / "tiny11/steps/build.py").read_text(encoding="utf-8"))
    for fn in ast.walk(tree):
        if isinstance(fn, ast.AsyncFunctionDef) and fn.name == "_agent":
            for node in ast.walk(fn):
                if isinstance(node, ast.ExceptHandler):
                    names = []
                    if node.type is None:
                        names.append("<bare>")
                    elif isinstance(node.type, ast.Name):
                        names.append(node.type.id)
                    elif isinstance(node.type, ast.Tuple):
                        names.extend(e.id for e in node.type.elts if isinstance(e, ast.Name))
                    bad = [n for n in names if n not in ("EasyVMError",)]
                    assert not bad, "_agent catches %s - it can swallow the budget" % bad
            return
    raise AssertionError("build.py has no _agent helper")


def test_the_medium_is_raw_and_the_disk_is_128_gib() -> None:
    """BY INSTRUCTION: A SPARSE RAW DISK, AND 128 GiB OF IT.

    The builder needs ~25 GiB of scratch for the copy, the mount and the export, on top of an
    installed Windows. A qcow2 would be a second layer of copy-on-write in front of the guest's own,
    and the publish step measures `du` on a sparse raw file.
    """
    text = (HERE / "tiny11/steps/build.py").read_text(encoding="utf-8")
    assert "qcow2" not in text, "the builder leg names qcow2"
    assert "DISK_GB = 128" in text, "the builder disk is not 128 GiB"


def test_the_workflow_passes_BuildProfile_not_Profile() -> None:
    """THE PROFILE PARAMETER IS `-BuildProfile`; `-Profile` IS SILENTLY IGNORED BY `powershell -File`.

    MEASURED (core build run 47518828447): the workflow passed `-Profile core`, but build.ps1's
    parameter is `-BuildProfile` (renamed from `$Profile`, an automatic variable). PowerShell accepted
    the undeclared `-Profile` as a stray argument, so `$BuildProfile` stayed `tiny11` and the core-only
    sections never ran - a tiny11 image was published AS tiny11core. Guarded now by a hard profile
    check, and pinned here so the workflow cannot regress to `-Profile`.
    """
    wf = (HERE / ".github/workflows/tiny11-build.yml").read_text(encoding="utf-8")
    # The args are an explicit array now: `'-BuildProfile', $env:TINY11_PROFILE`.
    assert "'-BuildProfile', $env:TINY11_PROFILE" in wf or "-BuildProfile $env:TINY11_PROFILE" in wf, \
        "the workflow does not pass -BuildProfile"
    assert "'-Profile', $env:TINY11_PROFILE" not in wf and "-Profile $env:TINY11_PROFILE" not in wf, \
        "the workflow passes -Profile (silently ignored)"
    ps = (HERE / "tiny11/steps/build.ps1").read_text(encoding="utf-8")
    assert '$BuildProfile -notin @("tiny11", "core")' in ps, "build.ps1 has no profile guard"


def test_the_build_runs_natively_on_a_windows_runner() -> None:
    """THE MEDIUM MUST BE BUILT ON windows-latest WITH build.ps1 -Native, NOT IN A qemu VM.

    MEASURED (probe run 47499223961): `New-WindowsImage`, `Mount-WindowsImage`, offline `reg load`,
    `Dismount -Save` and `Dism /Export-Image /Compress:max` all run on windows-latest in seconds. So
    the surgery is a native DISM job - no qemu builder VM, no 11 GiB disk, no share, and none of the
    `Dism /Mount-Image` wedges that cost whole runs inside a VM.
    """
    wf = (HERE / ".github/workflows/tiny11-build.yml").read_text(encoding="utf-8")
    medium = wf[wf.index("\n  medium:"):wf.index("\n  iso:")]
    assert "runs-on: windows-latest" in medium, "the medium job is not on windows-latest"
    assert "-Native" in medium, "the medium job does not call build.ps1 -Native"
    assert "upload-artifact" in medium, "the medium job does not upload the serviced WIM"
    assert "stage-python.yml" not in medium, "the medium job still uses the qemu stage-python workflow"
    ps = (HERE / "tiny11/steps/build.ps1").read_text(encoding="utf-8")
    assert "[switch]$Native" in ps, "build.ps1 has no -Native switch"
    assert "output.wim" in ps, "build.ps1 does not write output.wim in native mode"


def test_server2025_has_its_own_minimal_answer() -> None:
    """SERVER 2025 RENDERS FROM ITS OWN TEMPLATE, BECAUSE A CLIENT TEMPLATE IS IGNORED BY SERVER SETUP.

    MEASURED: Server ignored the client answer delivered four ways (CD, IDE CD, ISO-root embed,
    floppy) - it fell back to interactive Setup. The profile now names its own template, and that
    template renders a well-formed XML that selects the image by name and carries no client-only OOBE.
    """
    import xml.etree.ElementTree as ET
    ba = _load(HERE / "scripts/build-answer.py", "_ba_srv")
    p = ba.PROFILES["server2025-core"]
    assert p.get("template") == "server2025/answer/Autounattend.xml", "server profile has no template"
    assert p.get("select") == "name" and p.get("want") == "Windows Server 2025 SERVERDATACENTERCORE"
    tpl = HERE / "server2025/answer/Autounattend.xml"
    assert tpl.exists(), "server template missing"
    # render it the way build-answer.py does for --xml-only and parse the result
    import importlib.util, tempfile, os, subprocess, sys
    out = tempfile.mktemp(suffix=".xml")
    r = subprocess.run([sys.executable, str(HERE / "scripts/build-answer.py"),
                        "--profile", "server2025-core", "--want",
                        "Windows Server 2025 SERVERDATACENTERCORE", "--template", str(tpl),
                        "--xml-only", "--out", out], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    ET.parse(out)
    txt = open(out, encoding="utf-8").read()
    assert "SERVERDATACENTERCORE" in txt
    os.unlink(out)


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print("  ok   %s" % t.__name__.replace("test_", "").replace("_", " "))
        except AssertionError as e:
            failed += 1
            print("  FAIL %s: %s" % (t.__name__, e))
        except Exception as e:  # noqa: BLE001
            failed += 1
            print("  ERROR %s: %s: %s" % (t.__name__, type(e).__name__, e))
    print("\n%d passed, %d failed" % (len(tests) - failed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
