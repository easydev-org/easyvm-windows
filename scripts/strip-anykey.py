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
        raise SystemExit("%s is not installed; this needs 7z and genisoimage" % tool)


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
    size = os.path.getsize(out)
    print("    size: %d bytes" % size)
    if size < (100 << 20):
        raise SystemExit("the rebuilt medium is only %d bytes" % size)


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
        rebuild(root, args.out, got)
        verify(args.out)
        print("  done")
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
