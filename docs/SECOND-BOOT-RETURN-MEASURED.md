# WHY THE SECOND BOOT STILL PRESSED RETURN — MEASURED

Run 46612869570 (windows-ltsc, commit e3b8582, disk=0 / DVD=1). This is the run that first had the
new boot order, and it settles the question "can the Return be removed now".

## WHAT ACTUALLY HAPPENED

    [09:08:04] === 1 - the firmware asks for a key
    [09:08:10] a firmware screen is up - pressing Return      <- boot 1
    [09:08:04] === 2 - the image is applied
    ... 122 rounds of "not the progress page yet" ...
    [09:18:50] a firmware screen is up - pressing Return      <- boot 2
    [09:19:13] the install's progress page is up              <- 23 SECONDS LATER
    [09:19:13] === 3 - the desktop

THE 23 SECONDS IS THE PROOF. MEASURED on the same guests: a full firmware cycle (TianoCore logo ->
`Press any key` -> Setup -> failure -> black) is **~680 s**, and the failing run's recording has
627 s of it in one stretch. If the 09:18:50 press had landed on a TianoCore logo, `Installing` could
not have followed 23 s later. So 09:18:50 landed on a real `Press any key to boot from CD or DVD`
and the installer continued immediately.

BOTH PRESSES ARE `bootfix.bin`. The second one is a DVD boot, not a firmware logo, which is why the
decision test had to be checked separately:

    frame               any_key_showing   progress_page_showing
    Installing t=1261   False             True
    InInstalling t=1400 False             True
    Press any key       True              False
    TianoCore logo      False             False

The tests are not confusing the two. The second press was correct for the screen that was there.

## AND THE COUNT STILL IMPROVED — THE ORDER DID WORK

    old order (DVD=0)   ltsc recording: `Press any key` at t=4, t=706, t=1232  -> THREE
                        `Installing` only at t=1261, i.e. 21 MINUTES in
    new order (disk=0)  run 46612869570: `Press any key` at 09:08:10, 09:18:50 -> TWO
                        `Installing` at 09:19:13, i.e. 11 MINUTES in

**3 -> 2 and 21 -> 11 minutes.** The order removed one whole cycle. It did not remove both, and the
reason is in the daemon rather than in the guest:

## WHY THE SECOND BOOT STILL CHOSE THE DVD

MEASURED in `internal/daemon/driver.go` (the image this run used):

    // THE VARIABLES STORE IS A COPY, BECAUSE qemu WRITES TO IT.
    // `OVMF_VARS` is firmware NVRAM: a guest registers its boot entries there and expects them on
    // the next boot. ...
    // IT IS MADE WHEN ABSENT RATHER THAN OVERWRITTEN. A stage that reboots inside one run must keep
    // the entries the last boot registered, and a copy every boot would erase them.

So within ONE run the NVRAM persists across the installer's own reboot — the boot entries the first
boot registered are still there on the second. Windows writes its EFI loader to the disk **while
installing**, and whether that loader is registered as a boot entry before the first reboot is
Windows' own BUILTIN decision (`\\EFI\\Microsoft\\Boot\\bootmgfw.efi` plus a `Boot####` entry), not
something this repository can order. The firmware therefore still has the DVD entry it registered
on boot 1, and it is still ahead of the disk.

## SO: CAN THE RETURN BE REMOVED? NO — AND WHAT WOULD BE NEEDED

    boot 1   the disk is empty, so the guest MUST come from the DVD, so bootfix.bin runs
             -> ONE key is unavoidable without changing Microsoft's ISO

    boot 2   Windows has written its loader, but the firmware's own NVRAM still lists the DVD
             -> the firmware may start the DVD again, and bootfix.bin asks again
             -> ONE key is possible there too, and costs nothing to send

A leg that does not send it would hang at that prompt until its budget ran out. `answer_the_firmware`
is what covers it, it presses ONLY on real firmware frames (measured above), and with the new order
it presses twice instead of three times.

The two things that would remove it entirely are both out of bounds by the task's own rules:

    editing the ISO        breaks the pinned sha256 (iso-windows-11 is a signed Microsoft payload
                           with a hard-coded digest in prepare.py) and is a per-version chore
    ejecting the DVD       the daemon has no eject command - MEASURED against
                           internal/protocol/protocol.go, which has acpi/facts/snapshot/stop and no
                           eject - and the ISO is attached for the whole boot anyway

## THE ONE THING WORTH TRYING NEXT, AND IT IS MEASURED IN PRINCIPLE

OVMF falls through a device it cannot boot (MEASURED: empty disk at 0 + ISO at 1 boots the ISO with
no key). If the DVD were attached for the FIRST boot only and the machine restarted with the ISO
gone, the second boot would have nothing to fall through to. The daemon cannot eject today, so this
needs a daemon change (`acpi`-style command that detaches media0), which is not this repository's.
Until then: two presses, which is what the recordings now show.
