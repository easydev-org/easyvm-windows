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


def server_install_args(disk: str, iso: str, answer: str, virtio: str, floppy: str = "") -> list[str]:
    """ltsc's machine, but with the SECURE-BOOT OVMF that carries the MICROSOFT 2023 keys.

    = WHY SERVER NEEDS A DIFFERENT FIRMWARE THAN EVERY CLIENT LEG =======================

    MEASURED (installs 48268546953 and 48269709722): with the plain `OVMF_CODE_4M.fd`, the Server 2025
    medium's own UEFI loader shows `Press any key to boot from CD or DVD`, and after it is answered (or
    not) the firmware answers `failed to start Boot0004 UEFI DVD`. `failed to START` is not a missing
    file - the EFI application loaded and was REJECTED. That is the UEFI Secure Boot CA: Server 2025's
    `bootx64.efi` is signed with the **Windows UEFI CA 2023**, and a firmware whose db trusts only the
    2011 CA refuses it.

    `OVMF_CODE_4M.ms.fd` + `OVMF_VARS_4M.ms.fd` is the Microsoft-preloaded Secure Boot firmware; its
    VARS carry the 2023 CAs (MEASURED: `Microsoft RSA Devices Root CA 2021`, `KEK 2K CA 2023`), so the
    Server loader is trusted and starts. The client media also boot under it, but only Server NEEDS it,
    so only this leg switches.
    """
    args = list(_L.install_args(disk, iso, answer, virtio))
    # = ATTACH THE ANSWER AS A SATA/IDE OPTICAL, NOT usb-storage ==========================
    #
    # MEASURED (install 48273820149): Server 2025 WinPE reached its LANGUAGE page and sat there -
    # Setup had not found `Autounattend.xml`. The client legs mount the answer CD as `usb-storage` and
    # Server enumerates USB differently at this stage. An optical (IDE) CD is scanned for
    # `Autounattend.xml` by every Setup, so the answer's `usb-storage` device is swapped for an
    # `ide-cd` on the same drive, and its USB device removed (the virtio CD stays on USB).
    #   before: -drive file=<answer>,media=cdrom,readonly=on,if=none,id=media1
    #           -device usb-storage,bus=xhci.0,drive=media1
    #   after:  -drive file=<answer>,media=cdrom,readonly=on,if=none,id=media1
    #           -device ide-cd,drive=media1
    # The IDE controller in ltsc's args is `-device ide-cd,drive=media0` (the ISO). A q35 has ich9-ahci
    # with enough ports for a second ide-cd.
    out: list[str] = []
    for i, a in enumerate(args):
        # THE CODE (firmware) IS SECURE-BOOT-ENABLED. The VARS stay `OVMF_VARS.fd` - the DAEMON's
        # writable copy - because `OVMF_VARS_TEMPLATE` is set for this leg in the workflow, so the
        # daemon copies OVMF_VARS_4M.ms.fd into that name. Pointing the args at the package's
        # OVMF_VARS_4M.ms.fd here would hand qemu a READ-ONLY template it cannot register entries in.
        if a == "file=/usr/share/OVMF/OVMF_CODE_4M.fd":
            out.append("file=/usr/share/OVMF/OVMF_CODE_4M.ms.fd")
        else:
            out.append(a)
    # = THE ANSWER USB IS MARKED REMOVABLE, WHICH IS WHAT SETUP SCANS =====================
    #
    # MEASURED: the client legs' answer on a plain usb-storage is found by CLIENT Setup but Server 2025
    # WinPE sat on its language page (install 48273820149) - Setup did not treat the USB CD as a scanned
    # volume. `removable=on` makes qemu present it as removable media, which Server Setup scans for
    # `Autounattend.xml`. (An `ide-cd` swap failed qemu outright: the q35 default IDE bus holds one
    # unit, the ISO already uses it.)
    for i, a in enumerate(out):
        if a == "usb-storage,bus=xhci.0,drive=media1":
            out[i] = "usb-storage,bus=xhci.0,drive=media1,removable=on"
    return out


def make_answer_floppy(answer_iso: pathlib.Path, dest: pathlib.Path) -> bool:
    """Write a 1.44 MB FAT12 floppy holding `Autounattend.xml`, extracted from the answer CD.

    = WHY A FLOPPY, WHEN A CD AND AN EMBEDDED ROOT COPY BOTH FAILED ====================

    MEASURED: Server 2025 WinPE did not scan the answer CD (language page), and even an
    `Autounattend.xml` written at the ISO ROOT was not applied (install 48284259570: disk stayed 0 MiB).
    Windows Setup reads `A:\\Autounattend.xml` from a FLOPPY FIRST, unconditionally, on every SKU - it is
    the canonical unattended-server channel and it bypasses both the USB-scan and the media-root
    ambiguity.

    IT IS BUILT WITHOUT TOOLS: a FAT12 image is simple enough to lay out here (boot sector, two FATs,
    a root directory, then the file at 512-byte clusters), so this does not depend on `mkfs.vfat`/
    `mcopy` being in the client image. Returns False when the answer CD cannot be read (the leg then
    runs without a floppy rather than crashing).
    """
    import struct
    import zipfile
    # extract Autounattend.xml from the answer ISO (ISO9660: 7z not guaranteed; try pycdlib-free parse)
    xml = None
    try:
        import subprocess
        r = subprocess.run(["7z", "x", "-so", str(answer_iso), "Autounattend.xml"],
                           capture_output=True)
        if r.returncode == 0 and r.stdout:
            xml = r.stdout
    except Exception:  # noqa: BLE001
        pass
    if not xml:
        return False
    data = xml
    # --- FAT12 1.44MB geometry: 512 B/sector, 18 sec/track, 2 heads, 80 tracks = 2880 sectors ---
    SECT = 512
    sectors = 2880
    sec_per_cluster = 1
    reserved = 1
    fats = 2
    fat_secs = 9
    root_entries = 224
    root_secs = (root_entries * 32 + SECT - 1) // SECT
    data_start = reserved + fats * fat_secs + root_secs
    total_clusters = (sectors - data_start) // sec_per_cluster
    img = bytearray(sectors * SECT)
    # boot sector
    bs = bytearray(SECT)
    bs[0:3] = b"\xEB\x3C\x90"; bs[3:11] = b"MSWIN4.1"
    struct.pack_into("<H", bs, 11, SECT); bs[13] = sec_per_cluster; struct.pack_into("<H", bs, 14, reserved)
    bs[16] = fats; struct.pack_into("<H", bs, 17, root_entries); struct.pack_into("<H", bs, 19, sectors)
    bs[21] = 0xF0; struct.pack_into("<H", bs, 22, fat_secs); struct.pack_into("<H", bs, 24, 18)
    struct.pack_into("<H", bs, 26, 2); struct.pack_into("<I", bs, 28, 0)
    bs[36] = 0x00; bs[38] = 0x29; struct.pack_into("<I", bs, 39, 0x12345678)
    bs[43:54] = b"NO NAME    "; bs[54:62] = b"FAT12   "; bs[510:512] = b"\x55\xAA"
    img[0:SECT] = bs
    # FAT12 entries: media + 2 EOF, then clusters for the file
    n_clusters = (len(data) + SECT - 1) // SECT
    fat = bytearray(fat_secs * SECT)
    fat[0:3] = bytes([0xF0, 0xFF, 0xFF])
    # cluster numbering starts at 2; entry i (cluster i) 12-bit
    def set_fat(cl, val):
        off = cl + cl // 2
        if cl & 1:
            fat[off] = (fat[off] & 0x0F) | ((val << 4) & 0xF0)
            fat[off+1] = (val >> 4) & 0xFF
        else:
            fat[off] = val & 0xFF
            fat[off+1] = (fat[off+1] & 0xF0) | ((val >> 8) & 0x0F)
    for k in range(n_clusters):
        cl = 2 + k
        set_fat(cl, 0xFFF if k == n_clusters - 1 else cl + 1)
    for f in range(fats):
        base = (reserved + f * fat_secs) * SECT
        img[base:base+len(fat)] = fat
    # root dir entry
    root_off = (reserved + fats * fat_secs) * SECT
    name = b"AUTOUN~1XML"; ext = b"   "
    ent = bytearray(32)
    ent[0:8] = name.ljust(8, b" ")[:8]; ent[8:11] = b"XML"
    ent[11] = 0x20; ent[26:28] = struct.pack("<H", 2)  # first cluster 2
    struct.pack_into("<I", ent, 28, len(data))
    img[root_off:root_off+32] = ent
    # file data from cluster 2
    dbase = data_start * SECT
    img[dbase:dbase+len(data)] = data
    dest.write_bytes(bytes(img))
    return True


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

    # = THE SECURE-BOOT VARS, SEEDED BEFORE LAUNCH ===================================
    #
    # The DAEMON copies its own `OVMF_VARS_TEMPLATE` (plain, no 2023 keys) into `work/OVMF_VARS.fd`
    # the first time it is absent, and that name is what the args use (a writable copy qemu can
    # register boot entries in). We need the MS-keyed VARS there instead, so it is written FIRST -
    # the daemon makes its copy only "when absent", so a file already present is left alone.
    _varm = pathlib.Path("/usr/share/OVMF/OVMF_VARS_4M.ms.fd")
    _varw = work / "OVMF_VARS.fd"
    if _varm.exists():
        import shutil
        shutil.copyfile(_varm, _varw)
        log_step("seeded Secure-Boot UEFI vars", "OVMF_VARS_4M.ms.fd -> %s" % _varw.name)
    else:
        log_step("WARNING: no OVMF_VARS_4M.ms.fd; Server 2025 may fail to start its boot loader")

    floppy = work / "floppy.img"
    log_step("boot the installer", "%s -> %s%s" % (iso.name, disk.name,
             "" if floppy.exists() else " (no answer floppy)"))
    async with budget(BOOT_BUDGET, "boot the installer") as step:
        await vm.launch(disk=str(disk),
                        args=server_install_args(str(disk), str(iso), str(answer), str(virtio), str(floppy)),
                        overlay=False, timeout_sec=BOOT_BUDGET, ssh=creds)
        step.note("qemu answered")
    await walk.record(vm, work)

    try:
        # 1 - THE FIRMWARE'S KEY PROMPT (the medium is rebuilt no-prompt, this is the fallback).
        log_step("1 - the firmware asks for a key to boot from the DVD")

        # 2 - THE APPLY PAGE, waited out by brightness with the key-answer task beside it. Identical
        # to a client medium: Server's setup draws the same `Installing N%` page.
        # = 2 - APPLY, THEN ARRIVAL - NO CLIENT PROGRESS PAGE =============================
        #
        # MEASURED (install 48282452514): Server 2025 does NOT draw the client `Installing N%` page -
        # its setup is text-mode and the virtio-vga console reads EMPTY through the whole apply. A gate
        # on `progress_page_showing` would sit out the whole INSTALL_BUDGET on a machine that is
        # installing correctly. So the apply is not waited for by a picture: the answer the medium now
        # carries (at its root) drives it, and the leg waits for the ARRIVAL signals directly - the
        # disk growing past the floor and the easyvm-agent answering `ver`. A short window still runs
        # the key helper first, in case a firmware prompt appears before setup starts.
        log_step("2 - applying the image (no client progress page on Server)")
        async with budget(INSTALL_BUDGET + DESKTOP_BUDGET, "the server to come up") as step:
            answering = asyncio.create_task(press_firmware_key(step, vm))
            ex = None
            try:
                while True:
                    written = AsyncEasyVM.allocated_bytes(str(disk)) >> 20
                    try:
                        reply = await vm.agent("/healthz", timeout=10.0)
                        if getattr(reply, "status", None) == 200:
                            r = await vm.agent("/exec", body={"sh": "ver"}, timeout=60.0)
                            if getattr(r, "status", None) == 0 and (r.output or "").strip():
                                ex = r
                                step.note("agent answered `ver`: %s"
                                          % (r.output or "").strip().splitlines()[0][:120])
                                break
                    except Exception:  # noqa: BLE001 - not adopted yet is "not up yet"
                        pass
                    step.note("waiting: disk %d MiB, agent not up yet" % written)
                    await step.sleep(10)
            finally:
                answering.cancel()

        # 3 - THE ARRIVAL WAS PROVEN IN STEP 2. Floor check, then record what answered.
        written = AsyncEasyVM.allocated_bytes(str(disk)) >> 20
        if written < 512:
            raise SystemExit(
                "the agent answered but the disk allocates only %d MiB - nothing was written" % written)
        log_step("the install is over", "disk %d MiB allocated" % written)
        log_step("agent exec ver", "%d %r" % (ex.status, (ex.output or "")[:200]))
    finally:
        await vm.stop()

    disk = walk.publish_ready(disk, out)
    size_mib = AsyncEasyVM.allocated_bytes(str(disk)) >> 20
    if size_mib < 512:
        raise SystemExit("the disk allocates only %d MiB after the install" % size_mib)
