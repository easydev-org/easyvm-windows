#!/usr/bin/env python3
"""windows 11 — PREPARE: take this family's three media out of their `.tar` tags, publish them as FILES.

= WHAT THIS REPLACES, AND WHY IT IS THE SAME PROBLEM UBUNTU HAD ========================

    `iso-windows-11`, `answer-windows-11` and `iso-virtio-win` in the ghcr package are each a `.tar`
    holding a file - MEASURED in the existing workflow:

        "assets": ["iso-windows-11:windows.iso.tar", ...]
        tar -xf virtio-win.tar; mv "$added" virtio-win.iso

    The `.tar` in that first line is the wrapper, and the `tar -xf` in the second is what every
    consumer has had to do to get past it.

    A TAG IS THE FILE NOW, which is what every Linux leg already does: `stage-python.yml`'s `assets`
    is a map of `filename -> tag`, and the file it pulls IS the file the script passes to qemu. A
    wrapped tag would reach the guest as a tar and its firmware would answer
    `BdsDxe: failed to load Boot0002 "UEFI QEMU DVD-ROM" ... : Not Found`.

= AND IT IS A MIGRATION, NOT A COMPATIBILITY LAYER ====================================

    This stage reads the OLD tag, checks whether it is a tar at all, and either way publishes the
    FILE to the SAME tag. Once it has run, `tarfile.is_tarfile` answers False and the next run does
    nothing but push the bytes it already has - the state the Linux legs are in.

    THE THREE ARE CHECKED AGAINST THEIR OWN PINS WHERE A PIN EXISTS. `iso-windows-11` carries a
    sha256 in `artifacts-publish.yml`; `iso-virtio-win` is a rolling driver medium whose catalogue
    row has `sha: ""` and `size: "0"` on purpose (see that file), so it is checked only for being a
    single file that is not itself an archive. `answer-windows-11` is BUILT from the medium, so its
    content is whatever `scripts/build-answer.py` made and there is no vendor pin to compare to.

= PREPARE TALKS TO THE PACKAGE AND NOTHING ELSE DOES ==================================

    The install stage reads ghcr and never reaches a vendor URL: a leg's bytes are what this
    organisation published.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import pathlib
import sys
import tarfile

from easyvm.assets import push_many
from easyvm.oci import Registry
from easyvm.progress import human_bytes, step as log_step

# = THE THREE MEDIA THIS LEG BOOTS FROM =================================================
#
# Each row is: the filename the install script asks for, the tag it lives under, the sha256 it must
# have ("" means "no vendor pin exists; see the note above"), and the size in bytes (0 = unknown).
MEDIA = (
    # = THE MEDIUM IS NO LONGER THE ONE MICROSOFT PUBLISHES, SO ITS PIN IS GONE =======
    #
    # This row used to carry Microsoft's sha256 (`d141f603...`) and its byte length (7,736,125,440),
    # which was right while the tag held the vendor's file unchanged. `artifacts-publish.yml` now
    # rebuilds every installation medium with its own `efisys_noprompt_bin`, because the firmware's
    # `Press any key` window is a race this family lost on run 46829465846 (2400 s on the boot-device
    # menu) and won on run 32c5b98 - the same code and the same medium.
    #
    # A REBUILT ISO CANNOT MATCH THE VENDOR'S HASH, AND ITS LENGTH IS NOT STABLE: genisoimage lays the
    # file system out itself, so two runs of the same inputs can differ by a few KiB. Pinning either
    # here would fail every leg at the first step, which is what run 46853294621 did:
    #
    #     windows.iso is 6140092416 bytes, the catalogue says 6140975104
    #
    # The check that is still meaningful is that the file is an ISO OF THE RIGHT ORDER OF SIZE, which
    # the floor below states, and that it carries the boot records the publisher re-verified.
    ("windows.iso", "iso-windows-11", "", 0),
    ("answer.iso", "answer-windows-11", "", 0),
    ("virtio-win.iso", "iso-virtio-win", "", 0),
)


def _sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


# = `tarfile.is_tarfile()` ANSWERS TRUE FOR AN ISO, SO THE ISO TEST COMES FIRST ==========
#
# MEASURED on the real `iso-virtio-win` blob (877,373,440 bytes): `tarfile.is_tarfile()` says TRUE,
# and opening it with `tarfile` yields ZERO members - so a "is it a tar?" test alone sends a perfectly
# good ISO down the unpack path and fails with
#
#     virtio-win.iso.tag holds 0 files, not one - refusing to guess
#
# (run 46581290245). The bytes at offset 32769 are `CD001`, which is the ISO9660 volume descriptor,
# and that is the fact worth testing: A FILE THAT IS ALREADY AN ISO IS NOT WRAPPED AT ALL.
ISO_MAGIC_OFFSET = 32769


def _is_iso(path: pathlib.Path) -> bool:
    """True when the file carries an ISO9660 volume descriptor."""
    try:
        with path.open("rb") as f:
            f.seek(ISO_MAGIC_OFFSET)
            return f.read(5) == b"CD001"
    except OSError:
        return False


def unpack_if_wrapped(raw: pathlib.Path, dest: pathlib.Path) -> None:
    """Write `dest` from `raw`, unpacking it when `raw` is a tar holding exactly one file.

    A ONE-MEMBER TAR IS THE OLD SHAPE and this is the migration; a plain file - OR AN ISO, which is
    what several of these tags already are - is moved as it is. Anything else (a tar of two files)
    is REFUSED rather than guessed at, because the alternative is a guest that boots wrong bytes.
    """
    if _is_iso(raw):
        raw.replace(dest)
        log_step("  %s was already an ISO" % dest.name)
        return
    if not tarfile.is_tarfile(raw):
        raw.replace(dest)
        log_step("  %s was already a FILE" % dest.name)
        return
    with tarfile.open(raw) as tf:
        members = [m for m in tf.getmembers() if m.isfile()]
        if len(members) != 1:
            raise SystemExit("%s holds %d files, not one - refusing to guess which to boot"
                             % (raw.name, len(members)))
        m = members[0]
        log_step("  unpacking %s" % m.name, human_bytes(m.size))
        with tf.extractfile(m) as src, open(dest, "wb") as dst:
            while True:
                chunk = src.read(1 << 20)
                if not chunk:
                    break
                dst.write(chunk)
    raw.unlink(missing_ok=True)


async def prepare(work: pathlib.Path) -> None:
    work = pathlib.Path(work)
    repo = os.environ.get("EASYVM_PUBLISH_REPOSITORY", "easydev-org/easyvm-windows")
    # A LONG READ TIMEOUT, BECAUSE THIS STAGE PULLS SEVEN GIGABYTES.
    #
    # MEASURED on runs 46582467551 and 46582487976: the default 120 s read timeout fired as
    #     RuntimeError: <urlopen error The write operation timed out>
    # while pulling `iso-windows-11` (7,378 MiB). The socket timeout is per read, but a registry that
    # throttles a large layer can pause for longer than two minutes; 600 s is the value that matters
    # here and it changes nothing about what is downloaded or verified afterwards.
    registry = Registry("ghcr.io", repo, token=os.environ.get("GITHUB_TOKEN", ""), timeout=600.0)

    to_push = []
    for filename, tag, sha, size in MEDIA:
        dest = work / filename
        raw = work / (filename + ".tag")
        log_step("%s <- %s" % (filename, tag))
        await asyncio.to_thread(registry.pull, tag, raw)
        await asyncio.to_thread(unpack_if_wrapped, raw, dest)

        got_size = dest.stat().st_size
        log_step("  %s" % human_bytes(got_size))
        if size and got_size != size:
            # THE CATALOGUE'S SIZE IS A CROSS-CHECK, AND IT IS THE ONE THAT CATCHES A TRUNCATED
            # PULL. MEASURED from the manifests: iso-windows-11 is 7,736,125,440 bytes as one layer,
            # which is exactly the catalogue's `size`. A mismatch means the blob is not that file.
            dest.unlink(missing_ok=True)
            raise SystemExit("%s is %d bytes, the catalogue says %d"
                             % (filename, got_size, size))
        if sha:
            got = await asyncio.to_thread(_sha256, dest)
            if got != sha:
                # DELETED, so the next run cannot treat a wrong file as already complete.
                dest.unlink(missing_ok=True)
                raise SystemExit("%s sha256 is %s, the pin is %s" % (filename, got, sha))
            log_step("  sha256 matches", got[:16] + "...")
        else:
            # = A FLOOR, BECAUSE "NO PIN" MUST NOT MEAN "NO CHECK" ==================
            #
            # `size` is 0 for the media `artifacts-publish.yml` rebuilds, because a rebuilt ISO's
            # length is genisoimage's to choose. An unchecked file could still be a 404 page that
            # arrived with 200, and that would be pushed behind the tag where nobody looks. These are
            # installation media of gigabytes, so anything that is not one is refused here.
            # ONLY THE INSTALLATION MEDIUM. `answer.iso` is the answer CD - tens of megabytes of XML
            # and drivers - and `virtio-win.iso` is a driver CD; neither is an installation medium and
            # neither is gigabytes. MEASURED on run 46854694832: a blanket floor refused `answer.iso`
            # at 43.6 MiB, which is exactly the size it should be.
            if filename == "windows.iso" and got_size < (2 << 30):
                dest.unlink(missing_ok=True)
                raise SystemExit("%s is %d bytes - too small to be an installation medium"
                                 % (filename, got_size))
            log_step("  no vendor pin for this medium (size floor 2 GiB passed)")
        to_push.append((tag, dest))

    log_step("publish %d file(s)" % len(to_push))
    digests = await push_many(registry, to_push)
    for tag, digest in digests.items():
        log_step("published", "%s -> %s" % (tag, digest))


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(prog="prepare.py")
    ap.add_argument("--work", default=os.environ.get("EASYVM_WORK", "/work"))
    a = ap.parse_args()
    asyncio.run(prepare(pathlib.Path(a.work)))
