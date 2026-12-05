# tiny11 / tiny11core — how the medium is built, and the core-install bisect

## Architecture (all on GitHub-hosted runners — no inner VM)

    fetch   (ubuntu)          pull the VENDOR ISO from ghcr -> artifact
    medium  (windows-latest)  native DISM surgery on install.wim -> serviced.wim -> artifact
    iso     (ubuntu)          strip-anykey.py swaps serviced.wim into the vendor tree -> ISO
    answer  (ubuntu)          single-image Autounattend (consumer Pro needs the generic Pro key)

`tiny11/steps/build.ps1 -Native` does the surgery on a real Windows runner (probe: mount/reg-load/
export are seconds there). Scratch goes on D: (147 GiB; C: is ~30 GiB). No qemu, no agent, no share.

## tiny11 (passes install)

Appx list (27 removed) + Edge/WebView/OneDrive + offline registry + `StartComponentCleanup`
(no /ResetBase). install.wim 6.87 -> 5.70 GiB. Install `windows-tiny11` PASSED (agent `ver` ok).

## tiny11core — the install fails, and the bisect

"Windows 11 installation has failed" (no code) appears after the image is applied, for a core medium.

Measured, each a full build+install:

| build knobs                         | result |
|-------------------------------------|--------|
| core (all steps)                    | install FAILS |
| core + `-NoWinSxS`                  | install FAILS (so the manual WinSxS prune is NOT it) |
| core + `-NoWinSxS -NoResetBase`     | install FAILS (so `/ResetBase` is NOT it) |
| core + `-NoWinSxS -NoResetBase -NoSysPkg` | (running) — isolates the 37 system-package removals |

If the last passes, the system-package removal list is the breaker, and core ships without it (keeping
WinRE removed, WU/Defender off, and the Appx/registry work), or with a curated safe subset.

Switches exist so the bisect needs no code edits: `tiny11-build.yml` takes `nosx`/`norb`/`nosyspkg`.
