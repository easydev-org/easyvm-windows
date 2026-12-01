#!/usr/bin/env python3
"""windows 11 — the install, driven by what each page actually is.

= EVERY PAGE OF THIS LEG, READ OFF ITS OWN CI RECORDING ================================

MEASURED frame by frame from run 45964063505 (1425 frames at 1920x1080). The install is NOT four
pages: it is nine, and four of them cannot be told apart by a whole-frame picture at all.

    t=4   .. ~740   `Press any key to boot from CD or DVD`      firmware's console line
                    x 314..920, y 45..71 - NOT the top of the screen
                    IT STAYS UNTIL SOMETHING IS PRESSED. MEASURED: at t=658 the same line is
                    still there with one more dot, and Setup has not begun. This is what the
                    walk's three Returns are for, and why they are needed at all.

    t=~690 .. 1140  `Installing N%` / `Please keep your computer on.`
                    / `Your computer may restart a few times.`
                    THE PERCENTAGE CHANGES, so a whole-frame comparison against this page is
                    always "different" (t=700 vs t=1100 differs by 0.0049 on the frame, and the
                    bottom line by 0.0881 because the text shifts by a pixel). What is STABLE is
                    that the screen is almost entirely black: MEAN BRIGHTNESS 0.6..0.8.

    t=1004 .. 1033  `netsh.exe` - sysprep's own console window, and it is answered by closing it.
    t=1037 .. 1139  `Getting things ready for you.`
    t=1147 .. 1160  the account tile (`login`)
    t=1167 .. 1322  The OOBE proper: `This might take a few minutes.` then `Please keep your PC on
                    and plugged in.` then `Good things coming your way.`
                    THE THREE DIFFER BY 0.003 - UNDER the 0.01 threshold - because each is the same
                    blue field with one line of white text. Their words separate them; their
                    pictures do not.
    t=1328 .. end   the desktop

= THEREFORE THE DECISION IS MADE BY WHAT EACH PAGE IS ==================================

    a picture        login, netsh, desktop            (>= 0.021 from every other page)
    mean brightness  `Installing N%`                  (0.6..0.8, a whole order below the rest)
    words            the OOBE's three stages          (0.003 apart as pictures)
    a fixed strip    `Press any key`                  (small white text at y 45..71)

That is the same rule the Linux legs follow - a page is a picture WHERE A PICTURE CAN ANSWER, and
anything else only where it cannot - with the two cases a Windows guest adds: a changing number and
a firmware console line.

= AND A WAIT THAT RUNS OUT IS A STOP ==================================================

`budget()` raises `StepTimeout`, and no handler here swallows one: the runner then encodes the mp4
and stops the machine. A leg that walked past a page it never reached would report a failure it
cannot explain - which is exactly what the walk this replaces does with its bounded retry loops.
"""

from __future__ import annotations

import asyncio
import os
import pathlib
import statistics

from easyvm.asyncvm import AsyncEasyVM, StepTimeout, budget
from easyvm import SSH
from easyvm.progress import step as log_step

STEPS = pathlib.Path(__file__).resolve().parent

import sys as _sys
_sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from lib import walk  # noqa: E402

# = THE BUDGETS =========================================================================

BOOT_BUDGET = 30 * 60        # firmware, WinPE, and the image being applied
OOBE_BUDGET = 45 * 60        # `Press any key` through to the account tile
DESKTOP_BUDGET = 20 * 60     # the account tile through to the desktop
PAGE_BUDGET = 90
DISK_GB = 25

SETTLE_SCALE = float(os.environ.get("EASYVM_SETTLE_SCALE", "1") or 1)

# = THE FOUR KINDS OF DECISION, EACH WITH ITS OWN MEASUREMENT ===========================

# 1. THE FIRMWARE'S OWN LINE. `Press any key to boot from CD or DVD.` - MEASURED at t=4: the text
#    occupies x 314..920, y 45..71, and nothing else on the frame is drawn. Compared as a picture
#    over exactly that strip.
PRESS_ANY_KEY_STRIP = (300, 38, 940, 78)

# 2. `Installing N%`. The PERCENTAGE IS IN THE PICTURE, so it cannot be compared as one - but the
#    screen is almost entirely black while it is up. MEASURED on four frames across the page
#    (t=700, 900, 1100): whole-frame mean brightness 0.6, 0.7, 0.7, and the OOBE that follows it is
#    14.9, 18.8, 17.0 - a whole order apart. The band below is the middle of that gap.
INSTALLING_MEAN_MAX = 4.0

# 3. THE OOBE'S THREE STAGES, AS WORDS. MEASURED with pytesseract off the recording at t=1180,
#    1250, 1300. They are the only page decision in this file made of words, because their PICTURES
#    differ by 0.003 - under the 0.01 threshold - and no rectangle separates them.
OOBE_STAGES = (
    ("copying", ["this", "might", "take", "a", "few", "minutes"]),
    ("finishing", ["please", "keep", "your", "pc", "on"]),
    ("wrappingup", ["good", "things", "coming", "your", "way"]),
)

# 4. THE PICTURES. `desktop` stops above the taskbar, whose pinned icons and clock differ per run.
DESKTOP_RECT = (0, 0, 1920, 1000)
PAGE_RECT = (0, 0, 1920, 1080)
PAGE_THRESHOLD = 0.01
PIXEL_THRESHOLD = 0.15

# THE OOBE RECT IS THE FULL FRAME: the three stages are distinguished by words, so the picture test
# is only ever used to say "the OOBE is on screen, not the desktop".
OOBE_MEAN_MIN = 8.0


def install_args(disk: str, iso: str, answer: str, virtio: str) -> list[str]:
    """THE INSTALLER'S OWN DISK AND MEDIA, copied from `install.walk`'s `boot` step.

    THREE CDs: the Windows medium, the ANSWER CD (which is what makes Setup ask nothing), and the
    virtio-win drivers CD.

    `-m 12288` IS NOT COPIED CASUALLY. MEASURED on run 45207826684: this walk's SECOND boot omitted
    it, qemu's default is 128 MiB, and Windows could not build its boot ramdisk - `Error code:
    0xc0000017`. One number for both boots for that reason.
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
        "-device", "ide-cd,drive=media0,bootindex=0",
        "-drive", "file=%s,media=cdrom,readonly=on,if=none,id=media1" % answer,
        "-device", "usb-storage,bus=xhci.0,drive=media1,bootindex=2",
        "-drive", "file=%s,if=none,format=raw,id=target" % disk,
        "-device", "virtio-blk-pci,drive=target,bootindex=1",
        "-drive", "file=%s,media=cdrom,readonly=on,if=none,id=media2" % virtio,
        "-device", "usb-storage,bus=xhci.0,drive=media2,bootindex=3",
        "-audiodev", "none,id=snd0",
        "-device", "ich9-intel-hda",
        "-device", "hda-duplex,audiodev=snd0",
        "-netdev", "tap,id=net0,ifname=qemutap0,script=no,downscript=no",
        "-device", "virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450",
    ]


# = THE FOUR PREDICATES =================================================================


def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE - one comparison, one picture."""
    rect = DESKTOP_RECT if name == "desktop" else PAGE_RECT
    return frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                              rect, threshold=PIXEL_THRESHOLD)


def mean_brightness(frame) -> float:
    """The whole frame's average level, 0..255.

    MEASURED: `Installing N%` is 0.6..0.8 (a black screen with a spinner and two lines of text) and
    the OOBE that follows it is 15..19 (a blue field). A picture test cannot be used on the first
    because its percentage changes every second; its BRIGHTNESS does not.
    """
    import io
    import numpy as np
    from PIL import Image
    a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=np.uint8)
    return float(a.mean())


def any_key_showing(frame) -> bool:
    """True while the firmware's `Press any key to boot from CD or DVD` line is on screen.

    MEASURED off the recording: the line is at x 314..920, y 45..71, on an otherwise black frame,
    and it is STILL THERE at t=658 with one more dot - Setup does not start until a key is pressed.
    """
    import io
    import numpy as np
    from PIL import Image
    a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=np.uint8)
    x1, y1, x2, y2 = PRESS_ANY_KEY_STRIP
    strip = a[y1:y2, x1:x2]
    if strip.size == 0:
        return False
    # = THE WHOLE FRAME MUST BE BLACK TOO, OR THE STRIP IS JUST PART OF A DARKER PAGE ======
    #
    # MEASURED: the strip test alone answered True on the `netsh.exe` frame (mean 7.33) and on the
    # DESKTOP (mean 134) - both have something drawn at those rows, and neither is the prompt. The
    # firmware's prompt is drawn on a frame that is otherwise COMPLETELY black: MEASURED mean 0.34
    # at t=4, and every other page that reaches this rectangle is >= 0.6.
    if float(a.mean()) > 1.0:
        return False
    # the strip is black except for the words; any real ink in it is the prompt
    return bool((strip > 90).mean() > 0.004)


async def wait_any_key(step, vm: AsyncEasyVM) -> None:
    """WAIT FOR THE FIRMWARE'S PROMPT, THEN PRESS A KEY ONCE - and only then does Setup begin.

    THIS IS THE ONE PAGE THAT MUST BE ANSWERED FOR ANYTHING ELSE TO HAPPEN. MEASURED: without it the
    screen stays on `Press any key to boot from CD or DVD.` for the whole recording.
    """
    while True:
        frame = await vm.screenshot()
        if await asyncio.to_thread(any_key_showing, frame):
            step.note("the firmware is asking for a key - pressing Return")
            await vm.key("ret")
            await asyncio.sleep(3 * SETTLE_SCALE)
            return
        step.note("waiting for the firmware's `Press any key` line")
        await step.sleep(3)


async def wait_installing(step, vm: AsyncEasyVM) -> None:
    """WAIT UNTIL THE SCREEN IS THE INSTALL'S OWN BLACK PROGRESS PAGE, by its brightness."""
    while True:
        frame = await vm.screenshot()
        if frame.width != 1920:
            step.note("waiting for 1920x1080 (this frame is %dx%d)" % (frame.width, frame.height))
            await step.sleep(3)
            continue
        b = await asyncio.to_thread(mean_brightness, frame)
        if b <= INSTALLING_MEAN_MAX:
            step.note("the install's progress page is up (mean %.2f)" % b)
            return
        step.note("not the progress page yet (mean %.2f > %.1f)" % (b, INSTALLING_MEAN_MAX))
        await step.sleep(10)


async def wait_oobe(step, vm: AsyncEasyVM, work: pathlib.Path) -> None:
    """WAIT THROUGH THE OOBE, printing which of its three stages the words say it is on.

    The three share a background - 0.003 apart as pictures - so their WORDS are what names them.
    The wait itself ends when the DESKTOP picture appears, which is the caller's next wait.

    A STAGE ALREADY SEEN IS NOT RE-REPORTED, and the log carries the brightness so a screen that
    has gone black again is visible rather than silent.
    """
    seen = set()
    while True:
        frame = await vm.screenshot()
        b = await asyncio.to_thread(mean_brightness, frame)
        text = (await asyncio.to_thread(frame.read_text)).lower()
        newly = [n for n, words in OOBE_STAGES
                 if n not in seen and all(w in text for w in words)]
        for n in newly:
            seen.add(n)
            step.note("OOBE stage %r (mean %.1f)" % (n, b))
        if not newly:
            step.note("OOBE: mean %.1f, stages seen so far: %s"
                      % (b, ", ".join(sorted(seen)) or "none"))
        await step.sleep(10)


# = THE WALK ============================================================================


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    iso = work / "windows.iso"
    answer = work / "answer.iso"
    virtio = work / "virtio-win.iso"
    for p in (iso, answer, virtio):
        if not p.exists():
            raise SystemExit("no %s at %s - the pull step must run first" % (p.name, p))

    # A SPARSE RAW DISK. `truncate` claims the size and occupies nothing.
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
        # 1 - THE FIRMWARE'S PROMPT. Nothing begins until this is answered, and it is answered by a
        #     measurement rather than by a fixed number of presses: MEASURED, the line is still on
        #     screen at t=658, so "press three times at t=60" can miss it.
        log_step("1 - the firmware asks for a key to boot from the DVD")
        async with budget(OOBE_BUDGET, "the firmware's boot prompt") as step:
            await wait_any_key(step, vm)

        # 2 - THE INSTALL'S OWN PROGRESS PAGE. Its percentage changes every second, so it is
        #     recognised by being black rather than by being a picture.
        log_step("2 - the image is applied (`Installing N%%`)")
        async with budget(BOOT_BUDGET, "the install's progress page") as step:
            await wait_installing(step, vm)

        # 3 - THE OOBE, logged stage by stage while the account tile is waited for.
        log_step("3 - the OOBE")
        async with budget(OOBE_BUDGET, "the account tile") as step:
            oobe = asyncio.create_task(wait_oobe(step, vm, work))
            try:
                await walk.wait_for_page(step, vm, "login", lambda f: diff_from(f, "login"), work)
            finally:
                oobe.cancel()

        # 4 - THE DESKTOP. The account tile is a picture; nothing is typed, because the answer file
        #     already made `vmuser`.
        log_step("4 - the desktop")
        async with budget(DESKTOP_BUDGET, "the desktop") as step:
            await walk.wait_for_page(step, vm, "desktop", lambda f: diff_from(f, "desktop"), work)

        # 5 - A DESKTOP PICTURE ON AN UNWRITTEN DISK IS NOT AN INSTALL. The same floor the publish
        #     step enforces, checked here so a leg that passes cannot then fail there.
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
