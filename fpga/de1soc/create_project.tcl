# Create the Quartus project for the DE1-SoC prototype.
#
#   cd fpga/de1soc
#   quartus_sh -t create_project.tcl
#
# The project goes to fpga/de1soc/build/ (not in git). RTL sources come from info.yaml, in
# order, so the FPGA builds the same file list as the ASIC flow.
#
# FPGA pin numbers are from the DE1-SoC Board Baseline Pinout that ships with Quartus
# (common/devplatforms/DE1_SoC_Board) and match the DE1-SoC User Manual.

package require ::quartus::project

set here [file normalize [file dirname [info script]]]
set root [file normalize [file join $here .. ..]]
set build [file join $here build]

# ---- source_files from info.yaml ----
set sources {}
set in_list 0
set fh [open [file join $root info.yaml] r]
while {[gets $fh line] >= 0} {
    if {[regexp {^\s*source_files:} $line]} {
        set in_list 1
    } elseif {$in_list && [regexp {^\s*-\s*"([^"]+)"} $line -> name]} {
        lappend sources $name
    } elseif {$in_list && ![regexp {^\s*(#.*)?$} $line]} {
        set in_list 0
    }
}
close $fh
if {[llength $sources] == 0} {
    error "no source_files found in info.yaml"
}

# ---- RTL copy with Quartus 18.1 syntax fixes ----
# Quartus 18.1 rejects "for (genvar ...)" and a module-level "if" outside generate. The RTL
# is copied to build/rtl and those lines are rewritten there; src/ is not touched. Each fix
# lists the file, the text to find, the replacement and how often the text must occur. If
# the RTL changes so that a fix no longer applies, the script stops.
set fixes {
    {L1-PEm-system/L2-PEm-engine/L3-GPIO-mapping-table/gpio_mapping_table.sv
        "for (genvar pin = 0;" "for (pin = 0;" 2}
    {L1-PEm-system/L2-PEm-engine/L3-GPIO-mapping-table/gpio_mapping_table.sv
        "    int unsigned        physical_index;\n"
        "    int unsigned        physical_index;\n    genvar              pin;\n" 1}
    {L1-PEm-system/L2-PEm-engine/L3-PEm-core-array/pem_core_array.sv
        "for (genvar core = 0;" "for (core = 0;" 1}
    {L1-PEm-system/L2-PEm-engine/L3-PEm-core-array/pem_core_array.sv
        "    logic                      sync_csr_write_rejected;\n"
        "    logic                      sync_csr_write_rejected;\n    genvar                     core;\n" 1}
    {L1-PEm-system/L2-uart-controller/uart-controller.sv
        "  if (CLK_PER_BIT < 2 ||" "  generate if (CLK_PER_BIT < 2 ||" 1}
    {L1-PEm-system/L2-uart-controller/uart-controller.sv
        "    \$error(\"Invalid UART parameters\");\n  end\n"
        "    initial \$fatal(1, \"Invalid UART parameters\");\n  end endgenerate\n" 1}
}

foreach name $sources {
    set fh [open [file join $root src $name] r]
    fconfigure $fh -translation auto -encoding utf-8
    set text [read $fh]
    close $fh
    foreach fix $fixes {
        lassign $fix file from to count
        if {$file ne $name} continue
        set from [subst -nocommands -novariables $from]
        set to   [subst -nocommands -novariables $to]
        set found [expr {[llength [split [string map [list $from \x01] $text] \x01]] - 1}]
        if {$found != $count} {
            error "$name: expected $count x \"$from\", found $found. Update the fixes in create_project.tcl"
        }
        set text [string map [list $from $to] $text]
    }
    set out [file join $build rtl $name]
    file mkdir [file dirname $out]
    set fh [open $out w]
    fconfigure $fh -translation lf -encoding utf-8
    puts -nonewline $fh $text
    close $fh
}

file mkdir $build
cd $build
project_new de1soc_top -overwrite

set_global_assignment -name FAMILY "Cyclone V"
set_global_assignment -name DEVICE 5CSEMA5F31C6
set_global_assignment -name TOP_LEVEL_ENTITY de1soc_top
set_global_assignment -name PROJECT_OUTPUT_DIRECTORY output_files
set_global_assignment -name NUM_PARALLEL_PROCESSORS 4
# The paths to GPIO_SPI_CS_N have little slack: with seeds 1 and 4 setup fails by about 0.1 ns.
# After a change of the RTL, check the timing report and try other seeds if needed.
set_global_assignment -name SEED 3
set_global_assignment -name RESERVE_ALL_UNUSED_PINS_WEAK_PULLUP "AS INPUT TRI-STATED"

set_global_assignment -name SYSTEMVERILOG_FILE ../de1soc_top.sv
set_global_assignment -name SYSTEMVERILOG_FILE ../hps_loan_io.sv
foreach name $sources {
    set path rtl/$name
    if {[file extension $name] eq ".sv"} {
        set_global_assignment -name SYSTEMVERILOG_FILE $path
    } else {
        set_global_assignment -name VERILOG_FILE $path
    }
}
set_global_assignment -name SDC_FILE ../de1soc_top.sdc

# ---- Pins ----
proc pin {port loc} {
    set_location_assignment PIN_$loc -to $port
    set_instance_assignment -name IO_STANDARD "3.3-V LVTTL" -to $port
}
proc bus {port locs} {
    set i 0
    foreach loc $locs {
        pin "${port}\[$i\]" $loc
        incr i
    }
}

pin CLOCK_50 AF14
bus KEY  {AA14 AA15 W15 Y16}
bus SW   {AB12 AC12 AF9 AF10 AD11 AD12 AE11 AC9 AD10 AE12}
bus LEDR {V16 W16 V17 V18 W17 W19 Y19 W20 W21 Y21}
bus HEX0 {AE26 AE27 AE28 AG27 AF28 AG28 AH28}
bus HEX1 {AJ29 AH29 AH30 AG30 AF29 AF30 AD27}
bus HEX2 {AB23 AE29 AD29 AC28 AD30 AC29 AC30}
bus HEX3 {AD26 AC27 AD25 AC25 AB28 AB25 AB22}
bus HEX4 {AA24 Y23 Y24 W22 W24 V23 W25}
bus HEX5 {V25 AA28 Y27 AB27 AB26 AA26 AA25}

pin GPIO_SCLK_RX   AE18   ;# GPIO_0[26]
pin GPIO_MISO      AE19   ;# GPIO_0[27]
pin GPIO_SCLK_TX   AF20   ;# GPIO_0[28]
pin GPIO_MOSI      AF21   ;# GPIO_0[29]
pin GPIO_UART_RX   AF19   ;# GPIO_0[30]
pin GPIO_UART_TX   AG21   ;# GPIO_0[31]
pin GPIO_MCU_RST_N AF18   ;# GPIO_0[32]
pin GPIO_SPI_SCLK  AG20   ;# GPIO_0[33]
pin GPIO_SPI_MOSI  AG18   ;# GPIO_0[34]
pin GPIO_SPI_MISO  AJ21   ;# GPIO_0[35]
pin GPIO_SPI_CS_N  AD20   ;# GPIO_0[25]

# On-board ADC and I2C bus (user manual tables 3-22, 3-13 and 3-17, same pins in the schematic)
pin ADC_CONVST    AJ4
pin ADC_DOUT      AK3
pin ADC_DIN       AK4
pin ADC_SCLK      AK2
pin FPGA_I2C_SCLK J12
pin FPGA_I2C_SDAT K12
pin TD_RESET_N    F6

# On-board Ethernet PHY on HPS_GPIO14 to 27 (user manual and schematic). The fabric reaches these pins
# only through the loan I/O of the HPS, which has its own names for the pads.
set gpio 14
foreach {port loc pad} {
    HPS_ENET_GTX_CLK      H19 P19A0T
    HPS_ENET_TX_DATA\[0\] F20 P19B0T
    HPS_ENET_TX_DATA\[1\] J19 P19A1T
    HPS_ENET_TX_DATA\[2\] F21 P19B1T
    HPS_ENET_TX_DATA\[3\] F19 P20A0T
    HPS_ENET_RX_DATA\[0\] A21 P20B0T
    HPS_ENET_MDIO         E21 P20A1T
    HPS_ENET_MDC          B21 P20B1T
    HPS_ENET_RX_DV        K17 P21A0T
    HPS_ENET_TX_EN        A20 P21B0T
    HPS_ENET_RX_CLK       G20 P21A1T
    HPS_ENET_RX_DATA\[1\] B20 P21B1T
    HPS_ENET_RX_DATA\[2\] B18 P22A0T
    HPS_ENET_RX_DATA\[3\] D21 P22B0T
} {
    pin $port $loc
    set_instance_assignment -name HPS_LOCATION PIN_$pad -entity hps_loan_border -to "pad\[$gpio\]"
    incr gpio
}
set_instance_assignment -name HPS_PARTITION ON -entity hps_loan_border
set_instance_assignment -name HPS_LOCATION HPSPERIPHERALGPIO_X87_Y74_N111 -entity hps_loan_border -to gpio_inst

# Defined levels while the MCU is absent or in reset: UART idle, not in reset. ADC_DOUT is
# high impedance between conversions.
foreach port {GPIO_UART_RX GPIO_MCU_RST_N GPIO_MISO ADC_DOUT
              GPIO_SPI_SCLK GPIO_SPI_MOSI GPIO_SPI_CS_N GPIO_SPI_MISO} {
    set_instance_assignment -name WEAK_PULL_UP_RESISTOR ON -to $port
}
# Moderate drive on the jumper wires, to limit ringing. The board adds 47 ohm in series.
foreach port {GPIO_SCLK_RX GPIO_SCLK_TX GPIO_MOSI GPIO_UART_TX
              GPIO_SPI_SCLK GPIO_SPI_MOSI GPIO_SPI_CS_N GPIO_SPI_MISO} {
    set_instance_assignment -name CURRENT_STRENGTH_NEW 8MA -to $port
}
# SPI outputs use the I/O cell registers: short and repeatable clock-to-pad delay
foreach port {GPIO_SCLK_RX GPIO_SCLK_TX GPIO_MOSI} {
    set_instance_assignment -name FAST_OUTPUT_REGISTER ON -to $port
}

export_assignments
project_close
puts "Created [file join $build de1soc_top.qpf] with [llength $sources] RTL files"
