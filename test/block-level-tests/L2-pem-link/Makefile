# Makefile — block-level test: pem_link (SPI link controller, L2)
# See https://docs.cocotb.org/en/stable/quickstart.html for more info
#
# pem_link has exactly one RTL parameter (N, the number of SMs served).
# Everything else the bench varies — mode, SCLK divider, MISO sample delay — is a
# runtime cfg_* *input port* of the DUT, not a parameter, so it is passed to the
# Python only (via the environment) and never as a -P/-G compile flag.
# CLK_HZ is a bench-only concept: it sets the period of the clock cocotb drives.
#
# Examples:
#   make                                  (N=4, 50 MHz, /4, k=2, mode 0)
#   make CLK_HZ=30000000                  (ISA base clock)
#   make MODE=1                           (pull mode: CLK1 pauses instead of dropping)
#   make SCLK_SEL=3 MISO_DLY=3            (/32 divider, sample 3 clk after CLK1 fall)
#   make N=2                              (exercises the ss >= N header path; see README notes)

# defaults
SIM ?= icarus
TOPLEVEL_LANG ?= verilog
SRC_DIR = $(CURDIR)/../../../src/L1-PEm-system/L2-PEm-link

# Whole-link source set. pem_link.sv is the top level; the other five are its
# sub-blocks (ctrl, clk, rx, tx, fifo). There are no `include directives, so
# this is the complete list.
PROJECT_SOURCES = \
	pem_link.sv \
	pem_link_ctrl.sv \
	pem_link_clk.sv \
	pem_link_rx.sv \
	pem_link_tx.sv \
	pem_link_fifo.sv

# DUT parameter (pem_link.sv: parameter N = 4, elaboration-checked to 1..4)
N ?= 4

# Bench-only configuration: DUT runtime inputs plus the cocotb clock rate.
# CLK_HZ   — clock frequency in Hz; 50e6 per the SPI spec, 30e6 per the ISA.
# SCLK_SEL — cfg_sclk_sel: 0=/4, 1=/8, 2=/16, 3=/32.
# MISO_DLY — cfg_miso_dly: sample k clk after each CLK1 falling edge (0 maps to 1).
# MODE     — cfg_mode: 0 = predictive (drop + NACK), 1 = pull (pause CLK1).
CLK_HZ   ?= 50000000
SCLK_SEL ?= 0
MISO_DLY ?= 2
MODE     ?= 0
export N CLK_HZ SCLK_SEL MISO_DLY MODE

COCOTB_TOPLEVEL = pem_link

ifeq ($(SIM),icarus)
# The RTL uses SystemVerilog (typedef enum, foreach, $clog2, casts), so -g2012
# is required, not optional.
COMPILE_ARGS += -g2012
COMPILE_ARGS += -P$(COCOTB_TOPLEVEL).N=$(N)
endif

ifeq ($(SIM),verilator)
COMPILE_ARGS += -Wno-fatal -GN=$(N)
endif

# RTL simulation only (gate-level is done at the top level).
# Separate build dir per config so a parameter change always recompiles.
SIM_BUILD = sim_build/rtl_$(N)_$(CLK_HZ)_$(SCLK_SEL)_$(MISO_DLY)_$(MODE)
VERILOG_SOURCES += $(addprefix $(SRC_DIR)/,$(PROJECT_SOURCES))

# Allow `include files from the source dir
COMPILE_ARGS += -I$(SRC_DIR)

# Waveforms: make WAVES=1 writes pem_link.fst next to this Makefile.
# Off by default because dumping the whole hierarchy costs time and disk.
# cocotb drives pem_link directly, so wave_probe.sv supplies the $dumpvars that
# a testbench wrapper would normally hold, elaborated as a second top via -s.
ifeq ($(WAVES),1)
ifeq ($(SIM),icarus)
VERILOG_SOURCES += $(CURDIR)/wave_probe.sv
COMPILE_ARGS += -s pem_link_waves
PLUSARGS += -fst
endif
endif

# Test modules, comma-separated, no .py
COCOTB_TEST_MODULES = test_pem_link

.DEFAULT_GOAL := sim

# Use a cocotb venv if one exists (override with: make VENV=/path/to/venv)
VENV ?= $(HOME)/cocotb-env
ifneq ($(wildcard $(VENV)/bin/cocotb-config),)
export PATH := $(VENV)/bin:$(PATH)
endif

include $(shell PATH="$(PATH)" cocotb-config --makefiles)/Makefile.sim
