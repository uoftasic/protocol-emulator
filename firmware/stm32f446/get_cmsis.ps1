# Download the CMSIS headers the firmware needs, at fixed release tags, into cmsis/ (not in git).
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$dest = Join-Path $PSScriptRoot 'cmsis'
New-Item -ItemType Directory -Force $dest | Out-Null

$sources = @(
    @{ Base = 'https://raw.githubusercontent.com/STMicroelectronics/cmsis-device-f4/v2.6.9/Include'
       Files = 'stm32f4xx.h', 'stm32f446xx.h', 'system_stm32f4xx.h' },
    @{ Base = 'https://raw.githubusercontent.com/ARM-software/CMSIS_5/5.9.0/CMSIS/Core/Include'
       Files = 'core_cm4.h', 'cmsis_version.h', 'cmsis_compiler.h', 'cmsis_gcc.h', 'mpu_armv7.h' }
)
foreach ($s in $sources) {
    foreach ($f in $s.Files) {
        Invoke-WebRequest -UseBasicParsing -Uri "$($s.Base)/$f" -OutFile (Join-Path $dest $f)
    }
}
Get-ChildItem $dest | Select-Object Name, Length
