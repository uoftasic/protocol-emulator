# Test the Ethernet port of the FPGA board (command n) from this PC: ping, then UDP echo.
#   .\net_test.ps1                   10 s of UDP traffic per line
#   .\net_test.ps1 -Seconds 60
#   .\net_test.ps1 -Build            the chip adds header, padding and FCS to the answers (command N)
# Connect the RJ45 of the DE1-SoC to a free network port of the PC, and run
# fpga/de1soc/hps/hps_pins.tcl once after the board was powered up. The board is 169.254.77.2: a PC
# port without DHCP gives itself an address in the same network after a while, so no network setting
# has to be changed.
param([int]$Seconds = 10, [string]$Address = '169.254.77.2', [int]$LinkTimeout = 60, [string]$Port,
      [switch]$Build)
$ErrorActionPreference = 'Stop'
if (-not $Port) {
    $dev = Get-CimInstance Win32_PnPEntity | Where-Object { $_.DeviceID -match 'VID_0483&PID_374B&MI_02' }
    if ("$($dev.Name)" -notmatch '\((COM\d+)\)') { throw 'ST-LINK virtual COM port not found' }
    $Port = $Matches[1]
}

# The echo test has to keep up with the line, so it is compiled. window: datagrams under way at once.
Add-Type -TypeDefinition @'
using System;
using System.Diagnostics;
using System.Net;
using System.Net.Sockets;
public static class UdpEcho {
    // Returns sent, good, wrong, lost, kbit/s of UDP data in each direction
    public static long[] Run(string address, int size, int window, int ms) {
        var random = new Random(1);
        long sent = 0, good = 0, wrong = 0, lost = 0, bytes = 0;
        using (var s = new Socket(AddressFamily.InterNetwork, SocketType.Dgram, ProtocolType.Udp)) {
            s.ReceiveBufferSize = 1 << 20;
            s.Connect(IPAddress.Parse(address), 7);
            s.ReceiveTimeout = 500;
            var pending = new System.Collections.Generic.Dictionary<uint, byte[]>();
            var buffer = new byte[2048];
            var time = Stopwatch.StartNew();
            while (time.ElapsedMilliseconds < ms || pending.Count > 0) {
                while (pending.Count < window && time.ElapsedMilliseconds < ms) {
                    var data = new byte[size > 0 ? size : random.Next(4, 1473)];
                    random.NextBytes(data);
                    BitConverter.GetBytes((uint)sent).CopyTo(data, 0);
                    pending[(uint)sent] = data;
                    s.Send(data);
                    sent++;
                }
                int n;
                try { n = s.Receive(buffer); }
                catch (SocketException) { lost += pending.Count; pending.Clear(); continue; }
                byte[] want;
                uint key = n >= 4 ? BitConverter.ToUInt32(buffer, 0) : uint.MaxValue;
                bool ok = pending.TryGetValue(key, out want) && want.Length == n;
                for (int i = 0; ok && i < n; i++) ok = buffer[i] == want[i];
                if (ok) { good++; bytes += n; pending.Remove(key); } else wrong++;
            }
            return new long[] { sent, good, wrong, lost, bytes * 8 / Math.Max(1, time.ElapsedMilliseconds) };
        }
    }
}
'@

$sp = New-Object System.IO.Ports.SerialPort $Port, 115200, 'None', 8, 'One'
$sp.ReadTimeout = 500
$sp.Open()
$failed = 0
try {
    $sp.DiscardInBuffer()
    $sp.Write($(if ($Build) { 'N' } else { 'n' }))
    $end = (Get-Date).AddSeconds($LinkTimeout)
    $up = $false
    while (-not $up) {
        if ((Get-Date) -gt $end) { throw "No link within $LinkTimeout s. Is the cable connected?" }
        try { $line = $sp.ReadLine().TrimEnd() } catch [TimeoutException] { continue }
        $line
        if ($line -like 'DONE*') { throw 'The firmware gave up, see above' }
        $up = $line -like '*link up*'
    }
    # The PC needs its own address first, up to a minute without a DHCP server
    $ping = New-Object System.Net.NetworkInformation.Ping
    while ($true) {
        # Send throws while the port has no address, for example just after the link came back
        try { if ($ping.Send($Address, 500).Status -eq 'Success') { break } }
        catch [System.Net.NetworkInformation.PingException] { }
        if ((Get-Date) -gt $end) { throw "$Address does not answer to ping" }
        Start-Sleep -Milliseconds 500
    }
    foreach ($size in 32, 1472) {
        $times = foreach ($i in 1..100) {
            $r = $ping.Send($Address, 1000, (New-Object byte[] $size))
            if ($r.Status -eq 'Success' -and $r.Buffer.Length -eq $size) { $r.RoundtripTime }
        }
        $times = @($times)
        $ok = $times.Count -eq 100
        if (-not $ok) { $failed++ }
        '  {0} ping {1} bytes: {2} of 100 answered, at most {3} ms' -f @('FAIL', 'PASS')[[int]$ok], $size,
            $times.Count, ($times | Measure-Object -Maximum).Maximum
    }
    foreach ($case in @(18, 1), @(18, 8), @(1472, 1), @(1472, 2), @(1472, 3), @(1472, 4), @(0, 2), @(0, 4)) {
        $r = [UdpEcho]::Run($Address, $case[0], $case[1], $Seconds * 1000)
        $ok = $r[0] -gt 100 -and $r[1] -eq $r[0] -and $r[2] -eq 0
        if (-not $ok) { $failed++ }
        $name = if ($case[0]) { "$($case[0]) bytes" } else { '4-1472 bytes' }
        '  {0} UDP echo {1}, {2} at once: {3} sent, {4} good, {5} wrong, {6} lost, {7} kbit/s each way' -f
            @('FAIL', 'PASS')[[int]$ok], $name, $case[1], $r[0], $r[1], $r[2], $r[3], $r[4]
    }
} finally {
    $sp.Write('q')
    $end = (Get-Date).AddSeconds(5)
    while ((Get-Date) -lt $end) {
        try { $line = $sp.ReadLine().TrimEnd() } catch [TimeoutException] { continue }
        $line
        if ($line -like 'DONE*') { break }
    }
    $sp.Close()
}
"PC side: $failed check(s) failed"
