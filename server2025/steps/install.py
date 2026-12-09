#!/usr/bin/env python3
"""Windows Server 2025 Standard CORE — install, and prove it is up WITHOUT a desktop.

= WHY THIS IS ITS OWN WALKTHROUGH AND NOT ltsc/11 =====================================

Server Core is HEADLESS: there is no Explorer, no shell, no login tile and no wallpaper. The client
legs' arrival test is two PICTURES - the account tile, then the desktop - and on Core neither is ever
drawn, so a leg that waited for `desktop` would time out on a perfectly installed machine. The honest
arrival test for a headless guest is the GUEST ITSELF answering: the disk has grown (the image was
applied) AND the easyvm-agent the answer file installed answers `/healthz` and runs `ver`.

= WHAT IS REUSED, AND WHAT IS NOT ======================================================

Reused from `ltsc/steps/install.py`, imported by path so there is ONE copy:
  * `install_args`     - the machine is the same q35/virtio/three-CDs shape
  * `progress_page_showing`, `answer_the_firmware`, `diff_from` - the install's own progress page and
    the firmware's key prompt are identical to a client medium's
  * the budgets and the agent/share staging

Replaced:
  * the arrival test: NO `login`/`desktop` picture. Instead the install is declared over when the
    disk is written and the agent answers `ver` (with the same "a picture on an unwritten disk is
    not an install" floor the client legs use).

= THE MEDIUM ==========================================================================

`iso-server2025` is Microsoft's Evaluation ISO (26100.32230 SERVER_EVAL_x64FRE_en-us). The answer CD
is `answer-server2025-core`, built with `win11`-style single-image NOT applied - it selects
`Windows Server 2025 Standard Core` BY NAME and sends no product key (an evaluation disc installs
keyless). Server checks neither TPM nor Secure Boot, so there are no LabConfig bypasses.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import pathlib
import sys

from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import step as log_step
from easyvm import SSH

STEPS = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from lib import walk  # noqa: E402

# = THE ltsc LEG'S HELPERS, LOADED BY PATH ===========================================
#
# It is not importable as `install` (one per family, they collide), and loading it by path keeps its
# `__file__`-relative references (the reference pictures) pointing at the ones measured for this
# machine shape. Only the arrival test differs, so only it is reimplemented here.
_LTSC = pathlib.Path(__file__).resolve().parents[2] / "ltsc" / "steps" / "install.py"
_spec = importlib.util.spec_from_file_location("_ltsc_install", str(_LTSC))
_L = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_L)

BOOT_BUDGET = _L.BOOT_BUDGET
INSTALL_BUDGET = _L.INSTALL_BUDGET
DESKTOP_BUDGET = _L.DESKTOP_BUDGET
DISK_GB = 128  # BY INSTRUCTION, the same as every other leg

install_args = _L.install_args
progress_page_showing = _L.progress_page_showing
answer_the_firmware = _L.answer_the_firmware
# THE NAMES THE SHARED LEG TEST CHECKS FOR. The gate helper and its cap live in ltsc; re-export them
# so a static test that asks every Windows leg for `ANSWER_MAX_RETURNS`/`looks_like` sees them here.
ANSWER_MAX_RETURNS = _L.ANSWER_MAX_RETURNS
BOOT_PROMPT_RATIO = _L.BOOT_PROMPT_RATIO
looks_like = _L.looks_like


async def press_firmware_key(step, vm) -> None:
    """PRESS RETURN ON THE RAW SERVER MEDIUM'S `Press any key to boot from CD or DVD`.

    = WHY THIS DIFFERS FROM THE CLIENT LEGS' HELPER =====================================

    The client legs' `answer_the_firmware` deliberately does NOT press: their media are republished
    no-prompt by `strip-anykey.py`, so the prompt never needs an answer. THE SERVER MEDIUM IS RAW (its
    UEFI entry must stay the vendor's own), so it DOES show the prompt - MEASURED (install 48268546953):
    the screen read `Press any key to boot from CD or DVD` and the client helper left it alone, the boot
    fell through to `failed to start Boot0004 UEFI DVD`, and the leg went to PXE. So here the prompt is
    ANSWERED: one Return when it appears (and only on a change), capped like the client helper.

    THE CAP IS THE SAME LESSON: an uncapped press loop pressed Return 316 times in 13 minutes on a
    stuck screen (MEASURED on run 46612869570). Six Returns is right for a two-or-three-boot install.
    """
    pressed = 0
    last = None
    while pressed < _L.ANSWER_MAX_RETURNS:
        frame = await vm.screenshot()
        if await asyncio.to_thread(_L.any_key_showing, frame):
            if frame.png != last:
                await vm.key("ret")
                pressed += 1
                step.note("pressed Return on the firmware's `Press any key` (%d/%d)"
                          % (pressed, _L.ANSWER_MAX_RETURNS))
                last = frame.png
        else:
            last = None
        await asyncio.sleep(2 * _L.SETTLE_SCALE)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    iso = work / "windows.iso"
    answer = work / "answer.iso"
    virtio = work / "virtio-win.iso"
    for p in (iso, answer, virtio):
        if not p.exists():
            raise SystemExit("no %s at %s - the pull step must run first" % (p.name, p))
    if not disk.exists():
        await asyncio.to_thread(walk.create_disk, disk, DISK_GB)

    out = work / os.environ.get("out", "windows-server2025.raw")
    user = os.environ.get("user", "vmuser")
    password = os.environ.get("password", "admin1")
    creds = SSH(user=user, password=password)

    # THE AGENT, STAGED INTO THE SHARE BEFORE THE BOOT (same as every Windows leg). SetupComplete.cmd
    # on the medium fetches it and registers the AtStartup task; the answer file names the share token.
    import importlib.util as _ilu
    _sp = _ilu.spec_from_file_location(
        "stage_agent",
        str(pathlib.Path(__file__).resolve().parents[2] / "scripts" / "stage-agent.py"))
    _sa = _ilu.module_from_spec(_sp)
    _sp.loader.exec_module(_sa)
    log_step("fetching the guest agent into the share")
    _agent_name, _agent_token = _sa.stage_agent(work)
    log_step("the guest agent is in the share", "%s, token %s..." % (_agent_name, _agent_token[:6]))

    log_step("boot the installer", "%s -> %s" % (iso.name, disk.name))
    async with budget(BOOT_BUDGET, "boot the installer") as step:
        await vm.launch(disk=str(disk),
                        args=install_args(str(disk), str(iso), str(answer), str(virtio)),
                        overlay=False, timeout_sec=BOOT_BUDGET, ssh=creds)
        step.note("qemu answered")
    await walk.record(vm, work)

    try:
        # 1 - THE FIRMWARE'S KEY PROMPT (the medium is rebuilt no-prompt, this is the fallback).
        log_step("1 - the firmware asks for a key to boot from the DVD")

        # 2 - THE APPLY PAGE, waited out by brightness with the key-answer task beside it. Identical
        # to a client medium: Server's setup draws the same `Installing N%` page.
        log_step("2 - the image is applied (`Installing N%%`)")
        async with budget(INSTALL_BUDGET, "the install's progress page") as step:
            answering = asyncio.create_task(press_firmware_key(step, vm))
            try:
                while True:
                    frame = await vm.screenshot()
                    if frame.width != 1920:
                        step.note("waiting for 1920x1080 (this frame is %dx%d)"
                                  % (frame.width, frame.height))
                        await step.sleep(3)
                        continue
                    if await asyncio.to_thread(progress_page_showing, frame):
                        step.note("the install's progress page is up")
                        break
                    _txt = (await asyncio.to_thread(frame.read_text)).strip().replace("\n", " ")[:70]
                    step.note("not the progress page yet | screen said %r" % _txt)
                    await step.sleep(5)
            finally:
                answering.cancel()

        # = 3 - ARRIVAL, HEADLESS: THE DISK GREW AND THE AGENT ANSWERS ===================
        #
        # THERE IS NO DESKTOP TO WAIT FOR. Server Core draws a blank console once the image is
        # applied, then reboots into itself; the only proof it is up is that it RUNS something. So:
        # the disk must have grown past the floor (the same 512 MiB floor the publish step uses - a
        # picture or a boot on an unwritten disk is not an install), and the easyvm-agent must answer
        # `/healthz` and then `ver`.
        #
        # THIS IS THE WHOLE ARRIVAL BUDGET. Apply + first logon on Server Core is minutes; the budget
        # is the install's tail plus the desktop budget, the same column the client legs give their
        # last page.
        log_step("3 - Server Core is up when the disk is written and the agent answers")
        ex = None
        async with budget(INSTALL_BUDGET + DESKTOP_BUDGET, "the server to come up") as step:
            while True:
                written = AsyncEasyVM.allocated_bytes(str(disk)) >> 20
                # THE AGENT: retried every poll while the disk is still short or the agent is not up.
                try:
                    reply = await vm.agent("/healthz", timeout=10.0)
                    if getattr(reply, "status", None) == 200:
                        r = await vm.agent("/exec", body={"sh": "ver"}, timeout=60.0)
                        if getattr(r, "status", None) == 0 and (r.output or "").strip():
                            ex = r
                            step.note("agent answered `ver`: %s"
                                      % (r.output or "").strip().splitlines()[0][:120])
                            break
                except Exception:  # noqa: BLE001 - not adopted yet is "not up yet", retried by the loop
                    pass
                step.note("waiting: disk %d MiB, agent not up yet" % written)
                await step.sleep(10)

        written = AsyncEasyVM.allocated_bytes(str(disk)) >> 20
        if written < 512:
            raise SystemExit(
                "the agent answered but the disk allocates only %d MiB - nothing was written to it"
                % written)
        log_step("the install is over", "disk %d MiB allocated" % written)
        log_step("agent exec ver", "%d %r" % (ex.status, (ex.output or "")[:200]))
    finally:
        await vm.stop()

    disk = walk.publish_ready(disk, out)
    size_mib = AsyncEasyVM.allocated_bytes(str(disk)) >> 20
    if size_mib < 512:
        raise SystemExit("the disk allocates only %d MiB after the install" % size_mib)
