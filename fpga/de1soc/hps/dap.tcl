# ARM debug port of the HPS through the JTAG server: read and write system memory without a debugger
proc dap_open {} {
    foreach hw [get_hardware_names] { if {[string match "*DE-SoC*" $hw]} { set h $hw } }
    foreach dev [get_device_names -hardware_name $h] { if {[string match "*SOCVHPS*" $dev]} { set d $dev } }
    open_device -hardware_name $h -device_name $d
    device_lock -timeout 10000
}
proc dap_close {} { device_unlock; close_device }
# one 35-bit scan: data, A[3:2], RnW. Returns {ack data} of the scan before; a WAIT answer (1) means
# this scan was ignored, so it is sent again.
proc dap_scan {ir addr rnw data} {
    set v [expr {(wide($data) << 3) | (($addr >> 2 & 3) << 1) | $rnw}]
    for {set i 0} {$i < 200} {incr i} {
        device_ir_shift -ir_value $ir -no_captured_ir_value
        set r [device_dr_shift -length 35 -dr_value [format %09llX $v] -value_in_hex]
        scan $r %llx n
        device_run_test_idle -num_clocks 32
        if {($n & 7) == 2} { return [list 2 [expr {($n >> 3) & 0xFFFFFFFF}]] }
        if {($n & 7) != 1} { error "bad ACK [expr {$n & 7}]" }
    }
    error "WAIT for too long"
}
proc dp_write {a d} { dap_scan 0xA $a 0 $d }
proc dp_read {a} { dap_scan 0xA $a 1 0; return [dap_scan 0xA 0xC 1 0] }
proc ap_select {ap reg} { dp_write 8 [expr {$ap << 24 | $reg & 0xF0}] }
proc ap_write {ap reg d} { ap_select $ap $reg; dap_scan 0xB $reg 0 $d }
proc ap_read {ap reg} { ap_select $ap $reg; dap_scan 0xB $reg 1 0; return [dap_scan 0xA 0xC 1 0] }
proc dap_power {} {
    dp_write 4 0x50000032
    for {set i 0} {$i < 20} {incr i} { set s [lindex [dp_read 4] 1]; if {($s >> 28 & 0xA) == 0xA} break }
    return $s
}
proc dap_check {} { set s [lindex [dp_read 4] 1]; if {$s & 0x20} { dp_write 4 0x50000032; error "bus error" } }
proc mem_read {a} { ap_write 0 4 $a; set v [lindex [ap_read 0 0xC] 1]; dap_check; return $v }
proc mem_write {a d} { ap_write 0 4 $a; ap_write 0 0xC $d; dap_check }
proc hex {v} { format 0x%08X $v }