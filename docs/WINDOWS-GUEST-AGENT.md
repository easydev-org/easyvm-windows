# Reaching a Windows guest with no GUI, no terminal and no qemu-guest-agent

The three Windows legs (`windows-10`, `windows-ltsc`, `windows-11`) end with a disk that must accept
commands from the host. There is no sshd in the guest, no account to log in with, and
`qemu-guest-agent` never worked there. What follows is the mechanism that does, and the four wrong
answers that were measured before it.

## The mechanism: easyvm-agent, started by SetupComplete.cmd

```
Windows medium (rebuilt ISO)
└── sources/
    └── $OEM$/$$/Setup/Scripts/SetupComplete.cmd     ← written by scripts/strip-anykey.py
        ├── powershell -Command Invoke-WebRequest → C:\Windows\Temp\easyvm\easyvm-agent.exe
        ├── netsh advfirewall set allprofiles state off
        ├── schtasks /create /tn EasyVMAgent /sc onstart /ru SYSTEM /rl HIGHEST
        ├── schtasks /run  /tn EasyVMAgent
        └── powershell -Command Invoke-WebRequest -Method Post → share/guest-setupcomplete.log
```

`easyvm-agent` (github.com/easydev-org/easyvm-agent, v0.1.0) is one static Go binary serving
`/healthz`, `/exec`, `/files`, `/file`, `/shutdown`. The host reaches it with the daemon's `agent`
command, which proxies one HTTP request to `172.30.0.2:47590` over the tap bridge the daemon owns.

Verified (run 47143663169, windows-10 install PASSED in 990 s):

```
agent /healthz (HTTP 200 '{"ok":true,"root":false,"version":"v0.1.0"}')
agent /exec ver (HTTP 200 '{"code":0,"stderr":"","stdout":"\r\nMicrosoft Windows [Version 10.0.19045.2965]\r\n"}')
```

## The four wrong answers, each measured

| where the agent install was put | what happened | run |
|---|---|---|
| `specialize` `RunSynchronousCommand`, driver + MSI | install dies at 58%, "The computer restarted unexpectedly" | 4 runs |
| `specialize`, `certutil` + `schtasks` only | install still dies, at 42% | 47086945409 |
| `specialize`, one 271-char `reg add` | no crash, but 'Getting ready' for 21+ minutes | 47101534521 |
| `FirstLogonCommands` (oobeSystem) | NEVER RUNS under this file's `AutoLogon` 65432 | 47074034996 |
| `$OEM$` at the **medium root** | never read | 3 rounds |
| `$OEM$` under **`sources/`** | **runs** - and proves the rest of the chain | 47118999662 |

The last two are the important pair. `$OEM$` is looked for **beside `install.wim`**, i.e. inside
`sources/`, because that directory is what Setup treats as its installation source. At the medium
root it is silently ignored - and "silently" is why three rounds went by without a diagnosis.

## The two runtime faults, also measured

Read back out of the PUBLISHED disk's `C:\Windows\Temp\easyvm-agent.log` after the script finally ran:

```
=== SetupComplete.cmd Thu 12/03/2026 15:10:37.06
Access is denied.
download FAILED
Ok.                                    ← netsh: firewall off
SUCCESS: ... task created
SUCCESS: ... task run
=== done
```

**1. `certutil` cannot download as SYSTEM during Setup.** It stages the transfer through
`%LOCALAPPDATA%\Microsoft\Windows\INetCache`, and SYSTEM has no user profile at that point. The
destination was writable (the log itself was written there) and the network was fine (the script's
own final `Invoke-WebRequest -Method Post` reached the host share, which is how the log was readable
at all). `Invoke-WebRequest -OutFile` writes straight to the path and does not use INetCache.

**2. A scheduled task, not a service.** `easyvm-agent` has no Windows service-control handler, so
`sc create` answers 1053 ("did not respond in a timely fashion"). `schtasks /sc onstart /ru SYSTEM
/rl HIGHEST` runs it in session 0 on every boot with no login, which is what running arbitrary
commands needs.

## What the answer file does and does not contain

The answer file's `specialize` pass is **Orders 1-5 only** - the five registry/bcdedit writes every
green leg in this repository carries. `easyvm-agent` does not appear in it. Every attempt to put work
there either killed the install or stretched the pass to twenty-plus minutes, so the answer file is
left alone and the work happens in a script that Setup runs after the image is applied.

`FirstLogonCommands` is not used either: under `AutoLogon` with `LogonCount 65432` it never fires,
and it does not need to - SetupComplete runs earlier and as SYSTEM.

## Reading the guest's own log when something fails

`SetupComplete.cmd` POSTs its log to `/shared/guest-setupcomplete.log`, and both the install stage and
the smoke stage print it before they judge anything. That is what turned "the agent did not answer"
into `Access is denied` and then into a fix. A published disk also keeps the log at
`C:\Windows\Temp\easyvm-agent.log`, readable offline by unpacking the sparse raw and its NTFS
partition (`7z x disk.raw`, then the `Basic data partition.ntfs` member).