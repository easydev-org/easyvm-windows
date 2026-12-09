# tiny11 / tiny11core — how the medium is built

## Architecture (all on GitHub-hosted runners — no inner VM)

    fetch   (ubuntu)          pull the VENDOR ISO from ghcr -> artifact
    medium  (windows-latest)  native DISM surgery on install.wim -> serviced.wim -> artifact
    iso     (ubuntu)          strip-anykey.py swaps serviced.wim into the vendor tree -> ISO
    answer  (ubuntu)          single-image Autounattend (a consumer Pro image needs the Pro key)

`tiny11/steps/build.ps1 -Native` runs the surgery on a real Windows runner (probe: mount / offline
reg-load / export are seconds there). Scratch is on D: (147 GiB; C: is ~30 GiB). No qemu, no agent,
no share.

## tiny11 (PASSED install)

Appx list (27 removed) + Edge/WebView/OneDrive + offline registry + `StartComponentCleanup`
(no /ResetBase). install.wim 6.43 -> 5.70 GiB, ISO ~6.5 GiB. `windows-tiny11` PASSED, agent `ver` ok.

## tiny11core (PASSED install)

tiny11 PLUS the optional system packages (37), the manual WinSxS directory prune (404 kept),
`StartComponentCleanup /ResetBase`, and Windows Update + Defender disabled. install.wim 6.43 -> 3.73 GiB,
ISO ~4.6 GiB. `windows-tiny11core` PASSED, agent `ver` = 10.0.26200.6584.

## WinRE is LEFT ALONE — measured

tiny11core's docs delete WinRE to save space. Here EVERY removal broke the install on 26200:

  * a ZERO-BYTE winre.wim  -> "Windows 11 installation has failed" during apply (0 bytes = corrupt image)
  * DELETING winre.wim     -> the same (Setup needs it present to stage the recovery partition)
  * WinRE untouched + all other core steps -> installs and reaches a desktop

So the ~500 MiB WinRE save is not worth an uninstallable medium. Core still trims 6.43 -> 3.73 GiB via
the system packages, the WinSxS prune and /ResetBase.

## The bisect that found it (each a full build + install)

| knobs                                   | install |
|-----------------------------------------|---------|
| core (all)                              | FAIL    |
| core + no WinSxS prune                  | FAIL    |
| core + no prune + no /ResetBase         | FAIL    |
| core + no prune + no /ResetBase + no syspkg | FAIL |
| every core step off (= tiny11)          | PASS    |
| only WinRE removal on                   | FAIL    |
| WinRE kept, everything else aggressive  | PASS  <-- shipped |

## Windows Server 2025 (route B: dism /Apply-Image)

`windows-server2025-build.yml` builds the Datacenter Core disk WITHOUT graphical Setup:
diskpart VHDX -> `dism /Apply-Image` index 3 -> inject virtio drivers (viostor/vioscsi/NetKVM/
Balloon/vioserial) -> `bcdboot /f UEFI` -> place SetupComplete.cmd + a boot-time SYSTEM service that
detaches it (`start /b`, because SCM kills a 30 s+ ImagePath) -> the linux job converts the VHDX to the
sparse raw `windows-server2025`.

STATUS: the disk builds, and a smoke reaches **Windows Boot Manager** (`BdsDxe: starting Boot0008
Windows Boot Manager` from `bootmgfw.efi`), on BOTH virtio-blk and SATA/AHCI. But the OS does not hand
off: the screen goes black and easyvm-agent never answers, on either controller. So the applied image
boots bootmgr and stops before userland.

WHY THE GRAPHICAL INSTALLER WAS ABANDONED: nine attempts, Server Setup ignored every unattended answer
(USB CD, IDE CD, ISO-root embed, a FAT floppy) and its WinPE drew a blank VGA frame - no image applied,
no screen to see. Apply-Image is the offline path this repo trusts; it got further (bootmgr starts) but
the OS hand-off is the remaining gap.

NEXT STEP (precise, not a guess): turn on boot serial text so the black screen becomes readable -
`bcdedit /ems on` + `bcdedit /emssettings EMSPORT:1 EMSBAUDRATE:115200` in the image (or `bcdboot /v`),
and read COM1 (the daemon already writes console.log). That names the BSOD/hand-off failure instead of a
black frame. Likely then: a missing early-boot driver, or a BCD `device`/`osdevice` that bcdboot set to a
volume the OS cannot open.
