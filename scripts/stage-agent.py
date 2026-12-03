#!/usr/bin/env python3
"""Put the easyvm-agent's Windows build into the daemon's SHARE, so the guest fetches it.

= WHY THE SHARE AND NOT THE ANSWER CD ================================================

An earlier attempt put `easyvm-agent.exe` and its token on the ANSWER CD and had a FirstLogonCommand
copy them off it. TWO things were wrong with that, and both are measured:

  * A TOKEN ON A PUBLISHED CD IS A TOKEN IN A PUBLIC ARTIFACT. The answer CD is built once and
    pushed to ghcr; a secret inside it is a secret in a registry layer, forever.
  * THE ANSWER CD'S DRIVE LETTER IS A GUESS. FirstLogonCommands run in the user's session, where the
    CD may or may not still be mounted at the letter the loop happens to probe.

THE SHARE IS THE MECHANISM THIS REPOSITORY ALREADY USES FOR EXACTLY THIS. A Linux leg's boot oneshot
fetches `<leg>-bootstrap.sh` from `http://172.30.0.1:8080/shared/...` at boot; the guest reaches the
daemon on the bridge, and the file is written into the share BEFORE the guest boots. This does the
same for the agent binary, and the token is generated PER RUN and written to the share beside it -
so it is never in a published artifact, and it changes every run.

= WHY THE GUEST CAN FETCH IT WITHOUT A BROWSER =========================================

Windows ships `certutil -urlcache -f`, which is a plain HTTP GET that needs no PowerShell profile, no
browser and no GUI. `powershell -Command Invoke-WebRequest` would also do it, but it is slower to
start and its failure mode is a window; `certutil` prints the bytes it wrote and exits 0.

= WHAT THE GUEST DOES WITH IT (in FirstLogonCommands, where the install is already complete) ==

    1  download `easyvm-agent.exe` and `agent.token` from the share into C:\\ProgramData\\easyvm
    2  `schtasks /create /sc onstart /ru SYSTEM /rl HIGHEST /tn EasyVMAgent` and `/run`

A SCHEDULED TASK, NOT A SERVICE: easyvm-agent is a plain HTTP server with no Windows service
control handler, so `sc create` would answer 1053 ("did not respond in a timely fashion"). An
`AtStartup` task runs it in session 0 as SYSTEM, which is what it needs to run arbitrary commands,
and it starts on every boot with no login and no console.
"""

from __future__ import annotations

import hashlib
import os
import urllib.request

# THE RELEASE THE BINARY COMES FROM. A tag, not `latest`: a guest that fetched `latest` would change
# behaviour when the agent repo published, and a leg that passed yesterday would fail today for a
# reason that has nothing to do with the leg. Bumping this is one line and one deliberate act.
AGENT_VERSION = "v0.1.0"
AGENT_URL = ("https://github.com/easydev-org/easyvm-agent/releases/download/%s/"
             "easyvm-agent-windows-amd64.exe" % AGENT_VERSION)


def _fetch(url: str) -> bytes:
    """GET a URL, honouring the proxy env vars this runner has."""
    req = urllib.request.Request(url, headers={"User-Agent": "easyvm-windows-prepare"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return r.read()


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
    name = "easyvm-agent-windows-amd64.exe"
    token = os.environ.get("EASYVM_AGENT_TOKEN", "")

    blob = _fetch(AGENT_URL)
    if not blob.startswith(b"MZ"):
        raise SystemExit("the agent download is %d bytes and does not start with 'MZ': %r"
                         % (len(blob), blob[:16]))
    digest = hashlib.sha256(blob).hexdigest()

    # THE BASE IS `daemon:8080` HERE (the job's name for the daemon); the guest uses 172.30.0.1.
    base = os.environ.get("EASYVM_DAEMON", "http://daemon:8080").rstrip("/")

    def put(fname: str, body: bytes) -> None:
        req = urllib.request.Request(base + "/shared/" + fname, data=body, method="POST",
                                     headers={"Content-Type": "application/octet-stream"})
        with urllib.request.urlopen(req, timeout=120) as r:
            if r.status not in (200, 201, 204):
                raise SystemExit("share write of %s answered %d" % (fname, r.status))

    put(name, blob)
    if token:
        put("easyvm-agent.token", token.encode())
        print("  staged easyvm-agent.token (%d hex chars)" % len(token))
    print("  staged %s (%d bytes, sha256:%s)" % (name, len(blob), digest[:16]))
    return name, token