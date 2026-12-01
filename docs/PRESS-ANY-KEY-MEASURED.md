# WHAT ACTUALLY ANSWERS `Press any key to boot from CD or DVD`

MEASURED 2026-12-01 on this machine with qemu 10.2.1 and the same `OVMF_CODE_4M.fd` these legs boot,
plus the recordings of runs 46598684412 (windows 11) and the ltsc run. Every claim below was run,
not recalled.

## 1. THE LINE IS MICROSOFT'S, NOT THE FIRMWARE'S

    strings /usr/share/OVMF/OVMF_CODE_4M.fd | grep -i "press any key to boot"
    (nothing)

    strings /usr/share/OVMF/OVMF_CODE_4M.fd | grep -iE "time out|Boot Manager Menu"
    Time out

The firmware knows `Time out` and `Press any key to enter the Boot Manager Menu`. The sentence
`Press any key to boot from CD or DVD` is **Microsoft's `bootfix.bin`, inside the ISO**. This is the
fact the whole question turns on: nothing at the firmware level can suppress a string the firmware
does not print.

## 2. `-boot once=d` DOES NOTHING HERE — MEASURED, NOT ASSUMED

qemu 10.2 documents `-boot [order=drives][,once=drives]...` and it does reorder the drives qemu
reports. But **OVMF reads the drive order from the device `bootindex` properties**, and BdsDxe
printed the identical two lines with and without `-boot once=d`:

    an empty disk at bootindex=0, a bootable NetBSD EFI ISO at bootindex=1:

        without -boot          BdsDxe: loading Boot0002 "UEFI QEMU DVD-ROM QM00011"
        with -boot once=d      BdsDxe: loading Boot0002 "UEFI QEMU DVD-ROM QM00011"

        (both then: BdsDxe: starting Boot0002 ... / NetBSD/x86 EFI Boot (x64))

So `-boot once=` was the plan, and the measurement dropped it. **It is not in the code.**

## 3. THE BOOT ORDER IS THE LEVER, AND BOTH HALVES ARE MEASURED

OVMF tries the devices in `bootindex` order and **falls through** when one is not bootable.

    THE FIRST BOOT — an empty sparse disk at 0, the ISO at 1:

        BdsDxe: failed to load Boot0003 "UEFI Misc Device" ... Not Found
        BdsDxe: loading  Boot0002 "UEFI QEMU DVD-ROM QM00011"
        BdsDxe: starting Boot0002 ...
        NetBSD/x86 EFI Boot (x64)                  <-- NO KEY PRESSED

    EVERY LATER BOOT — a bootable disk at 0, the ISO still at 1:

        BdsDxe: loading  Boot0003 "UEFI Misc Device"
        BdsDxe: starting Boot0003 ...
        NetBSD/x86 EFI Boot (x64)                  <-- THE DVD IS NEVER TOUCHED

## 4. SO THE ORDER IS DISK=0, DVD=1 — AND IT WAS THE OTHER WAY ROUND

    first boot      the disk is empty, OVMF falls through to the installer
    the install     Windows writes its own EFI loader to the disk
    every reboot    the disk is bootable, OVMF starts it and never reaches the DVD,
                    so `bootfix.bin` never runs and never asks

The old order (DVD at 0, disk at 1) is **exactly** what made Setup ask again after its own reboot:
the DVD was first on every boot, forever.

## 5. WHAT THE RECORDING SHOWED, AND WHY IT LOOKED LIKE "THE FIRMWARE ASKS TWICE"

windows 11's recording, frame by frame (1425 frames at 1 fps):

    t=   4        `Press any key to boot from CD or DVD`
    t=  27.. 28   the Windows Setup window
    t=  29..655   black, 627 s
    t= 656..658   `Press any key to boot from CD or DVD`
    t= 690..      `Installing N%`

ltsc's shows the same cycle THREE times (t=4, 706, 1232) before its own `Installing` at t=1261.

**It is not the firmware asking twice in a row.** It is the whole boot cycle running twice, because
the DVD was first every time and `bootfix.bin` asked every time. The 627 s of black is the firmware
timing out on a boot device.

## 6. AND `answer_the_firmware` STAYS

The first boot still has to come from the DVD, so the first prompt still happens and still has to be
answered. That task presses Return **only on frames that really are firmware screens** (`any_key_showing`),
so it cannot press into Setup — the fault the walk records at run 45166271464, where a stray Escape
raised Setup's own quit dialog. It runs until the page being waited for arrives and is cancelled in a
`finally`. With the new order it answers one prompt and then has nothing to do.

## THE TWO THINGS ASKED, ANSWERED FROM THE ABOVE

    "can the FIRST boot also avoid the key?"
        NOT BY CHANGING THE ISO (it would break the pinned sha256 and is Microsoft's signed
        payload), and NOT BY -boot once= (measured to do nothing). The first boot is the DVD, so
        bootfix.bin runs, so one key is needed. That is what answer_the_firmware is for.

    "can the ISO be unmounted for the second boot?"
        IT DOES NOT NEED TO BE. With the disk first and bootable, OVMF never reaches the DVD, so
        bootfix.bin never runs. No eject command exists in the daemon (checked: the protocol has
        acpi/facts/snapshot/stop, no eject), and none is needed.
