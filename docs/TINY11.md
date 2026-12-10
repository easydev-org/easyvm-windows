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

## Windows Server 2025 (route B: dism /Apply-Image) — PASSED

`windows-server2025-build.yml` builds the Datacenter Core disk WITHOUT the graphical installer:

    diskpart: a dynamic VHDX (no Hyper-V module; windows-latest has none)
    dism /Apply-Image  index 3 = Windows Server 2025 SERVERDATACENTERCORE  onto the Windows volume
    dism /Add-Driver   viostor, vioscsi, NetKVM, Balloon, vioserial (from iso-virtio-win)
    bcdboot /f UEFI    onto the ESP, + bcdedit /ems on (COM1 boot text)
    bake easyvm-agent.exe into Windows\System32\easyvm, register it as a boot SERVICE
    publish job (ubuntu): qemu-img convert the VHDX -> the sparse raw `windows-server2025`

`windows-server2025-smoke.yml` boots it headless and proves `easyvm-agent` answers.

STATUS: PASSED. The smoke reached `/healthz {"ok":true}` and `ver` answered
`Microsoft Windows [Version 10.0.26100.32230]` in 157 s.

### What failed, and why, on the way here (all measured)

THE GRAPHICAL INSTALLER IS A DEAD END FOR SERVER. Nine install attempts: Server 2025 Setup ignored an
unattended answer delivered FOUR ways (USB CD, IDE CD, an `Autounattend.xml` at the ISO root, a real
1.44 MB FAT floppy), and its WinPE drew a BLANK frame through our VGA capture - so the leg could neither
apply the image (disk stayed 0 MiB) nor see the screen it was stuck on.

`dism /Apply-Image` is the offline servicing this repository already trusts (tiny11 builds media with
it), turned on a DISK. It got the OS to boot - but three things had to be fixed, each found by a real
failure:

  * **"BLACK SCREEN" WAS A LIE.** Turning on EMS (`bcdedit /ems on`, COM1 already captured to
    `console.log`) showed the OS booting to a full Windows Server Datacenter Core - SAC came up, `CMD`
    was available. virtio-vga simply does not display Server Core. The disk was never failing to boot.
  * **NO LOGON, SO NO HOOK FIRED.** An Apply-Image disk has no account and does not auto-logon; RunOnce
    (per-logon), a `cmd`-as-service (SCM's ~30 s START timeout kills a long script), and
    `Windows\Panther\unattend.xml` all failed to install the agent. The one hook that fires with no
    Setup, no account and no logon: a SERVICE whose ImagePath IS the agent binary - SCM starts it at
    boot as SYSTEM and it stays up (a long-running exe, not a cmd). So the agent is BAKED ONTO THE DISK
    and run as `EasyVMAgent` with `-connect 172.30.0.1:47590`; no download, no network race.
  * **NO viostor = BOOT LOOP.** On virtio-blk the firmware looped `starting Boot0002 UEFI Misc Device`
    forever: the applied image had no storage driver to see its own disk. `dism /Add-Driver` the virtio
    set fixes it; the smoke then boots on SATA/AHCI (in-box `storahci`) so no injected storage driver
    must load early, which is the most robust shape.

### Scope: the Server leg is UNTRIMMED, on purpose

`windows-server2025` is the plain Datacenter Core image, `dism /Apply-Image`'d with the virtio drivers,
the agent baked in as a boot service, and published. A "tiny server" variant (offline `ResetBase` +
`CompactOS`) was tried and REMOVED: Server Core is already minimal, and because the published artifact is
a zstd-compressed sparse raw, `ResetBase`/`CompactOS` changed the published size by ~10 MiB - they shrink
runtime disk usage, not the compressed artifact. There is no trimmed server tag; Windows work stops at the
verified untrimmed images below.

### Odd bugs met (each cost a build)

diskpart instead of New-VHD (no Hyper-V); read the ESP's drive letter AFTER assigning it (bcdboot /s `:`
-> exit 87); don't reuse `$d` as a loop variable (it nulled the disk for bcdboot); a flat qemu arg list
must drop `-device` AND its value as a PAIR (an odd count is "a flag whose argument went missing").
