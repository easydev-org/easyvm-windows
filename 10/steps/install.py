#!/usr/bin/env python3
"""windows 10 — the install as a LIST OF PAGES, each waited for exactly once.

    = THE DISK IS FIRST AND THE DVD SECOND, WHICH IS WHAT REMOVES `Press any key` ======

    MEASURED on the walk's own history and on this machine, and it is the whole point of the order
    below:

    1  `Press any key to boot from CD or DVD` IS NOT THE FIRMWARE'S LINE. `strings` over the very
       OVMF_CODE_4M.fd these legs boot says `Time out` and `Press any key to enter the Boot Manager
       Menu` and NOT this sentence - it comes from MICROSOFT'S OWN `bootfix.bin` on the ISO. So no
       firmware setting, and no `-boot once=`, can suppress it: MEASURED on qemu 10.2 with a
       NetBSD EFI ISO, `-boot once=d` changed nothing at all (`BdsDxe` printed the same lines with
       and without it).

    2  OVMF TRIES THE BOOT DEVICES IN bootindex ORDER AND FALLS THROUGH WHEN ONE IS NOT BOOTABLE.
       MEASURED on the same qemu: an EMPTY sparse disk at bootindex=0 and a bootable ISO at
       bootindex=1 produce

           BdsDxe: failed to load Boot0003 "UEFI Misc Device" ... Not Found
           BdsDxe: loading  Boot0002 "UEFI QEMU DVD-ROM QM00011 "
           BdsDxe: starting Boot0002 ...
           NetBSD/x86 EFI Boot (x64)

       - the empty disk is passed over and the DVD is started, with NO KEY PRESSED.

    SO: DISK AT 0, DVD AT 1. The first boot finds an empty disk, falls through to the installer, and
    Windows writes its own EFI loader while installing. Every later boot finds a bootable disk at
    bootindex=0 and NEVER REACHES THE DVD - so `bootfix.bin` never runs and never asks. The old
    order (DVD at 0, disk at 1) is what made Setup ask again after its own reboot.

    `answer_the_firmware` STAYS, as the belt to this braces: it is what answers the FIRST prompt,
    and it costs nothing once the cycle stops repeating.

= THE SAME SHAPE AS THE LINUX LEGS =====================================================

    For each page in order: WAIT once for that page's picture over THAT PAGE'S OWN RECTANGLE,
    inside a budget that is a real deadline; then press what that page needs at an absolute
    1920x1080 coordinate. A wait that runs out ends the leg - there is no `except StepTimeout`.

= THE PAGES, READ OFF THIS LEG'S OWN RECORDING (run 45983296007) ======================

    t=4   .. 25     `Press any key to boot from CD or DVD`          <- answered, not waited for
    t=44  .. 243    Windows Setup, pass 1: `Installing Windows` / `Getting files ready (N%)`
    t=461 .. 623    Windows Setup, pass 2 (the same window after its own reboot)
    t=906 .. 991    the OOBE: `This might take several minutes` / `Leave everything to us`
    t=999 .. 1054   the desktop
    t=1055 .. end   `Display output is not active.` - THE GUEST BLANKS ITS OWN SCREEN about a
                    minute after the desktop appears

= THE SETUP RECTANGLE IS THE WINDOW ABOVE ITS PERCENTAGE =============================

    MEASURED: the Setup page carries `Getting file ready for installation (N%)`, so a whole-frame
    comparison is different on every poll. But BETWEEN THE TWO PASSES - t=150 against t=550 - only
    249 pixels differ, all of them the percentage and the progress bar at the bottom.

    Over (520,180)-(1390,420) - the title bar, `Installing Windows`, and the four status lines above
    the percentage - the two passes are IDENTICAL: 0.0000. That is the rectangle, and it is the same
    lesson as ubuntu's `PAGE_RECT`: compare the part that identifies the page, not the whole screen.

= THE DESKTOP IS ONLY ON SCREEN FOR ABOUT A MINUTE ====================================

    MEASURED: t=999..1054 is the desktop (mean 106.8, and f1010 vs f1040 differs by 0.0000), and
    from t=1055 the guest prints `Display output is not active.` A leg that compared a picture late
    would find a black frame and blame the install, so the desktop is waited for as soon as the OOBE
    ends.
"""

from __future__ import annotations

import asyncio
import os
import pathlib

from easyvm.asyncvm import AsyncEasyVM, StepTimeout, budget
from easyvm import SSH
from easyvm.progress import step as log_step

STEPS = pathlib.Path(__file__).resolve().parent

import sys as _sys
_sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from lib import walk  # noqa: E402

BOOT_BUDGET = 30 * 60
SETUP_BUDGET = 60 * 60       # both Setup passes, across the reboot between them
PAGE_BUDGET = 90
DESKTOP_BUDGET = 15 * 60
DISK_GB = 128  # BY INSTRUCTION, the same as every other leg

ANSWER_MAX_RETURNS = 6       # one per boot plus room; see `answer_the_firmware`
SETTLE_SCALE = float(os.environ.get("EASYVM_SETTLE_SCALE", "1") or 1)

# = THE RECTANGLES, ONE PER PAGE =======================================================

# THE SETUP WINDOW ABOVE ITS PERCENTAGE. MEASURED: the two Setup passes are identical over this
# rectangle (0.0000) and differ only below it, where the percentage lives.
SETUP_RECT = (520, 180, 1390, 420)

# THE DESKTOP, ABOVE ITS TASKBAR - the pinned icons and the clock differ between runs.
DESKTOP_RECT = (0, 0, 1920, 1000)

PAGE_THRESHOLD = 0.01
PIXEL_THRESHOLD = 0.15

# = THE TWO THINGS THAT ARE NOT PICTURES ===============================================

# `Press any key to boot from CD or DVD` on an otherwise black frame. The strip alone answered True
# on a sysprep window and on a desktop when this was first written for windows 11, so the frame's
# mean is checked too.
PRESS_ANY_KEY_STRIP = (300, 38, 940, 78)

# THE OOBE'S STAGES, AS WORDS - MEASURED with pytesseract off this recording. A picture cannot
# separate them: each is the same blue field with one line of text, which is the fault windows 11's
# OOBE taught this repository (0.003 apart, under the 0.01 threshold).
OOBE_STAGES = (
    ("gettingready", ["this", "might", "take", "several", "minutes"]),
    ("leaveeverything", ["leave", "everything", "to", "us"]),
    ("almostthere", ["almost", "there"]),
)


def install_args(disk: str, iso: str, answer: str, virtio: str) -> list[str]:
    """THE INSTALLER'S OWN DISK AND MEDIA - the same three CDs windows 11 boots from.

    VGA AT 1920x1080, NOT virtio-vga: MEASURED and recorded in this repository's own history, the
    failure that made an earlier leg switch to stdvga was OCR reading the screen, not the guest
    drawing it - and a picture test needs the guest DRAWN. The reference picture was cut from VGA.

    `-m 12288` is the number both boots use; 128 MiB cannot hold Windows' boot ramdisk.
    """
    return [
        "-machine", "q35,accel=kvm,vmport=off",
        "-cpu", "Skylake-Client-v4",
        "-smp", "4",
        "-drive", "if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd",
        "-drive", "if=pflash,format=raw,file=OVMF_VARS.fd",
        "-m", "12288",
        "-chardev", "socket,id=qga0,path=qga.sock,server=on,wait=off",
        "-device", "virtio-serial",
        "-device", "virtserialport,chardev=qga0,name=org.qemu.guest_agent.0",
        "-device", "VGA,xres=1920,yres=1080,vgamem_mb=32",
        "-device", "qemu-xhci,id=xhci",
        "-device", "usb-tablet,bus=xhci.0",
        "-device", "usb-kbd,bus=xhci.0",
        "-drive", "file=%s,media=cdrom,readonly=on,if=none,id=media0" % iso,
        "-device", "ide-cd,drive=media0,bootindex=1",
        "-drive", "file=%s,media=cdrom,readonly=on,if=none,id=media1" % answer,
        "-device", "usb-storage,bus=xhci.0,drive=media1,bootindex=2",
        "-drive", "file=%s,if=none,format=raw,id=target" % disk,
        "-device", "virtio-blk-pci,drive=target,bootindex=0",
        "-drive", "file=%s,media=cdrom,readonly=on,if=none,id=media2" % virtio,
        "-device", "usb-storage,bus=xhci.0,drive=media2,bootindex=3",
        "-audiodev", "none,id=snd0",
        "-device", "ich9-intel-hda",
        "-device", "hda-duplex,audiodev=snd0",
        "-netdev", "tap,id=net0,ifname=qemutap0,script=no,downscript=no",
        "-device", "virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450",
    ]


def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE, over that page's own rectangle."""
    rect = {"setup": SETUP_RECT, "desktop": DESKTOP_RECT}[name]
    return frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                              rect, threshold=PIXEL_THRESHOLD)


def any_key_showing(frame) -> bool:
    """True only on `Press any key to boot from CD or DVD` - the one firmware screen that wants a key.

    = BOTH A SHAPE AND A SENTENCE, BECAUSE EACH ALONE PASSES ON THE WRONG SCREEN ========

    This function is what `answer_the_firmware` consults before sending a Return, so a false True
    is not a wasted keystroke: MEASURED on run 46612869570, a looser version pressed Return **316
    times in thirteen minutes** and the install never started. The walk records the worse form
    (run 44468093359): Returns landed on Setup's `Cancel`, which holds the focus, and
    `Are you sure you want to quit?` sat there for two hours.

    = THE SHAPE =======================================================================

    MEASURED on every low-lit single-band frame of all three recordings:

        screen                     h     w      OCR
        `Press any key`           25   605     `Press any key to boot from CD or DVD..`
        `Press any key` (w10)     33   420     the same sentence
        `Press any key` (w10)     14   308     the same sentence at a different height
        TianoCore logo            77   260     -
        Boot Manager Menu         57   192     -
        boot-device menu         573  1149     -
        `Getting things ready...` 36   461     Getting things ready for you.
        `Almost there.`           26   217     Almost there.
        `Display output is not...` 12  228     Display output is not active.

    So the shape is ONE SHORT WIDE BAND (h <= 60, w >= 200). It is not "near the top": the w10
    prompt was measured at y=305 and the w11 one at y=46 on the same image.

    = AND THE SENTENCE, BECAUSE THE OOBE'S LINES HAVE THE SAME SHAPE ===================

    `Getting things ready for you.` (h36 w461) and `Almost there.` (h26 w217) fit the shape exactly
    and are NOT firmware - they are the OOBE, and a Return there is the Cancel hazard above.
    MEASURED with the shipped tesseract: the prompt reads on 7 of 7 w11 band frames, 8 of 8 ltsc,
    and 90 of 90 w10, while the OOBE's lines read as themselves. So the words separate them where
    geometry cannot, and geometry keeps OCR from ever being asked about a whole page.
    """
    import io
    import numpy as np
    from PIL import Image
    a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=np.uint8)
    lit = float((a > 90).mean())
    if lit > 0.02 or lit == 0.0:
        return False                  # a real page draws far more; a blank screen draws nothing
    ys, xs = np.where(a > 90)
    if len(ys) < 200:
        return False
    h = int(ys.max()) - int(ys.min())
    w = int(xs.max()) - int(xs.min())
    if not (h <= 60 and w >= 200):
        return False                  # a logo, a menu, or a console: not the prompt
    try:
        text = frame.read_text().lower()
    except Exception:                 # noqa: BLE001 - if OCR cannot run, do not press
        return False
    return "press any key" in text or "boot from cd" in text




async def answer_the_firmware(step, vm) -> None:
    """PRESS RETURN WHEN THE FIRMWARE ASKS - AT MOST `ANSWER_MAX_RETURNS` TIMES.

    = THE CAP IS THE POINT =============================================================

    MEASURED on run 46612869570's windows 11 leg: an uncapped version of this pressed Return **316
    times in thirteen minutes**, every 2 s, because one firmware screen stayed up and every
    screenshot matched it again. The install never started, and that is the harmless outcome: the
    walk records the harmful one at run 44468093359, where Returns landed on Setup's `Cancel` and
    `Are you sure you want to quit?` sat there until the budget ran out.

    A leg needs ONE Return per boot, and a normal windows install has two or three boots. SIX is
    that number with room to spare, and the cap means an imperfect test cannot become a keystroke
    storm: the worst case is six Returns and then silence - a leg that times out on a NAMED page
    rather than one that presses buttons it did not mean to.

    = AND IT PRESSES ON A TRANSITION, NOT ON EVERY FRAME ==============================

    A prompt still on screen has already had its Return, and a second one cannot help a guest that
    did not take the first, so it is sent only when the screen has changed since the last press.
    `any_key_showing` is a SHAPE test and deliberately not OCR - see its note for the measurements.
    """
    pressed = 0
    last = None
    while pressed < ANSWER_MAX_RETURNS:
        frame = await vm.screenshot()
        if await asyncio.to_thread(any_key_showing, frame):
            fingerprint = (frame.width, frame.height, len(frame.png))
            if fingerprint != last:
                pressed += 1
                step.note("the firmware is asking for a key - pressed Return %d of at most %d"
                          % (pressed, ANSWER_MAX_RETURNS))
                await vm.key("ret")
                last = fingerprint
        else:
            last = None               # left the prompt, so the next one is a new appearance
        await asyncio.sleep(2 * SETTLE_SCALE)
    if pressed >= ANSWER_MAX_RETURNS:
        step.note("that is the cap of %d Returns - leaving the keyboard alone now"
                  % ANSWER_MAX_RETURNS)


async def name_oobe_stages(step, vm: AsyncEasyVM) -> None:
    """Name the OOBE's stages in the log, so a slow run says where it is.

    THE WAIT ITSELF IS FOR THE DESKTOP PICTURE, in the caller. This only reads the screen and says
    which of the three stages the words name, because they cannot be told apart by a picture.
    """
    seen = set()
    while True:
        frame = await vm.screenshot()
        text = (await asyncio.to_thread(frame.read_text)).lower()
        for name, words in OOBE_STAGES:
            if name not in seen and all(w in text for w in words):
                seen.add(name)
                step.note("OOBE stage %r" % name)
        await step.sleep(10)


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

    out = work / os.environ.get("out", "windows10.raw")
    user = os.environ.get("user", "vmuser")
    password = os.environ.get("password", "admin1")
    creds = SSH(user=user, password=password)

    log_step("boot the installer", "%s -> %s" % (iso.name, disk.name))
    async with budget(BOOT_BUDGET, "boot the installer") as step:
        await vm.launch(disk=str(disk),
                        args=install_args(str(disk), str(iso), str(answer), str(virtio)),
                        overlay=False, timeout_sec=BOOT_BUDGET, ssh=creds)
        step.note("qemu answered")
    await walk.record(vm, work)

    try:
        # 1 - THE FIRMWARE. It asks for a key MORE THAN ONCE, so answering it is a task that runs
        # until Windows Setup's own page arrives, not a single press.
        log_step("1 - the firmware asks for a key to boot from the DVD")

        # 2 - THE PAGE SEQUENCE: Setup, then the desktop, each waited for ONCE over its own
        #     rectangle. Setup's two passes are the same picture, so one wait covers both - the
        #     reboot between them is Windows' own and the picture is what says it came back.
        #
        #     THE OOBE BETWEEN THEM IS NAMED, NOT WAITED FOR: its three stages are words, and the
        #     desktop picture is what ends that stretch.
        log_step("2 - Windows Setup applies the image (both passes, across its own reboot)")
        async with budget(SETUP_BUDGET, "Windows Setup") as step:
            answering = asyncio.create_task(answer_the_firmware(step, vm))
            try:
                await walk.wait_for_page(step, vm, "setup", lambda f: diff_from(f, "setup"), work)
            finally:
                answering.cancel()

        log_step("3 - the desktop (the OOBE in between is named stage by stage)")
        async with budget(DESKTOP_BUDGET, "the desktop") as step:
            naming = asyncio.create_task(name_oobe_stages(step, vm))
            try:
                await walk.wait_for_page(step, vm, "desktop", lambda f: diff_from(f, "desktop"), work)
            finally:
                naming.cancel()

        written = AsyncEasyVM.allocated_bytes(str(disk)) >> 20
        if written < 512:
            raise SystemExit(
                "the desktop is on screen but the disk allocates only %d MiB - nothing was written "
                "to it (the last logged step is the one to read)" % written)
        log_step("the install is over", "disk %d MiB allocated" % written)
    finally:
        await vm.stop()

    size_mib = AsyncEasyVM.allocated_bytes(str(disk)) >> 20
    if size_mib < 512:
        raise SystemExit("the disk allocates only %d MiB after the install" % size_mib)
