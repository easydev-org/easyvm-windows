#!/usr/bin/env python3
"""Boot a PUBLISHED windows disk and run an arbitrary command in it through easyvm-agent.

= THE CLAIM THIS MAKES ================================================================

The install leg publishes a disk. That says nothing about whether a command can RUN inside it.
Four rounds of `qga`/`guest-ping` timed out against a guest whose desktop was plainly up, because a
Windows guest had no virtio-serial agent at all. The transport that works on Windows without sshd,
an account, or qemu-guest-agent is `easyvm-agent` - one static HTTP server, `/healthz` and `/exec` -
which the answer file's FirstLogonCommands fetch from the host share and register as an AtStartup
SYSTEM task.

= WHAT IT DOES =======================================================================

    boot the published disk with the tap network the install used
    wait for the guest to stop drawing the firmware (i.e. Windows is up)
    GET  /healthz          until it answers {"ok":true}, up to AGENT_BUDGET
    POST /exec {"sh":"ver"} and require exit code 0 and a version string

`/exec` runs `cmd.exe /c <the line>` on Windows, so `ver` is the one thing every Windows answers
with no arguments, profile or PATH - the same fact the install's own probes rely on.

THE TRANSPORT IS THE DAEMON'S `agent` COMMAND: it proxies one HTTP request to 172.30.0.2:47590, the
guest's fixed address on the tap bridge. No GUI, no terminal, no keystrokes - which is the whole
point of replacing the guest agent with one that answers over HTTP.
"""

from __future__ import annotations

import asyncio
import json
import pathlib
import sys

from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import step as log_step

STEPS = pathlib.Path(__file__).resolve().parent

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from lib import walk  # noqa: E402

DISK_GB = 25
BOOT_BUDGET = 15 * 60
AGENT_BUDGET = 3 * 60


def install_args(disk: str) -> list[str]:
    """The same machine `smoke.walk` boots, so this measures the artifact and not itself."""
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
        "-audiodev", "none,id=snd0",
        "-device", "ich9-intel-hda",
        "-device", "hda-duplex,audiodev=snd0",
        # THE TAP THE INSTALL USED. The daemon owns the bridge and dials this guest at
        # 172.30.0.2:47590; a hostfwd would need qemu user-net, which these legs do not use.
        "-netdev", "tap,id=net0,ifname=qemutap0,script=no,downscript=no",
        "-device", "virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450",
    ]


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    if not disk.exists():
        raise SystemExit("no %s - the pull step must run first" % disk)

    log_step("boot the published disk")
    async with budget(BOOT_BUDGET, "the published disk") as step:
        await vm.launch(disk=str(disk), args=install_args(str(disk)),
                        overlay=False, timeout_sec=BOOT_BUDGET, os="windows")
        step.note("qemu answered")
    await walk.record(vm, work)

    try:
        # = THE GUEST IS UP WHEN THE SCREEN IS NO LONGER THE FIRMWARE'S ==================
        #
        # MEASURED (run 46935785043): firmware mean 0.4..1.2, the Windows 11 desktop 139.4, a
        # blanked screen 0.0. A drawn Windows session is a LIGHT screen; a firmware splash is a
        # dark one. No OCR - a desktop has no word for "desktop".
        log_step("wait for the guest's own screen")
        async with budget(BOOT_BUDGET, "the guest to start") as step:
            while True:
                frame = await vm.screenshot()
                import io
                import numpy as np
                from PIL import Image
                a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=np.uint8)
                mean = float(a.mean())
                if mean > 60.0:
                    step.note("the guest is drawing its own screen (mean %.1f)" % mean)
                    break
                step.note("waiting for the guest: the screen is dark (mean %.1f)" % mean)
                await step.sleep(10)

        # = IF THE AGENT DOES NOT ANSWER, SAY WHY =================================
        #
        # SetupComplete.cmd POSTs its own log to /shared/guest-setupcomplete.log, and that file names
        # the failing line (a refused download, a task that would not register) - which is the
        # difference between a 3-minute timeout and a diagnosis. Read it BEFORE the wait, and again
        # after a failure, because SetupComplete runs during the install and the file is already
        # there by the time this stage boots.
        import urllib.request as _ur
        for _name in ("guest-setupcomplete.log",):
            try:
                with _ur.urlopen("http://daemon:8080/shared/" + _name, timeout=10) as _f:
                    _txt = _f.read().decode("utf-8", "replace").strip()
                log_step("the guest's SetupComplete log", _txt[:1500] if _txt else "(empty)")
            except Exception as _e:  # noqa: BLE001
                log_step("no SetupComplete log at the share", str(_e)[:200])

        log_step("the easyvm-agent")
        async with budget(AGENT_BUDGET, "the easyvm-agent") as step:
            while True:
                try:
                    r = await vm.agent("/healthz", timeout=20.0)
                    if r.status == 200 and '"ok":true' in (r.output or "").replace(" ", ""):
                        step.note("agent healthz: %s" % (r.output or "").strip())
                        break
                except Exception:  # noqa: BLE001 - a refused port means "not yet"
                    pass
                await step.sleep(5)
        log_step("the agent answered `/healthz`")

        # = AND IT RUNS A COMMAND, WHICH IS THE WHOLE POINT =============================
        #
        # `ver` is answered by every Windows with no arguments, no profile and no PATH. The agent
        # runs `cmd.exe /c ver` because it detects Windows, and `code` is the command's own status.
        log_step("`/exec` runs a command in the guest")
        r = await vm.agent("/exec", body={"sh": "ver", "timeout": 60}, timeout=90.0)
        if r.status != 200:
            raise SystemExit("agent /exec answered HTTP %d: %r" % (r.status, (r.output or "")[:400]))
        reply = json.loads(r.output)
        if reply.get("code") != 0:
            raise SystemExit("`ver` exited %r: %r" % (reply.get("code"), reply.get("stderr", "")[:400]))
        out = (reply.get("stdout") or "").strip()
        if not out:
            raise SystemExit("`ver` exited 0 but printed nothing: %r" % reply)
        log_step("`ver` answered", out.splitlines()[0][:200])
    finally:
        await vm.stop()