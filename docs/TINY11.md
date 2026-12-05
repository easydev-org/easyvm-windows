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
