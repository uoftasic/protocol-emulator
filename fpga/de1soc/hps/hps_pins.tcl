# Make the HPS lend the pins of the Ethernet PHY (HPS_GPIO14 to 27) to the FPGA fabric:
#
#   quartus_stp -t hps_pins.tcl
#
# Once after power-up, with no software running on the HPS. This does what a boot loader would do for
# pins used as loan I/O, but over JTAG. Only registers are written, so a power cycle undoes it. The
# steps follow the scan manager and freeze controller drivers of U-Boot (arch/arm/mach-socfpga).

set here [file dirname [info script]]
source [file join $here dap.tcl]
source [file join $here iocsr.tcl]

# Reset manager
set MPUMODRST 0xFFD05010
set PERMODRST 0xFFD05014
# System manager: ID, freeze controller (one register per bank), pin multiplexers
set SILICONID 0xFFD08000
set VIOCTRL   0xFFD08040
set FRZ_SRC   0xFFD08054
set MIXED1IO0 0xFFD08500
set GPLMUX14  0xFFD0860C
# Scan manager
set SCAN_STAT 0xFFF02000
set SCAN_EN   0xFFF02004
set SCAN_FIFO1 0xFFF02010
set SCAN_FIFO2 0xFFF02014
set SCAN_FIFO4 0xFFF0201C

proc scan_idle {} {
    for {set i 0} {$i < 100} {incr i} {
        if {([mem_read $::SCAN_STAT] & 0xF0000000) == 0} return
    }
    error "scan manager busy"
}

# Shift the I/O configuration of one bank in, in packets of up to 128 bits
proc scan_chain {id bits words} {
    scan_idle
    mem_write $::SCAN_EN [expr {1 << $id}]
    while {$bits > 0} {
        set n [expr {$bits > 128 ? 128 : $bits}]
        mem_write $::SCAN_FIFO2 [expr {0x80 | ($n - 1) << 8}]
        for {} {$n >= 32} {incr n -32; incr bits -32} {
            mem_write $::SCAN_FIFO4 [lindex $words 0]
            set words [lrange $words 1 end]
        }
        if {$n > 24} {
            mem_write $::SCAN_FIFO4 [lindex $words 0]
        } else {
            for {set i 0} {$i < $n} {incr i 8} {
                mem_write $::SCAN_FIFO1 [expr {[lindex $words 0] >> $i & 0xFF}]
            }
        }
        incr bits -$n
        scan_idle
    }
    mem_write $::SCAN_EN 0
}

proc hps_pins {} {
    dap_power
    set id [mem_read $::SILICONID]
    if {$id >> 16 != 0} { error "unexpected silicon ID [hex $id]" }
    mem_write $::MPUMODRST 3                                    ;# hold both CPUs in reset
    mem_write $::PERMODRST [expr {[mem_read $::PERMODRST] | 0xC0}]  ;# and both watchdogs
    mem_write $::FRZ_SRC 0                                      ;# freeze control by software
    foreach bank {0 1 2} {
        set reg [expr {$::VIOCTRL + 4 * $bank}]
        mem_write $reg 0x03
        mem_write $reg 0x00
    }
    foreach bank {0 1 2} {
        scan_chain $bank [lindex $::iocsr($bank) 0] [lrange $::iocsr($bank) 1 end]
    }
    for {set i 0} {$i < 14} {incr i} {
        mem_write [expr {$::MIXED1IO0 + 4 * $i}] 0              ;# GPIO or loan I/O
        mem_write [expr {$::GPLMUX14 + 4 * $i}] 0               ;# loan I/O
    }
    foreach bank {0 1 2} {
        set reg [expr {$::VIOCTRL + 4 * $bank}]
        foreach value {0x03 0x0F 0x1F} { mem_write $reg $value }
        if {[mem_read $reg] != 0x1F} { error "I/O bank $bank does not leave the frozen state" }
    }
}

dap_open
set failed [catch hps_pins message]
dap_close
if {$failed} {
    puts "ERROR: $message"
    exit 1
}
puts "The HPS lends the pins of the Ethernet PHY to the FPGA"
