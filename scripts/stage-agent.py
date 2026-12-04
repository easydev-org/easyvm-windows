#!/usr/bin/env python3
"""Put the easyvm-agent's Windows build into the daemon's SHARE, so the guest fetches it.

= WHY THE SHARE AND NOT THE ANSWER CD ================================================

An earlier attempt put `easyvm-agent.exe` on the ANSWER CD and had a FirstLogonCommand copy it off.
TWO things were wrong, both measured: a token (or any secret) on a published CD is a secret in a
registry layer forever; and FirstLogonCommands run in the USER's session, where the CD's drive letter
is a guess.

THE SHARE IS THE MECHANISM THIS REPOSITORY ALREADY USES. A Linux leg's boot oneshot fetches
`<leg>-bootstrap.sh` from `http://172.30.0.1:8080/shared/...` at boot; the guest reaches the daemon
on the bridge, and the file is written into the share BEFORE the guest boots. This does the same for
the agent binary.

= WHERE THE BINARY COMES FROM: ghcr, LIKE EVERY OTHER INPUT ===========================

NOT github.com/releases. MEASURED on run 47042527933: the runner's container has no route to
github.com, so `urlopen(releases...)` failed with `ConnectionResetError: [Errno 104] Connection reset
by peer` and the leg died in its install stage. Every other input this project uses comes from ghcr,
which the runner CAN reach, so the agent is published there too:

    easydev-org/easyvm-windows:easyvm-agent-windows

one file, `application/vnd.easydev.artifact`, exactly the shape `pull-artifact.sh` reads. It is
`easyvm-agent`'s `v0.1.0` Windows build, sha256-pinned in AGENT_SHA so a replaced tag is refused.
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import urllib.request

# THE TAG HOLDS THE AGENT'S `windows-virtio-serial` BUILD: the same agent, plus its own protocol on
# the virtio-serial port (`-virtio-serial`), so `exec` has no network surface at all. The digest is
# the SHA-256 of those bytes, so a re-pushed tag with different bytes is refused here rather than
# booted into a guest.
AGENT_REPO = "easydev-org/easyvm-windows"
AGENT_TAG = "easyvm-agent-windows"
AGENT_SHA = "ae9e6db1a813085c439af85986fe48cb04610ffe15535d37d1ed6ff52bdf3743"
AGENT_NAME = "easyvm-agent-windows-amd64.exe"


def _sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def shell_pull(dest: pathlib.Path) -> bytes:
    """Pull the agent through `.github/pull-artifact.sh`, which resumes and needs only ghcr.

    = EVERY STEP PRINTS, AND THE SUBPROCESS HAS A DEADLINE ============================

    MEASURED on run 47048799911: the walkthrough's check-run held NO OUTPUT for six minutes while
    three legs sat there. The cause was not log-stream - it was this function, called BEFORE the
    first `log_step`, so a stall here printed nothing at all, plus `pull-artifact.sh`'s `curl`, which
    has NO `--max-time` and waits forever on a connection that stops answering.

    So: say what is about to happen, bound it, and keep the subprocess's own output, because its
    lines - `=== manifest`, `layer sha256:...`, `attempt 1/8` - are the diagnosis when it fails.
    """
    import subprocess
    import sys
    here = pathlib.Path(__file__).resolve().parent.parent
    repo = os.environ.get("EASYVM_PUBLISH_REPOSITORY", "easydev-org/easyvm-windows")
    script = here / ".github" / "pull-artifact.sh"
    print("  pulling %s:%s from ghcr (sha256-pinned) ..." % (repo, AGENT_TAG), flush=True)
    # 300 s IS THREE MINUTES OF A 5 MB FILE: generous for a slow registry, short enough that a
    # black-holed connection is a failure with a message rather than a silent six-minute hang.
    try:
        r = subprocess.run(["sh", str(script), "ghcr.io", repo, AGENT_TAG, str(dest)],
                           check=False, env=os.environ, timeout=300,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    except subprocess.TimeoutExpired:
        raise SystemExit("pulling %s:%s did not finish in 300s" % (repo, AGENT_TAG))
    for line in (r.stdout or "").splitlines()[-20:]:
        print("    " + line, flush=True)
    if r.returncode != 0:
        raise SystemExit("pull-artifact.sh exited %d for %s:%s" % (r.returncode, repo, AGENT_TAG))
    return dest.read_bytes()


def fetch_agent(work) -> pathlib.Path:
    """Download the agent into `work` (the PREPARE stage, which has GITHUB_TOKEN and ghcr).

    Returns the local path. `stage_agent` uses it when the file is not already there - it does NOT
    download, because the walkthrough's shell has no GITHUB_TOKEN (MEASURED on run 47043211281:
    `::error::GITHUB_TOKEN is empty; a private package needs it`, from inside pull-artifact.sh).
    """
    work = pathlib.Path(work)
    dest = work / AGENT_NAME
    if dest.exists() and _sha256(dest.read_bytes()) == AGENT_SHA:
        print("  %s already fetched (sha256:%s)" % (AGENT_NAME, AGENT_SHA[:16]))
        return dest
    raw = work / (AGENT_NAME + ".tag")
    blob = shell_pull(raw)
    got = _sha256(blob)
    if got != AGENT_SHA:
        raise SystemExit("%s:%s is sha256:%s, the pin is sha256:%s"
                         % (AGENT_REPO, AGENT_TAG, got, AGENT_SHA))
    if not blob.startswith(b"MZ"):
        raise SystemExit("%s does not start with 'MZ': %r - not a Windows executable"
                         % (AGENT_NAME, blob[:16]))
    dest.write_bytes(blob)
    print("  fetched %s (%d bytes, sha256:%s)" % (AGENT_NAME, len(blob), got[:16]))
    return dest


# THE GUEST-SIDE LAUNCHER, PUSHED TO THE SHARE WITH THE BINARY ========================
#
# THE REGISTRY VALUE MUST BE SHORT. MEASURED on run 47091876734 (windows-10): specialize spent
# TWENTY-FOUR minutes in 'Getting ready' when Order 6 was one `reg add` whose VALUE embedded a whole
# PowerShell command - against twelve minutes for the same medium with only Orders 1-5. The cost is
# reg.exe walking a long value full of quotes and metacharacters.
#
# So the RunOnce value is now SEVEN WORDS that name this file, and everything else lives here:
#
#     cmd /c certutil -urlcache -f <share>/easyvm-agent-setup.cmd %TEMP%\s.cmd && %TEMP%\s.cmd
#
# ...and this file does the download, the firewall, the task and the report.
LAUNCHER = r"""@echo off
set BASE=http://172.30.0.1:8080/shared
set DEST=C:\ProgramData\easyvm
set LOG=C:\Windows\Temp\easyvm-agent.log

if not exist "%DEST%" mkdir "%DEST%"
echo === setup %DATE% %TIME% >> "%LOG%"

certutil.exe -urlcache -f -split "%BASE%/easyvm-agent-windows-amd64.exe" "%DEST%\easyvm-agent.exe" >> "%LOG%" 2>&1
if exist "%DEST%\easyvm-agent.exe" (echo downloaded >> "%LOG%") else (echo download FAILED >> "%LOG%")

netsh.exe advfirewall set allprofiles state off >> "%LOG%" 2>&1

schtasks.exe /create /tn EasyVMAgent /sc onstart /ru SYSTEM /rl HIGHEST /tr "%DEST%\easyvm-agent.exe -port 47590" /f >> "%LOG%" 2>&1
schtasks.exe /run /tn EasyVMAgent >> "%LOG%" 2>&1
echo === done %DATE% %TIME% >> "%LOG%"

powershell.exe -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing -Method Post -Uri '%BASE%/guest-runonce.log' -InFile '%LOG%' -TimeoutSec 20 | Out-Null } catch { }"
"""


def stage_agent(work) -> tuple[str, str]:
    """Fetch the agent into the share; return (name, token) - token is "" unless one was asked for.

    `work` is the stage's work directory. The daemon's share is written over HTTP, exactly as
    `stage-python.yml` writes a bootstrap: `POST http://daemon:8080/shared/<name>`. The guest later
    reads the SAME file at `http://172.30.0.1:8080/shared/<name>` - the bridge address the guest
    has, because `daemon:8080` resolves only inside this job.

    = THE TOKEN IS OFF BY DEFAULT, AND THAT IS A DECISION ==========================

    The transport boundary is the tap: the guest is at 172.30.0.2 on a bridge only the daemon owns,
    and nothing routes to it. A per-run token would have to be readable by a smoke that runs in a
    DIFFERENT workflow run (a fresh share, a fresh token), so a token here would either be a fixed
    value - no better than the boundary - or break every smoke. `EASYVM_AGENT_TOKEN`, when set,
    stages a token as well and the answer file sets it; nothing in this repository sets it today.
    """
    work = pathlib.Path(work)
    local = work / AGENT_NAME
    if not local.exists():
        # NOT FETCHED YET - do it here. `GITHUB_TOKEN` is exported by stage-python.yml's walkthrough
        # step, so this works inside the walkthrough; see that step's comment for the run that
        # proved it did not before.
        fetch_agent(work)
    blob = local.read_bytes()
    got = _sha256(blob)
    token = os.environ.get("EASYVM_AGENT_TOKEN", "")

    # THE BASE IS `daemon:8080` HERE (the job's name for the daemon); the guest uses 172.30.0.1.
    base = os.environ.get("EASYVM_DAEMON", "http://daemon:8080").rstrip("/")

    def put(fname: str, body: bytes) -> None:
        req = urllib.request.Request(base + "/shared/" + fname, data=body, method="POST",
                                     headers={"Content-Type": "application/octet-stream"})
        with urllib.request.urlopen(req, timeout=120) as r:
            if r.status not in (200, 201, 204):
                raise SystemExit("share write of %s answered %d" % (fname, r.status))

    put(AGENT_NAME, blob)
    # THE LAUNCHER, CRLF because cmd.exe reads a bare-LF .cmd as one long line.
    put("easyvm-agent-setup.cmd", LAUNCHER.replace("\n", "\r\n").encode("ascii"))
    if token:
        put("easyvm-agent.token", token.encode())
        print("  staged easyvm-agent.token (%d hex chars)" % len(token))
    print("  staged %s (%d bytes, sha256:%s)" % (AGENT_NAME, len(blob), got[:16]))
    return AGENT_NAME, token

# THE OLD NAME, FOR CALLERS THAT REACHED FOR IT BEFORE THIS FILE HAD TWO HALVES.
share_agent = stage_agent
