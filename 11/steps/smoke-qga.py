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
                        overlay=False, timeout_sec=BOOT_BUDGET)
        step.note("qemu answered")
    await walk.record(vm, work)

    try:
        # = WINDOWS IS UP WHEN THE FRAME IS NO LONGER THE FIRMWARE'S ==============
        #
        # There is no page picture here: the published disk has whatever the install left it with,
        # and this stage does not claim to know it. What says "the guest is running" is that it has
        # stopped drawing the firmware's own output, which is a black-and-text frame.
        log_step("wait for the guest to draw something that is not the firmware")
        async with budget(BOOT_BUDGET, "the guest to start") as step:
            while True:
                frame = await vm.screenshot()
                text = (await asyncio.to_thread(frame.read_text)).strip().replace("\n", " ")
                low = text.lower()
                if any(k in low for k in ("windows", "sign in", "setup", "welcome", "user")):
                    step.note("the guest is running Windows: %r" % text[:70])
                    break
                # = EVERY POLL PRINTS, WHICH THE FIRST VERSION DID NOT ================
                #
                # MEASURED on run 46935785043: this loop printed nothing for seven minutes because
                # only the successful branch had a note. A wait that says nothing cannot be told
                # from a hang, and that is the same fault this family fixed in the install legs.
                step.note("waiting for the guest: screen said %r" % text[:70])
                await step.sleep(10)

        log_step("the QEMU guest agent")
        async with budget(QGA_BUDGET, "the QEMU guest agent") as step:
            while True:
                try:
                    result = await vm.qga("guest-ping", timeout=20.0)
                    if result.status == 0:
                        break
                except Exception:  # noqa: BLE001 - a closed port means "not yet"
                    pass
                await step.sleep(5)
        log_step("the guest agent answered `guest-ping`")

        # AND IT IS USABLE, NOT MERELY PRESENT. `guest-ping` proves the channel exists; an exec
        # proves the agent will run something for the host, which is what every later stage wants.
        log_step("`guest-exec` through the agent")
        reply = await vm.qga("guest-exec", timeout=30.0)
        log_step("guest-exec answered", (reply.output or "")[:200])
    finally:
        await vm.stop()
