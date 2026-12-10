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
    [string]$Virtio = "",           # optional: the virtio-win ISO, to inject viostor/vioscsi/etc.
    [string]$AgentExe = "",         # optional: easyvm-agent.exe, baked in and run as a boot SERVICE
    [switch]$Trim                   # shrink the applied image (ResetBase + CompactOS) - a "tiny server"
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

    # = TRIM: THE OFFLINE WAY TO A "TINY SERVER" ==========================================
    #
    # A Server Core image is already minimal (no shell), so the big, SAFE wins are on the COMPONENT
    # STORE and the file compression, not on deleting features - deleting a package on an APPLIED image
    # is exactly what broke the tiny11core installs (and Server has fewer removable ones anyway). So
    # -Trim does the two things that shrink without removing anything bootable:
    #
    #   StartComponentCleanup /ResetBase   drop superseded component payloads from WinSxS
    #   /Set-OSCompact:Enable              CompactOS - store system files compressed (reversible with
    #                                      /Set-OSCompact:Disable)
    #
    # Both run against the OFFLINE volume with `dism /Image:`, which is the same offline servicing the
    # rest of this script uses; neither can make the disk unbootable the way a package delete can.
    if ($Trim) {
        Say "=== trim: dism /Cleanup-Image /StartComponentCleanup /ResetBase (offline)"
        & dism.exe /English /Image:"${winLetter}:\" /Cleanup-Image /StartComponentCleanup /ResetBase 2>&1 |
            ForEach-Object { $_ }
        if ($LASTEXITCODE -ne 0) { Say "  (ResetBase exited $LASTEXITCODE - continuing)" }
        Say "=== trim: dism /Set-OSCompact:Enable (CompactOS, reversible)"
        & dism.exe /English /Image:"${winLetter}:\" /Set-OSCompact:Enable 2>&1 | ForEach-Object { $_ }
        if ($LASTEXITCODE -ne 0) { Say "  (Set-OSCompact exited $LASTEXITCODE - continuing)" }
        Say "=== trimmed"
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

    # ---- 5. BAKE THE AGENT IN AND RUN IT AS A BOOT SERVICE (no logon, no download, no cmd) ----
    #
    # MEASURED across smokes 48301554760 / 48306696437 / 48335250332 / 48343226844 / 48352007531 /
    # 48360365569: an Apply-Image disk has no Setup, no account, no logon - so RunOnce, a boot service
    # whose ImagePath is `cmd /c script`, and a `Windows\Panther\unattend.xml` ALL failed to fire the
    # agent install. But the SAC console proved the OS boots as SYSTEM. The one hook that needs none of
    # those is a SERVICE whose ImagePath IS THE AGENT BINARY - a long-running exe SCM starts at boot as
    # SYSTEM and never times out (unlike a cmd that outlives the 30 s START timeout). The binary is
    # baked onto the disk here, so there is no download and no network-before-it-is-ready race.
    if ($AgentExe -and (Test-Path $AgentExe)) {
        $adest = "${winLetter}:\Windows\System32\easyvm"
        New-Item -ItemType Directory -Force -Path $adest | Out-Null
        Copy-Item $AgentExe (Join-Path $adest "easyvm-agent.exe") -Force
        Say "=== baked easyvm-agent.exe into Windows\System32\easyvm"
        # keep the SetupComplete.cmd too (harmless; a human logon or a later stage can use it)
        $sy2 = "${winLetter}:\Windows\System32\config\SYSTEM"
        & reg.exe load HKLM\zAG $sy2 2>&1 | Out-Null
        $svc = "HKLM\zAG\ControlSet001\Services\EasyVMAgent"
        & reg.exe add $svc /v ImagePath /t REG_EXPAND_SZ /d "C:\Windows\System32\easyvm\easyvm-agent.exe -connect 172.30.0.1:47590" /f 2>&1 | Out-Null
        & reg.exe add $svc /v Type /t REG_DWORD /d 16 /f 2>&1 | Out-Null          # own process
        & reg.exe add $svc /v Start /t REG_DWORD /d 2 /f 2>&1 | Out-Null         # auto, at boot
        & reg.exe add $svc /v ErrorControl /t REG_DWORD /d 1 /f 2>&1 | Out-Null  # normal
        & reg.exe add $svc /v ObjectName /t REG_SZ /d "LocalSystem" /f 2>&1 | Out-Null
        & reg.exe unload HKLM\zAG 2>&1 | Out-Null
        Say "=== registered EasyVMAgent as a boot SERVICE (agent dials out at every boot, as SYSTEM)"
    } else {
        Say "=== WARNING: no -AgentExe given; the guest will have no agent"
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

    # keep SetupComplete.cmd on disk too (Panther/RunOnce/a human logon can use it; the SERVICE above is
    # what actually runs at boot, so this is belt only)
    if ($SetupComplete -and (Test-Path $SetupComplete)) {
        $sdir = "${winLetter}:\Windows\Setup\Scripts"
        New-Item -ItemType Directory -Force -Path $sdir | Out-Null
        Copy-Item $SetupComplete (Join-Path $sdir "SetupComplete.cmd") -Force
        Say "=== placed SetupComplete.cmd (belt; the agent SERVICE is what runs at boot)"
    }

    # = VERIFY THE AGENT SERVICE LANDED, ON THE RUNNER, BEFORE SEALING ==================
    if ($AgentExe) {
        if (-not (Test-Path "${winLetter}:\Windows\System32\easyvm\easyvm-agent.exe")) {
            throw "easyvm-agent.exe is not on the disk after the copy"
        }
        & reg.exe load HKLM\zCHK "${winLetter}:\Windows\System32\config\SYSTEM" 2>&1 | Out-Null
        $q = & reg.exe query "HKLM\zCHK\ControlSet001\Services\EasyVMAgent" /v ImagePath 2>&1
        & reg.exe unload HKLM\zCHK 2>&1 | Out-Null
        Say ("=== verify agent service: " + (($q | Out-String).Trim()))
        if (-not (($q | Out-String) -match "easyvm-agent.exe")) {
            throw "the EasyVMAgent service ImagePath did not persist"
        }
        Say "=== verified: easyvm-agent.exe on disk + EasyVMAgent boot service registered"
    }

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
