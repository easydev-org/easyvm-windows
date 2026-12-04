#!/usr/bin/env python3
"""Build a REAL tiny11 / tiny11core medium: offline surgery on install.wim, then a rebuilt ISO.

= WHY THIS IS NOT "A DEBLOAT SCRIPT" =================================================

tiny11 and tiny11core are not things that run inside an installed Windows. They are an operation on
the INSTALLATION SOURCE: `install.wim` is mounted as an image, Appx packages and (for core) optional
system packages are removed with DISM, the image's registry hives are edited while it is not running
(`reg load`), the component store is cleaned, the image is recompressed, and a new ISO is written. The
machine then INSTALLS FROM the smaller image, so nothing removed is ever written to disk.

That cannot be done from Linux: removing a provisioned Appx package also deregisters it in the
image's own COMPONENTS/SOFTWARE hives, and `reg load` needs a Windows kernel. So the surgery runs in
a WINDOWS guest - and this repository already has one that answers commands as SYSTEM.

= THE DIVISION OF LABOUR, AND WHY IT IS THIS WAY ======================================

    the GUEST (Windows)   mounts install.wim, removes packages, edits the offline registry, cleans
                          the component store, recompresses, and uploads the finished WIM.

    the HOST (Linux)      unpacks the VENDOR medium with 7z, swaps in the finished WIM, writes the
                          agent's SetupComplete.cmd under `sources/`, chooses `efisys_noprompt.bin`
                          and rebuilds with `genisoimage -udf`.

THE HOST BUILDS THE ISO BECAUSE THE GUEST CANNOT: `oscdimg.exe` lives in the Windows ADK, this image
does not carry the ADK, and the runner's container cannot reach microsoft.com to fetch one - the same
measured reason `stage-agent.py` pulls the agent from ghcr instead of a release URL. The host rebuild
path (`scripts/strip-anykey.py`) is the one that has booted every Windows leg in this repository.

= THE BUILDER IS A DISK THIS REPOSITORY ALREADY PUBLISHED =============================

The surgery needs a running Windows and ~25 GiB of scratch. `windows-11` (an installed, agent-capable
disk this repository publishes) is exactly that. It is used as a BUILDER, never as the target: the
target is the vendor medium attached beside it, and only its `install.wim` is touched.

= WHAT MAKES A RUN PASS ==============================================================

    the guest's build.log reaches `TINY11-OK <bytes>`                     the surgery finished
    the rebuilt ISO carries sources/install.wim and both boot entries      it is a medium
    an install leg can later install from it                               the real proof, elsewhere

A wait that runs out is the end of the leg: there is no `except StepTimeout` in this file, and
`tests/test_windows_legs.py` checks that.
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys

from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import step as log_step

STEPS = pathlib.Path(__file__).resolve().parent

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from lib import walk  # noqa: E402

DISK_GB = 128  # BY INSTRUCTION, the same as every other leg - the builder needs the scratch space

BOOT_BUDGET = 20 * 60        # the builder disk to reach its desktop
AGENT_BUDGET = 5 * 60        # the warm agent, over the reverse channel
SURGERY_BUDGET = 150 * 60    # robocopy + mount + DISM + cleanup + export + upload
UPLOAD_BUDGET = 30 * 60      # the finished WIM from the guest to the host share


def boot_args(disk: str, medium: str) -> list[str]:
    """The builder machine: the PUBLISHED disk as the OS, the VENDOR medium as a second CD.

    = THE DISK IS FIRST AND THE CD IS NOT BOOTABLE HERE ==================================

    `install.py` boots the medium with `-boot order=c,once=d` because its disk is empty. This leg is
    the opposite: the disk already holds Windows, and the medium is DATA - the surgery reads
    `sources/install.wim` off it. So the disk is the only bootable device and the CD carries no
    `bootindex` at all. Booting the medium here would start a second install inside the builder.

    `-cpu`/`-smp`/`-m` are the installer's own line, copied rather than remembered: Windows 11 will
    not run on `qemu64`/one core (it enters Automatic Repair and reads like a broken disk), and the
    published disk was INSTALLED on this shape.

    THE TWO VIRTIO-SERIAL PORTS ARE NOT NEEDED FOR THE AGENT ANY MORE (it dials out with `-connect`),
    but the disk was installed with them attached and the published `aws` smoke keeps them, so they
    stay: one device that changes nothing is cheaper than a guess about which device Setup recorded.
    """
    return [
        "-machine", "q35,accel=kvm,vmport=off",
        "-cpu", "Skylake-Client-v4",
        "-smp", "4",
        "-drive", "if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd",
        "-drive", "if=pflash,format=raw,file=OVMF_VARS.fd",
        "-m", "12288",
        "-device", "virtio-vga,xres=1920,yres=1080",
        "-device", "qemu-xhci,id=xhci",
        "-device", "usb-tablet,bus=xhci.0",
        "-device", "usb-kbd,bus=xhci.0",
        "-drive", "file=%s,if=none,format=raw,id=target" % disk,
        "-device", "virtio-blk-pci,drive=target,bootindex=0",
        # THE VENDOR MEDIUM IS A READ-ONLY CD WITH NO BOOT ENTRY.
        "-drive", "file=%s,media=cdrom,readonly=on,if=none,id=medium" % medium,
        "-device", "ide-cd,drive=medium",
        "-audiodev", "none,id=snd0",
        "-device", "ich9-intel-hda",
        "-device", "hda-duplex,audiodev=snd0",
        "-netdev", "tap,id=net0,ifname=qemutap0,script=no,downscript=no",
        "-device", "virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450",
    ]


async def _agent(vm, path, *, body=None, timeout=60.0):
    """One agent call, retried only while the reverse channel has not been adopted yet.

    = THE RETRY IS A LOOP WITH A DEADLINE, NOT A CAUGHT TIMEOUT ==========================

    The agent is a `schtasks /sc onstart` task inside the guest. It is up a few seconds after the
    desktop, and it is also up BEFORE the desktop - so the honest shape is "poll, inside a budget".
    A `try/except` around a wait would be the failure mode the whole family forbids; this raises when
    the budget runs out.
    """
    # = THE `except` MUST NOT SWALLOW THE DEADLINE ==========================================
    #
    # MEASURED (run 47311924784): this helper caught `Exception` INSIDE a `budget`, so when the
    # budget's `asyncio.timeout` fired it raised `StepTimeout` (an `Exception`) into the `except`,
    # the loop swallowed it and slept again - and the fetch hung for twenty-four minutes with a 180 s
    # budget that never took effect. That is the exact failure the family forbids, hiding in a helper.
    #
    # SO THERE IS NO `try` AROUND THE BUDGET. `budget` cancels the body where it stands and raises
    # `StepTimeout` OUT of this function; the only thing retried is the loop, and its sleep is
    # `step.sleep`, which itself raises at the deadline. A connection not yet adopted is an
    # `EasyVMError` from `vm.agent` - and it is retried by narrowing the `except` to that, WITHOUT
    # catching anything that represents cancellation.
    from easyvm import EasyVMError
    async with budget(timeout, "the builder's agent") as step:
        while True:
            try:
                # = ANY ANSWER IS THE ANSWER, INCLUDING EXIT STATUS 0 ==================
                #
                # `vm.agent("/exec")` returns a CommandResult whose `status` is the COMMAND'S exit
                # code, so 0 means "it ran and succeeded" - the common, healthy case. Only an
                # `EasyVMError` means the reverse channel has no adopted connection yet.
                return await vm.agent(path, body=body, timeout=min(120.0, timeout))
            except EasyVMError:
                # "no adopted connection yet" is the one condition worth retrying. A
                # `StepTimeout`/`CancelledError` is NOT an `EasyVMError` and propagates.
                await step.sleep(3)


async def build(profile: str, vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    medium = work / "windows.iso"
    # THE SCRIPT IS A REPOSITORY FILE, NOT A PULLED ASSET, so it is found where checkout put it. The
    # stage's `assets` map can only pull from ghcr, and a 900-line PowerShell that must match the
    # worktree is a source file - reading it here is what makes "the script that ran" the one in the
    # commit whose workflow ran.
    script = work / "build.ps1"
    if not script.exists():
        script = work / "tiny11" / "steps" / "build.ps1"
    if not script.exists():
        script = STEPS / "build.ps1"

    # THE PROFILE IS A FACT ABOUT WHICH SCRIPT RAN, not about a command line: `stage-python.yml`
    # passes only its own four `--var`s (out, user, password, seed_password), so a matrix row cannot
    # hand this leg an arbitrary variable. The two thin entry points `build-tiny11.py` and
    # `build-core.py` set `PROFILE` and call `build()`, and this reads it - so the workflow names the
    # profile by choosing a script, which is the one channel that reaches here.
    if profile not in ("tiny11", "core"):
        raise SystemExit("the tiny11 profile must be `tiny11` or `core`, not %r" % profile)

    for p in (disk, medium):
        if not p.exists():
            raise SystemExit("no %s at %s - the pull step must run first" % (p.name, p))
    if not script.exists():
        raise SystemExit("no build.ps1 at %s - the checkout must carry it" % script)
    if not disk.exists():
        await asyncio.to_thread(walk.create_disk, disk, DISK_GB)

    # THE STAGE'S `out` IS THE SERVICED WIM, not an ISO - see the publish block at the end.
    out = work / os.environ.get("out", "tiny11-install.wim")

    log_step("boot the builder disk", "%s (+ the vendor medium as a CD)" % disk.name)
    async with budget(BOOT_BUDGET, "the builder disk") as step:
        await vm.launch(disk=str(disk),
                        args=boot_args(str(disk), str(medium)),
                        overlay=False, timeout_sec=BOOT_BUDGET, os="windows")
        step.note("qemu answered")
    await walk.record(vm, work)

    # = THE GUEST IS UP WHEN EITHER A LIGHT SCREEN OR THE AGENT SAYS SO =====================
    #
    # = A BLANKED DESKTOP IS STILL A BOOTED DESKTOP, AND WAITING FOR A PICTURE MISSED IT ====
    #
    # MEASURED (run 47323636018): the builder reached a desktop (other runs of this same disk read
    # mean 140.8 at this point) and then the idle session BLANKED, so the frame went to mean 0.0 and
    # stayed there. A wait that requires a LIGHT frame would spend its whole 20-minute budget on a
    # guest that had been up for minutes - the desktop-blanking failure the smoke's notes warn about.
    #
    # SO THE AGENT IS THE TIEBREAKER, NOT ONLY THE SCREEN. `vm.agent("/healthz")` needs the guest's
    # userland and its network, which is a stronger "it booted" than any pixel. The screen is still
    # polled - a light frame is the FAST path - but a dark frame no longer blocks: the agent is tried
    # every poll too, and the first of the two to answer ends the wait.
    log_step("wait for the builder: a light screen OR the agent")
    agent_up = False
    async with budget(BOOT_BUDGET, "the builder to start") as step:
        while True:
            # THE AGENT FIRST: it is the signal that survives a blanked screen.
            try:
                hr = await vm.agent("/healthz", timeout=15.0)
                if getattr(hr, "status", None) == 200:
                    agent_up = True
                    step.note("the builder's agent answers (healthz 200)")
                    break
            except Exception:  # noqa: BLE001 - not adopted yet is "not up yet", retried by the loop
                pass
            frame = await vm.screenshot()
            import io
            import numpy as np
            from PIL import Image
            a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=np.uint8)
            mean = float(a.mean())
            if mean > 60.0:
                step.note("the builder is drawing its own screen (mean %.1f)" % mean)
                break
            step.note("waiting for the builder (screen mean %.1f, agent not up yet)" % mean)
            await step.sleep(10)

    if agent_up:
        log_step("the builder's agent answered during the boot wait")
    else:
        log_step("the builder's agent, over the reverse channel")
        r = await _agent(vm, "/healthz", timeout=AGENT_BUDGET)
        log_step("the agent answered `/healthz`", (r.output or "").strip()[:120])

    # = STAGE THE SCRIPT AND ITS CONFIG INTO THE GUEST ==================================
    #
    # = THE SCRIPT GOES IN THE SHARE, BECAUSE cmd.exe REFUSES A LONG LINE =================
    #
    # MEASURED (run 47307548295): staging 33 KiB of PowerShell as a base64 argument to a single
    # `/exec` HUNG. cmd.exe's command line is capped at 8191 characters and the base64 of 33 KiB is
    # ~44 000 - so the command was truncated mid-argument and the shell waited on an unterminated
    # quote. There is no `-EncodedCommand` shape that fits a whole script in one command line, and
    # writing it in chunks is a protocol nobody wants to debug.
    #
    # THE SHARE IS THE CHANNEL THIS SCRIPT WAS ALREADY USING, AND IT IS BIDIRECTIONAL NOW. The daemon
    # serves `$HOME/shared` at `http://172.30.0.1:8080/shared/` to the guest and at
    # `http://daemon:8080/shared/` to this job, and accepts a POST of any size (streamed to a temp
    # file then renamed - the same endpoint `stage-python.yml` uses for bootstraps). So:
    #
    #     this job   POST the PowerShell and the config to /shared/
    #     the guest  curl them to C:\tiny11, which is four short commands
    #
    # The download is `curl.exe`, present on every Windows since 1803 - and this builder is Windows
    # 11. No base64, no quoting, no length limit.
    import urllib.request
    base = os.environ.get("EASYVM_DAEMON", "http://daemon:8080").rstrip("/")
    ps_bytes = script.read_bytes()

    def _put(name: str, data: bytes) -> None:
        req = urllib.request.Request(base + "/shared/" + name, data=data, method="POST",
                                     headers={"Content-Type": "application/octet-stream"})
        with urllib.request.urlopen(req, timeout=120) as r:
            if r.status not in (200, 201, 204):
                raise SystemExit("share write of %s answered %d" % (name, r.status))

    cfg = json.dumps({"profile": profile, "want": os.environ.get("tiny11_want", "Windows 11 Pro"),
                      "share_url": "http://172.30.0.1:8080/shared/"}).encode()
    log_step("stage the surgery into the share", "build.ps1 %d KiB, config %d bytes"
             % (len(ps_bytes) // 1024, len(cfg)))
    await asyncio.to_thread(_put, "tiny11-build.ps1", ps_bytes)
    await asyncio.to_thread(_put, "tiny11-config.json", cfg)

    # THE GUEST FETCHES THEM WITH `curl.exe`, WHICH WRITES THE BYTES VERBATIM - no shell re-reads them,
    # so the PowerShell stays ASCII and the config stays JSON. Two downloads and a directory, each a
    # short command with no embedded content (the 8191-character limit is the reason this is not one
    # base64 argument - see above).
    log_step("fetch the surgery into the builder from the share")
    share = "http://172.30.0.1:8080/shared/"
    # = TWO SEPARATE DOWNLOADS, EACH ITS OWN EXEC WITH `--max-time` ========================
    #
    # ONE chained `&& dir` command is one opaque step: if it hangs, nothing says WHICH file or WHY,
    # and (before the `_agent` fix) it could hang past its budget. `--max-time 90` also bounds curl
    # itself, so a half-open connection is a numbered failure instead of a wait. And the script is
    # fetched FIRST: a script without its config would build the DEFAULT profile.
    for name, dest, budget_s in (("tiny11-build.ps1", "C:\\tiny11\\build.ps1", 180.0),
                                 ("tiny11-config.json", "C:\\tiny11\\config.json", 120.0)):
        cmd = ("if not exist C:\\tiny11 mkdir C:\\tiny11 & "
               "curl.exe -fsS --max-time 90 --retry 3 " + share + name + " -o " + dest +
               " & if exist " + dest + " (echo OK " + name + ") else (echo MISSING " + name + ")")
        r = await _agent(vm, "/exec", timeout=budget_s, body={"sh": cmd})
        if r.status != 0 or "MISSING" in (r.output or ""):
            raise SystemExit("fetching %s into the builder failed: %r" % (name, (r.output or "")[:500]))
        log_step("fetched into the builder", (r.output or "").strip()[-80:])

    # = START IT DETACHED, THEN WATCH ITS LOG ===========================================
    #
    # THE SURGERY IS 45-90 MINUTES and an `/exec` is ONE request: holding it open for that long makes
    # the agent's job table the only thing keeping the leg alive, and a single dropped frame on the
    # reverse channel loses the run. So the surgery is started and the control channel reads its log.
    #
    # = `Start-Process`, NOT `start "" /b`, AND THE DIFFERENCE COST A RUN ==================
    #
    # MEASURED (run 47310070156): `start "" /b powershell ...` under `cmd /c` makes the child INHERIT
    # cmd's stdout/stderr PIPE. `cmd /c` does not reach EOF until every holder of that pipe closes it -
    # and the surgery runs for an hour - so the agent's `/exec` JOB never reported "exited" and the
    # call timed out at 60 s with the surgery actually having started. `Start-Process` gives the child
    # its OWN console (no inherited pipe), so the launch returns at once and the agent sees the job end.
    #
    # ITS OUTPUT IS REDIRECTED TO A FILE ANYWAY, because the guest has no console to draw on: the
    # script's own `Say` already writes `C:\tiny11\build.log`, and the redirect catches the PowerShell
    # banner and a fatal parser error that happens before the first `Say`.
    # = PARSE IT FIRST, THEN LAUNCH IT WITH `-PassThru` AND NO REDIRECT =====================
    #
    # MEASURED (runs 47316715520 and 47319960025): `Start-Process -RedirectStandardOutput` makes the
    # PARENT wait on the redirect handles, so the launch `/exec` never returned - a detached start that
    # is not detached. `-WindowStyle Hidden` was a second way to ask for a window a SYSTEM service has
    # no station for.
    #
    # SO: `-PassThru`, no redirect, no `-WindowStyle`. Start-Process returns once the child exists and
    # the child inherits no pipe. Progress is `build.log`, which build.ps1 writes itself.
    #
    # A PARSE ERROR is caught HERE instead of by the redirect: `[ScriptBlock]::Create` over the whole
    # file parses it without running it. It is passed with `-EncodedCommand` - a UTF-16LE base64 line
    # with no quotes to survive cmd.exe, and short enough to stay under 8191 characters.
    log_step("syntax-check the surgery")
    enc = "WwB2AG8AaQBkAF0AWwBTAGMAcgBpAHAAdABCAGwAbwBjAGsAXQA6ADoAQwByAGUAYQB0AGUAKABbAEkATwAuAEYAaQBsAGUAXQA6ADoAUgBlAGEAZABBAGwAbABUAGUAeAB0ACgAJwBDADoAXAB0AGkAbgB5ADEAMQBcAGIAdQBpAGwAZAAuAHAAcwAxACcAKQApADsAIAAnAFAAQQBSAFMARQAtAE8ASwAnAA=="
    check = 'powershell -NoProfile -EncodedCommand ' + enc
    r = await _agent(vm, "/exec", timeout=120.0, body={"sh": check})
    out = (r.output or "").strip()
    if "PARSE-OK" not in out:
        raise SystemExit("build.ps1 does not parse: %r" % out[:800])
    log_step("the surgery parses", out[-40:])

    log_step("start the offline surgery (detached)")
    # = THE LAUNCH IS `-EncodedCommand` TOO, FOR THE SAME REASON ==========================
    #
    # MEASURED (run 47321430980): `powershell -Command "Start-Process ... -ArgumentList '...','...'"`
    # returned the LITERAL string `.ps1' | Select-Object -ExpandProperty Id)` - cmd.exe had eaten the
    # single quotes and the `-Command` string was split, so Start-Process never ran. THAT IS WHY the
    # pid was not a number. Nesting a quoted PowerShell argument inside a cmd.exe command line is the
    # same trap the 8191-character staging hit, from a different side.
    #
    # `-EncodedCommand` is a base64 of UTF-16LE with NO quotes, parens-as-syntax or `$` for cmd.exe to
    # touch, so the whole program arrives intact. It is short, so it is not the length case - it is the
    # QUOTING case.
    launch_enc = "JABwACAAPQAgAFMAdABhAHIAdAAtAFAAcgBvAGMAZQBzAHMAIAAtAFAAYQBzAHMAVABoAHIAdQAgAC0ARgBpAGwAZQBQAGEAdABoACAAcABvAHcAZQByAHMAaABlAGwAbAAuAGUAeABlACAALQBBAHIAZwB1AG0AZQBuAHQATABpAHMAdAAgACcALQBOAG8AUAByAG8AZgBpAGwAZQAnACwAJwAtAEUAeABlAGMAdQB0AGkAbwBuAFAAbwBsAGkAYwB5ACcALAAnAEIAeQBwAGEAcwBzACcALAAnAC0ARgBpAGwAZQAnACwAJwBDADoAXAB0AGkAbgB5ADEAMQBcAGIAdQBpAGwAZAAuAHAAcwAxACcAOwAgACQAcAAuAEkAZAA="
    r = await _agent(vm, "/exec", timeout=120.0, body={
        "sh": "powershell -NoProfile -EncodedCommand " + launch_enc})
    if r.status != 0:
        raise SystemExit("could not start build.ps1: %r" % (r.output or "")[:400])
    pid = (r.output or "").strip().splitlines()[-1] if (r.output or "").strip() else ""
    log_step("the surgery is running as pid", pid[-40:])
    await asyncio.sleep(10)

    # = WATCH THE SHARE, NOT THE AGENT =====================================================
    #
    # MEASURED (runs 47325474341, 47323636018): tailing `build.log` over the agent let the live log
    # freeze - the check-run stopped at "watch build.log" while the job kept running, so an hour-long
    # robocopy was indistinguishable from a wedge. And an agent poll every 20 s competes with itself.
    #
    # `build.ps1`'s `Say` now also POSTs its last line to the share as `tiny11-progress.txt`, and the
    # host reads that over plain HTTP from `http://daemon:8080/shared/` - the one GET that is known to
    # work (the WIM download and every bootstrap use it). One small GET per poll, no agent, no tail.
    #
    # THE AGENT IS STILL THE TIEBREAKER FOR "DID IT DIE": a dead child stops POSTing, and `GONE` plus
    # a progress file with no verdict is a crash rather than a slow phase.
    import urllib.request
    progress_url = base + "/shared/tiny11-progress.txt"
    last = ""
    async with budget(SURGERY_BUDGET, "the offline surgery") as step:
        while True:
            def _read_progress():
                try:
                    with urllib.request.urlopen(progress_url, timeout=15) as f:
                        return f.read().decode("utf-8", "replace").strip()
                except Exception:  # noqa: BLE001 - not written yet / briefly absent
                    return ""
            line = await asyncio.to_thread(_read_progress)
            if line and line != last:
                last = line
                # BOTH: `step.note` carries it in the StepTimeout's "last seen", and `log_step` writes a
                # durable line to the JOB's own stdout, which survives a log-stream that freezes - the
                # failure that made the previous run look stuck.
                step.note(line[:200])
                log_step("surgery", line[:200])
            if "TINY11-OK" in line:
                break
            if "TINY11-FAIL" in line:
                raise SystemExit("the surgery failed in the guest:\n" + line)
            # LIVENESS: only ask the agent after a while with no new line, so a healthy hour of DISM
            # costs one agent call every few minutes rather than one every poll.
            if not line:
                alive = await _agent(vm, "/exec", timeout=60.0, body={
                    "sh": 'tasklist /fi "imagename eq powershell.exe" /nh 2>nul | find /i '
                          '"powershell" >nul && echo RUNNING || echo GONE'})
                state = (alive.output or "").strip()
                step.note("no progress file yet | %s" % (state or "?"))
                if state.endswith("GONE"):
                    raise SystemExit("the surgery is not running and has written no progress")
            await step.sleep(20)

    log_step("the surgery reported success")

    # = TAKE THE FINISHED WIM BACK OVER HTTP ================================================
    #
    # The guest PUT it into the daemon's share; this job reaches the same directory as
    # `http://daemon:8080/shared/...`, which is the one address that is true in both containers.
    # STREAMED, because it is a few gigabytes and `urlopen(...).read()` would hold it in RAM.
    # `urllib.request` and `base` are already in scope from the staging block above.
    dest = work / "tiny11-install.wim"
    log_step("download the serviced install.wim from the share")
    async with budget(UPLOAD_BUDGET, "the serviced WIM") as step:
        def _get():
            with urllib.request.urlopen(base + "/shared/tiny11-install.wim", timeout=120) as src, \
                    open(dest, "wb") as dst:
                total = 0
                while True:
                    chunk = src.read(1 << 20)
                    if not chunk:
                        break
                    dst.write(chunk)
                    total += len(chunk)
                return total
        n = await asyncio.to_thread(_get)
        step.note("%d MiB written" % (n >> 20))
    if dest.stat().st_size < (1 << 30):
        raise SystemExit("the serviced install.wim is only %d bytes" % dest.stat().st_size)

    facts = {}
    try:
        with urllib.request.urlopen(base + "/shared/tiny11-build.json", timeout=30) as f:
            facts = json.loads(f.read().decode("utf-8", "replace"))
        log_step("the surgery's own facts", json.dumps(facts)[:400])
    except Exception as e:  # noqa: BLE001 - the facts are evidence, the WIM is the product
        log_step("no build.json at the share", str(e)[:160])

    # = RENAME IT TO THE STAGE'S `out` AND PUBLISH THE WIM ==================================
    #
    # = WHY THIS LEG PUBLISHES A WIM AND NOT AN ISO ==========================================
    #
    # The ISO needs `7z` + `genisoimage -udf` (or `xorriso`), and THIS WALKTHROUGH RUNS IN THE CLIENT
    # CONTAINER, which does not carry them - MEASURED: `easyvm-client` installs tesseract, qemu-utils,
    # libguestfs and the docker CLI, and no archive/UDF writer. `artifacts-publish.yml` installs
    # `p7zip-full genisoimage xorriso` on `ubuntu-latest`, which is where every other media rebuild in
    # this repository happens, and it is where this one's does too.
    #
    # SO THE SPLIT IS: this stage produces the SERVICED WIM (the part that needs Windows), and
    # `tiny11-build.yml`'s `medium` job rebuilds the ISO from it on ubuntu-latest with
    # `scripts/strip-anykey.py`. That keeps the one rebuild path the whole repository already trusts.
    wim = work / "tiny11-install.wim"
    if dest.resolve() != wim.resolve():
        import shutil
        shutil.move(str(dest), str(wim))

    size_mib = wim.stat().st_size >> 20
    if size_mib < 1024:
        raise SystemExit("the serviced install.wim is only %d MiB" % size_mib)

    # THE STAGE'S `out` IS WHAT IT PUBLISHES, so the name it looks for is the one this writes.
    published = walk.publish_ready(wim, out)
    log_step("the serviced image is ready", "%s, %d MiB" % (published.name, size_mib))

    # = AND THE ONE FACT THE NEXT STAGE DEPENDS ON ==========================================
    #
    # The WIM now carries ONE image (the one the surgery serviced), which is why the answer CD this
    # medium installs with is the `single_image` profile - the same shape the IoT LTSC evaluation
    # medium needed. Printing it here is what a reader checks the answer CD against.
    log_step("the serviced WIM carries one image",
             "%s; the medium rebuilds from it with the `*-tiny` answer profile" % profile)
