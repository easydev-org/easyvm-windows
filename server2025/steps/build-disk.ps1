# Build a bootable Windows Server 2025 Core disk with `dism /Apply-Image`, NO graphical Setup.
#
# = WHY NOT THE INSTALLER =================================================================
#
# MEASURED (nine install attempts): Windows Server 2025 Setup did not honour an unattended answer
# delivered four different ways (USB CD, IDE CD, ISO-root embed, floppy), and its WinPE drew a BLANK
# frame through our VGA capture, so the leg could neither apply the image (disk stayed 0 MiB) nor see
# what screen it was stuck on. Fighting a graphical Setup we cannot see is the wrong shape.
#
# `dism /Apply-Image` is the SAME offline servicing this repository already trusts (tiny11 builds its
# medium with it). Here it is turned on a DISK instead of a WIM: partition a VHDX, apply the Server Core
# image onto it, write the boot files with `bcdboot`, and drop the agent's SetupComplete onto the volume
# so the first boot installs easyvm-agent - exactly like every client medium. No Setup wizard, no answer
# file, no screen.
#
# THE DISK IS A VHDX because Windows can mount and partition one without Hyper-V (the Storage module +
# diskpart). The linux runner then converts it to a sparse raw with qemu-img, so the PUBLISHED artifact
# is the same sparse raw disk every other leg ships.
#
# THE IMAGE IS A VHDX at the end; the caller converts and publishes. This script exits non-zero on any
# failure and writes `server2025-apply.log` beside the VHDX for the diagnosis.

param(
    [string]$Iso = "",              # the vendor ISO, mounted here
    [string]$IsoDrive = "",         # or an already-mounted drive letter
    [string]$Out = "C:\srv\disk.vhdx",
    [int]$Index = 3,                # Windows Server 2025 SERVERDATACENTERCORE (from the medium's table)
    [string]$SizeGb = "40",         # the VHDX size (the caller grows/replaces; the raw is sparse anyway)
    [string]$ComputerName = "sandbox",
    [string]$AdminUser = "vmuser",
    [string]$AdminPassword = "admin1",
    [string]$SetupComplete = "",    # optional: a SetupComplete.cmd to place under $OEM$ (agent install)
    [string]$Virtio = ""            # optional: the virtio-win ISO, to inject viostor/vioscsi/etc.
)

$ErrorActionPreference = "Stop"
$log = Join-Path (Split-Path $Out -Parent) "server2025-apply.log"
function Say($m) { $line = "[{0}] {1}" -f (Get-Date -Format "HH:mm:ss"), $m; Add-Content -Path $log -Value $line; Write-Host $line }
New-Item -ItemType Directory -Force -Path (Split-Path $Out -Parent) | Out-Null
Remove-Item $log -ErrorAction SilentlyContinue

try {
    # ---- 1. the medium
    if (-not $IsoDrive) {
        if (-not $Iso) { throw "need -Iso or -IsoDrive" }
        Say "=== mounting $Iso"
        $img = Mount-DiskImage -ImagePath $Iso -PassThru
        Start-Sleep -Seconds 3
        $IsoDrive = (($img | Get-Volume | Select-Object -First 1).DriveLetter) + ":"
    }
    if (-not (Test-Path "$IsoDrive\sources\install.wim") -and -not (Test-Path "$IsoDrive\sources\install.esd")) {
        throw "no sources\install.wim|esd on $IsoDrive"
    }
    $wim = if (Test-Path "$IsoDrive\sources\install.wim") { "$IsoDrive\sources\install.wim" } else { "$IsoDrive\sources\install.esd" }
    Say "=== medium on $IsoDrive, image $wim"

    # ---- 2. the VHDX, partitioned and mounted
    Remove-Item $Out -ErrorAction SilentlyContinue
    Say "=== creating $Out ($SizeGb GiB, dynamic) with diskpart (no Hyper-V module needed)"
    # DISKPART, NOT New-VHD: `New-VHD` is the Hyper-V module, which is NOT enabled on a stock
    # windows-latest runner. `diskpart create vdisk ... type=expandable` makes a dynamic VHD and
    # `attach vdisk` mounts it; the Storage module then partitions it. This is the shape that works on
    # a runner with no Hyper-V.
    $dp = (@(
      ('create vdisk file="' + $Out + '" maximum=' + ([int64]$SizeGb * 1024) + ' type=expandable'),
      ('select vdisk file="' + $Out + '"'),
      'attach vdisk'
    ) -join "`r`n")
    $dpFile = Join-Path (Split-Path $Out -Parent) "mkvhd.txt"
    Set-Content -Path $dpFile -Value $dp -Encoding ASCII
    & diskpart.exe /s $dpFile 2>&1 | ForEach-Object { $_ }
    if ($LASTEXITCODE -ne 0) { throw "diskpart create/attach exited $LASTEXITCODE" }
    Start-Sleep -Seconds 3
    # the newly attached disk is the last one with our size
    $d = Get-Disk | Where-Object { $_.Location -match "Virtual" -or $_.FriendlyName -match "Virtual" } |
         Sort-Object Number | Select-Object -Last 1
    if (-not $d) { $d = Get-Disk | Sort-Object Number | Select-Object -Last 1 }
    Say ("=== attached disk number {0}" -f $d.Number)
    Say ("=== disk {0} is {1:N0} bytes" -f $d.Number, $d.Size)
    Initialize-Disk -Number $d.Number -PartitionStyle GPT -Confirm:$false
    # EFI 260 MB, MSR 16 MB, Windows = rest
    $efi = New-Partition -DiskNumber $d.Number -Size 260MB -GptType '{c12a7328-f81f-11d2-ba4b-00a0c93ec93b}' -AssignDriveLetter:$false
    $msr = New-Partition -DiskNumber $d.Number -Size 16MB -GptType '{e3c9e316-0b5c-4db8-817d-f92df00215ae}' -AssignDriveLetter:$false
    $win = New-Partition -DiskNumber $d.Number -UseMaximumSize -AssignDriveLetter
    Format-Volume -Partition $efi -FileSystem FAT32 -NewFileSystemLabel System -Confirm:$false | Out-Null
    Format-Volume -Partition $win -FileSystem NTFS -NewFileSystemLabel Windows -Confirm:$false | Out-Null
    $winLetter = $win.DriveLetter
    Say "=== windows partition at ${winLetter}:, EFI at disk/partition $($efi.PartitionNumber)"

    # ---- 3. apply the Server Core image
    Say "=== dism /Apply-Image index $Index onto ${winLetter}:"
    & dism.exe /English /Apply-Image /ImageFile:$wim /Index:$Index /ApplyDir:"${winLetter}:\" 2>&1 |
        ForEach-Object { $_ }
    if ($LASTEXITCODE -ne 0) { throw "dism /Apply-Image exited $LASTEXITCODE" }
    if (-not (Test-Path "${winLetter}:\Windows\System32\config\SOFTWARE")) { throw "apply produced no Windows tree" }

    # = INJECT THE VIRTIO DRIVERS, OR THE DISK BOOTS INTO A FIRMWARE LOOP ===================
    #
    # MEASURED (smoke 48323698635): the disk's console.log was nothing but
    #     BdsDxe: loading Boot0002 "UEFI Misc Device"  /  starting ...   (repeated forever)
    # - the firmware started the virtio-blk disk and Windows IMMEDIATELY restarted, in an endless boot
    # loop: the applied image has NO viostor, so Windows cannot see the disk it booted from and dies.
    # `dism /Apply-Image` does not run Setup's driver injection; a Setup INSTALL (the client media) does,
    # which is exactly why tiny11's disks boot and this raw one did not. So the drivers are added to the
    # OFFLINE image here, the same way.
    if ($Virtio -and (Test-Path $Virtio)) {
        Say "=== mounting virtio-win to inject drivers"
        $vimg = Mount-DiskImage -ImagePath $Virtio -PassThru
        Start-Sleep -Seconds 2
        $vdrive = (($vimg | Get-Volume | Select-Object -First 1).DriveLetter) + ":"
        # the same five the client answer CD ships (build-answer.py DRIVERS); w11 tree is right for 26100
        # THE LOOP VARIABLE MUST NOT BE `$d`: `$d` is the DISK OBJECT the partition calls below use,
        # and reusing it to hold a driver path string made `$d.Number` null - MEASURED (build
        # 48328059581): "Cannot validate argument on parameter 'DiskNumber'. The argument is null" at
        # bcdboot, after the drivers loaded. So the driver dirs iterate as `$drv`.
        foreach ($drv in @("viostor\w11\amd64", "vioscsi\w11\amd64", "NetKVM\w11\amd64",
                           "Balloon\w11\amd64", "vioserial\w11\amd64")) {
            $inf = Join-Path "$vdrive" "$drv"
            if (Test-Path (Join-Path $inf "*.inf")) {
                Say "=== dism /Add-Driver $drv"
                & dism.exe /English /Image:"${winLetter}:\" /Add-Driver /Driver:$inf /Recurse 2>&1 |
                    ForEach-Object { $_ }
                if ($LASTEXITCODE -ne 0) { Say "  (driver $drv exited $LASTEXITCODE - continuing)" }
            } else {
                Say "  (no $drv on the virtio medium - skipped)"
            }
        }
        Dismount-DiskImage -ImagePath $Virtio -ErrorAction SilentlyContinue
    } else {
        Say "=== WARNING: no -Virtio given; the disk will boot-loop (no viostor to see its own disk)"
    }

    # ---- 4. boot files
    Say "=== bcdboot (UEFI) onto the EFI partition"
    # = THE ESP NEEDS A REAL DRIVE LETTER, AND `$efi.DriveLetter` WAS READ BEFORE IT HAD ONE ======
    #
    # MEASURED (build 48294332172): `bcdboot /s /f UEFI` exited 87 (invalid parameter) because
    # `$efi.DriveLetter` was evaluated on the partition object BEFORE a letter was assigned, so `/s`
    # received `:` with no letter. Assign the access path first, then READ the letter back with
    # Get-Partition, then pass `"X:"`.
    Add-PartitionAccessPath -DiskNumber $d.Number -PartitionNumber $efi.PartitionNumber -AssignDriveLetter -ErrorAction Stop
    $efiLetter = (Get-Partition -DiskNumber $d.Number -PartitionNumber $efi.PartitionNumber).DriveLetter
    if (-not $efiLetter) { throw "the EFI partition did not get a drive letter" }
    Say ("=== EFI partition at ${efiLetter}:")
    & bcdboot.exe "${winLetter}:\Windows" /s "${efiLetter}:" /f UEFI 2>&1 | ForEach-Object { $_ }
    if ($LASTEXITCODE -ne 0) { throw "bcdboot exited $LASTEXITCODE" }

    # = TURN ON BOOT SERIAL TEXT, SO A BLACK SCREEN BECOMES READABLE ====================
    #
    # MEASURED (smokes 48335250332, 48343226844): the disk reaches Windows Boot Manager (BOOTMGR starts
    # `bootmgfw.efi`) and then the screen is BLACK with no agent, on BOTH virtio-blk and SATA/AHCI - the
    # OS stops before userland and a Server Core guest has no screen to say why. Emergency Management
    # Services make the loader and the kernel write to COM1, and the daemon already records COM1 to
    # `console.log`, so the next smoke SHOWS the stop instead of a black frame. Set on the OFFLINE BCD
    # store that bcdboot just wrote.
    $bcd = "${efiLetter}:\EFI\Microsoft\Boot\BCD"
    if (Test-Path $bcd) {
        Say "=== bcdedit /ems on + emssettings COM1 (boot text on the console)"
        & bcdedit.exe /store $bcd /ems "{default}" on 2>&1 | ForEach-Object { $_ }
        & bcdedit.exe /store $bcd /emssettings EMSPORT:1 EMSBAUDRATE:115200 2>&1 | ForEach-Object { $_ }
        # and show the loaders' own progress on the console
        & bcdedit.exe /store $bcd /set "{default}" bootux disabled 2>&1 | ForEach-Object { $_ }
    } else {
        Say "=== WARNING: no BCD at $bcd to enable EMS"
    }
    Remove-PartitionAccessPath -DiskNumber $d.Number -PartitionNumber $efi.PartitionNumber -AccessPath "${efiLetter}:" -ErrorAction SilentlyContinue

    # ---- 5. the agent's SetupComplete, offline (the same mechanism every client medium uses)
    #
    # `$OEM$\$$\Setup\Scripts\SetupComplete.cmd` runs once as SYSTEM after the image is applied - but
    # Apply-Image does NOT run it (no Setup). So it is placed where the first boot's `unattend`/Setup
    # would find it AND ALSO registered to run via the offline registry RunOnce, so a headless first
    # boot installs the agent with no OOBE. We use the $OEM$ path (Setup-compatible) plus a RunOnce key
    # that runs the same script, which is what actually fires without Setup.
    if ($SetupComplete -and (Test-Path $SetupComplete)) {
        $dir = "${winLetter}:\Windows\Setup\Scripts"
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
        Copy-Item $SetupComplete (Join-Path $dir "SetupComplete.cmd") -Force
        Say "=== placed SetupComplete.cmd at Windows\Setup\Scripts"
        # = RUN IT AT BOOT AS SYSTEM, WITH NO LOGON ======================================
        #
        # MEASURED (smoke 48301554760): a RunOnce under HKLM runs at a USER LOGON, and an
        # Apply-Image disk has NO account and does NOT auto-logon - Server Core boots to a login
        # prompt nobody answers, so SetupComplete never ran (no agent, no share log). The boot-time
        # one-shot has to be a SYSTEM process that starts with the machine.
        #
        # THE HOOK IS A FAKE SERVICE, BUT ITS ImagePath RETURNS AT ONCE AND DETACHES THE WORK.
        #
        # MEASURED (smoke 48314970208, and the build's own verify): the files and the SERVICE WERE on
        # disk, yet the agent never came up and no log appeared. The cause is SCM's ~30 s START TIMEOUT:
        # the ImagePath ran `SetupComplete.cmd` IN THE FOREGROUND, that script retries the download for
        # up to ~2 minutes, and SCM killed the cmd at 30 s - before the script could finish or POST its
        # log. So the service now STARTS INSTANTLY and detaches the real work with `start /b`, which SCM
        # never waits on; the detached cmd still runs as SYSTEM (session 0) and is idempotent.
        $sy = "${winLetter}:\Windows\System32\config\SYSTEM"
        & reg.exe load HKLM\zSYS $sy 2>&1 | Out-Null
        $svc = "HKLM\zSYS\ControlSet001\Services\EasyVMBootstrap"
        & reg.exe add $svc /v ImagePath /t REG_EXPAND_SZ /d "cmd.exe /c start /b C:\Windows\Setup\Scripts\SetupComplete.cmd" /f 2>&1 | Out-Null
        & reg.exe add $svc /v Type /t REG_DWORD /d 16 /f 2>&1 | Out-Null          # own process
        & reg.exe add $svc /v Start /t REG_DWORD /d 2 /f 2>&1 | Out-Null         # auto, at boot
        & reg.exe add $svc /v ErrorControl /t REG_DWORD /d 0 /f 2>&1 | Out-Null  # ignore failure
        & reg.exe add $svc /v ObjectName /t REG_SZ /d "LocalSystem" /f 2>&1 | Out-Null
        # ALSO a RunOnce, for the case a human DOES log in (belt and suspenders)
        $sw = "${winLetter}:\Windows\System32\config\SOFTWARE"
        & reg.exe load HKLM\zSOFT $sw 2>&1 | Out-Null
        & reg.exe add "HKLM\zSOFT\Microsoft\Windows\CurrentVersion\RunOnce" /v ServerBootstrap /t REG_SZ /d "cmd.exe /c C:\Windows\Setup\Scripts\SetupComplete.cmd" /f 2>&1 | Out-Null
        & reg.exe unload HKLM\zSOFT 2>&1 | Out-Null
        # = READ IT BACK, ON THE RUNNER, BEFORE THE DISK IS SEALED ========================
        #
        # MEASURED (smokes 48301554760, 48306696437): the disk booted but the agent never installed and
        # no SetupComplete log appeared - and a headless guest gives no screen to see why. So the writes
        # are VERIFIED here, where the volume is mounted: if the service key or the script is missing,
        # this fails the BUILD (with the reason) instead of shipping a disk whose bootstrap is absent.
        if (-not (Test-Path "${winLetter}:\Windows\Setup\Scripts\SetupComplete.cmd")) {
            throw "SetupComplete.cmd is not on the disk after the copy"
        }
        # READ THE ALREADY-LOADED zSYS (do NOT load the same hive twice: a second `reg load` of one
        # file answers "The process cannot access the file because it is being used by another
        # process" - MEASURED, build 48308926186).
        $img = & reg.exe query "HKLM\zSYS\ControlSet001\Services\EasyVMBootstrap" /v ImagePath 2>&1
        Say ("=== verify service: " + (($img | Out-String).Trim()))
        if (-not (($img | Out-String) -match "SetupComplete.cmd")) {
            throw "the EasyVMBootstrap service ImagePath did not persist"
        }
        & reg.exe unload HKLM\zSYS 2>&1 | Out-Null
        Say "=== verified: SetupComplete.cmd on disk + EasyVMBootstrap service registered (agent installs at boot, no logon)"
    } else {
        Say "=== WARNING: no SetupComplete.cmd given; the guest will have no agent"
    }

    # = A FIRST-BOOT `unattend.xml` AT C:\Windows\Panther: THE SUPPORTED APPLIED-IMAGE HOOK ====
    #
    # MEASURED (smoke 48352007531's SAC console): the APPLIED image boots to a full Windows Server
    # Datacenter Core (SAC + CMD came up) - so the disk is good; only the agent never installed, because
    # NOBODY LOGGED IN and neither the boot service nor RunOnce fired the script. The supported way to
    # run something once at first boot of a dism-applied image is an `unattend.xml` in
    # `Windows\Panther`: Windows processes THAT file's oobeSystem on first boot (it is how Microsoft's
    # own tools finalise an applied image), so a local admin account + AutoLogon + a FirstLogonCommand
    # that runs SetupComplete.cmd all fire with no human.
    $panther = "${winLetter}:\Windows\Panther"
    New-Item -ItemType Directory -Force -Path $panther | Out-Null
    $cn = $ComputerName; $au = $AdminUser; $ap = $AdminPassword
    $unattend = @(
      '<?xml version="1.0" encoding="utf-8"?>',
      '<unattend xmlns="urn:schemas-microsoft-com:unattend">',
      ' <settings pass="oobeSystem">',
      '  <component name="Microsoft-Windows-Shell-Setup" processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State">',
      ("   <ComputerName>" + $cn + "</ComputerName>"),
      '   <UserAccounts><LocalAccounts><LocalAccount wcm:action="add">',
      ("    <Name>" + $au + "</Name><DisplayName>" + $au + "</DisplayName><Group>Administrators</Group>"),
      ("    <Password><Value>" + $ap + "</Value><PlainText>true</PlainText></Password>"),
      '   </LocalAccount></LocalAccounts></UserAccounts>',
      '   <AutoLogon>',
      ("    <Username>" + $au + "</Username><Password><Value>" + $ap + "</Value><PlainText>true</PlainText></Password>"),
      '    <Enabled>true</Enabled><LogonCount>1</LogonCount>',
      '   </AutoLogon>',
      '   <OOBE><HideEULAPage>true</HideEULAPage><HideLocalAccountScreen>true</HideLocalAccountScreen><HideOnlineAccountScreens>true</HideOnlineAccountScreens><HideWirelessSetupInOOBE>true</HideWirelessSetupInOOBE><NetworkLocation>Work</NetworkLocation><ProtectYourPC>3</ProtectYourPC><SkipMachineOOBE>true</SkipMachineOOBE><SkipUserOOBE>true</SkipUserOOBE></OOBE>',
      '   <FirstLogonCommands>',
      '    <SynchronousCommand wcm:action="add"><Order>1</Order><CommandLine>cmd.exe /c C:\Windows\Setup\Scripts\SetupComplete.cmd</CommandLine><Description>install easyvm-agent</Description></SynchronousCommand>',
      '   </FirstLogonCommands>',
      '  </component>',
      ' </settings>',
      '</unattend>'
    ) -join "`r`n"
    Set-Content -Path (Join-Path $panther "unattend.xml") -Value $unattend -Encoding UTF8
    Say "=== placed Panther\unattend.xml (admin $au + AutoLogon + FirstLogonCommand -> SetupComplete)"

    # make the built-in Administrator enabled too, as a belt: an offline SAM F-bit clear is fiddly, so
    # rely on the Panther account above; only the TPM lab key is set here.
    $sy = "${winLetter}:\Windows\System32\config\SYSTEM"
    & reg.exe load HKLM\zSYS $sy 2>&1 | Out-Null
    & reg.exe add "HKLM\zSYS\Setup\LabConfig" /v BypassTPMCheck /t REG_DWORD /d 1 /f 2>&1 | Out-Null
    & reg.exe unload HKLM\zSYS 2>&1 | Out-Null

    # ---- 7. unmount
    Say "=== detaching the VHDX"
    $dp2 = (@(('select vdisk file="' + $Out + '"'), 'detach vdisk') -join "`r`n")
    $dp2File = Join-Path (Split-Path $Out -Parent) "rmvhd.txt"
    Set-Content -Path $dp2File -Value $dp2 -Encoding ASCII
    & diskpart.exe /s $dp2File 2>&1 | ForEach-Object { $_ }
    $sz = (Get-Item $Out).Length
    Say ("SERVER2025-OK {0} {1}" -f $Out, $sz)
}
catch {
    Say ("SERVER2025-FAIL " + $_.Exception.Message)
    try { $dp3 = @("select vdisk file=`"$Out`"","detach vdisk"); $f=Join-Path (Split-Path $Out -Parent) "rmvhd2.txt"; Set-Content $f $dp3 -Encoding ASCII; & diskpart.exe /s $f 2>&1 | Out-Null } catch {}
    exit 1
}
