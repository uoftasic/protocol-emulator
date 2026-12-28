#!/bin/bash
# Run all co-simulation scenarios in parallel (Linux or WSL; needs icarus and cocotb).
# RTL_DIR selects another source tree, e.g. fpga/de1soc/build/rtl.
# Arguments select scenarios by name prefix, e.g. run.sh board
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
rtl=${RTL_DIR:-$root/src}
[ -d "$HOME/cocotb-env/bin" ] && export PATH="$HOME/cocotb-env/bin:$PATH"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

gcc -std=gnu99 -Wall -Wextra -O2 -shared -fPIC -I"$here/../common" \
    -o "$work/libpem.so" "$here/cosim_shim.c" "$here/../common/pem_link_proto.c" \
    "$here/../common/pem_programs.c" "$here/../common/pem_eth.c" "$here/../common/pem_net.c" || exit 1
sources=$(sed -n '/source_files:/,/^# The pinout/s/^ *- *"\([^"]*\)".*/\1/p' "$root/info.yaml" | tr -d '\r' | sed "s|^|$rtl/|")

scenario() {    # name, bench (tb_*.v), Verilog parameter, then VAR=value settings
    local name=$1 bench=$2 param=$3
    shift 3
    local wrapper=
    [[ $bench = board || $bench = spi_master || $bench = i2c_slave || $name = *_board ]] &&
        wrapper="-DBOARD $root/fpga/de1soc/de1soc_top.sv $here/hps_loan_io_model.v"
    mkdir "$work/$name"
    iverilog -g2012 -s "tb_$bench" -P"tb_$bench.$param" -o "$work/$name/sim.vvp" \
        $sources $wrapper "$here/tb_$bench.v" > "$work/$name.log" 2>&1 || {
        echo "FAIL $name: compile"; grep -v sorry "$work/$name.log" | head; return 1; }
    (cd "$work/$name" && env "$@" PEM_LINK_LIB="$work/libpem.so" PYTHONPATH="$here" \
        PYGPI_PYTHON_BIN="$(cocotb-config --python-bin)" COCOTB_TEST_MODULES="test_$bench" \
        TOPLEVEL_LANG=verilog COCOTB_TOPLEVEL="tb_$bench" \
        vvp -M "$(cocotb-config --lib-dir)" -m "$(cocotb-config --lib-name vpi icarus)" sim.vvp) \
        >> "$work/$name.log" 2>&1
    local result=FAIL
    grep -q 'TESTS=1 PASS=1 FAIL=0' "$work/$name.log" && result=PASS
    echo "$result $name: $(grep -oE '(SCLK /|BOARD |RG?MII |SPI (slave|master) |I2C slave ).*' "$work/$name.log" | tail -1)"
    [ $result = PASS ] || { grep -E 'Error|error|assert' "$work/$name.log" | tail -8; return 1; }
}

pids=()
filter=("$@")
start() {       # scenario name, then the command to run for it
    local f
    for f in "${filter[@]:-}"; do
        if [[ $1 == "$f"* ]]; then
            "${@:2}" &
            pids+=($!)
            return
        fi
    done
}
run() { start "$1" scenario "$@"; }
net() {
    local out
    out=$(python3 "$here/test_net.py" "$work/libpem.so" 2>&1) && echo "PASS net: $out" || { echo "FAIL net: $out"; return 1; }
}
# Link and protocol layer with the echo program
run one_sm_div8   cosim MISO_DELAY_NS=22 SCLK_SEL=1 MISO_DLY=2 SMS=1  BYTES=700
run four_sm_div4  cosim MISO_DELAY_NS=22 SCLK_SEL=0 MISO_DLY=2 SMS=15 BYTES=600
run four_sm_dly3  cosim MISO_DELAY_NS=45 SCLK_SEL=0 MISO_DLY=3 SMS=15 BYTES=600
run gap_nack      cosim MISO_DELAY_NS=22 SCLK_SEL=0 MISO_DLY=3 SMS=1  BYTES=1200 GAP=3
run slow_service  cosim MISO_DELAY_NS=22 SCLK_SEL=0 MISO_DLY=3 SMS=15 BYTES=400 SERVICE_EVERY=60
# A 22 ns MCU delay cannot meet the 20 ns window of miso_dly = 1
run dly1_too_late cosim MISO_DELAY_NS=22 SCLK_SEL=0 MISO_DLY=1 SMS=1  BYTES=200 EXPECT=fail
# Protocol programs on the FPGA wrapper, with models of the devices on the board
run board_spi_ltc2308 board ADC_AD7928=0 COMBO=spi AD7928=0
run board_spi_ad7928  board ADC_AD7928=1 COMBO=spi AD7928=1
run board_i2c         board ADC_AD7928=0 COMBO=i2c
run board_i2c_400k    board I2C_FAST=1 COMBO=i2c FAST=1
# The timing check of standard mode must notice the fast program
run board_i2c_too_fast board I2C_FAST=0 COMBO=i2c FAST=1 EXPECT=fail
# I2C master with open-drain SCL, without and with a device that stretches the clock
run board_i2c_od_400k    board I2C_FAST=1 COMBO=i2c_od FAST=1
run board_i2c_od_100k    board I2C_FAST=0 COMBO=i2c_od
run board_i2c_od_stretch board I2C_FAST=1 COMBO=i2c_od FAST=1 STRETCH=1
# UART programs at other rates, and with a peer that is 3 % off
for baud in 9600 230400 460800 921600 1000000 2500000 3125000; do
    run board_uart_$baud board ADC_AD7928=0 COMBO=uart BAUD=$baud
done
run board_uart_fast_peer board ADC_AD7928=0 COMBO=uart SKEW=3
run board_uart_slow_peer board ADC_AD7928=0 COMBO=uart SKEW=-3
run board_uart_wrong_peer board ADC_AD7928=0 COMBO=uart SKEW=8 EXPECT=fail
# 10 Mbit/s Ethernet: MDIO, RMII TX and RMII RX programs against a PHY model
run rmii_tx     rmii MISO_DELAY_NS=22 SCENARIO=tx
run rmii_rx     rmii MISO_DELAY_NS=22 SCENARIO=rx
run rmii_duplex rmii MISO_DELAY_NS=22 SCENARIO=duplex
# The same over RGMII. The receive clock is the PHY's: exact, 200 ppm off, and with skewed data
run rgmii_tx      rgmii RXD_SKEW_PS=500 SCENARIO=tx
run rgmii_rx      rgmii RXD_SKEW_PS=500 SCENARIO=rx
run rgmii_rx_fast rgmii RXC_PERIOD_PS=399920 SCENARIO=rx
run rgmii_rx_slow rgmii RXC_PERIOD_PS=400080 SCENARIO=rx
run rgmii_rx_skew rgmii RXD_SKEW_PS=-15000 SCENARIO=rx
run rgmii_duplex  rgmii RXC_PERIOD_PS=399920 SCENARIO=duplex
# and on the FPGA wrapper, through the pads of the Ethernet PHY
run rgmii_duplex_board rgmii RXC_PERIOD_PS=399920 SCENARIO=duplex
# Frames built on the chip: the MCU sends payloads, the chip adds header, padding and FCS
run rmii_tx_build         rmii MISO_DELAY_NS=22 SCENARIO=tx BUILD=1
run rgmii_tx_build        rgmii RXD_SKEW_PS=500 SCENARIO=tx BUILD=1
run rgmii_duplex_build    rgmii RXC_PERIOD_PS=399920 SCENARIO=duplex BUILD=1
run rgmii_duplex_build_board rgmii RXC_PERIOD_PS=399920 SCENARIO=duplex BUILD=1
# The answers of the network host in the firmware, without a simulator
start net net
# SPI slave with an external master
for mode in 0 1 2 3; do
    run spi_slave_mode$mode spi_slave MISO_DELAY_NS=22 MODE=$mode HALF_PS=${HALF_PS:-119900}
done
run spi_slave_cs        spi_slave MISO_DELAY_NS=22 MODE=0 CS=1 HALF_PS=${HALF_PS:-119900}
# At 5 MHz MISO comes too late
run spi_slave_too_fast  spi_slave MISO_DELAY_NS=22 MODE=0 HALF_PS=100300 EXPECT=fail
# SPI master with an external slave, on the wires of the FPGA wrapper
for mode in 0 1 2 3; do
    run spi_master_mode$mode spi_master SLAVE_DELAY_NS=40 MODE=$mode
done
run spi_master_div2     spi_master SLAVE_DELAY_NS=40 MODE=0 CLKDIV=2
run spi_master_too_slow spi_master SLAVE_DELAY_NS=230 MODE=0 EXPECT=fail
# I2C slave with an external master and traffic for other devices on the bus
run i2c_slave_400k     i2c_slave MISO_DELAY_NS=22 KHZ=400
run i2c_slave_100k     i2c_slave MISO_DELAY_NS=22 KHZ=100 ADDR=0x2D
run i2c_slave_slow_mcu i2c_slave MISO_DELAY_NS=22 KHZ=400 MCU_US=60 ADDR=0x77
run i2c_slave_too_fast i2c_slave MISO_DELAY_NS=22 KHZ=400 LOW_NS=300 HIGH_NS=200 EXPECT=fail

[ ${#pids[@]} -gt 0 ] || { echo "no scenario matches: $*"; exit 1; }
failed=0
for p in "${pids[@]}"; do wait "$p" || failed=1; done
exit $failed
