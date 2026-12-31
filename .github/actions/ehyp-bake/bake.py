#!/usr/bin/env python3
"""Bake a Windows 11 disk with easy-hypervisor (ehyp) instead of qemu.

This is the ehyp twin of the qemu `windows-11-install-python` leg. The recipe is the one measured on
the pod (2026-12-20) that reached the Windows 11 desktop and then booted the produced disk on its own:

  * primary disk: virtio-blk on a sparse raw file (the answer CD carries the viostor driver)
  * install medium: windows.iso as an AHCI SATAPI CD-ROM
  * answer CD and virtio-win ISO: USB mass-storage behind xHCI (`usb_cdroms`), exactly like the qemu
    recipe's `-device usb-storage,bus=xhci.0`. Windows Setup looks for its answer file on removable
    USB storage; with the answer CD on AHCI it stopped at "We're getting a few things ready".
  * display: BochsVBE std-VGA, xHCI keyboard+tablet (the only input path on pc)
  * irq: allow_msi + allow_intx_fallback (the AHCI/virtio-net devices need MSI/INTx)
  * network: virtio-net on ehyp's in-process slirp (no tap, no root). The host HTTP share is
    forwarded to the guest at 172.30.0.1:8080 / 10.0.2.2:8080, so SetupComplete.cmd (baked into the
    installation medium) downloads our signed test drivers (evcore.sys / evcore_exec.exe / evio-gpu.sys / evio-gpu.inf /
    evio-gpu.cat / ca.pem / leaf.pem) from the share, enables testsigning and registers `evcore` as a kernel service
    plus `EvCoreExec` as the user-mode EXEC worker service.
    Guest control is EVRP over evio-channel (no easyvm-agent).

The guest runs Setup unattended from `Autounattend.xml` on the answer CD: it partitions and formats
the disk, applies the WIM, reboots through FirstBoot/PreSysPrep/PostSysPrep/PreOOBE/PostOOBE, signs
in as `vmuser` (AutoLogon) and lands on the desktop. The desktop is proved by the frame: the blue
"Installing Windows" screen has mean ~83, the OOBE screen ~45, the desktop wallpaper > 110 with almost
the whole frame drawn.

Inputs (environment):
  EHYP            path to the ehyp binary
  DISK            path to the sparse raw disk (created if absent)
  WINDOWS_ISO     the installation medium
  ANSWER_ISO      the answer CD (Autounattend.xml + $WinPEDriver$)
  VIRTIO_ISO      the virtio-win driver medium (usb-storage)
  WORK            evidence directory
  INSTALL_TIMEOUT seconds to wait for the desktop (default 14400)
  DISK_GB         logical size of the sparse raw disk (default 128)

Writes $WORK/{ehyp.log,console.log,screenshot.png,state.json,booted}.
"""
from __future__ import annotations

import io
import json
import os
import pathlib
import subprocess
import sys
import time
import urllib.request

WORK = pathlib.Path(os.environ["WORK"])
FAMILY = os.environ.get("FAMILY", "windows-11")
EHYP = os.environ["EHYP"]
DISK = pathlib.Path(os.environ["DISK"])
WINDOWS_ISO = os.environ["WINDOWS_ISO"]
ANSWER_ISO = os.environ["ANSWER_ISO"]
VIRTIO_ISO = os.environ["VIRTIO_ISO"]
TIMEOUT = int(os.environ.get("INSTALL_TIMEOUT", "14400"))
# A STALL WATCHDOG FOR THE 4-HOUR SILENT HANG.
#
# MEASURED on run 52635445999 (AMD runner, virtio-vga): the guest rebooted twice (0xCF9 at 23:36
# and 23:58), started its third boot (virtio-pci-blk negotiated 00:08:20), and then produced
# NOTHING for 2.5 hours: ehyp.log did not grow, the frame was the same 1280x800 / 7206-px freeze
# frame, no `share: accepted` (SetupComplete was never reached). The loop just polled until the
# 4-hour INSTALL_TIMEOUT and uploaded a screenshot of the frozen logo.
#
# So: if neither ehyp.log (host-side progress: BAR programming, virtio negotiations, reset, share
# connections) nor the screenshot bytes changed for STALL_TIMEOUT seconds (default 30 min — the
# quietest legit phase measured locally was 33 min between the 2nd reset and the share connection,
# and its frame kept changing with the spinner), the VM is dead and we fail early with the evidence
# instead of burning the runner for hours.
STALL_TIMEOUT = int(os.environ.get("STALL_TIMEOUT", "1800"))
DISK_GB = int(os.environ.get("DISK_GB", "128"))
LISTEN = os.environ.get("EHYP_LISTEN", "127.0.0.1:5997")
# AGENT_LISTEN removed: EVRP runs over evio-channel (listen = "evrp:")
OVMF_CODE = os.environ.get("OVMF_CODE", "/usr/share/OVMF/OVMF_CODE_4M.fd")
OVMF_VARS = os.environ.get("OVMF_VARS", "/usr/share/OVMF/OVMF_VARS_4M.fd")
SHARE_DIR = os.environ.get("SHARE_DIR", "")
SHARE_LISTEN = os.environ.get("SHARE_LISTEN", "127.0.0.1:8080")


def write_config(toml_path: pathlib.Path) -> None:
    vars_dst = WORK / "OVMF_VARS.fd"
    vars_dst.write_bytes(pathlib.Path(OVMF_VARS).read_bytes())
    # Server 2025's applied image carries only the inbox NVMe driver (stornvme) and no viostor, so
    # the primary disk is NVMe; every other family uses virtio-blk (the answer CD carries viostor).
    # Server 2025's WinPE does not scan the separate answer CD, so its Autounattend.xml is embedded
    # at the installation medium root by artifacts-publish (the answer CD is still attached).
    server = FAMILY in ("windows-server2025", "server2025")
    storage = 'controller = "nvme"' if server else 'controller = "virtio-blk"'
    evio = os.environ.get("EHYP_EVIO", "") == "1"
    evio_toml = ""
    if evio:
        # `evrp:` starts ehyp's in-process EVRP-over-evio bridge (replaces easyvm-agent: the
        # HTTP /api/command agent command serves /healthz /info /exec /shutdown /set_display /
        # /list /get /put /rm over this channel).
        evio_toml = (
            "\n[virtio.evio-channel]\n"
            "enabled = true\n"
            "transport = \"auto\"\n"
            "listen = \"evrp:\"\n"
            "[virtio.evio-shmem]\n"
            "enabled = true\n"
            "transport = \"auto\"\n"
            "size_mib = 16\n"
        )
    toml = f"""machine = "q35"
memory_mib = 4096
vcpus = 2
irqchip = "kernel"
work_dir = "{WORK}"
serial_log = "{WORK}/console.log"
cdroms = ["{WINDOWS_ISO}"]
usb_cdroms = ["{ANSWER_ISO}", "{VIRTIO_ISO}"]
[display]
# virtio-vga (1af4:1050, class 0x0300): the evio-gpu Windows display driver (KMDOD) binds
# this PCI function; stdvga (1234:1111) has no evio-gpu device.  The driver is installed from
# SetupComplete (evio-gpu.inf) and takes over the scanout once bound.
device = "virtio-vga"
vnc = "127.0.0.1:6199"
width = 1024
height = 768
[firmware]
code = "{OVMF_CODE}"
vars = "{vars_dst}"
[[disks]]
path = "{DISK}"
overlay = false
[storage]
{storage}
[network]
device = "virtio-net"
mac = "52:54:00:56:4d:01"
[share]
listen = "{SHARE_LISTEN}"
dir = "{SHARE_DIR}"
[input]
xhci = true
[irq]
allow_msi = true
allow_intx_fallback = true
[acpi]
cpus = true
madt_qemu = true
{evio_toml}"""
    toml_path.write_text(toml)


def screenshot_png() -> bytes | None:
    try:
        with urllib.request.urlopen("http://%s/api/screen.png" % LISTEN, timeout=30) as r:
            return r.read()
    except Exception:
        return None


def analyse(png: bytes):
    from PIL import Image
    import numpy as np
    im = Image.open(io.BytesIO(png)).convert("RGB")
    a = np.asarray(im)
    w, h = im.size
    return {
        "width": w, "height": h,
        "pixels_nonblack": int((a.sum(2) > 30).sum()),
        "mean": round(float(a.mean()), 2),
        # fraction of near-white pixels: the Windows 10 Setup page is a big white window (~0.24..0.27)
        # while the Windows 10 desktop wallpaper is blue with only ~0.007 white pixels.
        "white_frac": round(float((a.min(2) > 220).mean()), 4),
    }


def agent_cmd(path: str) -> dict:
    req = urllib.request.Request(
        "http://%s/api/command" % LISTEN,
        data=json.dumps({"command": "agent", "text": path}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def wait_agent(timeout: float = 180.0) -> tuple[bool, str]:
    """Wait for EVRP over evio-channel (/healthz) to answer.

    SetupComplete.cmd stages evcore.sys/evio-gpu.sys (from the host share), enables testsigning and
    registers the evcore kernel service; evcore starts EVRP over evio-channel at boot. Recorded, not
    fatal: the desktop is the bake's pass condition; EVRP is proved by the smoke workflow.
    """
    started = time.time()
    while time.time() - started < timeout:
        try:
            r = agent_cmd("/healthz")
            if r.get("ok"):
                return True, str(r.get("output", ""))
        except Exception:
            pass
        time.sleep(5)
    return False, ""



def setup_complete_done() -> bool:
    """True when SetupComplete.cmd has finished (its uploaded log ends with '=== done')."""
    if not SHARE_DIR:
        return False
    try:
        data = pathlib.Path(SHARE_DIR, "guest-setupcomplete.log").read_text(errors="replace")
    except OSError:
        return False
    return "=== done" in data


def stop_ehyp(proc):
    try:
        urllib.request.urlopen(urllib.request.Request(
            "http://%s/api/command" % LISTEN, method="POST",
            data=b'{"command":"stop"}',
            headers={"Content-Type": "application/json"}), timeout=10).read()
    except Exception:
        pass
    try:
        proc.wait(timeout=20)
    except Exception:
        proc.kill()
        try:
            proc.wait(timeout=10)
        except Exception:
            pass


def cold_reboot(work: pathlib.Path, toml_path: pathlib.Path, env: dict, log):
    """Fork a fresh ehyp on the same disk (fresh OVMF_VARS, fresh RAM).

    WHY: after SetupComplete installs evio-gpu (the display driver), Windows switches the
    scanout to the evio-gpu KMDOD and the firmware/virtio-vga scanout is black for the rest of
    that boot. It is a real reboot that brings the OOBE up with the driver bound (and evcore
    answering EVRP). Measured on the ghactrl runner (AMD EPYC 9V45): SetupComplete done at
    15:05:56 -> frame 1024x768 mean 0 for the next 25 minutes -> stop + cold boot of the SAME
    disk.raw -> 1600x900 desktop at 15:49, evio-gpu/evcore RUNNING, EVRP /healthz ok.
    """
    # Do NOT call write_config(): it would copy the stock OVMF_VARS over the store the guest
    # flushed on stop (BootOrder/Boot000B -> Windows Boot Manager on the hard disk). With a
    # stock store OVMF boots the install DVD again and the unattended Setup re-formats the disk
    # (measured on the AMD ghactrl runner, 19:10: the ESP came back empty).
    # Keep the SAME machine.toml (install media still present): OVMF with the guest-flushed vars
    # booted Boot000B -> Windows in 20 s (20:30, Intel ghactrl). A version with cdroms/usb_cdroms
    # stripped hung at the TianoCore logo (no boot entry usable), so do not remove them.
    return subprocess.Popen(
        [EHYP, "serve", "--config", str(toml_path), "--listen", LISTEN],
        stdout=log, stderr=subprocess.STDOUT, env=env,
    )


def is_desktop(s: dict) -> bool:
    # Measured on the pod (2026-12-20), 1280x800:
    #   firmware           mean  0
    #   OOBE blue page     mean ~45
    #   "Installing N%"    mean ~83
    #   Setup language     mean ~118   (pixels ~1.022M)
    #   Windows 11 desktop mean ~205   (pixels ~1.024M)
    # The Setup language page is the one that fooled an earlier threshold of 110; 170 separates the
    # Windows 11 desktop wallpaper from every installer/OOBE page with a wide margin.
    # Windows 10's desktop is its blue wallpaper at mean ~106.8 (its Setup page is dark, mean < 2),
    # so the 10 family uses a lower mean threshold.
    px = s.get("pixels_nonblack", 0)
    mean = s.get("mean", 0)
    # The reference desktop frames measured in the repo:
    #   windows-10  desktop mean ~122  (the "Installing Windows" Setup page is mean ~90..101:
    #                                    purple background + white window, fooled a 60 threshold)
    #   windows-ltsc desktop mean ~151 (Win11-kernel Setup pages mean ~83..118)
    #   windows-11  desktop mean ~205 (Setup language page mean ~118)
    if FAMILY == "windows-10":
        # The desktop is the blue wallpaper (mean ~122, white ~0.007); the Setup page is a big white
        # window on purple (mean ~90..101, white ~0.24..0.27). Require BOTH a bright mean AND little
        # white area so neither page can be mistaken for the other.
        return px > 1_000_000 and mean > 110.0 and s.get("white_frac", 1.0) < 0.05
    if FAMILY in ("windows-server2025", "server2025"):
        # Server Core is headless (SAC/text console, no desktop). "Booted" is proved by the agent
        # answering /healthz (the wait loop polls the agent instead of the frame; see main()).
        return False
    if FAMILY == "windows-ltsc":
        return px > 1_000_000 and mean > 135.0
    # windows-11: measured on run 52849723628 (2026-12-30, 1024x768 after the SetupComplete cold
    # reboot): the plain desktop (wallpaper + Recycle Bin + Edge + taskbar + Test Mode watermark)
    # is mean 147.4 with white_frac 0.058, while the Setup language page is mean ~118 with
    # white_frac ~0.36, OOBE "Please wait" mean ~0.2..0.3 and Installing mean < 45. The earlier
    # reference frame (run 52479552097, 1280x800) was 203.7 with white_frac 0.43 because the
    # Start menu was open. Accept either a bright frame (Start menu open) or a mean>130 frame
    # with little white (plain desktop); both reject the Setup language page.
    white = s.get("white_frac", 1.0)
    return px > 750_000 and (mean > 170.0 or (mean > 130.0 and white < 0.15))


def main() -> int:
    WORK.mkdir(parents=True, exist_ok=True)
    if not DISK.exists():
        subprocess.run(["truncate", "-s", f"{DISK_GB}G", str(DISK)], check=True)
    toml_path = WORK / "machine.toml"
    write_config(toml_path)
    env = dict(os.environ)
    env["RUST_LOG"] = "info"
    # Diagnostics: emit the guest RIP/CR3 sample lines (1 Hz) so a post-0xCF9 firmware hang can
    # be read from ehyp.log (which code the guest is spinning in) instead of a silent black frame.
    env.setdefault("EHYP_RIP_SAMPLE", "1")
    log = open(WORK / "ehyp.log", "wb")
    proc = subprocess.Popen(
        [EHYP, "serve", "--config", str(toml_path), "--listen", LISTEN],
        stdout=log, stderr=subprocess.STDOUT, env=env,
    )
    started = time.time()
    booted = False
    shot = None
    stats = {}
    last_png = None
    # Stall watchdog state: last observed (ehyp.log size, screenshot bytes) + when it changed.
    ehyp_log_path = WORK / "ehyp.log"
    stall_sig = None
    stall_changed = time.time()
    stalled = False
    # Post-SetupComplete cold reboot (see cold_reboot): once SetupComplete has finished and the
    # frame has stayed black for COLD_BLACK seconds, stop and cold-boot the same disk once.
    cold_done = False
    cold_since = None
    COLD_BLACK = int(os.environ.get("EHYP_COLD_BLACK_SECS", "90"))
    try:
        server = FAMILY in ("windows-server2025", "server2025")
        while time.time() - started < TIMEOUT:
            time.sleep(5)
            if proc.poll() is not None:
                print("ehyp exited early rc=%s" % proc.returncode)
                break
            if server:
                # Headless Server Core: the agent answering /healthz is the proof the OS booted and
                # the SetupComplete-installed agent runs. The screen stays blank/SAC text, so do
                # not gate on it. The image reboots once on first boot; keep polling the agent.
                ok, info = wait_agent(15.0)
                if ok:
                    print("agent connected: %r" % info[:120], flush=True)
                    booted = True
                    stats = {"agent_info": info[:120]}
                    break
                if int(time.time() - started) % 60 < 6:
                    print("t=%ds waiting for agent" % int(time.time() - started), flush=True)
                continue
            png = screenshot_png()
            if not png:
                continue
            last_png = png
            if STALL_TIMEOUT > 0:
                try:
                    log_sz = ehyp_log_path.stat().st_size
                except OSError:
                    log_sz = 0
                sig = (log_sz, hash(png))
                if sig != stall_sig:
                    stall_sig = sig
                    stall_changed = time.time()
                elif time.time() - stall_changed >= STALL_TIMEOUT:
                    stalled = True
                    print("STALL: no ehyp.log growth and no frame change for %ds (elapsed %ds)" % (
                        int(time.time() - stall_changed), int(time.time() - started)), flush=True)
                    break
            try:
                s = analyse(png)
            except Exception:
                continue
            if int(time.time() - started) % 60 < 6:
                print("t=%ds %s" % (int(time.time() - started), json.dumps(s)), flush=True)
            if (not cold_done and not server and setup_complete_done()
                    and s.get("pixels_nonblack", 0) < 5000 and s.get("mean", 0) < 1.0):
                if cold_since is None:
                    cold_since = time.time()
                    print("setupcomplete done + black frame; cold reboot armed", flush=True)
                elif time.time() - cold_since >= COLD_BLACK:
                    print("COLD REBOOT: stopping ehyp and cold-booting the same disk (elapsed %ds)" % int(time.time() - started), flush=True)
                    stop_ehyp(proc)
                    proc = cold_reboot(WORK, toml_path, env, log)
                    cold_done = True
                    cold_since = None
                    stall_sig = None
                    stall_changed = time.time()
                    continue
            if is_desktop(s):
                # Require two consecutive desktop frames so a transient frame does not end the wait.
                time.sleep(5)
                png2 = screenshot_png()
                if png2:
                    try:
                        s2 = analyse(png2)
                        if is_desktop(s2):
                            booted = True
                            shot = png2
                            stats = s2
                            break
                    except Exception:
                        pass
        if not booted and last_png:
            (WORK / "screenshot.png").write_bytes(last_png)
            try:
                stats = analyse(last_png)
            except Exception:
                stats = {}
    finally:
        if booted and proc.poll() is None:
            (WORK / "ehyp.pid").write_text(str(proc.pid))
        else:
            try:
                urllib.request.urlopen(urllib.request.Request(
                    "http://%s/api/command" % LISTEN, method="POST",
                    data=b'{"command":"stop"}',
                    headers={"Content-Type": "application/json"}), timeout=10)
            except Exception:
                pass
            time.sleep(1)
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except Exception:
                    proc.kill()
        log.close()

    if shot:
        (WORK / "screenshot.png").write_bytes(shot)
    elapsed = round(time.time() - started, 1)
    if FAMILY in ("windows-server2025", "server2025"):
        agent_ok, agent_info = (booted, stats.get("agent_info", ""))
        if booted and not shot:
            png = screenshot_png()
            if png:
                shot = png
    else:
        agent_ok, agent_info = wait_agent(120.0) if booted else (False, "")
    if agent_ok:
        print("agent connected: %r" % agent_info[:120], flush=True)
    state = {"booted": booted, "elapsed_sec": elapsed, **stats,
             "agent_connected": agent_ok}
    (WORK / "state.json").write_text(json.dumps(state, indent=2))
    (WORK / "booted").write_text("true" if booted else "false")
    print(json.dumps(state))
    if not booted:
        if stalled:
            print("::error::stalled: %s made no progress (ehyp.log and frame unchanged) for %ds" % (
                FAMILY, STALL_TIMEOUT))
        else:
            print("::error::the %s desktop was not reached within %ds" % (FAMILY, TIMEOUT))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
