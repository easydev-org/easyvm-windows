#!/usr/bin/env python3
"""Boot a PUBLISHED windows disk and ask its QEMU guest agent to answer.

= THE CLAIM THIS MAKES, AND WHY IT IS NOT THE INSTALL LEG'S ==========================

The install leg publishes a disk. That says nothing about whether the guest agent inside it can be
reached: the agent is installed by `specialize`, and whether it actually ANSWERS depends on the
virtio-serial port having been bound and the service having started.

MEASURED why this belongs here rather than there: run 46897831698 reached

    at page 'desktop' (0.0000 differs)
    the install is over (disk 8575 MiB allocated)

and then failed the leg at `step 'the QEMU guest agent' exceeded its 120s budget`. A finished,
publishable install was thrown away over a probe the install stage never needed - and that probe was
also the wrong place for it, because the channel is what THIS stage is for.

= WHAT IT DOES ====================================================================

    boot the published disk with the agent's virtio-serial port attached
    wait for the guest to stop drawing the firmware (i.e. Windows is up)
    `guest-ping` until it answers, up to QGA_BUDGET
    also run `guest-exec` once, because ping proves the channel and exec proves it is usable
    publish nothing - `out` is empty, so the only artifact is the recording

A guest that answers `guest-ping` has a working agent. A guest that does not is reported with the
step that timed out, which is a fact about the disk rather than a flake.
"""

from __future__ import annotations

import asyncio
import pathlib
import sys

from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import step as log_step

STEPS = pathlib.Path(__file__).resolve().parent

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from lib import walk  # noqa: E402

DISK_GB = 25                   # every family publishes a disk that fits this
BOOT_BUDGET = 15 * 60          # firmware + Windows starting
QGA_BUDGET = 3 * 60            # the agent answering after Windows is up


def install_args(disk: str) -> list[str]:
    """The same machine `smoke.walk` boots, so this measures the artifact and not itself."""
    return [
        "-machine", "q35,accel=kvm,vmport=off",
        "-cpu", "Skylake-Client-v4",
        "-smp", "4",
        "-drive", "if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd",
        "-drive", "if=pflash,format=raw,file=OVMF_VARS.fd",
        "-m", "12288",
        # THE AGENT'S PORT, WHICH IS THE WHOLE POINT OF THIS STAGE.
        "-chardev", "socket,id=qga0,path=qga.sock,server=on,wait=off",
        "-device", "virtio-serial",
        "-device", "virtserialport,chardev=qga0,name=org.qemu.guest_agent.0",
        "-device", "virtio-vga,xres=1920,yres=1080",
        "-device", "qemu-xhci,id=xhci",
        "-device", "usb-tablet,bus=xhci.0",
        "-device", "usb-kbd,bus=xhci.0",
        "-drive", "file=%s,if=none,format=raw,id=target" % disk,
        "-device", "virtio-blk-pci,drive=target,bootindex=0",
        "-audiodev", "none,id=snd0",
        "-device", "ich9-intel-hda",
        "-device", "hda-duplex,audiodev=snd0",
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
        # = WINDOWS IS UP WHEN THE FRAME IS NO LONGER THE FIRMWARE'S ==============
        #
        # There is no page picture here: the published disk has whatever the install left it with,
        # and this stage does not claim to know it. What says "the guest is running" is that it has
        # stopped drawing the firmware's own output, which is a black-and-text frame.
        # = THE GUEST IS UP WHEN THE SCREEN IS NO LONGER THE FIRMWARE'S ===========
        #
        # MEASURED on run 46935785043, whose recording answered this better than the log did:
        #
        #     t=30    mean   0.44    the firmware
        #     t=90    mean 139.39    the WINDOWS 11 DESKTOP (Recycle Bin, Edge, the taskbar, 6:13 PM)
        #     t=450   mean 139.37    still the desktop
        #     t=600   mean   0.00    the screen blanked
        #
        # and that run FAILED with `step 'the guest to start' exceeded its 900s budget`, because the
        # test was OCR for words like "windows" or "sign in" - and a Windows desktop contains NEITHER.
        # It draws `Recycle Bin`, `Microsoft Edge`, `Search`, a clock. So the page was there for
        # fifteen minutes and the test read past it.
        #
        # THE BRIGHTNESS IS THE PROPERTY THAT SEPARATES THEM, and it is already measured elsewhere in
        # this family: the desktop reads 139.4 where the firmware reads 0.4..1.2 and a blank screen
        # reads 0.0. A drawn Windows session is a LIGHT screen; a firmware splash is a dark one.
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

        log_step("the QEMU guest agent")
        async with budget(QGA_BUDGET, "the QEMU guest agent") as step:
            while True:
                try:
                    # = THE DAEMON'S OWN VERB, NOT THE PROTOCOL'S COMMAND NAME ==========
                    #
                    # `internal/daemon/launch.go`'s `qgaOne` switches on the FIRST WORD and knows
                    # three: `ping`, `info` and `exec <line>`. This used to send `guest-ping` and
                    # `guest-exec`, which are the QGA protocol's names and match no branch, so the
                    # daemon answered
                    #
                    #     `qga` does not know "guest-ping"; it knows ping, info and exec
                    #
                    # on every poll - a smoke that could never pass no matter how well the agent
                    # was installed. MEASURED on runs 46941379144, 46943517043 and 46945731181.
                    result = await vm.qga("ping", timeout=20.0)
                    if result.status == 0:
                        break
                except Exception:  # noqa: BLE001 - a closed port means "not yet"
                    pass
                await step.sleep(5)
        log_step("the guest agent answered `ping`")

        # AND IT IS USABLE, NOT MERELY PRESENT. `ping` proves the channel exists; an `exec` proves
        # the agent will run something for the host, which is the whole point of this stage - "run
        # an arbitrary command in the guest". THE COMMAND IS THE GUEST'S OWN: this disk is Windows,
        # so it is `cmd.exe /c`, and `ver` is the one thing every Windows answers without arguments,
        # a profile or a PATH. The daemon picks the wrapper from the launch's `os: windows`.
        log_step("`exec` through the agent")
        reply = await vm.qga("exec ver", timeout=60.0)
        if reply.status != 0:
            raise SystemExit("`exec ver` answered status %d: %r" % (reply.status, reply.output[:400]))
        log_step("`exec` answered", (reply.output or "").strip()[:200])
    finally:
        await vm.stop()
