#!/usr/bin/env python3
"""Boot a PUBLISHED Windows Server Core disk and prove easyvm-agent answers — HEADLESS.

= WHY THIS IS NOT 11/steps/smoke-qga.py ==============================================

The client smoke waits for a LIGHT screen (mean > 60) before it tries the agent, because a Windows
desktop is a bright frame and a firmware splash/blank is dark. Server Core has NO desktop: it draws a
blank or text console, so that gate would sit out its whole BOOT_BUDGET on a perfectly booted machine.

So this smoke skips the screen gate entirely and polls the agent directly: boot, then `/healthz` until it
answers, then `ver`. That is the honest test for a headless disk - the machine is up when it RUNS a
command, not when it paints a pixel. The machine shape, the reverse agent and the `ver` check are the
same as the client smoke (reused from 11/steps via install_args), so this measures the ARTIFACT, not a
different machine.
"""

from __future__ import annotations

import asyncio
import importlib.util
import pathlib
import sys

from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import step as log_step

STEPS = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from lib import walk  # noqa: E402

# The client smoke's own machine vector and budgets, so the two smokes boot the same machine.
_11 = pathlib.Path(__file__).resolve().parents[2] / "11" / "steps" / "smoke-qga.py"
_spec = importlib.util.spec_from_file_location("_smoke11", str(_11))
_S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_S)

install_args = _S.install_args
BOOT_BUDGET = _S.BOOT_BUDGET
AGENT_BUDGET = _S.AGENT_BUDGET


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    if not disk.exists():
        raise SystemExit("no %s - the pull step must run first" % disk)

    # = BOOT THE DISK ON SATA/AHCI, NOT virtio-blk =====================================
    #
    # MEASURED (smoke 48335250332): with the disk on virtio-blk, even after `dism /Add-Driver` of
    # viostor the guest reached Windows Boot Manager and then went BLACK with no agent - the applied
    # image cannot bring its storage driver up early enough (0x7B "inaccessible boot device") and a
    # Server Core guest has no serial/BSOD text to prove it. SATA/AHCI uses the IN-BOX `storahci` the
    # applied image already carries, so no injected storage driver has to load to boot; the disk is
    # device-agnostic and only the MACHINE's controller changes. (The agent still needs NetKVM, which
    # build-disk injected.)
    # THE VECTOR IS FLAT (`-device`, `virtio-blk-pci,...`, `-device`, ...), so a device is TWO list
    # elements: dropping the value but not its `-device` (or vice versa) leaves an odd count - MEASURED
    # (smoke 48341475735): "args: has 47 elements ... an odd count is a flag whose argument went
    # missing". Skip the PAIR.
    base = install_args(str(disk))
    args: list[str] = []
    i = 0
    while i < len(base):
        a = base[i]
        if a == "-device" and i + 1 < len(base) and base[i + 1].startswith("virtio-blk-pci,drive=target"):
            i += 2  # skip `-device` AND the virtio disk value
            continue
        args.append(a)
        if a == "file=%s,if=none,format=raw,id=target" % disk:
            args += ["-device", "ich9-ahci,id=sata",
                     "-device", "ide-hd,drive=target,bus=sata.0"]
        i += 1
    log_step("boot the published Server Core disk (SATA/AHCI, in-box storahci)")
    async with budget(BOOT_BUDGET, "the published disk") as step:
        await vm.launch(disk=str(disk), args=args,
                        overlay=False, timeout_sec=BOOT_BUDGET, os="windows")
    await walk.record(vm, work)

    try:
        # = NO SCREEN GATE: SERVER CORE HAS NO DESKTOP ==================================
        #
        # The firmware/blanket console reads dark or empty on a headless guest, so the client smoke's
        # "light screen" test would burn the budget. The agent answering is the real arrival: it needs
        # the guest's userland + network, which is a stronger "it booted" than any pixel. Poll it from
        # the moment qemu is up.
        import urllib.request as _ur
        for _name in ("guest-setupcomplete.log",):
            try:
                with _ur.urlopen("http://daemon:8080/shared/" + _name, timeout=10) as _f:
                    _txt = _f.read().decode("utf-8", "replace").strip()
                log_step("the guest's SetupComplete log", _txt[:1500] if _txt else "(empty)")
            except Exception as _e:  # noqa: BLE001
                log_step("no SetupComplete log at the share", str(_e)[:200])

        log_step("the guest agent, over the reverse channel (headless: no screen wait)")
        async with budget(BOOT_BUDGET, "the guest agent") as step:
            while True:
                try:
                    r = await vm.agent("/healthz", timeout=20.0)
                    if r.status == 200:
                        step.note("healthz: %s" % (r.output or "").strip())
                        break
                except Exception:  # noqa: BLE001 - no adopted connection yet means "not yet"
                    pass
                step.note("waiting for the agent (first boot installs it)")
                await step.sleep(10)
        log_step("the agent answered `/healthz`")

        log_step("`exec ver` in the guest")
        r = await vm.agent("/exec", body={"sh": "ver"}, timeout=90.0)
        if r.status != 0:
            raise SystemExit("`exec ver` exited %d: %r" % (r.status, (r.output or "")[:400]))
        out = (r.output or "").strip()
        if not out:
            raise SystemExit("`exec ver` exited 0 but printed nothing")
        log_step("`ver` answered", out.splitlines()[0][:200])
    finally:
        await vm.stop()
