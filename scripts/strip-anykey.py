#!/usr/bin/env python3
"""Republish a Windows medium so it boots WITHOUT being asked for a key.

= THE PROBLEM, MEASURED ============================================================

`Press any key to boot from CD or DVD` waits a few seconds. A leg that misses the window does
not boot the DVD: the firmware falls through to

    Please select boot device:
    UEFI QEMU DVD-ROM QM00011

and stays there. MEASURED on this repository's own runs:

    windows-11 run 32c5b98       pressed the key in time   PASSED in 1653 s
    windows-11 run 46829465846   missed it                  2400 s on the boot-device menu, then
                                                            `failed to start Boot0002 ...: Time out`

SAME CODE, SAME ISO, SAME QEMU ARGUMENTS. All three windows legs depend on pressing a key inside
a window of a few seconds: 10 and ltsc pressed in time on their good runs, and ltsc needed TWO
presses eight minutes apart, i.e. it was on the edge as well.

= THE FIX IS THE MEDIUM'S OWN NO-PROMPT BOOT IMAGE =================================

Windows media carry TWO UEFI boot images:

    efi/microsoft/boot/efisys.bin            the one that asks for a key
    efi/microsoft/boot/efisys_noprompt.bin   the same loader, minus the wait

Choosing the second at ISO-build time removes the prompt, and therefore the race. Both files are
present on the medium, and this tool CHECKS that rather than assuming it.

= WHY 7z AND genisoimage, NOT xorriso ==============================================

THE MEDIUM'S FILE SYSTEM IS UDF. MEASURED by reading its volume descriptors: the ISO9660 tree holds
a single README that says

    This disc contains a "UDF" file system and requires an operating system that supports the
    ISO-13346 "UDF" file system specification.

and every real file - /efi, /sources, /boot - lives in the UDF layer. Two consequences:

  * `xorriso` cannot do this job: libisofs writes ISO9660/Joliet/RockRidge and NOT UDF, so a medium
    rebuilt with it is a disc whose UDF layer - i.e. Windows - has vanished.
  * `xorriso -find /efi/...` finds nothing, because it searches the ISO9660 tree, which is the
    README. The files are not missing; they are in the other file system.

7z reads UDF and genisoimage writes it (`-udf`). That pair is what the established
dockur/windows installer uses for this exact job.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile


EFISYS = "efi/microsoft/boot/efisys.bin"
EFISYS_NOPROMPT = "efi/microsoft/boot/efisys_noprompt.bin"
ETFSBOOT = "boot/etfsboot.com"


def run(cmd, cwd=None):
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    if r.returncode != 0:
        raise SystemExit("%s failed:\n%s\n%s" % (cmd[0], r.stdout[-3000:], r.stderr[-3000:]))
    return r.stdout


def have(tool):
    if not shutil.which(tool):
        raise SystemExit("%s is not installed; this needs 7z and genisoimage (and wimtools for a "
                         "WinPE medium, whose startnet.cmd lives inside boot.wim)" % tool)


def unpack(iso, dest):
    """Extract the whole medium, UDF layer included."""
    have("7z")
    print("  unpacking %s" % iso)
    run(["7z", "x", "-y", "-o" + dest, iso])


def check_files(root):
    """Find the boot images by their real paths under `root`, case-insensitively."""
    found = {}
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            for want in (EFISYS, EFISYS_NOPROMPT, ETFSBOOT):
                if rel.lower() == want.lower():
                    found[want] = rel
    missing = [w for w in (EFISYS, EFISYS_NOPROMPT, ETFSBOOT) if w not in found]
    if missing:
        # = A MEDIUM WITHOUT THESE IS NOT A WINDOWS INSTALLATION MEDIUM =================
        #
        # MEASURED: `iso-virtio-win` is published by the same `group: windows` matrix row as the three
        # installation ISOs, and it has no `efisys*` and no `etfsboot.com` - it is a driver disc.
        # Failing on it would break a publish that has nothing to do with this tool, so the absence of
        # these three files is reported as "nothing to do" and the caller republishes the medium
        # untouched. A WINDOWS medium that HAS them and still cannot be rebuilt returns non-zero, which
        # is the case that must be loud.
        print("  not an installation medium: missing %s - leaving it unchanged" % ", ".join(missing))
        return None
    return found


def boot_catalog(root):
    for cand in ("boot/boot.catalog", "boot.catalog"):
        if os.path.exists(os.path.join(root, cand)):
            return cand
    return "boot.catalog"


def rebuild(root, out, got):
    """genisoimage with `-udf`, taking the no-prompt image for EFI."""
    have("genisoimage")
    efi = got[EFISYS_NOPROMPT]
    etfs = got[ETFSBOOT]
    cat = boot_catalog(root)
    print("  UEFI boot image: %s (no prompt)" % efi)
    print("  BIOS boot image: %s" % etfs)
    if os.path.exists(out):
        os.remove(out)
    # = THE ARGUMENTS, AND WHY EACH IS HERE =========================================
    #
    # -udf                     the medium is UDF, and this keeps it UDF
    # -iso-level 3             lifts the 4 GiB per-file limit that install.wim exceeds
    # -allow-limited-size      the ISO9660 side cannot add up with files that big; this says so
    #                          instead of failing
    # -b/-c/-boot-info-table   the BIOS El Torito entry
    # -eltorito-alt-boot -e    a SECOND boot entry, which is UEFI
    cmd = [
        "genisoimage",
        "-quiet",
        "-udf",
        "-iso-level", "3",
        "-allow-limited-size",
        "-J", "-joliet-long", "-r",
        "-V", "CCCOMA_X64FRE_EN-US_DV9",
        "-b", etfs,
        "-no-emul-boot",
        "-boot-load-size", "8",
        "-boot-info-table",
        "-c", cat,
        "-eltorito-alt-boot",
        "-e", efi,
        # = THE UEFI ENTRY NEEDS `-boot-load-size 1`, WHICH IS NOT A SIZE ========
        #
        # MEASURED, comparing the vendor's medium with the first rebuild of it:
        #
        #     vendor    El Torito boot img : 2  UEFI  y  none  ...  1        536
        #                                                        ^ Ldsiz  ^ LBA
        #     rebuilt   El Torito boot img : 2  UEFI  y  none  ...  2880     1763
        #
        # 1 IS THE EL TORITO CONVENTION FOR "LOAD THE WHOLE IMAGE". It is not one 512-byte sector;
        # the image it names is the ~1.3 GB FAT volume that carries EFI/BOOT/BOOTX64.EFI. Letting
        # genisoimage choose gave 2880 - 1.44 MB - and a UEFI firmware handed that much of a boot
        # loader has nowhere near enough to start: MEASURED on run 46854047232, whose windows-11 leg
        # sat at `waiting for 1920x1080 (this frame is 640x480)` and then `not the progress page yet`
        # for its whole budget.
        #
        # The BIOS entry keeps `-boot-load-size 8`, which is what the vendor's medium also has: that
        # ONE is a real sector count, because `boot/etfsboot.com` is a small loader that reads the
        # rest itself.
        "-boot-load-size", "1",
        "-no-emul-boot",
        "-o", out,
    ]
    print("  rebuilding (a few minutes for a 7 GiB medium)")
    r = subprocess.run(cmd + [root], capture_output=True, text=True)
    # genisoimage prints this for a UDF hybrid medium; it is expected and is the ONLY one allowed.
    err = (r.stderr or "").strip()
    ok_warn = "Warning: creating filesystem that does not conform to ISO-9660."
    if r.returncode != 0 or (err and ok_warn not in err):
        raise SystemExit("genisoimage failed (%d):\n%s" % (r.returncode, err[-3000:]))


def verify(out):
    """The rebuilt medium must still carry BOTH boot entries."""
    print("  verifying %s" % out)
    txt = run(["xorriso", "-return_with", "FATAL", "32", "-indev", out,
               "-report_el_torito", "plain"])
    has_bios = " BIOS " in txt
    has_uefi = " UEFI " in txt
    print("    boot entries: BIOS=%s UEFI=%s" % (has_bios, has_uefi))
    if not (has_bios and has_uefi):
        raise SystemExit("the rebuilt medium lost a boot entry:\n%s" % txt[-2000:])
    # = AND THE UEFI ENTRY MUST SAY Ldsiz=1, BECAUSE 1 MEANS "THE WHOLE IMAGE" ====
    #
    # MEASURED on the first rebuild: the entry read 2880, i.e. 1.44 MB, and the leg that booted it
    # stayed at 640x480 for its whole budget. A rebuild that produced that again would be a medium
    # that cannot start on UEFI, so it is refused here rather than at a leg's first step.
    import re as _re
    uefi_row = None
    for line in txt.splitlines():
        if " UEFI " in line and "boot img" in line:
            uefi_row = line
            break
    if uefi_row is None:
        raise SystemExit("no UEFI row in the rebuilt medium's El Torito table")
    fields = uefi_row.split()
    ldsiz = fields[-2] if len(fields) >= 2 else "?"
    print("    UEFI load size: %s (1 means the whole image)" % ldsiz)
    if ldsiz != "1":
        raise SystemExit(
            "the rebuilt medium's UEFI entry says -boot-load-size %s; only 1 loads the whole "
            "1.3 GB EFI image, and anything else leaves the firmware with too little to boot:\n%s"
            % (ldsiz, uefi_row))
    size = os.path.getsize(out)
    print("    size: %d bytes" % size)
    if size < (100 << 20):
        raise SystemExit("the rebuilt medium is only %d bytes" % size)


# = THE AGENT'S BOOT-TIME INSTALLER, ON THE MEDIUM ===================================
#
# WIN\Setup\Scripts\SetupComplete.cmd IS THE CONTRACT: Setup copies `$OEM$\$$\` over `%WINDIR%`
# and runs `SetupComplete.cmd` from there once, as SYSTEM, after the image is applied - and a failure
# in it does NOT fail the install. That is exactly what an optional agent install needs.
#
# IT DOWNLOADS FROM THE HOST SHARE, NOT FROM THE CD: the binary is 5.3 MB and comes from the daemon's
# `http://172.30.0.1:8080/shared/` (written before the guest boots by `scripts/stage-agent.py`), so
# no secret and no large file is baked into a published medium. `certutil -urlcache -f` is the
# download because it needs no PowerShell profile and no window.
SETUP_COMPLETE = r"""@echo off
setlocal
set LOG=C:\Windows\Temp\easyvm-agent.log
echo === SetupComplete.cmd %DATE% %TIME% >> "%LOG%"

REM = THE HOST SHARE CARRIES THE AGENT AND THE DAEMON'S ADDRESS ==================
set BASE=http://172.30.0.1:8080/shared
set DEST=C:\ProgramData\easyvm
if not exist "%DEST%" mkdir "%DEST%"

certutil.exe -urlcache -f -split "%BASE%/easyvm-agent-windows-amd64.exe" "%DEST%\easyvm-agent.exe" >> "%LOG%" 2>&1
if exist "%DEST%\easyvm-agent.exe" (
  echo downloaded >> "%LOG%"
) else (
  echo download FAILED >> "%LOG%"
)

REM = FIREWALL OFF: this guest exists to be driven from the host, and the agent listens on a port
REM it must accept from 172.30.0.1.
netsh.exe advfirewall set allprofiles state off >> "%LOG%" 2>&1

REM = AN AtStartup SYSTEM TASK, NOT A SERVICE: easyvm-agent has no Windows service-control handler,
REM so `sc create` answers 1053. schtasks runs it in session 0 on every boot with no login.
schtasks.exe /create /tn EasyVMAgent /sc onstart /ru SYSTEM /rl HIGHEST /tr "%DEST%\easyvm-agent.exe -port 47590" /f >> "%LOG%" 2>&1
schtasks.exe /run /tn EasyVMAgent >> "%LOG%" 2>&1
echo === done %DATE% %TIME% >> "%LOG%"

REM = AND REPORT BACK, because a guest with no agent cannot be asked why ==========
powershell.exe -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing -Method Post -Uri '%BASE%/guest-setupcomplete.log' -InFile '%LOG%' -TimeoutSec 20 | Out-Null } catch { }"
endlocal
"""


def install_setup_complete(root):
    """Write `sources/$OEM$/$$/Setup/Scripts/SetupComplete.cmd` into an unpacked medium.

    = IT GOES UNDER `sources/`, NOT THE MEDIUM ROOT - AND THAT WAS THE WHOLE BUG ==========

    IT WAS AT THE ROOT AND NEVER RAN. `$OEM$` is looked for BESIDE `install.wim`, i.e. in
    `sources/`, because that directory is what Setup treats as "the installation source" after it
    copies the medium's tree to its own scratch location. Microsoft's own documentation says it with
    the path spelled out:

        \sources\$OEM$\$$\Setup\Scripts\SetupComplete.cmd

    MEASURED: three answers put it at the root (`\$OEM$\$$\Setup\Scripts\SetupComplete.cmd`),
    verified it was in the published ISO's directory table, and the guest still posted no log and
    its agent never answered - because Setup copied `sources\` and left the root's `$OEM$` alone.

    = AND WHY THIS RATHER THAN A STANDARDIZE STEP ======================================

    `SetupComplete.cmd` runs as SYSTEM, once, after the image is applied and BEFORE the first logon -
    and Setup does not check its exit code, so it cannot fail the install. It does not depend on
    AutoLogon (FirstLogonCommands does, and never ran here) and it runs where the network is up.
    """
    scripts = os.path.join(root, "sources", "$OEM$", "$$", "Setup", "Scripts")
    os.makedirs(scripts, exist_ok=True)
    path = os.path.join(scripts, "SetupComplete.cmd")
    # CRLF: this is a .cmd, and cmd.exe reads a bare-LF file as one long line.
    with open(path, "w", encoding="ascii", newline="") as f:
        f.write(SETUP_COMPLETE.replace("\n", "\r\n"))
    print("  agent installer: sources/$OEM$/$$/Setup/Scripts/SetupComplete.cmd (%d bytes)"
          % os.path.getsize(path))


# = WinPE: THE AGENT GOES INTO `boot.wim`'s startnet.cmd ==============================
#
# A WinPE medium has no install, no answer file and no OOBE - it boots `sources/boot.wim` into a RAM
# disk and runs `X:\Windows\System32\startnet.cmd`. That file is WinPE's SetupComplete.cmd, and
# editing it is the whole customisation:
#
#     certutil -urlcache -f <share>/easyvm-agent-windows-amd64.exe X:\easyvm-agent.exe
#     start "" X:\easyvm-agent.exe -port 47590
#
# X: IS A RAM DISK: writable, and gone on the next boot. That is fine here - the agent only has to
# exist for THIS boot, which is the whole life of a WinPE session - and it is why the download is
# repeated every time instead of being baked in.
#
# THE EDIT NEEDS `wimlib-imagex`, because startnet.cmd lives INSIDE boot.wim and not on the ISO's
# file system. `wimlib-imagex update <wim> 1 --command="add ..."` replaces it in place.
WINPE_STARTNET = r"""@echo off
rem = easyvm: fetch and start the agent, then hand over to the normal WinPE shell ====
rem X: is a RAM disk, so this runs on EVERY boot; the download is one HTTP GET from the host share.
set BASE=http://172.30.0.1:8080/shared
certutil.exe -urlcache -f -split "%BASE%/easyvm-agent-windows-amd64.exe" X:\easyvm-agent.exe
if exist X:\easyvm-agent.exe start "" X:\easyvm-agent.exe -port 47590
rem WinPE HAS NO FIREWALL by default, so there is nothing to open.
wpeinit
cmd.exe
"""


def patch_winpe(root):
    """Replace `sources/boot.wim`'s startnet.cmd with the agent bootstrap.

    Returns True when this medium is a WinPE medium (i.e. it has `sources/boot.wim`), False when it
    is a normal installation medium.
    """
    boot_wim = None
    for cand in ("sources/boot.wim", "SOURCES/BOOT.WIM", "Sources/boot.wim"):
        p = os.path.join(root, cand)
        if os.path.exists(p):
            boot_wim = p
            break
    if boot_wim is None:
        return False
    have("wimlib-imagex")
    script = os.path.join(os.path.dirname(boot_wim), "_easyvm-startnet.cmd")
    # CRLF: cmd.exe reads a bare-LF .cmd as one long line.
    with open(script, "w", encoding="ascii", newline="") as f:
        f.write(WINPE_STARTNET.replace("\n", "\r\n"))
    # `--command` runs a wimlib script; `add` replaces an existing member of that name.
    run(["wimlib-imagex", "update", boot_wim, "1",
         "--command", "add %s /Windows/System32/startnet.cmd" % script])
    os.remove(script)
    print("  winpe: replaced /Windows/System32/startnet.cmd in sources/boot.wim")
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--iso", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    if not os.path.exists(args.iso):
        raise SystemExit("no ISO at %s" % args.iso)
    work = tempfile.mkdtemp(prefix="strip-anykey-")
    root = os.path.join(work, "tree")
    try:
        unpack(args.iso, root)
        got = check_files(root)
        if got is None:
            # NOT AN INSTALLATION MEDIUM: copy it through so the caller always has an output file.
            print("  copying the medium unchanged -> %s" % args.out)
            shutil.copyfile(args.iso, args.out)
            return
        print("  found: %s" % ", ".join("%s -> %s" % (k, v) for k, v in got.items()))
        # = THE GUEST AGENT'S AT-BOOT INSTALLER GOES ON THE MEDIUM ITSELF ==========
        #
        # `$OEM$\$$\Setup\Scripts\SetupComplete.cmd` is run ONCE by Setup, after the image is
        # applied and after specialize, as SYSTEM - and its exit status is NOT part of the install's
        # success. That is the one place a post-install customisation can live without being able to
        # kill the install, and it is the place this repository needed:
        #
        #   `specialize`  killed the install at 58% ("restarted unexpectedly") whenever a driver or
        #                 MSI install ran there - measured on four runs.
        #   `FirstLogonCommands` NEVER RAN. MEASURED on run 47074034996: the guest reported nothing
        #                 back (two 404s on its own logs) and its agent never answered, because an
        #                 AutoLogon logon does not trigger the first-logon commands.
        #   the ANSWER CD  does not work either: Windows copies `$OEM$` only off the MEDIUM IT IS
        #                 INSTALLING FROM, and the answer file is a second disc.
        #
        # So it goes here, into the rebuilt Windows medium, which this tool already unpacks and
        # writes back with `genisoimage -udf`.
        # A WinPE MEDIUM GETS startnet.cmd INSIDE boot.wim; a normal medium gets
        # $OEM$/$$/Setup/Scripts/SetupComplete.cmd. `patch_winpe` says which this is.
        if patch_winpe(root):
            print("  this is a WinPE medium: the agent starts from startnet.cmd")
        else:
            install_setup_complete(root)
        rebuild(root, args.out, got)
        verify(args.out)
        print("  done")
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
