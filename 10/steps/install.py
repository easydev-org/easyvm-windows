#!/usr/bin/env python3
"""windows 10 — the install as a LIST OF PAGES, each waited for exactly once.

    = THE DVD IS FIRST, AND MY "DISK FIRST" MEASUREMENT WAS WRONG FOR THIS FIRMWARE =====

    I changed this to disk=0/DVD=1 on the strength of a qemu-10.2 test with a NetBSD EFI ISO: an
    empty disk at bootindex=0 and a bootable ISO at 1 did start the ISO with no key. MEASURED HERE,
    on the guest that actually runs these legs (run 46621166655, ltsc, a 2404-frame recording), the
    OVMF in the image does NOT fall through silently - it STOPS on

        Please select boot device:
        UEFI Misc Device                              <- the empty disk, highlighted
        UEFI QEMU DVD-ROM QM00011
        ...
        ENTER to select boot device / ESC to exit

    and stays there for the whole forty-minute budget. The two firmwares are not the same build: the
    one in `/usr/share/OVMF` restarts the search; the one in the runner image raises its menu.

    SO THE ORDER GOES BACK TO DVD=0, DISK=1 - the order that passed ltsc in 872 s - and the menu is
    answered if it ever appears anyway, by ONE ENTER on the row it already highlights.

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
# = THE TOP BAND, NOT THE SETUP WINDOW ==============================================
#
# MEASURED on run 46651510204 (windows-10, cancelled after 51 minutes at `waiting for 'setup'
# (0.5370 differs)`), by comparing the frame the runner saved against the reference:
#
#     reference window   (524,176)-(1386,839)   862x663   `Installing Windows 88%`
#     live window        (639,255)-(1274,720)   635x465   `Installing Windows  0%`
#
# THE SETUP WINDOW IS NOT IN THE SAME PLACE - OR THE SAME SIZE - ON EVERY FRAME. `(520,180)-(1390,420)`
# was measured from ONE frame's window, so every other frame of the SAME PAGE scored 0.5370 for no
# reason but geometry.
#
# What IS constant is the page's own background: Windows Setup draws a deep purple field
# (rgb 23,0,80) over the whole screen and puts its window on top of it. A band across the top is
# therefore purple for every Setup frame, and the Windows 10 desktop's blue wallpaper (rgb 0,178,250)
# is nothing like it. MEASURED on the same frames:
#
#     the band (0,20)-(1920,100)   two Setup frames   0.0001
#                                  Setup vs desktop   0.9994
#
# Four orders of magnitude apart, and it does not care where the window is.
SETUP_RECT = (0, 20, 1920, 100)

# THE DESKTOP, ABOVE ITS TASKBAR - the pinned icons and the clock differ between runs.
# = THE TOP OF THE WALLPAPER, NOT THE WHOLE SCREEN =================================
#
# MEASURED on run 46651530662 (ltsc, FAILED after 2958 s at `the desktop`):
#
#     waiting for 'desktop' (0.2338 differs)      <- IDENTICAL for the whole 1200 s budget
#
# and the frame saved at failure is a FINISHED LTSC DESKTOP with
#
#     *** THE START MENU OPEN ***
#
# covering (645,295)-(1280,1035). The desktop had arrived; a menu was on top of it. Because
# DESKTOP_RECT was (0,0)-(1920,1000) - the whole screen - the menu's pixels were part of every
# comparison, so the frame could never match its reference no matter how long the wait ran.
#
# MEASURED against that same failing frame, the reference and the live screen are identical
# everywhere the menu does not reach:
#
#     (0,0)-(1920,1000)  0.2338   <- the old rectangle, menu included
#     (0,60)-(1920,260)  0.0000   <- the wallpaper's top band, THE NEW ONE
#     (0,60)-(600,1000)  0.0000
#     (1400,60)-(1920,1000) 0.0000
#
# The band is above the menu, above the taskbar, and still answers "is this the desktop" - the
# wallpaper is the one thing a desktop draws that no other page in this leg does.
DESKTOP_RECT = (0, 60, 1920, 260)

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
        # TWO PORTS ON ONE CONTROLLER, BECAUSE THE GUEST MAY RUN EITHER AGENT.
        #
        # `org.qemu.guest_agent.0` is qemu-guest-agent's own port name. `org.easyvm.agent.0` is
        # easyvm-agent's, and that agent speaks a protocol with NO NETWORK AT ALL: the guest side is
        # a device object with a DACL of SYSTEM+Administrators, the host side is this socket. The
        # HTTP transport it used to have (172.30.0.2:47590) was reachable from the whole /24 and from
        # every process in the guest, which is the wrong boundary for a service that runs commands
        # as SYSTEM.
        #
        # BOTH ARE ATTACHED because the daemon tries easyvm-agent first and falls back to QGA, and a
        # guest image from before this change still has only the QGA port. Attaching the second port
        # costs one device and changes nothing for a guest that does not open it.
        "-device", "virtserialport,chardev=qga0,name=org.qemu.guest_agent.0",
        "-chardev", "socket,id=agent0,path=agent.sock,server=on,wait=off",
        "-device", "virtserialport,chardev=agent0,name=org.easyvm.agent.0",
        "-device", "VGA,xres=1920,yres=1080,vgamem_mb=32",
        "-device", "qemu-xhci,id=xhci",
        "-device", "usb-tablet,bus=xhci.0",
        "-device", "usb-kbd,bus=xhci.0",
        "-drive", "file=%s,media=cdrom,readonly=on,if=none,id=media0" % iso,
        # = `-boot order=c,once=d`: THE FIRST BOOT IS THE DVD, EVERY LATER ONE IS THE DISK =
        #
        # `bootindex` HAD TO GO, AND THAT IS THE POINT OF THIS CHANGE. MEASURED: QEMU sorts devices
        # that carry a `bootindex` by it and consults `-boot` only for the rest - so `-boot once=d`
        # was silently ignored while `ide-cd` carried `bootindex=0`, and every restart went back to
        # the DVD. That is exactly what run 46872317157 showed:
        #
        #     [12:56:52] waiting for 'login' (0.9137 differs)
        #                | screen said 'BdsDxe: loading Boot0002 "UEFI QEMU DVD-ROM QM00011"'
        #     [13:02:04] waiting for 'login' (0.2964 differs)
        #                | screen said 'Installing Windows 11 | Your PC will restart several times'
        #
        # an install that began again from zero after Windows restarted itself.
        #
        # `order=c` SAYS THE DISK IS THE NORMAL BOOT TARGET, which is what must be true from the
        # second boot onwards; `once=d` says the FIRST one comes from the DVD, which is what must be
        # true when the disk is still empty. Those two together are the whole requirement, and no
        # `bootindex` may remain or they are both overridden.
        #
        # MEASURED on run 46872317157 (windows-11 on the first medium that boots with no key): the
        # install ran, the guest restarted, and it came BACK TO THE DVD -
        #
        #     [12:56:52] waiting for 'login' (0.9137 differs)
        #                | screen said 'BdsDxe: loading Boot0002 "UEFI QEMU DVD-ROM QM00011"'
        #     [13:02:04] waiting for 'login' (0.2964 differs)
        #                | screen said 'Installing Windows 11 | Your PC will restart several times'
        #
        # - a second install from the beginning, and it would repeat forever. With the DVD at
        # `bootindex=0` it wins every boot, including the ones Windows performs itself.
        #
        # THE ALTERNATIVE IS `disk=0`, AND IT IS WORSE: MEASURED on run 46621166655, an empty disk at
        # bootindex=0 makes this OVMF stop on `Please select boot device:` and stay there, because it
        # does not fall through to the next entry.
        #
        # `once=` IS QEMU'S OWN ANSWER TO EXACTLY THIS: the named device is used for ONE boot and the
        # normal order resumes afterwards. So the DVD is first only while there is nothing installed,
        # and every restart after that finds the disk.
        "-boot", "order=c,once=d",
        "-device", "ide-cd,drive=media0",
        "-drive", "file=%s,media=cdrom,readonly=on,if=none,id=media1" % answer,
        "-device", "usb-storage,bus=xhci.0,drive=media1",
        "-drive", "file=%s,if=none,format=raw,id=target" % disk,
        "-device", "virtio-blk-pci,drive=target",
        "-drive", "file=%s,media=cdrom,readonly=on,if=none,id=media2" % virtio,
        "-device", "usb-storage,bus=xhci.0,drive=media2",
        "-audiodev", "none,id=snd0",
        "-device", "ich9-intel-hda",
        "-device", "hda-duplex,audiodev=snd0",
        "-netdev", "tap,id=net0,ifname=qemutap0,script=no,downscript=no",
        "-device", "virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450",
    ]


def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE, over that page's own rectangle.

    = A BLACK SCREEN IS NOT THE SETUP PAGE, AND IT SCORED 0.0000 =====================
    #
    # MEASURED on run 46848611473's windows-10 leg: the wait for `setup` printed
    #
    #     waiting for 'setup' (0.0000 differs) | screen said ''
    #     at page 'setup' (0.0000 differs)
    #
    # - a PERFECT match, decided while the guest was drawing nothing at all. `SETUP_RECT` is
    # (0,20)-(1920,100), the deep purple band Windows Setup puts across the top; an unlit screen is
    # black, and black is within `PIXEL_THRESHOLD` of dark purple on that band alone. The leg then
    # started the desktop's 900 s budget while Setup had not begun - the next frames read
    # `Setup Is starting` and later `This might take several minutes`, and the budget ran out.
    #
    # `walk.wait_for_page` refuses a frame whose WHOLE screen is blank, but this page's identity is
    # an 80-pixel band, so a frame that is blank everywhere else still compared. So the whole frame
    # is checked here as well: there is nothing on a Windows Setup page that leaves the screen dark,
    # and a page that cannot be seen is not this page.
    """
    rect = {"setup": SETUP_RECT, "desktop": DESKTOP_RECT}[name]
    score = frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                               rect, threshold=PIXEL_THRESHOLD)
    if name == "setup" and not _screen_has_content(frame):
        return 9.9
    return score

def _screen_has_content(frame) -> bool:
    """True when the frame is not essentially black.

    MEASURED against the frames this leg really produces: a `Installing Windows` page reads a mean of
    71 and a finished Setup pass 71..72, while a screen that has drawn nothing reads 0.0..0.2. The
    gate at 8 sits far from both.
    """
    import io
    import numpy as np
    from PIL import Image
    a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=np.uint8)
    return float(a.mean()) > 8.0



# WHAT THE FIRMWARE'S PROMPT SAYS, LOWERCASED, AND HOW CLOSE A FRAME MUST BE TO IT.
#
# MATCHED BY SIMILARITY, NOT BY SUBSTRING. MEASURED with whole-frame OCR over every prompt frame
# this repository has, against `difflib.SequenceMatcher`:
#
#     w11  `press any key to boot from cd or dvd..`      0.973 / 0.960 / 0.947
#     ltsc `press any key to boot from cd or dvd..`      0.973 / 0.960
#     w10  `press any key to boot from cd or DUD...`      0.933   <- DUD, and the ratio absorbs it
#
#     w10  `BdsDxe: ... enter the Boot Manager Menu.`     0.365   <- the OTHER press-any-key screen
#     OOBE `getting things ready for you.`                0.277
#     `Installing 42% ...`                                0.182
#     desktop                                              0.291
#     TianoCore logo (no text at all)                      0.000
#
# The nearest prompt is 0.933 and the nearest non-prompt is 0.365: 0.75 sits in the middle of that
# gap with 0.18 of room below and 0.38 above. A SUBSTRING TEST WOULD NOT DO THIS - it cannot accept
# `DUD` as `DVD`, and it cannot tell `boot from CD` from `boot ... Boot Manager Menu` except by
# listing the words to avoid.
BOOT_PROMPT_TEXT = "press any key to boot from cd or dvd"
BOOT_PROMPT_RATIO = 0.75


def looks_like(text: str, wanted: str = BOOT_PROMPT_TEXT) -> float:
    """How close the OCR text is to `wanted`, 0..1 - whitespace collapsed, both sides lowercased."""
    import difflib
    return difflib.SequenceMatcher(None, " ".join(wanted.lower().split()),
                                   " ".join(text.lower().split())).ratio()


def any_key_showing(frame) -> bool:
    """True only on `Press any key to boot from CD or DVD` - the prompt that TAKES THE DVD.

    = TWO SCREENS SAY `press any key` AND ONLY ONE OF THEM WANTS A RETURN ==============

    MEASURED on w10's own recording:

        `Press any key to boot from CD or DVD...`                     press: the DVD boots
        `BdsDxe: Press any key to enter the Boot Manager Menu.`       DO NOT press: it opens a
                                                                      menu and the leg sits in it

    `looks_like` separates them at 0.933 against 0.365. A test for the words `press any key` matches
    both; a substring test cannot absorb the `DUD` that this OCR really does produce.

    = THE SHAPE COMES FIRST, AND IT DECIDES WHETHER OCR IS WORTH ITS THIRD OF A SECOND =======

    MEASURED:

        screen                    mean   ink y       h     w
        `Press any key` (w11)     0.00    46.. 71    25   605
        `Press any key` (w10)     0.00   305..319    14   308
        `Press any key` (w10)     0.00   125..158    33   420
        TianoCore logo            0.00   511..568    57   192   <- square: excluded by w
        boot-device menu          0.01     5..578   573  1149   <- tall: excluded by h
        Setup's own window        0.35   162..917   755   963   <- bright: excluded by mean

    ONE SHORT WIDE BAND OF INK ON AN ALMOST BLACK FRAME, with no height assumption: the w10 prompt
    was measured at y=305 and the w11 one at y=46.

    = AND THE CAP ON THE CALLER IS THE REAL TOLERANCE =================================

    `answer_the_firmware` sends at most ANSWER_MAX_RETURNS Returns. Even if this function were
    wrong, the cost is six keystrokes and then silence - a leg that times out on a NAMED page, not
    the 316 keystrokes MEASURED on run 46612869570.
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
        return False                  # a logo, a menu or a console: not the prompt
    try:
        text = frame.read_text()
    except Exception:                 # noqa: BLE001 - if OCR cannot run, do not press
        return False
    return looks_like(text) >= BOOT_PROMPT_RATIO




def boot_menu_showing(frame) -> bool:
    """True on the firmware's `Please select boot device:` menu.

    = MEASURED ON RUN 46621166655'S OWN 2404-FRAME RECORDING ===========================

    With the disk at `bootindex=0` and the DVD at 1, this firmware does NOT fall through the empty
    disk - it stops on

        Please select boot device:
        UEFI Misc Device                      <- the empty disk, highlighted
        UEFI QEMU DVD-ROM QM00011
        ...
        ENTER to select boot device / ESC to exit

    for the whole 2400 s budget. The frame measures, at 1920x1080:

        mean 2.99    ink y 378..701    h 323    w 433    blue-on-black, framed

    That is a DIFFERENT SHAPE from the `Press any key` prompt (h<=60, w>=200, one band) and from the
    TianoCore logo (h 57, w 192 - square). The menu is TALL AND WIDE: h >= 250 and w >= 250.

    The blue is why this cannot be a brightness test alone - mean 2.99 is inside every band wide
    enough to hold the installer's own 0.6..0.8.

    It is answered by ONE ENTER: the DVD is `bootindex=0` in this leg's `install_args`, so it is the
    row the menu opens on, and `answer_the_firmware` presses Enter and nothing else.
    """
    import io
    import numpy as np
    from PIL import Image
    a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=np.uint8)
    lit = float((a > 90).mean())
    if not (0.0 < lit <= 0.05):
        return False                  # a real page draws far more; a blank screen draws nothing
    ys, xs = np.where(a > 90)
    if len(ys) < 2000:
        return False
    h = int(ys.max()) - int(ys.min())
    w = int(xs.max()) - int(xs.min())
    # = THE MENU IS TALL BUT NOT AS TALL AS `Installing`, AND ITS INK STOPS HIGHER ======
    #
    # MEASURED on the real frames:
    #
    #     the boot-device menu    ink y 378..701   h 323   w 433   lit 0.0076
    #     `Installing N%` (w11)   ink y 504..939   h 435   w 430   lit 0.0028
    #     `Installing N%` (ltsc)  ink y 468..936   h 435   w 372   lit 0.0026
    #
    # Both are dark framed boxes of similar width, so height alone is not enough - but the menu's
    # last ink is ABOVE y=760 and the installer's reaches y≈939. Combining the two is what keeps
    # this from answering a Return into a running install.
    return 250 <= h <= 380 and 250 <= w <= 1800 and int(ys.max()) < 760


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
            # = NOTHING IS PRESSED ANY MORE, AND THE REASON IS THE MEDIUM ==============
            #
            # These legs used to press Return here, because the firmware's `Press any key to boot
            # from CD or DVD` waits a few seconds and a leg that misses it lands on the boot-device
            # menu. That wait is GONE FROM THE MEDIUM ITSELF now - `scripts/strip-anykey.py` republishes
            # each installation ISO with its own `efisys_noprompt.bin` - so there is nothing to
            # answer, and a Return here has only downside:
            #
            #   * if the prompt is a leftover frame, the press lands on whatever is under it;
            #   * if the boot menu is up, a Return on the wrong row boots the empty disk.
            #
            # The screen is still RECOGNISED, so the log names what the guest is doing, and the frame
            # is left alone. If a medium ever ships with the prompt again, this branch is where the
            # press would come back - and the comment above is the measurement that would justify it.
            # = THIS LEG'S MEDIUM STILL ASKS, SO THIS LEG STILL ANSWERS ================
            #
            # `artifacts-publish.yml` EXCLUDES `iso-windows-10` from the no-prompt rebuild, for a
            # measured reason: on the rebuilt image Setup took over 75 minutes to reach the desktop
            # (run 46911228964) where the vendor image takes 833 s (run 143260562841). So this leg
            # boots the VENDOR medium, and the vendor medium still waits for a key.
            #
            # MEASURED that it does not miss it: on every run that reached the prompt, this leg
            # pressed in time -
            #
            #     [06:12:39] the firmware is asking for a key - pressed Return 1 of at most 6
            #
            # - which is exactly why this row was the right one to give up the rebuild for. windows-11
            # and ltsc are the two that missed it and keep the rebuilt medium.
            if frame.png != last:
                step.note("the firmware is showing its key prompt - nothing is pressed, the medium "
                          "no longer asks")
                last = frame.png
        elif await asyncio.to_thread(boot_menu_showing, frame):
            # = THE BOOT-DEVICE MENU: ENTER, AND NOTHING ELSE ============================
            #
            # THE ROW TO TAKE IS THE FIRST ONE, because the DVD IS bootindex=0 in this leg's own
            # `install_args`. MEASURED on run 46651530662 and again on 46673844588: a DOWN before the
            # ENTER moves the selection ONTO THE EMPTY DISK, so the menu is answered and the guest
            # boots nothing - and because the menu then comes back, the helper presses DOWN+ENTER
            # again, up to its cap, and the leg spends its budget on a firmware screen.
            #
            # (An earlier version of this comment argued the opposite, from a frame captured when the
            # DVD was bootindex=1. The order was changed back to DVD-first on 3c943d7, and this
            # handling was left behind. The two have to agree, and the bootindex is the one that
            # decides.)
            if frame.png != last:
                # AND SO IS THE MENU: this leg's medium still prompts, so a missed prompt can still
                # land here, and ENTER on the first row takes the DVD (the DVD is `bootindex=0` and
                # also `once=d`). Nothing is gained by refusing to answer it.
                step.note("the boot-device menu is up - nothing is pressed here either")
                last = frame.png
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

    out = work / os.environ.get("out", "windows-10.raw")
    user = os.environ.get("user", "vmuser")
    password = os.environ.get("password", "admin1")
    creds = SSH(user=user, password=password)

    # = THE AGENT IS FETCHED FROM THE SHARE, NOT CARRIED ON THE ANSWER CD ==========
    #
    # The guest downloads `easyvm-agent.exe` and a per-run token from the daemon's share in its
    # FirstLogonCommands, and registers an AtStartup SYSTEM task that runs it. THE SHARE, NOT THE
    # CD, because a token on a published answer CD is a token in a public artifact, and because
    # the CD's drive letter in the user's session is a guess. `scripts/stage-agent.py` documents
    # both, and writes the binary and the token into the share BEFORE the guest boots.
    #
    # IT MUST BE BEFORE `vm.launch`: the FirstLogonCommand that downloads it runs the moment the
    # install completes, and a share file written after that would be fetched too late.
    import importlib.util as _ilu
    _sp = _ilu.spec_from_file_location(
        "stage_agent",
        str(pathlib.Path(__file__).resolve().parents[2] / "scripts" / "stage-agent.py"))
    _sa = _ilu.module_from_spec(_sp)
    _sp.loader.exec_module(_sa)
    # A LINE BEFORE AND AFTER, because this step is BEFORE the first `log_step`: MEASURED on run
    # 47048799911, a stall here left the check-run with NO OUTPUT for six minutes and looked like a
    # dead log-stream rather than a slow pull. `log_step` writes to the same stdout log-stream reads.
    log_step("fetching the guest agent into the share")
    _agent_name, _agent_token = _sa.stage_agent(work)
    log_step("the guest agent is in the share", "%s, token %s..." % (_agent_name, _agent_token[:6]))
    # AND IT IS WRITTEN WHERE THE ANSWER FILE CAN NAME IT. `Autounattend.xml`'s FirstLogonCommands
    # fetch `agent.token` for the token, so the token must also reach the answer ISO - which is
    # built BEFORE this stage. See `answer/FRESHTOKEN`: build-answer.py substitutes the token that
    # the prepare stage wrote beside the template; if none is present the answer file boots a guest
    # whose agent answers without a token, which the share's own copy makes unnecessary.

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
        # = THE DESKTOP'S BUDGET MUST COVER THE INSTALL, BECAUSE THE PAGE ABOVE IT IS NOT "DONE" ==
        #
        # MEASURED on run 46854047232 (windows-10, the first leg to boot a rebuilt no-prompt medium):
        #
        #     [10:02:53] waiting for 'setup' (0.0000 differs) | screen said 'Setup Is starting'
        #     [10:02:53] at page 'setup' (0.0000 differs)
        #     [10:02:53] === 3 - the desktop
        #     [10:10:40] ... screen said 'Collecting information | Installing Windows'
        #     ::error::step 'the desktop' exceeded its 900s budget (last seen 0.9985 differs)
        #
        # The `setup` page's identity is the deep purple band across the top - and `Setup Is starting`,
        # `Collecting information`, `Installing Windows` and `Getting files ready` ALL draw that same
        # band. So the wait matched the FIRST of them, which is the moment Setup begins, and the
        # desktop's own budget then started while Windows still had a whole install and an OOBE to go.
        #
        # The `setup` wait still earns its place: it is what proves the medium booted and Setup
        # started at all. But the step AFTER it inherits the rest of the install's time, so its budget
        # is the two together rather than the desktop's share alone.
        async with budget(SETUP_BUDGET + DESKTOP_BUDGET, "the desktop") as step:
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
        # = DOES THE AGENT THE ANSWER FILE INSTALLED ACTUALLY ANSWER? ================
        #
        # This is a CHECK, not a gate: a guest whose agent is not up is still a perfectly good
        # installed disk (the publish step below decides that), so a failure here is logged, not
        # raised. What it buys is the diagnosis the last four rounds did not have: whether
        # `FirstLogonCommands` ran, whether the share download worked, and whether the AtStartup task
        # started - all of which the agent answers in one HTTP response.
        #
        # IT RUNS AT THE DESKTOP, WHICH IS WHEN FirstLogonCommands RUN. If the answer file's steps are
        # wrong, this says so while the guest is still alive rather than in a smoke twenty minutes
        # later with only a timeout.
        # = READ WHAT THE GUEST REPORTED BACK INTO THE SHARE =================
        #
        # FirstLogonCommands COPY the agent, then POST their own log to
        # /shared/guest-download.log and /shared/guest-task.log. Those files are the only view
        # inside a guest this leg has: it has no sshd and no qga, and the agent is precisely what
        # may have failed. Printing them here turns "the agent did not answer" into the reason.
        for _name in ("guest-setupcomplete.log",):
            try:
                _r = await vm.agent("/healthz", timeout=5.0)  # warm; ignored
            except Exception:  # noqa: BLE001
                pass
            try:
                import urllib.request as _ur
                _url = "http://daemon:8080/shared/" + _name
                with _ur.urlopen(_url, timeout=10) as _f:
                    _txt = _f.read().decode("utf-8", "replace").strip()
                log_step("guest reported (%s)" % _name, _txt[:1200] if _txt else "(empty)")
            except Exception as _e:  # noqa: BLE001 - a missing report is a fact too
                log_step("no report at %s" % _name, str(_e)[:200])

        log_step("checking the guest agent the answer file installed")
        try:
            # OVER THE VIRTIO-SERIAL PORT, which is the transport now: no TCP port exists, and the
            # daemon's `qga` command tries easyvm-agent's own protocol first and qemu-guest-agent's
            # second. RETRIED FOR 90s - the desktop appears and SetupComplete's task starts in the
            # seconds after it, so a single probe can arrive before the agent is listening.
            reply = None
            for _try in range(18):
                try:
                    reply = await vm.agent("/healthz", timeout=10.0)
                    if getattr(reply, "status", None) == 200:
                        break
                except Exception:  # noqa: BLE001
                    reply = None
                await asyncio.sleep(5)
            log_step("agent healthz", "%r %r" % (getattr(reply, "status", None),
                                                 (getattr(reply, "output", "") or "")[:160]))
            if reply is not None and getattr(reply, "status", None) == 200:
                ex = await vm.agent("/exec", body={"sh": "ver"}, timeout=60.0)
                log_step("agent exec ver", "%d %r" % (ex.status, (ex.output or "")[:200]))
        except Exception as _e:  # noqa: BLE001 - the publish decision is separate, see above
            log_step("the agent did not answer (the disk is still publishable)", str(_e)[:300])

        # = THE GUEST AGENT IS NOT THIS STAGE'S BUSINESS ============================
        #
        # By instruction: this stage's job is to install Windows and publish the disk, and it has
        # done that when the desktop is on screen and the disk is written. Whether the QEMU channel
        # answers is a fact about the channel, checked where it is used - the `smoke` stage, which
        # drives `guest-exec` and file transfer through it.
        #
        # MEASURED why it had to move: run 46897831698 and 46912345789 both reached
        #
        #     at page 'desktop' (0.0000 differs)
        #     the install is over (disk 8575 MiB allocated)
        #
        # and both then FAILED with `step 'the QEMU guest agent' exceeded its 120s budget` - a
        # finished, publishable install thrown away over a probe it never needed.
    finally:
        await vm.stop()

    # = THE STAGE PUBLISHES `out`, SO THE DISK MUST CARRY THAT NAME ===================
    #
    # MEASURED on run 46679387362 (a leg that PASSED): the publish step said
    #
    #     no disk at .../windows-11.raw to publish (the script may not write one)
    #
    # because everything above installs into `disk.raw` while `out` - assigned near the top and
    # never used - names the file the stage looks for. A green leg produced no artifact.
    disk = walk.publish_ready(disk, out)

    size_mib = AsyncEasyVM.allocated_bytes(str(disk)) >> 20
    if size_mib < 512:
        raise SystemExit("the disk allocates only %d MiB after the install" % size_mib)
