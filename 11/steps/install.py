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

ANSWER_MAX_RETURNS = 6       # one per boot plus room; see `answer_the_firmware`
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
    """THE INSTALLER'S OWN DISK AND MEDIA - what the install leg boots and hands to Setup.

    THREE CDs: the Windows medium, the ANSWER CD (which is what makes Setup ask nothing), and the
    virtio-win drivers CD.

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
    img = Image.open(io.BytesIO(frame.png))
    a = np.asarray(img.convert("L"), dtype=np.uint8)
    rgb = np.asarray(img.convert("RGB"), dtype=np.int16)

    # = WINDOWS 11 HAS TWO PROGRESS PAGES, AND THE DARK TEST ONLY KNEW ONE ==========
    #
    # MEASURED on run 46863471248 (the first leg on a correctly rebuilt medium): the guest drew
    #
    #     Installing Windows 11
    #     Your PC will restart several times. This might take a while.
    #     35% complete
    #
    # on a BLUE full-screen page - L mean 71.56, RGB (0.8, 90.5, 157.3) - and sat on it for the whole
    # 2400 s budget while this test asked for `0.3 <= mean <= 2.0`. It never matched, the leg timed
    # out, and the log said only `not the progress page yet`.
    #
    # The DARK page the measurement above documents is real too - run 32c5b98's recording is 419
    # frames of it at mean 0.67 - so both exist and both must be accepted.
    #
    # THE BLUE PAGE IS IDENTIFIED BY ITS COLOUR, NOT ITS BRIGHTNESS. MEASURED over every page this
    # family draws:
    #
    #     Installing Windows 11 (blue)   L 71.56   B-R 156.5
    #     Please wait (light blue)       L 60.93   B-R  47.6
    #     TianoCore splash               L  1.67   B-R   0.0
    #     desktop                       L 139.40   B-R   ~0
    #
    # so `B - R >= 100` separates the progress page from every other page including the one that is
    # merely blue-ish. The dark test stays for the dark page.
    is_blue_progress = (float(rgb[:, :, 2].mean() - rgb[:, :, 0].mean()) >= 100.0
                        and 40.0 <= float(a.mean()) <= 110.0)
    if is_blue_progress:
        return True
    if not (INSTALLING_MEAN_MIN <= float(a.mean()) <= INSTALLING_MEAN_MAX):
        return False
    rows = np.where((a > 90).any(axis=1))[0]
    return bool(len(rows)) and int(rows.max()) >= INSTALLING_INK_BOTTOM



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
            if frame.png != last:
                step.note("the firmware is showing its key prompt - nothing is pressed, the medium "
                          "no longer needs an answer")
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
                step.note("the boot-device menu is up - nothing is pressed here either, and that IS "
                          "a change from the runs that answered it")
                last = frame.png
        else:
            last = None               # left the prompt, so the next one is a new appearance
        await asyncio.sleep(2 * SETTLE_SCALE)
    if pressed >= ANSWER_MAX_RETURNS:
        step.note("that is the cap of %d Returns - leaving the keyboard alone now"
                  % ANSWER_MAX_RETURNS)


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

    out = work / os.environ.get("out", "windows-11.raw")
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
                    # = THE SCORE AND THE WORDS, AS EVERY OTHER WAIT DOES ==========
                    #
                    # MEASURED on run 46863471248 (windows-11 on the first good rebuilt medium):
                    # this loop printed only `not the progress page yet` for twenty-six minutes,
                    # and a line that names no screen cannot say whether the install is running, the
                    # firmware is waiting, or the guest has stopped drawing.
                    #
                    # The progress test here is a brightness band plus ink at the bottom, which is
                    # what a DARK `Installing N%` page needs - but it is a picture test, and a picture
                    # test that fails says nothing about what it saw instead. The words do.
                    _txt = (await asyncio.to_thread(frame.read_text)).strip().replace("\n", " ")[:70]
                    step.note("not the progress page yet | screen said %r" % _txt)
                    await step.sleep(5)
            finally:
                answering.cancel()

        # = 3 - THE PAGE SEQUENCE, ONE WAIT EACH. Every page below is a picture over its own
        # rectangle and is waited for exactly ONCE; a wait that runs out ends the leg.
        pages = ("login", "desktop")
        for n, page in enumerate(pages, 3):
            log_step("%d - %s" % (n, page))
            # = THE WAIT FOR `login` COVERS THE WHOLE INSTALL, BECAUSE IT STARTS AT 0% =====
            #
            # MEASURED on run 46863471248 (the first leg that could SEE the blue page): the progress
            # page matched 89 s after boot, while `Installing Windows 11` still read a single-digit
            # percentage, and the guest needed the full install plus an OOBE after that. `OOBE_BUDGET`
            # alone is 30 minutes and the leg timed out at
            #
            #     ::error::step 'the login page' exceeded its 1800s budget
            #     (last seen: waiting for 'login' (0.2964 differs))
            #
            # with the screen still saying `Installing Windows 11 - 27% complete`.
            #
            # The successful recording on the OLD medium looked like an 8-minute wait only because the
            # firmware's `Press any key` had already spent fifteen minutes in front of it; the install
            # was most of the way through by the time the page was even looked for. Removing that
            # prompt moved all of that time into this wait.
            page_budget = {
                "login": INSTALL_BUDGET + OOBE_BUDGET,
                "desktop": DESKTOP_BUDGET,
            }.get(page, PAGE_BUDGET)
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
