# Send one command to the firmware and print its output until the DONE line.
#   .\run.ps1 4            stage 4
#   .\run.ps1 l -Seconds 75
param([Parameter(Mandatory)][string]$Command, [int]$Seconds = 45, [string]$Port)
$ErrorActionPreference = 'Stop'
if (-not $Port) {
    $dev = Get-CimInstance Win32_PnPEntity | Where-Object { $_.DeviceID -match 'VID_0483&PID_374B&MI_02' }
    if ("$($dev.Name)" -notmatch '\((COM\d+)\)') { throw 'ST-LINK virtual COM port not found' }
    $Port = $Matches[1]
}
$sp = New-Object System.IO.Ports.SerialPort $Port, 115200, 'None', 8, 'One'
$sp.ReadTimeout = 500
$sp.Open()
try {
    $sp.DiscardInBuffer()
    $sp.Write($Command)
    $end = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $end) {
        try { $line = $sp.ReadLine().TrimEnd() } catch [TimeoutException] { continue }
        $line
        if ($line -like 'DONE*') { return }
    }
    throw "No DONE line within $Seconds s"
} finally { $sp.Close() }
