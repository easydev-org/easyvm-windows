#!/usr/bin/env python3
"""BUILD THE ANSWER CD A WINDOWS GUEST BOOTS WITH: answer.iso.

THIS USED TO RUN INSIDE `easyvm run`, AS A `fetch: answer_iso` STEP. It is a CI build now, for the
same two reasons macOS's firmware build is:

  1. ITS INPUTS ARE FIXED. The four placeholders the template carries - the account name, its
     password, the computer name and the Windows image index - are the same for every guest of this
     family, and the driver tree comes from one pinned ISO. The same inputs always produce the same
     ISO, so building it once and publishing the result turns a build in every Windows stage into a
     download.

  2. IT IS NOT A GUEST ACTION. It never boots anything, types nothing and needs no screen: it
     renders an XML file, extracts four driver directories and runs xorriso. It was a step only
     because that was how code ran at the time, and a step that does host work is a step whose
     failure looks like a guest failure.

WHAT THE IDENTITY IS, AND WHY A SHARED ONE IS CORRECT HERE

  user      vmuser
  password  admin
  computer  sandbox
  image     6

Every walk in this family already defaults to those values, and macOS's firmware build made the same
call for the same reason: a guest's identity is a fact about the IMAGE, not about a run. A published
disk that boots with a per-run password cannot be re-opened by anyone, and a stage that has to
re-produce it cannot start from the artifact the stage before it published.

THE FILES THAT GO ON THE CD

  Autounattend.xml                    the rendered answer file, LF line endings
  $WinPEDriver$/<driver>/<files>      viostor, vioscsi, NetKVM, Balloon, viogpu

`viostor` IS NOT OPTIONAL: without it windowsPE cannot see the virtio disk and Setup stops at a
dialog nobody clicks. That is why no drivers is an error here rather than a smaller ISO.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile

# THE IDENTITY, IN ONE PLACE. If a guest ever needs a different name, it is a different artifact -
# not a flag, because a flag is a second place for the same fact.
#
# THE EDITION SELECTOR IS *NOT* HERE, AND THAT IS THE POINT OF THIS FILE'S SECOND HALF. It used to be
# `__WINDOWS_IMAGE_INDEX__: "6"` - a NUMBER THAT IS TRUE OF ONE MEDIUM. MEASURED across the images this
# repository publishes: Windows 11 consumer has Professional at 6, the IoT LTSC evaluation medium has
# one or two images and 6 is out of range. So the selector is read
# from the ISO being installed - `scripts/wim-editions.py` - and passed in as `--index` or `--want`.
IDENTITY = {
    "__ADMIN_USER__": "vmuser",
    "__ADMIN_PASSWORD__": "admin1",
    "__COMPUTER_NAME__": "sandbox",
}

# WHAT EACH FAMILY'S ANSWER FILE DIFFERS IN, AS DATA RATHER THAN AS FOUR COPIES OF A TEMPLATE.
#
# THE THREE DIFFERENCES THAT ARE NOT COSMETIC:
#
#	product key        Windows 11 Pro's generic install key selects Professional from a consumer
#	                   medium. The SAME key on an LTSC medium selects nothing - the edition it names
#	                   is not on the disc - and Setup stops asking for one. dockur/windows ships a
#	                   different key per family (CGK42-... for 11 IoT LTSC, M7XTQ-... for plain 11 LTSC,
#	                   for exactly this reason.
#	labconfig          The TPM/SecureBoot bypasses exist because OVMF_CODE_4M.fd has no Microsoft
#	                   keys. Windows 10 DOES NOT CHECK for either, and writes to LabConfig that
#	                   nothing reads - harmless, but a lie in a file that is supposed to say what
#	                   the guest needs.
#	architecture       `processorArchitecture="amd64"` eight times. It stays a placeholder because the
#	                   template is written once and Setup ignores a component whose architecture does
#	                   not match the medium - but EVERY PROFILE HERE IS amd64: ARM64 is out of scope
#	                   (docs/WINDOWS-VERSIONS.md), so `arm64` would be a value nothing produces.
#
# SO THE TEMPLATE CARRIES PLACEHOLDERS AND THIS TABLE FILLS THEM. A fourth release is a fourth row.
PROFILES = {
    # The generic Pro key: it SELECTS an edition from a multi-image consumer medium and activates
    # nothing. Published by Microsoft for exactly this.
    "win11": {
        "key": "VK7JG-NPHTM-C97JM-9MPGT-3V66T",
        "want": "Windows 11 Pro",
        "arch": "amd64",
        "labconfig": True,
        "select": "index",
        # `w11` IS THIS GUEST'S OWN TREE - the one tree that has always worked here.
        "drivers": ["w11", "w10", "2k19"],
    },
    "win10": {
        # Windows 10 22H2's consumer medium carries Pro at index 6 as well, and the same generic key
        # selects it. MEASURED against the medium this repository mirrors.
        "key": "VK7JG-NPHTM-C97JM-9MPGT-3V66T",
        "want": "Windows 10 Pro",
        "arch": "amd64",
        # NO LABCONFIG: Windows 10 has no TPM or Secure Boot requirement, so the bypasses would be
        # registry writes for checks that never run.
        "labconfig": False,
        "select": "index",
        # `w10` FIRST, AND THIS IS THE FIX FOR `boot-critical drivers`. MEASURED on run 45329047801:
        # Setup started and refused `viostor/w11/amd64`, which is compiled against the Windows 11
        # kernel; its .inf excludes Windows 10's build 19045, so windowsPE will not load it and will
        # not install without it. Windows 10's own tree is what the guest can load.
        "drivers": ["w10", "w11", "2k19"],
    },
    # = THE TWO tiny11 PROFILES ==========================================================
    #
    # A tiny11 medium is a CONSUMER Windows 11 medium whose install.wim has been serviced down to the
    # ONE image that was edited: the export in `tiny11/steps/build.ps1` writes a single-image WIM, so
    # the medium behaves exactly like the IoT LTSC evaluation disc that produced `0x40031` when it was
    # given an `<InstallFrom>` it could not match. So these are `single_image`: no selector is written,
    # and Setup installs the only image it has.
    #
    # THE KEY IS THE GENERIC PRO KEY AND IT IS HARMLESS HERE. A single-image WIM that is already "Pro"
    # needs no key to SELECT an edition - there is nothing to select - so the key is not sent at all
    # (the profile's `key` is empty and `__PRODUCT_KEY_BLOCK__` is omitted). Sending the Pro key to a
    # serviced image whose edition name may have been rewritten by the surgery is the one thing that
    # WOULD produce an edition mismatch, so it is not sent.
    #
    # A SERVICED MEDIUM IS STILL A WINDOWS 11 MEDIUM, so the TPM/Secure Boot bypasses stay: the
    # surgery does not touch the checks, and OVMF_CODE_4M.fd has no Microsoft keys.
    # = THE GENERIC PRO KEY IS SENT, BECAUSE A PRO IMAGE DEMANDS ONE =====================
    #
    # MEASURED (tiny11 install run 47508624822): with `key: ""` the tiny11 install reached the
    # interactive "Product key" page and sat there. The keyless shape was copied from the IoT LTSC
    # EVALUATION disc, which is keyless on purpose - but a CONSUMER Pro image is not: Windows 11 Setup
    # asks for a key unless the answer supplies one, and an absent `<ProductKey>` is not "skip", it is
    # "ask". The generic Pro key `VK7JG-...` is Microsoft's published install key: it SELECTS Pro and
    # activates nothing, and on a serviced Pro image it cannot mismatch an edition (the image IS Pro).
    #
    # `single_image` STAYS: the serviced WIM holds one image, so there is no `<InstallFrom>` to get
    # wrong - only the key page needed an answer.
    "win11-tiny": {
        "key": "VK7JG-NPHTM-C97JM-9MPGT-3V66T",
        "want": "Windows 11 Pro",
        "arch": "amd64",
        "labconfig": True,
        "select": "index",
        "single_image": True,
        "drivers": ["w11", "w10", "2k19"],
    },
    # tiny11core is the SAME medium shape with a more aggressive surgery behind it, so its answer CD
    # is identical. It is a separate row because the TAG is separate and a reader of a workflow should
    # see which build an artifact came from without opening it.
    "win11-core": {
        "key": "VK7JG-NPHTM-C97JM-9MPGT-3V66T",
        "want": "Windows 11 Pro",
        "arch": "amd64",
        "labconfig": True,
        "select": "index",
        "single_image": True,
        "drivers": ["w11", "w10", "2k19"],
    },
    # = WINDOWS SERVER 2025, STANDARD CORE (HEADLESS) ====================================
    #
    # The Evaluation ISO (26100.32230 SERVER_EVAL_x64FRE_en-us) carries FOUR images:
    #   Windows Server 2025 Standard               (Desktop Experience)
    #   Windows Server 2025 Standard Core          (no GUI)
    #   Windows Server 2025 Datacenter             (Desktop Experience)
    #   Windows Server 2025 Datacenter Core        (no GUI)
    # "Headless" is the CORE image: no Explorer/shell. We select it BY NAME (Server media answer to
    # /IMAGE/NAME, not INDEX - a number is not stable here), and it needs NO product key (evaluation
    # media) and NO TPM/Secure-Boot bypass (Server checks neither). Server Core does not draw the
    # client OOBE panes; the template's SkipMachineOOBE/SkipUserOOBE make the remaining ones run
    # silently, and the specialize pass sets the admin account, RDP and the serial console.
    "server2025-core": {
        "key": "",
        # THE EXACT NAME FROM THE MEDIUM'S OWN TABLE (wim-editions.py): the Evaluation ISO names its
        # images with an ALL-CAPS suffix - `Windows Server 2025 SERVERDATACENTERCORE` is index 3, the
        # headless (Core, no GUI) DATACENTER image (BY INSTRUCTION: Datacenter Core, not Standard). `--want` is matched by name, so this
        # string is the medium's spelling, not a title-cased guess. MEASURED: an earlier
        # "Windows Server 2025 Standard Core" selected nothing and the answer build refused with the
        # whole table.
        "want": "Windows Server 2025 SERVERDATACENTERCORE",
        # SERVER HAS ITS OWN MINIMAL ANSWER TEMPLATE: the client template's OOBE/AutoLogon made Server
        # Setup ignore the file (measured). See server2025/answer/Autounattend.xml.
        "template": "server2025/answer/Autounattend.xml",
        "arch": "amd64",
        "labconfig": False,
        "select": "name",
        "drivers": ["2k25", "2k22", "2k19"],
    },
    "win11iot-ltsc": {
        # THE **IoT** LTSC KEY, WHICH IS NOT THE LTSC KEY, AND THE DIFFERENCE COST A RUN.
        #
        # MEASURED on run 9195696's ltsc leg: Setup came up, applied nothing, and drew
        #
        #	Windows 11 Setup
        #	Windows installation encountered an unexpected error.
        #	Error code: 0x0000A000 - 0x40031
        #
        # 0x40031 IS THE EDITION MISMATCH. The medium this repository mirrors carries exactly one image,
        # and its FLAGS read
        #
        #	1   Windows 11 IoT Enterprise LTSC 2024 Evaluation   IoTEnterpriseSEval
        #
        # - the IoT EVALUATION edition. `M7XTQ-FN8P6-TTKYV-9D4CC-J462D` is the key for Windows 11
        # ENTERPRISE LTSC (no "IoT"), which is a different SKU on a different disc, so Setup found a key
        # that named an edition the medium does not carry and stopped.
        #
        # THE MEDIUM IS AN EVALUATION DISC, SO NO KEY IS SENT. MEASURED: its only image has FLAGS
        # `IoTEnterpriseSEval`, and the retail/IoT key `CGK42-GYN6Y-VD22B-BX98W-J8JXD` still produced
        # `0x0000A000 - 0x40031` - the edition-mismatch code - because that key names a RETAIL IoT
        # edition and the disc carries the EVALUATION one.
        #
        # dockur/windows resolves this the same way: `removeEmbeddedProductKeys` strips the key from
        # generated answer files for `-eval` images, and its own win11x64-iot template ships an EMPTY
        # `<Key />`. An evaluation disc installs without one.
        "key": "",
        "want": "IoT Enterprise LTSC",
        "arch": "amd64",
        "labconfig": True,
        "select": "index",
        # ONE IMAGE ON THE DISC, SO SETUP IS ASKED FOR NOTHING. See `install_from_block`: the
        # `<InstallFrom>` block is what produced `0x40031` here, and removing it is what let the
        # install run to 83% by hand.
        "single_image": True,
        # WINDOWS 11 IOT LTSC IS A WINDOWS 11 KERNEL (build 26100), so `w11` is its own tree and the
        # one that belongs on the CD. `w10` is the fallback for a virtio-win ISO old enough to have no
        # `w11` directory at all.
        "drivers": ["w11", "w10", "2k19"],
    },
}

# THE PLACEHOLDER NAMES THE TEMPLATE USES, filled from a profile above and from `--index`/`--want`.
PROFILE_KEYS = ("key", "arch", "labconfig")

# THE FOUR BYPASSES, AS ONE STRING, BECAUSE THE WHOLE ELEMENT IS PRESENT OR ABSENT.
#
# AN EMPTY <RunSynchronous/> IS NOT THE SAME AS NO ELEMENT: the schema wants at least one command, so
# "this family does not need the bypasses" has to delete the element rather than fill it with nothing.
LABCONFIG = r"""      <RunSynchronous>
        <!-- TPM check. NO TPM IS ATTACHED BY DEFAULT and this is what makes that work.
             dockur/windows installs and runs Windows 11 the same way; its own install.sh
             says the secure/TPM path exists only for an install that was aborted, since
             that one has no answer file to bypass with. -->
        <RunSynchronousCommand wcm:action="add">
          <Order>1</Order>
          <Path>reg.exe add "HKLM\SYSTEM\Setup\LabConfig" /v BypassTPMCheck /t REG_DWORD /d 1 /f</Path>
          <Description>Do not stop on the TPM check</Description>
        </RunSynchronousCommand>
        <!-- THE ONE THAT MATTERS: the firmware has no Secure Boot keys. -->
        <RunSynchronousCommand wcm:action="add">
          <Order>2</Order>
          <Path>reg.exe add "HKLM\SYSTEM\Setup\LabConfig" /v BypassSecureBootCheck /t REG_DWORD /d 1 /f</Path>
          <Description>Do not stop on the Secure Boot check</Description>
        </RunSynchronousCommand>
        <!-- RAM. 8 GiB is configured, above the 4 GiB floor, but a smaller bake would
             otherwise fail on a check nobody was looking at. -->
        <RunSynchronousCommand wcm:action="add">
          <Order>3</Order>
          <Path>reg.exe add "HKLM\SYSTEM\Setup\LabConfig" /v BypassRAMCheck /t REG_DWORD /d 1 /f</Path>
          <Description>Do not stop on the RAM check</Description>
        </RunSynchronousCommand>
        <!-- Upgrades from unsupported CPUs. The guest CPU is `-cpu host`, so this is
             relevant only on a host whose model Windows does not list. -->
        <RunSynchronousCommand wcm:action="add">
          <Order>4</Order>
          <Path>reg.exe add "HKLM\SYSTEM\Setup\MoSetup" /v AllowUpgradesWithUnsupportedTPMOrCPU /t REG_DWORD /d 1 /f</Path>
          <Description>Allow an unlisted CPU model</Description>
        </RunSynchronousCommand>
      </RunSynchronous>
"""


def list_members(medium):
    """Every member path on a medium, lower-cased, from `7z l`.

    THE UNFILTERED LISTING IS THE POINT: `p7zip` 16.02 ignores a trailing member argument where 7-Zip
    24/26 honours it, and the ignored form succeeds with no output - so "filter here, match elsewhere"
    is the only shape that behaves the same on both. `-slt` prints one `Path = ...` per member; the
    plain table is the fallback for a build without it.
    """
    out = subprocess.run(["7z", "l", "-ba", "-slt", medium], capture_output=True, text=True)
    if out.returncode != 0:
        out = subprocess.run(["7z", "l", "-ba", medium], capture_output=True, text=True)
        if out.returncode != 0:
            raise SystemExit(f"{medium}: 7z could not list it: {(out.stderr or out.stdout).strip()[:300]}")
    paths = []
    for line in out.stdout.splitlines():
        line = line.strip()
        if line.startswith("Path = "):
            paths.append(line[len("Path = "):].strip().lstrip("./"))
            continue
        parts = line.split()
        if len(parts) >= 6 and (parts[2].isdigit() or parts[3].isdigit()):
            paths.append(" ".join(parts[5:]).strip().lstrip("./"))
    # THE ORIGINAL CASE IS KEPT, because `7z x -i@-` matches the member names as the medium spells
    # them and an ISO's tree is mixed case (`Balloon/w11/amd64/Balloon.inf`). Matching folds case at
    # the comparison instead - see `extract_drivers`.
    return paths


# THE DIRECTORY NAME IS THE CONFIGURATION: Setup looks for `$WinPEDriver$` beside the answer file.
WINPE_DIR = "$WinPEDriver$"

# drivers windowsPE must load before it can install anything, and the release trees they live under.
#
# `viogpudo` IS THE ONE THAT MAKES `virtio-vga` A DISPLAY RATHER THAN A BLACK SCREEN. Every walk in this
# family was booted with `-device VGA,xres=...,vgamem_mb=32` - QEMU's stdvga - and the guest drove it
# through the driver Windows ships for it. `virtio-vga` has no in-box driver at all: without this one
# the guest sees a device it cannot use, and the frames every step reads are blank.
#
# THE DIRECTORY IS CALLED `viogpudo`, NOT `viogpu`, AND THAT EXACT NAME IS WHAT MATTERS. The extractor
# matches `"<driver>/<release>/amd64"` against the ISO's own listing, so a near-miss SKIPS THE DRIVER IN
# SILENCE - which is what the first attempt at this did: the published `answer-windows-11` still carried
# only Balloon, NetKVM, vioscsi and viostor, and `7z l` of that CD proved it.
#
# MEASURED from the pinned virtio-win ISO: the tree is `viogpudo/{w8,w8.1,w10,w11,2k16,2k19,2k22,2k25}
# /amd64/viogpudo.inf`, so it resolves exactly like the other four as
# `$WinPEDriver$/viogpudo/<release>/amd64/...`.
# `vioserial` IS THE ONE THIS LIST DID NOT HAVE, AND IT IS WHY THE AGENT COULD NOT START.
#
# `\\.\Global\org.easyvm.agent.0` is a VIRTIO-SERIAL PORT, and that device node is created by the
# vioserial driver. Without it the name does not exist, `CreateFile` fails with "the system cannot
# find the file specified", and easyvm-agent exits - the task said SUCCESS because the task started,
# not because the process stayed up.
#
# MEASURED: the published answer CD carried Balloon, NetKVM, viogpudo, vioscsi and viostor, and no
# vioserial; the guest's agent installed, registered and exited, and the host timed out on the port.
DRIVERS = ["viostor", "vioscsi", "NetKVM", "Balloon", "viogpudo", "vioserial"]

# THE RELEASE TREE IS A FACT ABOUT THE GUEST, NOT A UNIVERSAL PREFERENCE, AND THIS LIST USED TO BE ONE
# ORDER FOR EVERY FAMILY: `w11` first, always. That is why windows-11 installed and the other three did
# not.
#
# MEASURED on run 45329047801 (windows-10, frame t=1490). Setup started, then drew
#
#	Windows Setup
#	Windows Setup could not install one or more boot-critical drivers.
#	To install Windows, make sure that the drivers are valid, and restart the installation.
#
# and the machine rebooted back into the firmware menu. `viostor/w11/amd64` is compiled against the
# Windows 11 kernel (NT 10.0 build 22000+); its .inf carries a decoration that excludes Windows 10's
# build 19045, so windowsPE refuses it as a boot-critical driver and refuses to install without one.
# The disk is therefore invisible to Setup, which is the same outcome the driver tree exists to prevent.
#
# SO THE ORDER IS PER FAMILY - see PROFILES[...]["drivers"]. The list below is only the set of trees
# this script knows how to look for.
DRIVER_VERSIONS = ["w11", "w10", "2k25", "2k22", "2k19"]


def run(argv):
    out = subprocess.run(argv, capture_output=True, text=True)
    if out.returncode != 0:
        raise SystemExit(f"{' '.join(argv[:3])}: {out.stderr.strip() or out.stdout.strip()}")
    return out.stdout


def substitute(text, values):
    """Replace every `__NAME__` placeholder, and refuse an unknown one.

    A TEMPLATE THAT INVENTS A PLACEHOLDER IS A TEMPLATE WHOSE VALUE NOBODY SUPPLIES, and Setup then
    receives the literal text - which reads as a Windows problem and is not one.
    """
    found = set(re.findall(r"__[A-Z_]+__", text))
    unknown = found - set(values)
    if unknown:
        raise SystemExit(f"the template uses {sorted(unknown)}, which have no value. The vocabulary "
                         f"is {sorted(values)}")
    for name, value in values.items():
        text = text.replace(name, value)
    return text


def has_files(path):
    try:
        return any(not e.is_dir() for e in os.scandir(path))
    except OSError:
        return False


def seven_zip_version():
    """The build's own version line, for a failure message that has to name it."""
    try:
        out = subprocess.run(["7z"], capture_output=True, text=True)
        for line in (out.stdout or out.stderr).splitlines():
            if "7-Zip" in line:
                return line.strip()
    except OSError:
        pass
    return "(7z could not be run)"


def members_written(root):
    """Every file currently under a directory, relative to it."""
    for base, _dirs, files in os.walk(root):
        for name in files:
            yield os.path.relpath(os.path.join(base, name), root).replace(os.sep, "/")


def find_tree(root, member_dir):
    """The directory that holds `member_dir`'s files, wherever `7z` decided to put it.

    CASE-INSENSITIVE AND STRUCTURE-AGNOSTIC ON PURPOSE. `7z` writes members under their own paths,
    which differ between builds and between the ISO9660 and Joliet trees: the same four drivers arrive
    as `viostor/w11/amd64/...` from one and as `viostor/w11/amd64/...` from another. What is stable is
    the SHAPE - a directory whose name is `amd64` under a `w11`, `w10` or `2k19` under the driver - so
    the walk looks for that shape rather than for one exact spelling.
    """
    parts = member_dir.split("/")
    if len(parts) != 3:
        return None
    driver, version, leaf = (p.lower() for p in parts)
    for base, dirs, files in os.walk(root):
        if os.path.basename(base).lower() != leaf:
            continue
        parent = os.path.basename(os.path.dirname(base)).lower()
        grand = os.path.basename(os.path.dirname(os.path.dirname(base))).lower()
        if parent == version and grand == driver and any(not os.path.isdir(os.path.join(base, f))
                                                          for f in files):
            return base
    return None


def extract_drivers(virtio_iso, stage, versions=DRIVER_VERSIONS):
    """Lay the four driver trees out flat, as `$WinPEDriver$/<driver>/<files>`.

    SEVEN-ZIP RATHER THAN A HAND-WRITTEN Joliet READER: the ISO carries a Joliet tree, and extracting
    it by hand produces 8.3 filenames that do not match the driver the answer file names.
    """
    if not os.path.isfile(virtio_iso):
        raise SystemExit(f"no virtio-win ISO at {virtio_iso}")
    if not shutil.which("7z"):
        raise SystemExit("7z is not installed; the virtio-win ISO needs it to extract the drivers")

    winpe = os.path.join(stage, WINPE_DIR)
    os.makedirs(winpe, exist_ok=True)

    # THE MEMBERS ARE LISTED ONCE AND MATCHED HERE, BECAUSE 7z'S OWN MEMBER FILTER IS NOT THE SAME
    # PROGRAM ON EVERY BUILD.
    #
    # MEASURED ON RUN 45218712522: this function extracted nothing at all on an ubuntu runner and said
    # "no drivers were extracted", for a virtio-win ISO whose trees are present. `p7zip` 16.02 - what
    # `apt-get install p7zip-full` gives - answers NOTHING and exit status 0 when `7z x` is given a
    # member pattern it does not apply literally; 7-Zip 24/26 expands `driver/version/amd64/*` and
    # extracts the files. Same command, two answers, and the failing one is silent.
    #
    # So the listing is taken WITHOUT a filter - the same call `wim-editions.py` was fixed to make -
    # and each wanted directory is handed to `7z x` as the list of members that matched it.
    members = list_members(virtio_iso)
    # A LISTING THAT FOUND NOTHING IS SAID OUT LOUD, BECAUSE THE NEXT LINE'S FAILURE IS MISLEADING.
    # "no drivers were extracted" for a medium whose trees are present sends a reader to the driver
    # names; the real question is whether `7z l` could read the ISO at all.
    if not members:
        raise SystemExit(
            "7z listed no members at all from %s, so the driver trees cannot be found.\n"
            "  7z version: %s" % (virtio_iso, seven_zip_version()))

    found = []
    for driver in DRIVERS:
        for version in versions:
            # THE VERSION DIRECTORIES ARE MATCHED AS DIRECTORIES, NOT AS A FILE PREFIX.
            #
            # MEASURED ON RUN 45219352187: this function still extracted nothing on a runner after
            # being rewritten to list the medium first, and the listing was not the problem - the
            # EXTRACTION was. `7z x -i@<list>` is honoured by 7-Zip 26 and quietly does nothing useful
            # on `p7zip` 16.02, and every fallback here then looked for files that had never been
            # written. The medium was never at fault.
            #
            # SO THE EXTRACTION TAKES A DIRECTORY NAME AND NOTHING ELSE. `7z x iso 'dir/*'` is the one
            # form both builds have always honoured, and the files are found afterwards by walking
            # what actually landed rather than by assuming a path.
            member_dir = f"{driver}/{version}/amd64"
            if not any(m.lower() == member_dir.lower() for m in members):
                continue
            before = set(members_written(winpe))
            subprocess.run(["7z", "x", "-y", f"-o{winpe}", f"{member_dir}/*", virtio_iso],
                           capture_output=True, text=True)
            source = find_tree(winpe, member_dir)
            if source is None:
                # SECOND ATTEMPT WITH NO PATTERN AT ALL: `7z x iso` extracts everything, which is
                # slower and cannot be ignored by any build. A virtio-win ISO is 877 MB and this only
                # runs when the patterned form produced nothing.
                subprocess.run(["7z", "x", "-y", f"-o{winpe}", virtio_iso],
                               capture_output=True, text=True)
                source = find_tree(winpe, member_dir)
            if source is None:
                continue
            # ONE TREE, FLAT, AND NOTHING ELSE UNDER THE DRIVER'S NAME.
            #
            # MEASURED ON A LOCAL ltsc INSTALL, 2026-11-24. The CD built for `win11iot-ltsc` carried,
            # beside the flattened files it meant to ship:
            #
            #	$WinPEDriver$/viostor/2k12/amd64/viostor.sys
            #	$WinPEDriver$/viostor/2k12R2/amd64/viostor.sys
            #	$WinPEDriver$/viostor/2k16/amd64/...        (and every other release)
            #
            # and Setup answered
            #
            #	Windows installation encountered an unexpected error. Error code: 0x0000A000 - 0x40031
            #
            # windowsPE LOADS EVERY .inf IT FINDS under $WinPEDriver$. A directory holding the same
            # driver for a dozen Windows releases is a dozen candidates for one device, and the one
            # that wins can be a tree built for a different kernel - which is what 0x40031 reports.
            #
            # THE OLD LINE REMOVED ONLY THE VERSION JUST USED - which had already been moved away, so
            # it removed nothing and left every other tree in place.
            #
            # SO THE DRIVER DIRECTORY IS CLEARED AND REBUILT FROM THE ONE CHOSEN TREE: files at
            # `$WinPEDriver$/<driver>/<files>`, and no release directory anywhere beneath it.
            target = os.path.join(winpe, driver)
            # THE CHOSEN TREE IS MOVED TO A SCRATCH NAME FIRST, because it lives INSIDE the directory
            # about to be cleared: `source` is `<target>/<version>/amd64`, so deleting `target` would
            # delete the files this loop is about to move.
            staged = os.path.join(winpe, "_staged_" + driver)
            shutil.rmtree(staged, ignore_errors=True)
            shutil.copytree(source, staged)
            shutil.rmtree(target, ignore_errors=True)
            os.makedirs(target, exist_ok=True)
            for entry in sorted(os.listdir(staged)):
                os.replace(os.path.join(staged, entry), os.path.join(target, entry))
            shutil.rmtree(staged, ignore_errors=True)
            found.append(f"{driver}({version})")
            break

    if not found:
        # THE DIAGNOSIS IS IN THE MESSAGE, BECAUSE THIS FAILURE HAS THREE POSSIBLE CAUSES AND THEY ARE
        # INDISTINGUISHABLE FROM THE SENTENCE ABOVE. It was "the medium is not readable" twice and
        # "the extraction wrote nothing" once, and each needed a different fix.
        want = [f"{d}/{v}/amd64" for d in DRIVERS for v in versions]
        present = [w for w in want if any(m.lower() == w.lower() for m in members)]
        wrote = sorted(members_written(winpe))
        raise SystemExit(
            "no drivers were extracted from %s.\n"
            "  7z: %s\n"
            "  members listed: %d\n"
            "  the directories it was asked for, and whether the medium has them:\n%s\n"
            "  what the extraction actually wrote (%d file(s)):\n%s\n"
            "  Without viostor, windowsPE cannot see the virtio disk and Setup stops at a dialog "
            "nobody clicks"
            % (virtio_iso, seven_zip_version(), len(members),
               "\n".join("    %-24s %s" % (w, "present" if w in present else "ABSENT") for w in want),
               len(wrote),
               "\n".join("    " + w for w in wrote[:12]) or "    (nothing)"))
    # EVERYTHING ELSE UNDER `$WinPEDriver$` GOES, and this is the other half of the `0x40031` fix.
    #
    # The `7z x` fallback above extracts the WHOLE virtio-win ISO when the patterned form produces
    # nothing, which lays down every driver the medium carries - `fwcfg`, `pvpanic`, `vioserial`,
    # `qxl`, and a release directory under each. windowsPE loads every `.inf` it finds there, so the
    # CD was offering Windows a dozen drivers this walk never asked for.
    #
    # MEASURED: the first CD built this way listed `$WinPEDriver$/fwcfg/w11`,
    # `$WinPEDriver$/pvpanic/2k25` and a release tree under each of the four drivers that WERE
    # wanted. Setup answered 0x40031 before writing a byte to the disk - the same failure as the
    # release directories inside a wanted driver, from the sibling direction.
    #
    # THE FOUR NAMES IN `DRIVERS` ARE THE CONTRACT: windowsPE needs exactly the disk, the scsi
    # controller, the network card and the balloon driver. Anything else is a device this repository
    # does not attach, and a file Setup may pick instead of the one that matches the guest.
    for entry in sorted(os.listdir(winpe)):
        if entry not in DRIVERS:
            victim = os.path.join(winpe, entry)
            if os.path.isdir(victim):
                shutil.rmtree(victim, ignore_errors=True)
            else:
                os.remove(victim)
    return found


def build(template, virtio_iso, out, label, values, versions=DRIVER_VERSIONS):
    if not os.path.isfile(template):
        raise SystemExit(f"no answer file at {template}")
    if not shutil.which("xorriso"):
        raise SystemExit("xorriso is not installed; the answer CD is an ISO9660 image with a "
                         "Joliet tree, and building one by hand truncates filenames")

    stage = tempfile.mkdtemp(prefix="answeriso-")
    try:
        with open(template, encoding="utf-8") as f:
            text = substitute(f.read(), values)

        # WINDOWS .cmd FILES MUST BE CRLF, BUT THIS FILE IS .xml - which has no such requirement,
        # and rewriting it only risks a BOM or an encoding question. The engine's builder made the
        # same choice (it normalised CRLF to LF), so the bytes on the CD match what it produced.
        text = text.replace("\r\n", "\n")
        with open(os.path.join(stage, "Autounattend.xml"), "w", encoding="utf-8") as f:
            f.write(text)

        found = extract_drivers(virtio_iso, stage, versions)
        print(f"  drivers on the answer CD: {', '.join(found)}")

        # THE AGENT IS INSTALLED BY `FirstLogonCommands` IN THE TEMPLATE, not by a specialize
        # step and not by `$OEM$`: MEASURED on four runs, an agent install during specialize
        # makes Setup answer "The computer restarted unexpectedly..." at 58%, and Windows only
        # copies `$OEM$` off the MEDIUM IT IS INSTALLING FROM - this answer CD is a second disc,
        # so a `$OEM$` tree here reaches nothing. `FirstLogonCommands` is the documented path for
        # a second disc, and it runs after the install is declared complete.

        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        # xorriso refuses an existing output, and a stale one would be published with a fresh log
        # line saying it was rebuilt.
        if os.path.exists(out):
            os.remove(out)

        print(f"  building the answer ISO -> {out}")
        # THE NATIVE xorriso FORM, NOT `-as mkisofs`, so the bytes match what the engine's builder
        # produced for the same inputs - `-map` on a directory inserts its whole subtree and "/"
        # puts the file at the image root, which is where Setup looks. Joliet lets Windows read the
        # long driver names. THERE IS NO `-rock`: Rock Ridge is on by default and asking for it is an
        # error rather than a no-op.
        run(["xorriso", "-outdev", out, "-volid", label, "-joliet", "on",
             "-map", stage, "/", "-commit"])

        size = os.path.getsize(out)
        # A 448 KB ISO IS THE FAILURE THIS CHECK EXISTS TO AVOID: a boot record with the answer file
        # and none of the installer's drivers.
        if size < 100 << 10:
            raise SystemExit(f"the answer ISO is {size} bytes, which is smaller than an ISO9660 "
                             f"volume with one file and a driver tree; xorriso wrote a boot "
                             f"record only")
        print(f"  {os.path.basename(out)}: {size >> 10} KiB")
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def install_from_block(metadata, profile):
    """The `<InstallFrom>` block, or NOTHING for a medium that carries one image.

    MEASURED BY HAND ON THE POD, 2026-11-24, and it is the answer to a failure this repository has
    carried for weeks. The IoT LTSC evaluation medium carries exactly one image and no product key is
    sent; with `<InstallFrom>/IMAGE/INDEX 1</InstallFrom>` Setup answered

        Windows installation encountered an unexpected error. Error code: 0x0000A000 - 0x40031

    before writing a byte to the disk, and every explanation under `0x40031` - a wrong key, a wrong
    index, a stray driver - was wrong. Removing the WHOLE `<InstallFrom>` block, and nothing else,
    produced an install that ran: 28%, 83%, and the disk grew past 9 GiB.

    `0x40031` is the code Setup uses when the edition it is ASKED FOR cannot be matched against the
    medium. On a single-image evaluation disc the request itself is the problem: there is nothing to
    select, and asking for `INDEX 1` makes Setup validate a selection where it would otherwise use the
    only image it has.

    SO A PROFILE THAT SAYS `"single_image": True` GETS NO SELECTOR AT ALL. Consumer media keep theirs -
    Windows 11 Pro is one of eleven images and something has to choose it.
    """
    if profile.get("single_image"):
        return ""
    return ("          <InstallFrom>\n" + metadata + "\n          </InstallFrom>")

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--template", required=False, help="the Autounattend.xml to render")
    ap.add_argument("--virtio-iso", required=False, help="the virtio-win ISO the drivers come from")
    ap.add_argument("--out", required=False, help="the ISO to write")
    ap.add_argument("--label", default="ANSWER", help="the ISO's volume name")
    ap.add_argument("--profile", required=True, choices=sorted(PROFILES),
                    help="which Windows family this answer CD is for: the product key, the "
                         "architecture and whether the TPM bypasses belong in it")
    # ASK ONE QUESTION AND EXIT, SO A CALLER CAN CHECK THE SELECTOR DECISION WITHOUT BUILDING.
    #
    # `artifacts-publish.yml` unpacks the ISO it just wrote and reads `/IMAGE/INDEX` back out of the
    # answer file, so that a selector which does not resolve fails at build time rather than at
    # Setup's picker. A SINGLE-IMAGE MEDIUM HAS NO SELECTOR BY DESIGN - `install_from_block` returns
    # nothing for it, because `/IMAGE/INDEX 1` on a one-image evaluation disc is what produces
    # `0x0000A000 - 0x40031` - so the read-back has to be able to ask "was no selector correct here",
    # and the only place that answer lives is this profile.
    #
    # EXIT 0 MEANS "THIS MEDIUM IS SUPPOSED TO HAVE NO SELECTOR", 1 MEANS "IT IS NOT".
    ap.add_argument("--xml-only", action="store_true",
                    help="render ONLY the Autounattend.xml to --out (no drivers, no ISO). Used by the "
                         "Server 2025 medium, which embeds the answer at its ROOT instead of shipping "
                         "a second answer CD (Server WinPE does not scan the separate CD).")
    ap.add_argument("--explain-selector", action="store_true",
                    help="print whether this profile's medium is single-image and exit 0 if so, "
                         "without building anything")
    # THE EDITION SELECTOR COMES FROM THE MEDIUM, NEVER FROM THIS FILE. One of these two is required,
    # because a template with neither leaves Setup on its image-picker page inside an install nobody
    # is watching.
    sel = ap.add_mutually_exclusive_group(required=False)
    sel.add_argument("--index", type=int,
                     help="the /IMAGE/INDEX to install - the number scripts/wim-editions.py "
                          "printed for this ISO")
    sel.add_argument("--want",
                     help="the /IMAGE/NAME to install - used by Server, whose medium names its "
                          "images instead of numbering them")
    ap.add_argument("--single-image", action="store_true",
                    help="the medium carries ONE image, so write no /IMAGE selector at all - see "
                         "`install_from_block` for the 0x40031 this avoids on an evaluation disc")
    args = ap.parse_args()
    if args.explain_selector:
        single = bool(PROFILES[args.profile].get("single_image"))
        print("%s: single_image=%s" % (args.profile, single))
        raise SystemExit(0 if single else 1)
    _need = ("template", "out") if args.xml_only else ("template", "virtio_iso", "out")
    for required in _need:
        if getattr(args, required) is None:
            raise SystemExit("--%s is required unless --explain-selector is given"
                             % required.replace("_", "-"))
    if not args.single_image and args.index is None and not args.want:
        raise SystemExit("one of --index, --want or --single-image is required: without a selector "
                         "Setup stops on its image picker, and an evaluation disc answers 0x40031 "
                         "when it is given one it cannot match")

    profile = dict(PROFILES[args.profile])
    values = dict(IDENTITY)
    # AN EMPTY KEY OMITS THE ELEMENT - see the template's note on 0x40031. `substitute` replaces the
    # placeholder with the string, so `""` leaves a blank line where an evaluation disc wants no key.
    if profile["key"]:
        values["__PRODUCT_KEY_BLOCK__"] = (
            "<ProductKey>\n"
            "            <Key>%s</Key>\n"
            "            <WillShowUI>Never</WillShowUI>\n"
            "          </ProductKey>" % profile["key"])
    else:
        values["__PRODUCT_KEY_BLOCK__"] = ""
    values["__ARCH__"] = profile["arch"]
    # AN EMPTY REPLACEMENT DELETES THE ELEMENT, and that is the whole point: `substitute` replaces
    # the placeholder with the string, so "" leaves a blank line where a family does not need the
    # TPM bypasses - which is what "absent" has to look like in a file this one generates.
    values["__LABCONFIG__"] = LABCONFIG if profile["labconfig"] else ""

    if args.single_image:
        values["__IMAGE_SELECTOR__"] = ""
        selection = "no selector (single-image medium)"
    elif args.index is not None:
        if args.index < 1:
            raise SystemExit("--index must be 1 or more; %d is not an image index" % args.index)
        # AN INDEX IS A SELECTOR, NOT AN EDITION NAME. Setup matches the number against the medium's
        # own list, so a wrong number installs a different edition or fails - which is why the caller
        # is expected to have got it from wim-editions.py rather than from this repository.
        values["__IMAGE_SELECTOR__"] = install_from_block(
            "            <MetaData wcm:action=\"add\">\n"
            "              <Key>/IMAGE/INDEX</Key>\n"
            "              <Value>%d</Value>\n"
            "            </MetaData>" % args.index,
            profile)
        selection = "index %d" % args.index
    else:
        want = args.want.strip()
        if not want:
            raise SystemExit("--want is empty; it must name an image")
        # XML-ESCAPED, because an image name can contain `&` (Windows 11 "IoT Enterprise LTSC" does
        # not, but a localized name may) and an unescaped one is a file Setup cannot parse.
        escaped = (want.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
        values["__IMAGE_SELECTOR__"] = install_from_block(
            "            <MetaData wcm:action=\"add\">\n"
            "              <Key>/IMAGE/NAME</Key>\n"
            "              <Value>%s</Value>\n"
            "            </MetaData>" % escaped,
            profile)
        selection = "name %r" % want

    print("  profile %s: %s, %s" % (args.profile, profile["key"], selection))
    if args.xml_only:
        if not args.template or not args.out:
            raise SystemExit("--xml-only needs --template and --out")
        with open(args.template, encoding="utf-8") as f:
            text = substitute(f.read(), values)
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text.replace("\r\n", "\n"))
        print("  wrote %s (%d bytes)" % (args.out, os.path.getsize(args.out)))
        return
    build(args.template, args.virtio_iso, args.out, args.label, values,
          profile.get("drivers", DRIVER_VERSIONS))


if __name__ == "__main__":
    main()
