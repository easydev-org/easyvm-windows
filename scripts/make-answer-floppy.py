#!/usr/bin/env python3
"""Build a 1.44 MB FAT12 floppy holding Autounattend.xml, for Windows Server Setup (reads A: first).

    make-answer-floppy.py <Autounattend.xml> <out.img>

= WHY A FLOPPY =========================================================================

MEASURED: Server 2025 WinPE did not scan the answer CD (language page), and an Autounattend.xml at the
ISO ROOT was not applied either (install 48284259570: disk stayed 0 MiB). Windows Setup reads
A:\\Autounattend.xml from a floppy FIRST, unconditionally, on every SKU - the canonical unattended-
server channel, free of both the USB-scan and media-root ambiguity.

THE LAYOUT IS WRITTEN HERE, so it needs no mkfs.vfat/mcopy in the image that runs it. Geometry is the
1.44 MB standard: 512 B/sector, 18 sec/track, 2 heads, 80 tracks = 2880 sectors, FAT12, one sector per
cluster. Verified with `mdir`/`mcopy` (a byte-identical round trip).
"""
import struct
import sys


def build(xml: bytes) -> bytes:
    SECT, sectors = 512, 2880
    reserved, fats, fat_secs, root_entries = 1, 2, 9, 224
    root_secs = (root_entries * 32 + SECT - 1) // SECT
    data_start = reserved + fats * fat_secs + root_secs
    img = bytearray(sectors * SECT)
    bs = bytearray(SECT)
    bs[0:3] = b"\xEB\x3C\x90"; bs[3:11] = b"MSWIN4.1"
    struct.pack_into("<H", bs, 11, SECT)
    bs[13] = 1
    struct.pack_into("<H", bs, 14, reserved)
    bs[16] = fats
    struct.pack_into("<H", bs, 17, root_entries)
    struct.pack_into("<H", bs, 19, sectors)
    bs[21] = 0xF0
    struct.pack_into("<H", bs, 22, fat_secs)
    struct.pack_into("<H", bs, 24, 18)
    struct.pack_into("<H", bs, 26, 2)
    bs[36] = 0x00; bs[38] = 0x29; struct.pack_into("<I", bs, 39, 0x12345678)
    bs[43:54] = b"NO NAME    "; bs[54:62] = b"FAT12   "; bs[510:512] = b"\x55\xAA"
    img[0:SECT] = bs
    n = (len(xml) + SECT - 1) // SECT
    fat = bytearray(fat_secs * SECT)
    fat[0:3] = bytes([0xF0, 0xFF, 0xFF])
    def set_fat(cl, val):
        off = cl + cl // 2
        if cl & 1:
            fat[off] = (fat[off] & 0x0F) | ((val << 4) & 0xF0)
            fat[off + 1] = (val >> 4) & 0xFF
        else:
            fat[off] = val & 0xFF
            fat[off + 1] = (fat[off + 1] & 0xF0) | ((val >> 8) & 0x0F)
    for k in range(n):
        set_fat(2 + k, 0xFFF if k == n - 1 else 3 + k)
    for f in range(fats):
        base = (reserved + f * fat_secs) * SECT
        img[base:base + len(fat)] = fat
    root = (reserved + fats * fat_secs) * SECT
    ent = bytearray(32)
    ent[0:8] = b"AUTOUN~1"; ent[8:11] = b"XML"; ent[11] = 0x20
    struct.pack_into("<H", ent, 26, 2); struct.pack_into("<I", ent, 28, len(xml))
    img[root:root + 32] = ent
    dbase = data_start * SECT
    img[dbase:dbase + len(xml)] = xml
    return bytes(img)


def main():
    if len(sys.argv) != 3:
        sys.exit("usage: make-answer-floppy.py <Autounattend.xml> <out.img>")
    with open(sys.argv[1], "rb") as f:
        xml = f.read()
    if len(xml) > 1400 * 1024:
        sys.exit("the answer is too big for a 1.44 MB floppy (%d bytes)" % len(xml))
    with open(sys.argv[2], "wb") as f:
        f.write(build(xml))
    print("wrote %s (%d bytes, answer %d bytes)" % (sys.argv[2], 2880 * 512, len(xml)))


if __name__ == "__main__":
    main()
