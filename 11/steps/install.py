#!/usr/bin/env python3
"""windows 11 — the install as a LIST OF PAGES, each waited for exactly once.

= THE SAME SHAPE AS THE LINUX LEGS =====================================================

    For each page in order:

        WAIT until the frame matches that page's own picture, ONCE, inside a budget that is a real
        deadline. The comparison is over THAT PAGE'S RECTANGLE - never the whole frame, because a
        frame carries things that are not the page (a taskbar clock, a percentage).

        THEN press the one thing that page needs, at an ABSOLUTE 1920x1080 coordinate.

    A WAIT THAT RUNS OUT IS THE END OF THE LEG. There is no `except StepTimeout` anywhere in this
    file: the runner encodes the mp4 and stops the machine, and the last logged step names the page
    that never arrived.

= THE PAGES, READ OFF THIS LEG'S OWN RECORDING (run 45964063505) ======================

    t=4   .. ~740   `Press any key to boot from CD or DVD`     <- answered, not waited for
    t=~690..1140    `Installing N%` / `Please keep your computer on.`
    t=1004..1033    sysprep's `netsh.exe` window               <- it closes itself
    t=1037..1139    `Getting things ready for you.`
    t=1147..1160    the account tile
    t=1167..1322    the OOBE: three stages, one line of text each
    t=1328.. end    the desktop

= WHICH OF THOSE ARE PICTURES, AND WHY THE OTHERS ARE NOT =============================

    A PICTURE, over its own rectangle:
        `login`      the account tile on a blue field                  (nearest other page 0.80)
        `desktop`    the wallpaper, above the taskbar                  (nearest other page 0.80)
        `netsh`      the sysprep console window, top-left

    NOT a picture, and each for a measured reason:
        `Press any key`  a firmware line on a frame that is otherwise black. Measured at
                         x 314..920, y 45..71 - compared as a strip, and the frame must be black.
        `Installing N%`  THE PERCENTAGE IS IN THE PICTURE. Measured: t=700 vs t=1100 differs by
                         0.0049 on the frame, and only 360 pixels are stable-and-drawn across the
                         whole page - too few to be a reference. It is waited out by its BRIGHTNESS
                         (mean 0.6..0.8, against 15..19 for the OOBE that follows).
        the OOBE          three stages that differ by 0.003 as pictures - the same blue field with
                         one line of text. Their WORDS separate them.

    That is exactly the Linux rule: a page is a picture WHERE a picture can answer, and the two
    cases a Windows guest adds - a changing number and a firmware line - are the only exceptions.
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

# = THE BUDGETS =========================================================================

BOOT_BUDGET = 30 * 60        # firmware + WinPE + the image being applied
INSTALL_BUDGET = 40 * 60     # the `Installing N%` page's whole life
PAGE_BUDGET = 90             # one page arriving
OOBE_BUDGET = 30 * 60        # the `Installing` page's tail through the account tile
DESKTOP_BUDGET = 20 * 60     # the account tile through to the desktop
DISK_GB = 128  # BY INSTRUCTION, the same as every other leg

SETTLE_SCALE = float(os.environ.get("EASYVM_SETTLE_SCALE", "1") or 1)

# = THE RECTANGLES, ONE PER PAGE, EACH MEASURED =========================================

# THE WIZARD'S WINDOW, for the pages that have one. This guest draws its installer pages full
# screen, but the LOGIN TILE is a centred card, and the DESKTOP is the whole screen: each page names
# its own rectangle below rather than sharing one, because sharing is how kubuntu lost a page.
# THE ACCOUNT TILE'S AVATAR, NOT THE WHOLE TILE. MEASURED: the spinner under the name ROTATES, so
# (870,340)-(1060,700) - avatar and name together - differs by 0.0029 between two frames a few
# seconds apart, while the avatar alone is 0.0000. The avatar is also what makes this page unlike
# any other, which is what a page rectangle is for.
LOGIN_RECT = (870, 340, 1060, 470)
DESKTOP_RECT = (0, 0, 1920, 1000)       # above the taskbar; its pinned icons and clock differ per run
NETSH_RECT = (50, 40, 1180, 300)        # sysprep's console window, title bar and first rows

PAGE_THRESHOLD = 0.01
PIXEL_THRESHOLD = 0.15

# = THE THREE THINGS THAT ARE NOT PICTURES, EACH WITH ITS OWN BOUND =====================

# `Press any key to boot from CD or DVD` - MEASURED at x 314..920, y 45..71 on an otherwise black
# frame. The whole frame must be black too: the strip test alone answered True on the sysprep
# window and on the desktop, because both have something drawn at those rows.
PRESS_ANY_KEY_STRIP = (300, 38, 940, 78)

# THE PROGRESS PAGE, BY TWO MEASUREMENTS THAT MUST AGREE - see `progress_page_showing`. A band alone
# passed on the TianoCore splash (mean 1.15) and the ink test alone passes on the desktop; only a
# DARK frame whose ink reaches y≈939 is the installer. MEASURED on run 46629665122.
INSTALLING_MEAN_MIN = 0.3
INSTALLING_MEAN_MAX = 2.0
INSTALLING_INK_BOTTOM = 900

# THE OOBE'S STAGES, AS WORDS. MEASURED with pytesseract at t=1180, 1250, 1300.
OOBE_STAGES = (
    ("copying", ["this", "might", "take", "a", "few", "minutes"]),
    ("finishing", ["please", "keep", "your", "pc", "on"]),
    ("wrappingup", ["good", "things", "coming", "your", "way"]),
)


def install_args(disk: str, iso: str, answer: str, virtio: str) -> list[str]:
    """THE INSTALLER'S OWN DISK AND MEDIA, copied from `install.walk`'s `boot` step.

    THREE CDs: the Windows medium, the ANSWER CD (which is what makes Setup ask nothing), and the
    virtio-win drivers CD.

    = THE DISK IS FIRST AND THE DVD SECOND, WHICH IS WHAT REMOVES `Press any key` ======

    MEASURED on the walk's own history and on this machine, and it is the whole point of the order
    below:

    1  `Press any key to boot from CD or DVD` IS NOT THE FIRMWARE'S LINE. `strings` over the very
       OVMF_CODE_4M.fd these legs boot says `Time out` and `Press any key to enter the Boot Manager
       Menu` and NOT this sentence - it comes from MICROSOFT'S OWN `bootfix.bin` on the ISO. So no
       firmware setting, and no `-boot once=`, can suppress it: MEASURED on qemu 10.2 with a
       NetBSD EFI ISO, `-boot once=d` changed nothing at all (`BdsDxe` printed the same two lines
       with and without it).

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

    `-m 12288` IS NOT COPIED CASUALLY. MEASURED on run 45207826684: this walk's SECOND boot omitted
    it, qemu's default is 128 MiB, and Windows could not build its boot ramdisk - `0xc0000017`.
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


# = ONE COMPARISON PER PAGE, OVER THAT PAGE'S OWN RECTANGLE =============================


def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE, over that page's own rectangle."""
    rect = {
        "login": LOGIN_RECT,
        "desktop": DESKTOP_RECT,
        "netsh": NETSH_RECT,
    }[name]
    return frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                              rect, threshold=PIXEL_THRESHOLD)


def progress_page_showing(frame) -> bool:
    """True only on the installer's own `Installing N%` page.

    = TWO MEASUREMENTS, BECAUSE EITHER ONE ALONE PASSES ON SOMETHING ELSE ================

    A PICTURE cannot do it: the percentage is part of the picture, so two frames of the same page
    seconds apart differ.

    A BRIGHTNESS BAND alone cannot do it, and that is the fault that cost a run. MEASURED on run
    46629665122: `Installing` was declared up NINE SECONDS after the boot, while the screen was the
    TianoCore splash - mean 1.15, inside any band wide enough to hold the progress page at 0.6..0.8.

    INK AT THE BOTTOM alone cannot do it either: the desktop reaches the bottom of the frame too.

    SO IT IS BOTH, AND MEASURED OVER EVERY FRAME OF THE RECORDINGS ON THIS MACHINE:

        screen                mean      ink stops at   dark?  bottom?
        `Press any key`       0.34      y  71          yes    no
        TianoCore splash      1.15      y 568          yes    NO     <- the fault
        `Installing N%`       0.67      y 939          yes    YES
        the sysprep window    7.33      y 939          NO     yes
        the desktop         139.40      y1079          NO     yes

    `Your computer may restart a few times.` is drawn at y≈939 and is the lowest thing on the page,
    which is why the progress page is the only DARK frame that reaches the bottom. MEASURED:
    accepting (0.3 <= mean <= 2.0) AND (ink stops at y >= 900) takes 419 frames of windows 11's own
    recording and 187 of ltsc's - the progress page and its own tail, contiguous - and NONE of the
    14 frames of the failed boot, none of w10's, and none of the desktop or OOBE.
    """
    import io
    import numpy as np
    from PIL import Image
    a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=np.uint8)
    if not (INSTALLING_MEAN_MIN <= float(a.mean()) <= INSTALLING_MEAN_MAX):
        return False
    rows = np.where((a > 90).any(axis=1))[0]
    return bool(len(rows)) and int(rows.max()) >= INSTALLING_INK_BOTTOM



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


# = THE WALK ============================================================================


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

    out = work / os.environ.get("out", "windows11.raw")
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
        # = 1 - THE FIRMWARE'S PROMPT. Answered once, by a measurement: MEASURED, the line is still
        # on screen at t=658, so "press three times early" can miss it and "press six times" can
        # land on Setup's own Cancel.
        # 1 - THE FIRMWARE. It asks for a key MORE THAN ONCE (MEASURED: t=3 and again at t=656 on
        # windows 11's recording), so answering it is a task that runs until the installer's own page
        # arrives, not a single press. It presses only on frames that really are firmware screens.
        log_step("1 - the firmware asks for a key to boot from the DVD")

        # = 2 - THE INSTALL'S OWN PROGRESS PAGE, waited out by its brightness. This is the ONE page
        # given a brightness test, because its percentage is part of the picture.
        log_step("2 - the image is applied (`Installing N%%`)")
        async with budget(INSTALL_BUDGET, "the install's progress page") as step:
            answering = asyncio.create_task(answer_the_firmware(step, vm))
            try:
                while True:
                    frame = await vm.screenshot()
                    if frame.width != 1920:
                        step.note("waiting for 1920x1080 (this frame is %dx%d)"
                                  % (frame.width, frame.height))
                        await step.sleep(3)
                        continue
                    # SEE `progress_page_showing` FOR WHY THIS IS TWO MEASUREMENTS AND NOT ONE.
                    if await asyncio.to_thread(progress_page_showing, frame):
                        step.note("the install's progress page is up")
                        break
                    step.note("not the progress page yet")
                    await step.sleep(5)
            finally:
                answering.cancel()

        # = 3 - THE PAGE SEQUENCE, ONE WAIT EACH. Every page below is a picture over its own
        # rectangle and is waited for exactly ONCE; a wait that runs out ends the leg.
        pages = ("login", "desktop")
        for n, page in enumerate(pages, 3):
            log_step("%d - %s" % (n, page))
            # THE OOBE IS NOT A PAGE ARRIVING IN 90 s. MEASURED on windows 11's recording: the
            # `Installing N%` page holds for 450 s and the OOBE's three stages come after it, so the
            # wait for the account tile gets OOBE_BUDGET while the desktop keeps its own.
            page_budget = {"login": OOBE_BUDGET, "desktop": DESKTOP_BUDGET}.get(page, PAGE_BUDGET)
            async with budget(page_budget, "the %s page" % page) as step:
                await walk.wait_for_page(step, vm, page,
                                         lambda f, p=page: diff_from(f, p), work)
            if page == "desktop":
                break

        # = 4 - A DESKTOP PICTURE ON AN UNWRITTEN DISK IS NOT AN INSTALL. The same floor the
        # publish step enforces, so a leg that passes here cannot then fail there.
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
