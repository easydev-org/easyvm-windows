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
    """True while a firmware screen is up - the two shapes it takes on these guests.

    = THERE ARE TWO FIRMWARE SCREENS AND BOTH NEED A KEY ===============================

        1.  `Press any key to boot from CD or DVD.`   one line of text on a black frame
        2.  `Please select boot device:`              a framed menu, its DVD row highlighted,
                                                      `ENTER to select boot device` beneath

    AND THE SECOND ONE IS THE TRAP: MEASURED on run 46584124135, windows 11 reached that menu, the
    row it highlights is `UEFI QEMU DVD-ROM QM00011` - the DVD - and nothing was pressed, so the leg
    waited ninety seconds for `login` at 0.4485 while the disk was one ENTER away.

    = WHY THIS IS GEOMETRY AND NOT COLOUR OR WORDS ====================================

    COLOUR IS NOT AVAILABLE: the daemon's screenshot is greyscale - MEASURED on the boot-menu frame,
    every lit pixel is (255,255,255) - so a "blue box" test cannot work at all.

    WORDS ARE NOT RELIABLE: OCR on that same frame reads `iefi qemu dud-rom qno0611`, because the
    reverse-video menu defeats a bare tesseract.

    WHAT IS LEFT IS SHAPE, AND IT IS UNAMBIGUOUS. Both firmware screens are a SMALL drawn area on a
    large flat field, and the boot menu's is a FRAMED BOX: MEASURED on the frame, the lit pixels
    occupy x 739..1172, y 378..701 - a 433x323 rectangle - against a frame whose mean is 3.0.
    MEASURED for comparison: windows desktop lit 0.81, Windows Setup lit 0.52, the sysprep window
    lit 0.021 (and its lit area is a ribbon across the top, not a centred box).
    """
    import io
    import numpy as np
    from PIL import Image
    a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=np.uint8)
    lit = float((a > 90).mean())
    if lit > 0.05:
        return False                      # a real page draws far more than this
    try:
        text = frame.read_text().lower()
    except Exception:  # noqa: BLE001 - OCR is a helper here, never the verdict on its own
        text = ""
    if ("press" in text and "key" in text) or "boot from cd" in text or "boot manager menu" in text:
        return True
    if "select boot device" in text or ("enter" in text and "select" in text):
        return True
    # THE FRAMED MENU, AND THE ONE THING THAT SEPARATES IT FROM SYSPREP'S WINDOW.
    #
    # MEASURED on both frames, and the difference is in the FIRST THIRTY ROWS of the lit bounding
    # box:
    #
    #     the boot menu   bbox 433x323  fill 0.113   top-band 0.095   <- a border and text
    #     sysprep window  bbox 1114x886 fill 0.042   top-band 0.864   <- a SOLID TITLE BAR
    #
    # So a firmware menu is a framed box whose top band is nearly empty, and the sysprep window is
    # a window: a solid bar across its top. The desktop and Setup are already excluded by the lit
    # fraction above.
    ys, xs = np.where(a > 90)
    if len(ys) < 500:
        return False
    y0, y1, x0, x1 = int(ys.min()), int(ys.max()), int(xs.min()), int(xs.max())
    h, w = y1 - y0, x1 - x0
    if not (h >= 250 and w >= 250 and w < 1800 and h < 900):
        return False
    top = a[y0:min(y0 + 30, y1), x0:x1] > 90
    if float(top.mean()) >= 0.35:
        return False                  # a solid title bar: the sysprep window, not a menu
    # = AND THE INSTALLER'S PROGRESS PAGE IS NOT A FIRMWARE SCREEN =====================
    #
    # MEASURED, and it is the fault that made windows 11 wait 2400 s for a page that was on screen:
    #
    #     w11 firmware menu   ink y 378..701          <- a box in the middle
    #     w11 `Press any key`  ink y  46.. 71 and 125..158   <- text at the top
    #     w11 `Installing N%` ink y 504..939, mean 3.02     <- ALSO small, ALSO framed, ALSO empty
    #                                                            at the top - every test above passes
    #
    # THE DIFFERENCE IS WHERE THE INK STOPS. A firmware screen's last ink is at or above y=760; the
    # installer's progress page draws down to the bottom line (`Your computer may restart a few
    # times.`) at y≈939. MEASURED on all four frames.
    if y1 >= 800:
        return False
    return True




async def answer_the_firmware(step, vm) -> None:
    """PRESS RETURN WHENEVER A FIRMWARE SCREEN IS UP, AND NOTHING OTHERWISE.

    = THE BOOT IS A CYCLE, AND THE CYCLE REPEATS WHEN THE DVD IS NOT TAKEN ==============

    MEASURED frame by frame on windows 11's own recording (1425 frames, 1 fps). This is the WHOLE
    boot, not a guess at it:

        t=   1..  2   black
        t=   3        TianoCore logo
        t=   4        `Press any key to boot from CD or DVD`     <- the prompt
        t=   5.. 19   TianoCore logo, then `BdsDxe: ...` console text scrolling
        t=  20.. 26   black
        t=  27.. 28   THE WINDOWS SETUP WINDOW (bright, the installer)  <- one key was enough, here
        t=  29.. 655  black, 627 s          <- AND THE INSTALLER IS GONE

        t= 656..658   `Press any key to boot from CD or DVD`     <- THE PROMPT AGAIN
        t= 659..675   TianoCore logo and console text
        t= 676..684   black
        t= 685..688   TianoCore logo
        t= 690..      `Installing N%`                            <- the install really starts here

    SO IT IS NOT "THE FIRMWARE ASKS TWICE". It is THE BOOT CYCLE RUNNING TWICE: firmware, prompt, a
    moment of Setup, back to firmware, prompt, and only the second time does Setup take the DVD and
    get as far as `Installing`. The ltsc recording shows the same cycle THREE times (t=4, t=706,
    t=1232) before its own `Installing` at t=1261.

    WHERE THE 627 SECONDS OF BLACK COME FROM IS NOT THIS FILE'S BUSINESS - that is the firmware
    timing out on a boot device and starting over. What matters is that a leg which waits for ONE
    prompt, presses Return once and moves on leaves the guest at the NEXT prompt of the next cycle
    with nobody to answer it, and then waits out its budget on a black screen.

    = AND IT IS NOT A BLIND LOOP OF KEYSTROKES ========================================

    This presses only when a frame IS a firmware screen, so it cannot send a Return into Setup and
    activate an unmeant default control - the fault the walk records at
    `45166271464` where a stray Escape raised Setup's own quit dialog. `any_key_showing` is the same
    measurement the page tests use. The caller cancels this task the moment its page arrives.
    """
    while True:
        frame = await vm.screenshot()
        if await asyncio.to_thread(any_key_showing, frame):
            step.note("a firmware screen is up - pressing Return")
            await vm.key("ret")
        await asyncio.sleep(2 * SETTLE_SCALE)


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
