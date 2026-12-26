#!/bin/bash
# Run all co-simulation scenarios in parallel (Linux or WSL; needs icarus and cocotb).
# RTL_DIR selects another source tree, e.g. fpga/de1soc/build/rtl.
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
rtl=${RTL_DIR:-$root/src}
[ -d "$HOME/cocotb-env/bin" ] && export PATH="$HOME/cocotb-env/bin:$PATH"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

gcc -std=gnu99 -Wall -Wextra -O2 -shared -fPIC -I"$here/../common" \
    -o "$work/libpem.so" "$here/cosim_shim.c" "$here/../common/pem_link_proto.c" || exit 1
sources=$(sed -n '/source_files:/,/^# The pinout/s/^ *- *"\([^"]*\)".*/\1/p' "$root/info.yaml" | tr -d '\r' | sed "s|^|$rtl/|")

run() {     # name, MISO delay in ns, then VAR=value settings
    local name=$1 delay=$2
    shift 2
    mkdir "$work/$name"
    iverilog -g2012 -s tb_cosim -Ptb_cosim.MISO_DELAY_NS="$delay" -o "$work/$name/sim.vvp" \
        $sources "$here/tb_cosim.v" > "$work/$name.log" 2>&1 || { echo "FAIL $name: compile"; return 1; }
    (cd "$work/$name" && env "$@" PEM_LINK_LIB="$work/libpem.so" PYTHONPATH="$here" \
        PYGPI_PYTHON_BIN="$(cocotb-config --python-bin)" COCOTB_TEST_MODULES=test_cosim \
        TOPLEVEL_LANG=verilog COCOTB_TOPLEVEL=tb_cosim \
        vvp -M "$(cocotb-config --lib-dir)" -m "$(cocotb-config --lib-name vpi icarus)" sim.vvp) \
        >> "$work/$name.log" 2>&1
    local result=FAIL
    grep -q 'TESTS=1 PASS=1 FAIL=0' "$work/$name.log" && result=PASS
    echo "$result $name: $(grep -oE 'SCLK /.*' "$work/$name.log" | tail -1)"
    [ $result = PASS ] || { grep -E 'Error|error|assert' "$work/$name.log" | tail -5; return 1; }
}

pids=()
run one_sm_div8   22 SCLK_SEL=1 MISO_DLY=2 SMS=1  BYTES=700 & pids+=($!)
run four_sm_div4  22 SCLK_SEL=0 MISO_DLY=2 SMS=15 BYTES=600 & pids+=($!)
run four_sm_dly3  45 SCLK_SEL=0 MISO_DLY=3 SMS=15 BYTES=600 & pids+=($!)
run gap_nack      22 SCLK_SEL=0 MISO_DLY=3 SMS=1  BYTES=1200 GAP=3 & pids+=($!)
run slow_service  22 SCLK_SEL=0 MISO_DLY=3 SMS=15 BYTES=400 SERVICE_EVERY=60 & pids+=($!)
# A 22 ns MCU delay cannot meet the 20 ns window of miso_dly = 1
run dly1_too_late 22 SCLK_SEL=0 MISO_DLY=1 SMS=1  BYTES=200 EXPECT=fail & pids+=($!)
failed=0
for p in "${pids[@]}"; do wait "$p" || failed=1; done
exit $failed
