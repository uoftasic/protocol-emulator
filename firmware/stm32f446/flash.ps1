# Program the board by copying the image to the ST-LINK mass storage drive.
param([string]$Image = (Join-Path $PSScriptRoot 'build\firmware.bin'))
$ErrorActionPreference = 'Stop'
$volume = Get-Volume | Where-Object { $_.FileSystemLabel -eq 'NOD_F446ZE' -and $_.DriveLetter }
if (@($volume).Count -ne 1) { throw 'Expected exactly one NOD_F446ZE drive. Is the Nucleo connected?' }
$drive = "$($volume.DriveLetter):\"
Copy-Item $Image $drive
Start-Sleep -Seconds 4      # the ST-LINK programs the flash, then remounts the drive
$fail = Join-Path $drive 'FAIL.TXT'
if (Test-Path $fail) { throw "ST-LINK reports: $(Get-Content $fail -Raw)" }
"Programmed $((Get-Item $Image).Length) bytes through $drive"
