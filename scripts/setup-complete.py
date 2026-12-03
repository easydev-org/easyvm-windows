#!/usr/bin/env python3
"""Write the SetupComplete.cmd the answer CD carries, and nothing else.

= WHY THE AGENT IS INSTALLED HERE RATHER THAN IN `specialize` ======================

Specialize is BEFORE the image is finished: it runs while Setup still owns the disk and still
decides whether the install succeeded. MEASURED on four runs - 46990649928, 46990666378,
47003615782 and the one at f9edead - every leg that carried the agent's commands in a specialize
RunSynchronousCommand stopped at the SAME place:

    0% ... 33% ... 42% ... 55% ... 58% ... 'The computer restarted unexpectedly or encountered
                                            an unexpected error. To install Windows, click OK.'

58% is specialize. A driver install (`pnputil`) and an MSI install (`msiexec`) each want to restart
the machine, or write to a hive Setup is still committing, and one of them loses that race. `exit
/b 0` did not help (the step already returned 0), and `start /b` did not help (the child still
touched the disk while Setup was finalising it). The fault is WHERE the agent is installed, not how
the command is written.

= `SetupComplete.cmd` IS THE PLACE MICROSOFT DEFINES FOR THIS ====================

    %WINDIR%\\Setup\\Scripts\\SetupComplete.cmd

Windows Setup runs it ONCE, after the image is applied and after specialize, as SYSTEM, and its exit
status is NOT part of the install's success. That is exactly the contract an optional post-install
customisation wants: if every line here fails, the guest still installs and still boots; the smoke
then reads C:\\Windows\\Temp\\qga-install.log instead of a half-installed machine.

= HOW IT REACHES THE GUEST ========================================================

Setup copies `$OEM$\\$$\\Setup\\Scripts\\*` from the installation media into `%WINDIR%` and then runs
`SetupComplete.cmd` from there. That `$OEM$` tree lives on a CD the guest has at install time - the
answer CD - so this writes it beside `Autounattend.xml` and `build-answer.py` puts it on the ISO.

THE DRIVE IS THE ANSWER CD'S OWN. `%~d0` is the drive `SetupComplete.cmd` is running FROM, and
because Setup copies `$OEM$` off the answer CD, that is where `virtio-win` sits too - the two are
mounted together. Ten candidates of headroom are appended for the case where they are not.
"""

from __future__ import annotations

import os

# `%~d0` IS THE ANSWER CD. The virtio-win medium is mounted beside it, and the install script
# attaches it as a second USB CD-ROM, so its letter is D:..M: in every layout measured.
DRIVE_CANDIDATES = "%~d0 D E F G H I J K L M"

SCRIPT = r"""@echo off
REM = THE QEMU GUEST AGENT, INSTALLED AFTER SETUP HAS FINISHED ====================
REM
REM Windows Setup runs this file ONCE, after the image is applied and after specialize,
REM as SYSTEM, and its exit status does not fail the install. That is the whole reason
REM the agent is installed HERE and not in a specialize RunSynchronousCommand: measured
REM four times, a driver or MSI install during specialize makes Windows answer
REM   "The computer restarted unexpectedly or encountered an unexpected error."
REM at 58%, and the guest never finishes installing.
REM
REM WHAT IT DOES: bind the virtio-serial port driver, install qemu-ga, set it to start
REM automatically, start it now, and record every step in one log. THE LOG IS THE POINT -
REM a smoke that cannot reach the agent is diagnosed from this file instead of guessed at.

set LOG=C:\Windows\Temp\qga-install.log
echo === SetupComplete.cmd %DATE% %TIME% >> "%LOG%"

REM THE PORT DRIVER FIRST, OR THE AGENT INSTALLS AND HAS NOWHERE TO TALK.
REM One INF, not `pnputil /subdirs`: the medium carries a copy for every Windows release
REM and installing all of them takes longer than Setup's own clock allows.
for %%d in (__DRIVES__) do (
  if exist "%%d\vioserial\w10\amd64\vioser.inf" (
    echo === vioserial on %%d >> "%LOG%"
    pnputil.exe /add-driver "%%d\vioserial\w10\amd64\vioser.inf" /install >> "%LOG%" 2>&1
  )
)

REM THEN THE AGENT ITSELF. `/qn` registers the service and leaves it STOPPED; the two `sc`
REM lines below are what actually make it answer a `guest-ping`.
for %%d in (__DRIVES__) do (
  if exist "%%d\guest-agent\qemu-ga-x86_64.msi" (
    echo === qemu-ga MSI on %%d >> "%LOG%"
    msiexec.exe /i "%%d\guest-agent\qemu-ga-x86_64.msi" /qn /norestart /l*v C:\Windows\Temp\qga-msi.log >> "%LOG%" 2>&1
  )
)

sc.exe config QEMU-GA start= auto >> "%LOG%" 2>&1
sc.exe start  QEMU-GA              >> "%LOG%" 2>&1
sc.exe query  QEMU-GA              >> "%LOG%" 2>&1
echo === done %DATE% %TIME% >> "%LOG%"
"""


def write(stage: str) -> str:
    """Create `$OEM$/$$/Setup/Scripts/SetupComplete.cmd` under `stage`; return its path.

    The path is the one Windows Setup copies INTO `%WINDIR%`, so a `-map stage /` ISO puts it at
    `/$OEM$/$$/Setup/Scripts/SetupComplete.cmd`, which is where Setup looks for it.
    """
    script_dir = os.path.join(stage, "$OEM$", "$$", "Setup", "Scripts")
    os.makedirs(script_dir, exist_ok=True)
    text = SCRIPT.replace("__DRIVES__", DRIVE_CANDIDATES)
    # A .cmd IS RUN BY cmd.exe, so it MUST be CRLF: a file with bare LF is a file whose
    # `for %%d in (...)` loop Windows may read as one long line. This is the ONE file here
    # where the line endings matter.
    text = text.replace("\r\n", "\n").replace("\n", "\r\n")
    path = os.path.join(script_dir, "SetupComplete.cmd")
    with open(path, "w", encoding="ascii", newline="") as f:
        f.write(text)
    return path