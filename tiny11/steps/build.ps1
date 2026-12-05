<#
.SYNOPSIS
    Build a tiny11 / tiny11core installation medium by SURGICALLY EDITING install.wim OFFLINE.

.DESCRIPTION
    = THIS IS THE REAL THING, AND "REAL" MEANS OFFLINE ==============================

    tiny11 and tiny11core are NOT a debloat that runs after Windows is installed. They are an
    OPERATION ON THE INSTALLATION SOURCE: `install.wim` is mounted as an image, packages are removed
    from it with DISM, its registry hives are edited while it is not running (`reg load`), and the
    result is recompressed and written back into a new ISO. The whole point is that the machine
    installs from a smaller image, so nothing that was removed is ever written to disk.

    That CANNOT be done from Linux with `wimlib-imagex`: removing a provisioned Appx package also
    deregisters it in the image's own COMPONENTS/SOFTWARE hives, and `reg load` needs a Windows
    kernel. That is why this script runs INSIDE a Windows guest, driven over easyvm-agent.

    = WHAT EACH PROFILE DOES =========================================================

      tiny11       the app set, Edge, OneDrive, the sponsored/OOBE registry, the telemetry task
                   definitions, then `StartComponentCleanup` (no /ResetBase) and a recompressed image.
                   Windows Update, Defender, WinRE and the component store all stay.

      core         tiny11 PLUS: optional system packages (IE optional, handwriting/OCR/speech
                   language features, MediaPlayer, WordPad, TabletPCMath, StepsRecorder, the
                   Defender client package, the wallpaper content pack), WinRE deleted, WinSxS cut
                   down to the servicing stack + Win32 side-by-side assemblies, Windows Update and
                   Defender disabled, and `/ResetBase`.

                   THE PRICE IS SERVICEABILITY AND IT IS REAL: after core, languages, features and
                   updates cannot be added back, because the component store that serves them is
                   gone. That is tiny11core's own documented trade, not a bug here.

    = HOW IT REPORTS ================================================================

    Every phase appends a timestamped line to `<Scratch>\build.log`, which the walkthrough tails.
    The last line is either

        TINY11-OK <bytes>      the ISO is built, verified and uploaded to the host share
        TINY11-FAIL <reason>   and the reason, so a failure is one grep away

    The serviced WIM is UPLOADED with `curl.exe -T -H "Expect:"`, which streams; it is not read into memory.

.NOTES
    Runs as SYSTEM (that is what easyvm-agent is). Needs no account, no desktop and no keystrokes.
#>

param(
    [string]$BuildProfile = "tiny11",
    [string]$IsoDrive = "",
    [string]$Scratch = "C:\tiny11",
    [string]$ShareUrl = "http://172.30.0.1:8080/shared/",
    [string]$Want = "Windows 11 Pro",
    # = -Native: WRITE THE SERVICED WIM LOCALLY, NO SHARE ================================
    #
    # Set by `tiny11-build.yml`'s `medium` job, which runs this ON A GITHUB WINDOWS RUNNER: there is
    # no daemon share to upload to, so the finished WIM is copied to `C:\tiny11\output.wim` and the
    # runner's `upload-artifact` step takes it. Without -Native the script uses the qemu/share path
    # (the old builder-VM design), kept because the flag is the only difference.
    [switch]$Native,
    # = -NoWinSxS: SKIP THE MANUAL WinSxS DIRECTORY PRUNE ================================
    #
    # MEASURED (core install run 47525106769): the full core medium - which manually deletes every
    # WinSxS directory except a version-specific keep-list - applies the image and then `Windows 11
    # installation has failed` with no code, i.e. Setup's post-apply phase found a component it needs
    # gone. The keep-list is tiny11builder's, written for a different build; on 26200 it is too small.
    # `/ResetBase` still prunes the component store substantially and is the documented core step; the
    # manual directory delete is the fragile, build-specific part. This switch lets the prune be
    # skipped (proven by an install) while the rest of core - WinRE, system packages, WU/Defender,
    # /ResetBase - stays.
    [switch]$NoWinSxS,
    # = -NoResetBase: DROP `/ResetBase` (THE IRREVERSIBLE, SUSPECTED-INSTALL-BREAKING STEP) ====
    #
    # MEASURED (installs 47525106769 full-prune, 47530508676 nosx): BOTH fail with "Windows 11
    # installation has failed" even after the manual WinSxS prune was skipped, so the prune is NOT the
    # cause. tiny11 PASSES with `StartComponentCleanup` and NO `/ResetBase`; core adds `/ResetBase`.
    # This switch isolates that one difference: core minus /ResetBase.
    [switch]$NoResetBase,
    # = -NoSysPkg: SKIP THE 37 OPTIONAL SYSTEM-PACKAGE REMOVALS =========================
    #
    # MEASURED: core still fails with neither the WinSxS prune nor /ResetBase (install 47535466718),
    # so the break is in the remaining deltas - most likely the system-package removals, where removing
    # a package whose component Setup's post-apply phase depends on gives "installation has failed" with
    # no code. This isolates section 6.
    [switch]$NoSysPkg,
    # = -NoWinRE: LEAVE WinRE ALONE ======================================================
    #
    # MEASURED: core still fails with no syspkg, no prune and no /ResetBase (install 47539437360), so
    # the break is in what core still does over tiny11: the WinRE handling (it replaces winre.wim with a
    # ZERO-BYTE file), the WU/Defender registry (harmless), or the Edge WebView WinSxS directory delete.
    # A 0-byte winre.wim is a prime suspect: Setup validates the recovery image during apply. This skips
    # section 8 entirely.
    [switch]$NoWinRE,
    # = -NoEdgeWV: SKIP THE manual edge-webview WinSxS DIRECTORY DELETE ==================
    #
    # This is the OTHER manual component-directory delete core does (section 7). It is the same class of
    # operation as the WinSxS prune and a second suspect for the apply-phase failure.
    [switch]$NoEdgeWV
)

# = THE CONFIG FILE THE WALKTHROUGH WRITES BESIDE THIS SCRIPT =========================
#
# Parameter names are fine, but the launcher is a `Start-Process` inside a bootstrap script, and a
# JSON file is one less quoting problem between `cmd.exe`, PowerShell and the agent's exec. The file
# WINS over the default parameters above, so the profile is a fact of the build, not of a command
# line someone can mistype.
$configPath = Join-Path $PSScriptRoot "config.json"
if (Test-Path $configPath) {
    $cfg = Get-Content -Raw -Path $configPath | ConvertFrom-Json
    if ($cfg.profile)   { $BuildProfile = $cfg.profile }
    if ($cfg.want)      { $Want = $cfg.want }
    if ($cfg.iso_drive) { $IsoDrive = $cfg.iso_drive }
    if ($cfg.share_url) { $ShareUrl = $cfg.share_url }
}

# = A WRONG PROFILE MUST FAIL, NOT SILENTLY BUILD THE DEFAULT ==========================
#
# MEASURED (core build run 47518828447): the workflow passed `-Profile core`, but this script's
# parameter is `-BuildProfile` (renamed from `$Profile`, which is a PowerShell automatic variable).
# An undeclared `-Profile` is accepted by `powershell -File` as a stray argument, NOT an error, so
# `$BuildProfile` stayed `tiny11` and the "core" build ran every core-only section FALSE - it produced
# a tiny11 image and published it as tiny11core. A silent wrong artifact is the worst outcome, so an
# unknown profile is fatal here.
if ($BuildProfile -notin @("tiny11", "core")) {
    Fail ("unknown profile '" + $BuildProfile + "' (must be tiny11 or core)")
}

$ErrorActionPreference = "Continue"
New-Item -ItemType Directory -Force -Path $Scratch | Out-Null
$Log = Join-Path $Scratch "build.log"
Remove-Item -Path $Log -Force -ErrorAction SilentlyContinue

# = SAY WRITES THE LOCAL LOG AND ALSO MIRRORS IT TO THE HOST SHARE ===================
#
# MEASURED (runs 47325474341, 47323636018 ...): the host's `build.log` tail over the agent froze - the
# check-run stopped at "watch build.log" while the job kept running, so the leg could not tell a
# long robocopy from a wedge. A guest that writes only to its OWN disk is a guest whose progress the
# host sees only through a channel that can lag.
#
# SO EVERY `Say` ALSO PUTS THE LAST LINE WHERE THE HOST CAN GET IT WITHOUT THE AGENT: the daemon
# serves `$HOME/shared` as HTTP, the guest can POST into it, and the host GETs it from
# `http://daemon:8080/shared/`. `tiny11-progress.txt` is that one line; `tail` on the host is a GET.
#
# THE POST IS BEST EFFORT: a share that is briefly unreachable must not kill the surgery, so its exit
# status is ignored. The SAME loop that wrote build.log keeps working if this does nothing.
$script:ShareUrl = $ShareUrl
function Say([string]$m) {
    $line = "[{0}] {1}" -f (Get-Date -Format "HH:mm:ss"), $m
    Add-Content -Path $Log -Value $line
    Write-Host $line
    # = THE MIRROR MUST NOT SLOW THE SURGERY =============================================
    #
    # MEASURED (run 47343557833): the mirror was a SYNCHRONOUS `curl -T` inside Say, and during the
    # Appx loop - one Say per package, ~1 s of curl each - it serialised the surgery behind its own
    # logging. `Start-Job` fires the POST and Say returns immediately; a mirror that is late or fails
    # costs nothing, because build.log (written every call, above) is the durable record.
    try {
        $curl = Join-Path $env:SystemRoot "System32\curl.exe"
        $tmp = Join-Path $Scratch ("progress-" + [guid]::NewGuid().ToString("N").Substring(0,6) + ".txt")
        Set-Content -Path $tmp -Value $line -Encoding ASCII
        Start-Job -ScriptBlock {
            param($c, $t, $u)
            & $c "-fsS" "--max-time" "20" "-T" $t $u 2>&1 | Out-Null
            Remove-Item -LiteralPath $t -Force -ErrorAction SilentlyContinue
        } -ArgumentList $curl, $tmp, ($script:ShareUrl + "tiny11-progress.txt") | Out-Null
        # KEEP THE JOB TABLE TIDY: completed fire-and-forget jobs are reaped here.
        Get-Job | Where-Object { $_.State -eq "Completed" } | Remove-Job -Force -ErrorAction SilentlyContinue
    } catch { }
}

function Fail([string]$m) {
    Say ("TINY11-FAIL " + $m)
    exit 1
}

# = DISM RETURNS ITS OWN WORDS, AND A PACKAGE THAT IS NOT THERE IS NOT A FAILURE ======
#
# MEASURED on the real medium: `Dism /Remove-ProvisionedAppxPackage` answers
#
#     Error: 0x800f0805  The specified package is not present in this image
#
# for a package that a different build of Windows shipped under a slightly different name. tiny11's
# list is written for 24H2/25H2 as they are at the time it is released, and a medium one build later
# will have moved one of them. A build that aborts on that is a build that only works on one ISO, so
# a per-package failure is COUNTED and the phase continues - the log says which ones.
$script:Removed = 0
$script:Missed = 0

function RemoveAppx([string]$name) {
    $out = & dism.exe /English /Image:$Mount /Remove-ProvisionedAppxPackage /PackageName:$name 2>&1
    if ($LASTEXITCODE -eq 0) {
        $script:Removed++
        Say ("  removed appx " + $name)
    } else {
        $script:Missed++
        $why = ($out | Select-String -Pattern "Error" | Select-Object -First 1)
        Say ("  skipped appx " + $name + "  (" + ("" + $why).Trim() + ")")
    }
}

function RemovePackage([string]$identity) {
    $out = & dism.exe /English /Image:$Mount /Remove-Package /PackageName:$identity 2>&1
    if ($LASTEXITCODE -eq 0) {
        $script:Removed++
        Say ("  removed package " + $identity)
    } else {
        $script:Missed++
        $why = ($out | Select-String -Pattern "Error" | Select-Object -First 1)
        Say ("  skipped package " + $identity + "  (" + ("" + $why).Trim() + ")")
    }
}

function SetReg([string]$path, [string]$name, [string]$type, [string]$value) {
    & reg.exe add $path /v $name /t $type /d $value /f 2>&1 | Out-Null
}

function DelReg([string]$path) {
    & reg.exe delete $path /f 2>&1 | Out-Null
}

# = "TAKE OWNERSHIP" IS NOT DECORATION =================================================
#
# The mounted image's files carry the ACLs of a SYSTEM-protected installation: `Remove-Item` on
# `Program Files (x86)\Microsoft\Edge` as SYSTEM answers "Access is denied" without it, because
# TrustedInstaller owns the tree and DISM's mount does not re-acl it. tiny11builder does the same two
# calls, and the order matters - takeown first, then icacls, then the delete.
function Take([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return }
    & takeown.exe /f $path /r /d Y 2>&1 | Out-Null
    & icacls.exe $path /grant "Administrators:(F)" /T /C /Q 2>&1 | Out-Null
    & icacls.exe $path /grant "SYSTEM:(F)" /T /C /Q 2>&1 | Out-Null
}

# ============================== THE BUILD ==============================

Say ("=== tiny11 build: profile=$BuildProfile want='$Want' scratch=$Scratch")
# = AN UNHANDLED EXCEPTION MUST STILL LEAVE A VERDICT ==================================
#
# MEASURED WHY: the walkthrough waits on `TINY11-OK`/`TINY11-FAIL` in C:\tiny11\build.log. A
# terminating error - a null reference, a path a locale spells differently, a cmdlet that is absent -
# ends the script WITHOUT running any `Fail`, so the log simply stops. The walkthrough has a `tasklist`
# liveness check for that, but a verdict is a far better diagnosis than "the process is gone". Only a
# catch sees a method-invocation exception; `-ErrorAction` does not.
try {
    # ---- 0. free space, because a WIM surgery needs ~25 GB and a failure here is opaque otherwise
    $c = Get-PSDrive C
    Say ("  C: free {0:N1} GiB of {1:N1} GiB" -f ($c.Free / 1GB), (($c.Free + $c.Used) / 1GB))
    if ($c.Free -lt 18GB) { Fail ("C: has only {0:N1} GiB free; the copy, the mount and the export need about 18" -f ($c.Free / 1GB)) }

    # ---- 1. find the medium
    if (-not $IsoDrive) {
    foreach ($letter in "DEFGHIJKLMNOPQRSTUVWXYZ".ToCharArray()) {
        $candidate = "${letter}:"
        if (Test-Path "$candidate\sources\install.wim") { $IsoDrive = $candidate; break }
    }
}
if (-not $IsoDrive) { Fail "no drive with \sources\install.wim; the medium is not attached" }
if (-not (Test-Path "$IsoDrive\sources\install.wim")) { Fail "$IsoDrive has no sources\install.wim" }
Say ("=== medium on {0}" -f $IsoDrive)

# ---- 2. copy the medium's tree: the WIM must be writable, and the ISO is built from a directory
$Tree = Join-Path $Scratch "tree"
$Mount = Join-Path $Scratch "mount"
if (Test-Path $Tree)   { Remove-Item -Path $Tree -Recurse -Force -ErrorAction SilentlyContinue }
if (Test-Path $Mount)  { & dism.exe /English /Unmount-Image /MountDir:$Mount /Discard 2>&1 | Out-Null; Remove-Item -Path $Mount -Recurse -Force -ErrorAction SilentlyContinue }
New-Item -ItemType Directory -Force -Path $Tree, $Mount | Out-Null
Say "=== copying the medium (about 6 GiB; this is the slowest single step that is not DISM)"
& robocopy.exe $IsoDrive $Tree /E /NFL /NDL /NJH /NJS /NP /R:2 /W:2 | Out-Null
# robocopy: 0-7 are success. Anything else is a copy that did not finish, and building an ISO out of
# half a tree produces a medium that fails at `sources/install.wim` with a confusing message.
if ($LASTEXITCODE -ge 8) { Fail ("robocopy exited " + $LASTEXITCODE) }
Say "=== copied"

# ---- 3. which image? BY NAME, because the index is a fact about the medium, not about Windows
$wim = Join-Path $Tree "sources\install.wim"
if (-not (Test-Path $wim)) { Fail "no install.wim in the copied tree" }
$info = & dism.exe /English /Get-WimInfo /WimFile:$wim 2>&1
$index = 0
$current = 0
$names = @()
foreach ($line in $info) {
if ($line -match '^\s*Index\s*:\s*(\d+)') { $current = [int]$Matches[1] }
elseif ($line -match '^\s*Name\s*:\s*(.+?)\s*$') {
    $nm = $Matches[1]
    $names += ("{0}={1}" -f $current, $nm)
    if ($current -eq 0) { $current = 0 }
    if ($nm -eq $Want -and $index -eq 0) { $index = $current }
}
}
Say ("=== images on the medium: " + ($names -join "; "))
if ($index -eq 0) { Fail ("no image named '" + $Want + "' on this medium") }
Say ("=== servicing index {0} ('{1}')" -f $index, $Want)

# ---- 4. mount
#
# = THE MOUNT IS THE ONE STEP THAT HAS WEDGED, AND IT GETS ITS OWN WATCHDOG ============
#
# MEASURED (run 47475627061): `Dism /Mount-Image` sat at "mounting install.wim" for the WHOLE 9000 s
# surgery budget and never returned - while the SAME disk and the SAME WIM mounted in ~7 minutes on
# another run (47437447022). A wedged DISM mount is a random kernel-level stall, and because the whole
# surgery was inside one budget, this single step ate it all.
#
# SO THE MOUNT IS A `Start-Job` WITH A HEARTBEAT AND A HARD TIMEOUT. The heartbeat is the file count
# under the mount directory (a healthy mount writes thousands of files; a wedged one writes none). No
# growth for 6 minutes, or 20 minutes total, is a FAILURE that names the mount - so a wedge costs
# minutes, not the run, and the retry (a fresh medium copy) has a clean state.
& attrib.exe -R $wim 2>&1 | Out-Null
Say "=== mounting install.wim (this takes a few minutes; watched for a stall)"
$mountJob = Start-Job -ScriptBlock {
    param($w, $i, $d)
    & dism.exe /English /Mount-Image /ImageFile:$w /Index:$i /MountDir:$d 2>&1
    $LASTEXITCODE
} -ArgumentList $wim, $index, $Mount
$lastFiles = -1; $stall = 0; $t0 = Get-Date
while ($true) {
    Start-Sleep -Seconds 30
    $done = $mountJob.State -ne "Running"
    $files = 0
    try { $files = @(Get-ChildItem -LiteralPath $Mount -Recurse -File -ErrorAction SilentlyContinue |
                     Select-Object -First 200000).Count } catch { $files = 0 }
    $elapsed = [int]((Get-Date) - $t0).TotalMinutes
    Say ("  mount: {0} files, {1} min, job {2}" -f $files, $elapsed, $mountJob.State)
    if ($done) { break }
    if ($files -eq $lastFiles) { $stall++ } else { $stall = 0 }
    $lastFiles = $files
    if ($stall -ge 12 -or $elapsed -ge 20) {
        Stop-Job $mountJob -ErrorAction SilentlyContinue
        Remove-Job $mountJob -Force -ErrorAction SilentlyContinue
        & dism.exe /English /Unmount-Image /MountDir:$Mount /Discard 2>&1 | Out-Null
        Fail ("the mount stalled ({0} files, {1} min) - DISM wedged; a fresh attempt has a clean state" -f $files, $elapsed)
    }
}
# = THE SUCCESS TEST IS THE MOUNTED IMAGE, NOT THE JOB'S CAPTURED EXIT CODE ==========
#
# MEASURED (this is the bug that failed a run whose mount had actually WORKED): `Receive-Job` came
# back EMPTY - the job's `& dism ...; $LASTEXITCODE` output was not delivered reliably through the
# job channel - so `"$mrc" -ne "0"` was TRUE for an empty string and the script wrote
# `TINY11-FAIL mount failed (exit )` while the WIM was fully mounted (its 76 MB SOFTWARE hive was
# there). A FAILED mount leaves an (almost) empty directory; a SUCCESSFUL one has the hives.
#
# So the verdict is the IMAGE: if `Windows\System32\config\SOFTWARE` is present and non-trivial, the
# mount succeeded whatever the exit code said. Only when it is missing is the exit text printed as the
# reason. This is the same rule the Linux legs use - prove the artifact, do not trust a status.
$mrc = Receive-Job $mountJob
Remove-Job $mountJob -Force -ErrorAction SilentlyContinue
$hive = Join-Path $Mount "Windows\System32\config\SOFTWARE"
if (-not (Test-Path $hive) -or (Get-Item $hive).Length -lt 1MB) {
    Say ("  mount output: " + (("$mrc" -split "[`r`n]" | Select-Object -Last 8) -join " | "))
    & dism.exe /English /Unmount-Image /MountDir:$Mount /Discard 2>&1 | Out-Null
    Fail ("mount did not produce a Windows image (exit was '" + "$mrc" + "')")
}
Say ("=== mounted ({0:N0} bytes of SOFTWARE hive)" -f (Get-Item $hive).Length)

# ---- 5. the appx the list names
#
# THE PREFIX LIST IS tiny11builder's, AND IT IS MATCHED AS A SUBSTRING OF THE FULL PACKAGE NAME
# (`Microsoft.BingNews_4.55.10.0_x64__8wekyb3d8bbwe`), because that name carries a version that
# changes every release and an architecture that is not part of the identity anyone writes down.
$appxPrefixes = @(
"AppUp.IntelManagementandSecurityStatus",
"Clipchamp.Clipchamp",
"DolbyLaboratories.DolbyAccess",
"DolbyLaboratories.DolbyDigitalPlusDecoderOEM",
"Microsoft.BingNews",
"Microsoft.BingSearch",
"Microsoft.BingWeather",
"Microsoft.Copilot",
"Microsoft.Windows.CrossDevice",
"Microsoft.GamingApp",
"Microsoft.GetHelp",
"Microsoft.Getstarted",
"Microsoft.Microsoft3DViewer",
"Microsoft.MicrosoftOfficeHub",
"Microsoft.MicrosoftSolitaireCollection",
"Microsoft.MicrosoftStickyNotes",
"Microsoft.MixedReality.Portal",
"Microsoft.MSPaint",
"Microsoft.Office.OneNote",
"Microsoft.OfficePushNotificationUtility",
"Microsoft.OutlookForWindows",
"Microsoft.Paint",
"Microsoft.People",
"Microsoft.PowerAutomateDesktop",
"Microsoft.SkypeApp",
"Microsoft.StartExperiencesApp",
"Microsoft.Todos",
"Microsoft.Wallet",
"Microsoft.Windows.DevHome",
"Microsoft.Windows.Copilot",
"Microsoft.Windows.Teams",
"Microsoft.WindowsAlarms",
"Microsoft.WindowsCamera",
"microsoft.windowscommunicationsapps",
"Microsoft.WindowsFeedbackHub",
"Microsoft.WindowsMaps",
"Microsoft.WindowsSoundRecorder",
"Microsoft.WindowsTerminal",
"Microsoft.Xbox.TCUI",
"Microsoft.XboxApp",
"Microsoft.XboxGameOverlay",
"Microsoft.XboxGamingOverlay",
"Microsoft.XboxIdentityProvider",
"Microsoft.XboxSpeechToTextOverlay",
"Microsoft.YourPhone",
"Microsoft.ZuneMusic",
"Microsoft.ZuneVideo",
"MicrosoftCorporationII.MicrosoftFamily",
"MicrosoftCorporationII.QuickAssist",
"MSTeams",
"MicrosoftTeams",
"Microsoft.549981C3F5F10"
)

Say "=== removing provisioned Appx packages"
$provisioned = & dism.exe /English /Image:$Mount /Get-ProvisionedAppxPackages 2>&1
$packages = @()
foreach ($line in $provisioned) {
if ($line -match 'PackageName\s*:\s*(\S+)') { $packages += $Matches[1] }
}
Say ("  {0} provisioned package(s) on the image" -f $packages.Count)
$targets = @()
foreach ($p in $packages) {
foreach ($pre in $appxPrefixes) {
    if ($p -like "*$pre*") { $targets += $p; break }
}
}
Say ("  {0} match the tiny11 list" -f $targets.Count)
foreach ($t in $targets) { RemoveAppx $t }
Say ("=== appx: {0} removed, {1} skipped" -f $script:Removed, $script:Missed)

# ---- 6. core only: optional system packages
if ($BuildProfile -eq "core" -and -not $NoSysPkg) {
Say "=== removing optional system packages (core)"
$intl = & dism.exe /English /Get-Intl /Image:$Mount 2>&1
$languageCode = "en-us"
foreach ($line in $intl) {
    if ($line -match 'Default system UI language\s*:\s*([a-zA-Z]{2}-[a-zA-Z]{2})') { $languageCode = $Matches[1]; break }
}
Say ("  system UI language: " + $languageCode)

$patterns = @(
    "Microsoft-Windows-InternetExplorer-Optional-Package~31bf3856ad364e35",
    "Microsoft-Windows-Kernel-LA57-FoD-Package~31bf3856ad364e35~amd64",
    "Microsoft-Windows-LanguageFeatures-Handwriting-$languageCode-Package~31bf3856ad364e35",
    "Microsoft-Windows-LanguageFeatures-OCR-$languageCode-Package~31bf3856ad364e35",
    "Microsoft-Windows-LanguageFeatures-Speech-$languageCode-Package~31bf3856ad364e35",
    "Microsoft-Windows-LanguageFeatures-TextToSpeech-$languageCode-Package~31bf3856ad364e35",
    "Microsoft-Windows-MediaPlayer-Package~31bf3856ad364e35",
    "Microsoft-Windows-Wallpaper-Content-Extended-FoD-Package~31bf3856ad364e35",
    "Windows-Defender-Client-Package~31bf3856ad364e35~",
    "Microsoft-Windows-WordPad-FoD-Package~",
    "Microsoft-Windows-TabletPCMath-Package~",
    "Microsoft-Windows-StepsRecorder-Package~"
)
$table = & dism.exe /English /Image:$Mount /Get-Packages /Format:Table 2>&1
$rows = @($table | Select-Object -Skip 1)
foreach ($pat in $patterns) {
    foreach ($row in $rows) {
        $trim = ("" + $row).Trim()
        if ($trim -like "$pat*") {
            $identity = ($trim -split "\s+")[0]
            if ($identity) { RemovePackage $identity }
        }
    }
}
Say ("=== system packages: {0} removed, {1} skipped (running total)" -f $script:Removed, $script:Missed)
}

# ---- 7. Edge, its WebView runtime, and OneDrive
Say "=== removing Edge, the WebView runtime and OneDrive"
foreach ($rel in @("Program Files (x86)\Microsoft\Edge", "Program Files (x86)\Microsoft\EdgeUpdate", "Program Files (x86)\Microsoft\EdgeCore")) {
$p = Join-Path $Mount $rel
if (Test-Path -LiteralPath $p) { Take $p; Remove-Item -LiteralPath $p -Recurse -Force -ErrorAction SilentlyContinue }
}
$edgeWebview = Join-Path $Mount "Windows\System32\Microsoft-Edge-Webview"
if (Test-Path -LiteralPath $edgeWebview) { Take $edgeWebview; Remove-Item -LiteralPath $edgeWebview -Recurse -Force -ErrorAction SilentlyContinue }

if ($BuildProfile -eq "core" -and -not $NoEdgeWV) {
$wv = Get-ChildItem -Path (Join-Path $Mount "Windows\WinSxS") -Filter "amd64_microsoft-edge-webview_31bf3856ad364e35*" -Directory -ErrorAction SilentlyContinue
foreach ($d in $wv) { Take $d.FullName; Remove-Item -LiteralPath $d.FullName -Recurse -Force -ErrorAction SilentlyContinue }
}

$oneDrive = Join-Path $Mount "Windows\System32\OneDriveSetup.exe"
if (Test-Path -LiteralPath $oneDrive) { Take $oneDrive; Remove-Item -LiteralPath $oneDrive -Force -ErrorAction SilentlyContinue }

# ---- 8. core only: WinRE
if ($BuildProfile -eq "core" -and -not $NoWinRE) {
Say "=== removing WinRE"
$recovery = Join-Path $Mount "Windows\System32\Recovery"
if (Test-Path -LiteralPath $recovery) {
    Take $recovery
    # = DELETE winre.wim; DO NOT LEAVE A ZERO-BYTE FILE ================================
    #
    # MEASURED (install of the WinRE-only medium): replacing winre.wim with a ZERO-BYTE file makes
    # Windows Setup answer "Windows 11 installation has failed" during apply - Setup validates the
    # recovery image and a 0-byte one is a corrupt image, not "recovery disabled". A MISSING winre.wim
    # is the state a recovery-disabled image ships in, so it is deleted outright; Setup re-stages its
    # own winre for the WinPE it needs from the install media.
    $winre = Join-Path $recovery "winre.wim"
    if (Test-Path -LiteralPath $winre) { Remove-Item -LiteralPath $winre -Force -ErrorAction SilentlyContinue }
}
}

# ---- 9. core only: the WinSxS cut
#
# = THIS IS WHAT MAKES tiny11core SMALL, AND IT IS ALSO WHAT MAKES IT UNSERVICEABLE =====
#
# WinSxS holds every component's payload, including the older versions the servicing stack needs to
# add a language, a feature or an update. tiny11core keeps only the SERVICING STACK and the Win32
# side-by-side assemblies (the C runtimes and common controls a plain Win32 program links against),
# deletes everything else, and renames the pruned copy back. After that:
#
#   * `Dism /Enable-Feature` for anything removed fails - the payload is gone;
#   * language packs cannot be added;
#   * `sfc /scannow` cannot repair from the store.
#
# THAT IS tiny11core'S DOCUMENTED TRADE, and it is why this is a separate profile and a separate tag.
if ($BuildProfile -eq "core" -and -not $NoWinSxS) {
Say "=== pruning WinSxS (this is the slow part of core)"
Take (Join-Path $Mount "Windows\WinSxS")
$src = Join-Path $Mount "Windows\WinSxS"
$dst = Join-Path $Mount "Windows\WinSxS_edit"
Remove-Item -LiteralPath $dst -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path $dst | Out-Null

$keep = @(
    "x86_microsoft.windows.common-controls_6595b64144ccf1df_*",
    "x86_microsoft.windows.gdiplus_6595b64144ccf1df_*",
    "x86_microsoft.windows.i..utomation.proxystub_6595b64144ccf1df_*",
    "x86_microsoft.windows.isolationautomation_6595b64144ccf1df_*",
    "x86_microsoft-windows-s..ngstack-onecorebase_31bf3856ad364e35_*",
    "x86_microsoft-windows-s..stack-termsrv-extra_31bf3856ad364e35_*",
    "x86_microsoft-windows-servicingstack_31bf3856ad364e35_*",
    "x86_microsoft-windows-servicingstack-inetsrv_*",
    "x86_microsoft-windows-servicingstack-onecore_*",
    "amd64_microsoft.vc80.crt_1fc8b3b9a1e18e3b_*",
    "amd64_microsoft.vc90.crt_1fc8b3b9a1e18e3b_*",
    "amd64_microsoft.windows.c..-controls.resources_6595b64144ccf1df_*",
    "amd64_microsoft.windows.common-controls_6595b64144ccf1df_*",
    "amd64_microsoft.windows.gdiplus_6595b64144ccf1df_*",
    "amd64_microsoft.windows.i..utomation.proxystub_6595b64144ccf1df_*",
    "amd64_microsoft.windows.isolationautomation_6595b64144ccf1df_*",
    "amd64_microsoft-windows-s..stack-inetsrv-extra_31bf3856ad364e35_*",
    "amd64_microsoft-windows-s..stack-msg.resources_31bf3856ad364e35_*",
    "amd64_microsoft-windows-s..stack-termsrv-extra_31bf3856ad364e35_*",
    "amd64_microsoft-windows-servicingstack_31bf3856ad364e35_*",
    "amd64_microsoft-windows-servicingstack-inetsrv_31bf3856ad364e35_*",
    "amd64_microsoft-windows-servicingstack-msg_31bf3856ad364e35_*",
    "amd64_microsoft-windows-servicingstack-onecore_31bf3856ad364e35_*",
    "x86_microsoft.vc80.crt_1fc8b3b9a1e18e3b_*",
    "x86_microsoft.vc90.crt_1fc8b3b9a1e18e3b_*",
    "x86_microsoft.windows.c..-controls.resources_6595b64144ccf1df_*",
    "Catalogs",
    "FileMaps",
    "Fusion",
    "InstallTemp",
    "Manifests"
)
foreach ($pattern in $keep) {
    Get-ChildItem -Path $src -Filter $pattern -Directory -ErrorAction SilentlyContinue | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $dst $_.Name) -Recurse -Force -ErrorAction SilentlyContinue
    }
}
Say ("=== WinSxS: kept {0} entr(y/ies)" -f (Get-ChildItem -Path $dst -ErrorAction SilentlyContinue).Count)
Remove-Item -LiteralPath $src -Recurse -Force -ErrorAction SilentlyContinue
if (Test-Path -LiteralPath $src) {
    # A PARTIAL DELETE IS WORSE THAN NONE: the mount would commit a WinSxS with holes in it.
    Fail "could not delete the mounted WinSxS; refusing to commit a half-pruned component store"
}
Rename-Item -LiteralPath $dst -NewName "WinSxS"
Say "=== WinSxS pruned"
}

# ---- 10. the offline registry
Say "=== loading the offline registry"
foreach ($pair in @(@("zCOMPONENTS", "Windows\System32\config\COMPONENTS"),
                @("zDEFAULT",    "Windows\System32\config\default"),
                @("zNTUSER",     "Users\Default\ntuser.dat"),
                @("zSOFTWARE",   "Windows\System32\config\SOFTWARE"),
                @("zSYSTEM",     "Windows\System32\config\SYSTEM"))) {
$hive = Join-Path $Mount $pair[1]
$r = & reg.exe load ("HKLM\" + $pair[0]) $hive 2>&1
if ($LASTEXITCODE -ne 0) {
    Say ("  could not load " + $pair[1] + ": " + (($r | Out-String).Trim()))
}
}

Say "=== system requirements, on the image"
SetReg "HKLM\zDEFAULT\Control Panel\UnsupportedHardwareNotificationCache" "SV1" "REG_DWORD" "0"
SetReg "HKLM\zDEFAULT\Control Panel\UnsupportedHardwareNotificationCache" "SV2" "REG_DWORD" "0"
SetReg "HKLM\zNTUSER\Control Panel\UnsupportedHardwareNotificationCache" "SV1" "REG_DWORD" "0"
SetReg "HKLM\zNTUSER\Control Panel\UnsupportedHardwareNotificationCache" "SV2" "REG_DWORD" "0"
SetReg "HKLM\zSYSTEM\Setup\LabConfig" "BypassCPUCheck" "REG_DWORD" "1"
SetReg "HKLM\zSYSTEM\Setup\LabConfig" "BypassRAMCheck" "REG_DWORD" "1"
SetReg "HKLM\zSYSTEM\Setup\LabConfig" "BypassSecureBootCheck" "REG_DWORD" "1"
SetReg "HKLM\zSYSTEM\Setup\LabConfig" "BypassStorageCheck" "REG_DWORD" "1"
SetReg "HKLM\zSYSTEM\Setup\LabConfig" "BypassTPMCheck" "REG_DWORD" "1"
SetReg "HKLM\zSYSTEM\Setup\MoSetup" "AllowUpgradesWithUnsupportedTPMOrCPU" "REG_DWORD" "1"

Say "=== sponsored apps and suggestions"
SetReg "HKLM\zNTUSER\SOFTWARE\Microsoft\Windows\CurrentVersion\ContentDeliveryManager" "OemPreInstalledAppsEnabled" "REG_DWORD" "0"
SetReg "HKLM\zNTUSER\SOFTWARE\Microsoft\Windows\CurrentVersion\ContentDeliveryManager" "PreInstalledAppsEnabled" "REG_DWORD" "0"
SetReg "HKLM\zNTUSER\SOFTWARE\Microsoft\Windows\CurrentVersion\ContentDeliveryManager" "SilentInstalledAppsEnabled" "REG_DWORD" "0"
SetReg "HKLM\zSOFTWARE\Policies\Microsoft\Windows\CloudContent" "DisableWindowsConsumerFeatures" "REG_DWORD" "1"
SetReg "HKLM\zNTUSER\Software\Microsoft\Windows\CurrentVersion\ContentDeliveryManager" "ContentDeliveryAllowed" "REG_DWORD" "0"
SetReg "HKLM\zSOFTWARE\Microsoft\PolicyManager\current\device\Start" "ConfigureStartPins" "REG_SZ" '{"pinnedList": [{}]}'
SetReg "HKLM\zNTUSER\Software\Microsoft\Windows\CurrentVersion\ContentDeliveryManager" "FeatureManagementEnabled" "REG_DWORD" "0"
SetReg "HKLM\zNTUSER\Software\Microsoft\Windows\CurrentVersion\ContentDeliveryManager" "PreInstalledAppsEverEnabled" "REG_DWORD" "0"
SetReg "HKLM\zNTUSER\Software\Microsoft\Windows\CurrentVersion\ContentDeliveryManager" "SoftLandingEnabled" "REG_DWORD" "0"
SetReg "HKLM\zNTUSER\Software\Microsoft\Windows\CurrentVersion\ContentDeliveryManager" "SubscribedContentEnabled" "REG_DWORD" "0"
foreach ($id in @("310093", "338388", "338389", "338393", "353694", "353696")) {
SetReg "HKLM\zNTUSER\Software\Microsoft\Windows\CurrentVersion\ContentDeliveryManager" ("SubscribedContent-" + $id + "Enabled") "REG_DWORD" "0"
}
SetReg "HKLM\zNTUSER\Software\Microsoft\Windows\CurrentVersion\ContentDeliveryManager" "SystemPaneSuggestionsEnabled" "REG_DWORD" "0"
SetReg "HKLM\zSOFTWARE\Policies\Microsoft\PushToInstall" "DisablePushToInstall" "REG_DWORD" "1"
SetReg "HKLM\zSOFTWARE\Policies\Microsoft\MRT" "DontOfferThroughWUAU" "REG_DWORD" "1"
DelReg "HKLM\zNTUSER\Software\Microsoft\Windows\CurrentVersion\ContentDeliveryManager\Subscriptions"
DelReg "HKLM\zNTUSER\Software\Microsoft\Windows\CurrentVersion\ContentDeliveryManager\SuggestedApps"
SetReg "HKLM\zSOFTWARE\Policies\Microsoft\Windows\CloudContent" "DisableConsumerAccountStateContent" "REG_DWORD" "1"
SetReg "HKLM\zSOFTWARE\Policies\Microsoft\Windows\CloudContent" "DisableCloudOptimizedContent" "REG_DWORD" "1"

Say "=== local accounts at OOBE, reserved storage, Chat"
SetReg "HKLM\zSOFTWARE\Microsoft\Windows\CurrentVersion\OOBE" "BypassNRO" "REG_DWORD" "1"
SetReg "HKLM\zSOFTWARE\Microsoft\Windows\CurrentVersion\ReserveManager" "ShippedWithReserves" "REG_DWORD" "0"
SetReg "HKLM\zSYSTEM\ControlSet001\Control\BitLocker" "PreventDeviceEncryption" "REG_DWORD" "1"
SetReg "HKLM\zSOFTWARE\Policies\Microsoft\Windows\Windows Chat" "ChatIcon" "REG_DWORD" "3"
SetReg "HKLM\zNTUSER\SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\Advanced" "TaskbarMn" "REG_DWORD" "0"
DelReg "HKLM\zSOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Microsoft Edge"
DelReg "HKLM\zSOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Microsoft Edge Update"
SetReg "HKLM\zSOFTWARE\Policies\Microsoft\Windows\OneDrive" "DisableFileSyncNGSC" "REG_DWORD" "1"

Say "=== telemetry"
SetReg "HKLM\zNTUSER\Software\Microsoft\Windows\CurrentVersion\AdvertisingInfo" "Enabled" "REG_DWORD" "0"
SetReg "HKLM\zNTUSER\Software\Microsoft\Windows\CurrentVersion\Privacy" "TailoredExperiencesWithDiagnosticDataEnabled" "REG_DWORD" "0"
SetReg "HKLM\zNTUSER\Software\Microsoft\Speech_OneCore\Settings\OnlineSpeechPrivacy" "HasAccepted" "REG_DWORD" "0"
SetReg "HKLM\zNTUSER\Software\Microsoft\Input\TIPC" "Enabled" "REG_DWORD" "0"
SetReg "HKLM\zNTUSER\Software\Microsoft\InputPersonalization" "RestrictImplicitInkCollection" "REG_DWORD" "1"
SetReg "HKLM\zNTUSER\Software\Microsoft\InputPersonalization" "RestrictImplicitTextCollection" "REG_DWORD" "1"
SetReg "HKLM\zNTUSER\Software\Microsoft\InputPersonalization\TrainedDataStore" "HarvestContacts" "REG_DWORD" "0"
SetReg "HKLM\zNTUSER\Software\Microsoft\Personalization\Settings" "AcceptedPrivacyPolicy" "REG_DWORD" "0"
SetReg "HKLM\zSOFTWARE\Policies\Microsoft\Windows\DataCollection" "AllowTelemetry" "REG_DWORD" "0"
SetReg "HKLM\zSYSTEM\ControlSet001\Services\dmwappushservice" "Start" "REG_DWORD" "4"

Say "=== DevHome/Outlook/Copilot/Teams push"
SetReg "HKLM\zSOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Orchestrator\UScheduler_Oobe\OutlookUpdate" "workCompleted" "REG_DWORD" "1"
SetReg "HKLM\zSOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Orchestrator\UScheduler\OutlookUpdate" "workCompleted" "REG_DWORD" "1"
SetReg "HKLM\zSOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Orchestrator\UScheduler\DevHomeUpdate" "workCompleted" "REG_DWORD" "1"
DelReg "HKLM\zSOFTWARE\Microsoft\WindowsUpdate\Orchestrator\UScheduler_Oobe\OutlookUpdate"
DelReg "HKLM\zSOFTWARE\Microsoft\WindowsUpdate\Orchestrator\UScheduler_Oobe\DevHomeUpdate"
SetReg "HKLM\zSOFTWARE\Policies\Microsoft\Windows\WindowsCopilot" "TurnOffWindowsCopilot" "REG_DWORD" "1"
SetReg "HKLM\zSOFTWARE\Policies\Microsoft\Edge" "HubsSidebarEnabled" "REG_DWORD" "0"
SetReg "HKLM\zSOFTWARE\Policies\Microsoft\Windows\Explorer" "DisableSearchBoxSuggestions" "REG_DWORD" "1"
SetReg "HKLM\zSOFTWARE\Policies\Microsoft\Teams" "DisableInstallation" "REG_DWORD" "1"
SetReg "HKLM\zSOFTWARE\Policies\Microsoft\Windows\Windows Mail" "PreventRun" "REG_DWORD" "1"

if ($BuildProfile -eq "core") {
Say "=== core: Windows Update and Defender off"
# WU IS DISABLED TWICE, BECAUSE ONCE IS NOT ENOUGH: the service start type is what survives, and
# the RunOnce entries are what stop the copy of WU that Setup itself starts during OOBE - the
# same two-part shape tiny11core uses.
SetReg "HKLM\zSOFTWARE\Microsoft\Windows\CurrentVersion\RunOnce" "StopWUPostOOBE1" "REG_SZ" "net stop wuauserv"
SetReg "HKLM\zSOFTWARE\Microsoft\Windows\CurrentVersion\RunOnce" "StopWUPostOOBE2" "REG_SZ" "sc stop wuauserv"
SetReg "HKLM\zSOFTWARE\Microsoft\Windows\CurrentVersion\RunOnce" "StopWUPostOOBE3" "REG_SZ" "sc config wuauserv start= disabled"
SetReg "HKLM\zSOFTWARE\Policies\Microsoft\Windows\WindowsUpdate" "DoNotConnectToWindowsUpdateInternetLocations" "REG_DWORD" "1"
SetReg "HKLM\zSOFTWARE\Policies\Microsoft\Windows\WindowsUpdate" "DisableWindowsUpdateAccess" "REG_DWORD" "1"
SetReg "HKLM\zSOFTWARE\Policies\Microsoft\Windows\WindowsUpdate" "WUServer" "REG_SZ" "localhost"
SetReg "HKLM\zSOFTWARE\Policies\Microsoft\Windows\WindowsUpdate" "WUStatusServer" "REG_SZ" "localhost"
SetReg "HKLM\zSOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU" "UseWUServer" "REG_DWORD" "1"
SetReg "HKLM\zSOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU" "NoAutoUpdate" "REG_DWORD" "1"
SetReg "HKLM\zSOFTWARE\Microsoft\Windows\CurrentVersion\OOBE" "DisableOnline" "REG_DWORD" "1"
SetReg "HKLM\zSYSTEM\ControlSet001\Services\wuauserv" "Start" "REG_DWORD" "4"
DelReg "HKLM\zSYSTEM\ControlSet001\Services\WaaSMedicSVC"
DelReg "HKLM\zSYSTEM\ControlSet001\Services\UsoSvc"
foreach ($svc in @("WinDefend", "WdNisSvc", "WdNisDrv", "WdFilter", "Sense")) {
    SetReg ("HKLM\zSYSTEM\ControlSet001\Services\" + $svc) "Start" "REG_DWORD" "4"
}
SetReg "HKLM\zSOFTWARE\Microsoft\Windows\CurrentVersion\Policies\Explorer" "SettingsPageVisibility" "REG_SZ" "hide:virus;windowsupdate"
}

Say "=== unloading the offline registry"
foreach ($name in @("zCOMPONENTS", "zDEFAULT", "zNTUSER", "zSOFTWARE", "zSYSTEM")) {
& reg.exe unload ("HKLM\" + $name) 2>&1 | Out-Null
}

# ---- 11. the scheduled tasks that are the telemetry pipeline
Say "=== deleting the telemetry task definitions"
$tasksPath = Join-Path $Mount "Windows\System32\Tasks"
foreach ($rel in @("Microsoft\Windows\Application Experience\Microsoft Compatibility Appraiser",
               "Microsoft\Windows\Customer Experience Improvement Program",
               "Microsoft\Windows\Application Experience\ProgramDataUpdater",
               "Microsoft\Windows\Chkdsk\Proxy",
               "Microsoft\Windows\Windows Error Reporting\QueueReporting")) {
Remove-Item -LiteralPath (Join-Path $tasksPath $rel) -Recurse -Force -ErrorAction SilentlyContinue
}

# ---- 12. cleanup the component store
Say "=== StartComponentCleanup"
# = /ResetBase IS CORE-ONLY, AND THAT IS BOTH THE DESIGN AND THE PERFORMANCE ==========
#
# tiny11 (the non-core profile) is meant to be the REVERSIBLE build: Windows Update, Defender, WinRE
# and the component store all stay, so features and languages can still be added back. `/ResetBase`
# is exactly what makes a build irreversible, so it does not belong here - and MEASURED, it is also
# what turned `Dismount /Commit` into a 34-minute rewrite of the whole component store in runs
# 47327358885 and 47351185568, which is most of a build's wall-clock.
#
# core keeps `/ResetBase` because dropping it is the point of core: the component store is pruned and
# what is gone cannot be serviced back. It is applied to a COPY of the medium's WIM either way, so the
# vendor ISO on the CD is never touched.
$cleanupArgs = @("/English", "/Image:$Mount", "/Cleanup-Image", "/StartComponentCleanup")
if ($BuildProfile -eq "core" -and -not $NoResetBase) { $cleanupArgs += "/ResetBase" }
Say ("  cleanup: " + ($cleanupArgs -join " "))
$cl = & dism.exe @cleanupArgs 2>&1
Say ("  cleanup exited with " + $LASTEXITCODE)

# ---- 13. unmount and recompress
Say "=== unmounting (commit)"
$un = & dism.exe /English /Unmount-Image /MountDir:$Mount /Commit 2>&1
if ($LASTEXITCODE -ne 0) { Fail ("unmount failed: " + (($un | Select-Object -Last 6) -join " | ")) }

Say "=== recompressing install.wim (max/LZX compression; this is minutes)"
# = EXPORT THE INDEX THAT WAS SERVICED, NOT INDEX 1 ==================================
#
# MEASURED REASON: the export produces a SINGLE-IMAGE WIM, and the new index 1 is whatever was
# exported. Exporting `SourceIndex:1` of a consumer medium would ship Windows 11 HOME as the only
# image on a medium whose answer file asks for Pro - a `0x0000A000 - 0x40031` edition mismatch that
# names neither the index nor the WIM. So the index this build serviced is the one that goes out,
# and it becomes index 1 of the new file, which is what `single_image` in build-answer.py expects.
$newWim = Join-Path $Tree "sources\install.new.wim"
Remove-Item -LiteralPath $newWim -Force -ErrorAction SilentlyContinue
# = `Compress:max` (LZX), NOT `Compress:recovery` (LZMS), AND THE DIFFERENCE COST A RUN ==
#
# MEASURED (run 47327358885): `Compress:recovery` on the serviced image hung for FORTY-FIVE MINUTES
# with no progress and no error - LZMS on a heavily-modified serviceable WIM is where DISM's export
# deadlocks, and the whole run was lost to it after the surgery itself had succeeded. `Compress:max`
# is LZX: about 3-4x faster, still smaller than the vendor's original (it re-packs without the
# superseded components `/ResetBase` dropped), and it does NOT hit that deadlock. tiny11's own
# `install.wim` is LZX too; only tiny11core's ESD switches to recovery compression, and a smaller ISO
# is not worth an export that can wedge for an hour.
# THE EXPORT IS RUN AS A BACKGROUND JOB WITH A SIZE HEARTBEAT, SO A HANG IS VISIBLE ====
#
# MEASURED (run 47327358885): the previous export said nothing for forty-five minutes and there was no
# way to tell "compressing" from "deadlocked". The DISM call is now a `Start-Job`, and every 30 s this
# loop Says the output file's size, so the progress file the host reads shows the image GROWING. A size
# that stops moving for ten minutes is a `Fail` naming the export, not a silent hour.
$job = Start-Job -ScriptBlock {
    param($w, $i, $d)
    & dism.exe /English /Export-Image /SourceImageFile:$w /SourceIndex:$i /DestinationImageFile:$d /Compress:max 2>&1
    $LASTEXITCODE
} -ArgumentList $wim, $index, $newWim
$lastSize = -1; $stall = 0
while ($true) {
    Start-Sleep -Seconds 30
    $done = $job.State -ne "Running"
    $size = if (Test-Path $newWim) { (Get-Item $newWim).Length } else { 0 }
    Say ("  export: {0:N2} GiB written, job {1}" -f ($size / 1GB), $job.State)
    if ($done) { break }
    if ($size -eq $lastSize) { $stall++ } else { $stall = 0 }
    $lastSize = $size
    if ($stall -ge 20) {
        Stop-Job $job -ErrorAction SilentlyContinue
        Fail ("the export wrote no bytes for ten minutes at {0:N2} GiB - DISM hung" -f ($size / 1GB))
    }
}
$rc = Receive-Job $job
Remove-Job $job -Force -ErrorAction SilentlyContinue
if ("$rc" -notmatch "0" -and $rc -ne 0) { Say ("  export reported: " + (("$rc" -split "[`r`n]" | Select-Object -Last 6) -join " | ")) }
if (-not (Test-Path $newWim) -or (Get-Item $newWim).Length -lt 100MB) { Fail "the export produced no image" }
$before = (Get-Item $wim).Length
$after = (Get-Item $newWim).Length
Remove-Item -LiteralPath $wim -Force
Rename-Item -LiteralPath $newWim -NewName "install.wim"
Say ("=== install.wim {0:N2} GiB -> {1:N2} GiB" -f ($before / 1GB), ($after / 1GB))
if ($after -ge $before) {
Say "  WARNING: the image did not get smaller; the removal list matched nothing on this medium"
}

# ---- 14. SEND THE SURGICED WIM BACK, AND NOT AN ISO =================================
#
# = WHY THE ISO IS BUILT ON THE HOST AND NOT HERE ====================================
#
# The guest has no `oscdimg.exe` (it is in the Windows ADK, which this image does not carry), and the
# runner's container cannot reach microsoft.com to fetch one - MEASURED: the same container has no
# route to github.com, which is why `stage-agent.py` pulls the agent from ghcr rather than a release
# URL. So the ONE thing that cannot be done here is the one the host already does well: this
# repository's own `scripts/strip-anykey.py` unpacks the VENDOR medium with 7z, writes the agent's
# SetupComplete.cmd under `sources/`, picks the no-prompt `efisys_noprompt.bin`, and rebuilds with
# `genisoimage -udf` - a pipeline that has booted every Windows leg here.
#
# WHAT THE GUEST OWNS IS THE PART THAT NEEDS WINDOWS: the offline servicing of `install.wim`. So it
# uploads the finished WIM (plus a small JSON saying which image it serviced) to the host share, and
# the walkthrough swaps it into the vendor tree and rebuilds the ISO.
$wimSize = (Get-Item -LiteralPath $wim).Length
if ($wimSize -lt 1GB) { Fail ("the serviced install.wim is only {0:N1} GiB - it is not an image" -f ($wimSize / 1GB)) }

Say "=== writing the build facts"
$facts = [ordered]@{
profile    = $BuildProfile
want       = $Want
source     = $IsoDrive
wim_bytes  = $wimSize
removed    = $script:Removed
missed     = $script:Missed
finished   = (Get-Date -Format "o")
}
$facts | ConvertTo-Json | Set-Content -Path (Join-Path $Scratch "build.json") -Encoding ascii

if ($Native) {
    # = NATIVE: COPY THE SERVICED WIM WHERE THE RUNNER'S upload-artifact STEP LOOKS ==========
    #
    # No share, no curl, no pipe. `Copy-Item` on the local NTFS volume (the source is C:\tiny11\tree,
    # the target C:\tiny11\output.wim); a copy, not a move, so a failed copy leaves the tree intact.
    Say "=== native mode: writing C:\tiny11\output.wim"
    $outWim = Join-Path $Scratch "output.wim"
    Copy-Item -LiteralPath $wim -Destination $outWim -Force
    if (-not (Test-Path $outWim) -or (Get-Item $outWim).Length -lt 1GB) {
        Fail "the serviced WIM copy is missing or too small at $outWim"
    }
    Say ("=== wrote {0} ({1:N2} GiB)" -f $outWim, ((Get-Item $outWim).Length / 1GB))
} else {
    Say "=== uploading the serviced install.wim to the host share"
    $curl = Join-Path $env:SystemRoot "System32\curl.exe"
    # = `-H "Expect:"` IS NOT OPTIONAL FOR A MULTI-GIGABYTE PUT ==========================
    #
    # MEASURED (run 47437447022): the export SUCCEEDED - `export: 4.28 GiB written` - and then this
    # upload HUNG for 94 minutes. That is curl's `Expect: 100-continue` handshake deadlocking on a
    # large `-T` PUT; an empty `Expect:` disables the wait. And the upload runs under `cmd /c` with its
    # output to a FILE, because `& $curl ... 2>&1` captures the whole transfer through a PowerShell
    # pipe that blocks on a multi-gigabyte body (MEASURED, run 47459187785).
    $upLog = Join-Path $Scratch "upload.log"
    $shareWim = $ShareUrl + "tiny11-install.wim"
    $cmdLine = '"' + $curl + '" -sS -H "Expect:" --retry 3 --max-time 1800 -T "' + $wim + '" "' + $shareWim + '"'
    & cmd.exe /c ($cmdLine + ' > "' + $upLog + '" 2>&1')
    $rc = $LASTEXITCODE
    if ($rc -ne 0) {
        $tail = if (Test-Path $upLog) { (Get-Content $upLog -Tail 8) -join " | " } else { "(no log)" }
        Fail ("uploading install.wim failed (curl exit $rc): " + $tail)
    }
    $shareJson = $ShareUrl + "tiny11-build.json"
    $cmdLine2 = '"' + $curl + '" -sS -H "Expect:" --retry 3 --max-time 120 -T "' + (Join-Path $Scratch "build.json") + '" "' + $shareJson + '"'
    & cmd.exe /c ($cmdLine2 + ' > "' + $upLog + '" 2>&1')
    if ($LASTEXITCODE -ne 0) {
        $tail = if (Test-Path $upLog) { (Get-Content $upLog -Tail 8) -join " | " } else { "(no log)" }
        Fail ("uploading build.json failed (curl exit $LASTEXITCODE): " + $tail)
    }
}

Say ("TINY11-OK {0}" -f $wimSize)
}
catch {
    Fail ("unhandled: " + $_.Exception.Message + "  at " + $_.InvocationInfo.PositionMessage)
}
