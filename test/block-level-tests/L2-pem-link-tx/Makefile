# Makefile -- pem_link TX tests (cocotb + Icarus)
# Plan: local_docs/zh/pem_link_tx_testplan.md
#
#   make                          N=4, mode 0, /4, MISO_DLY 2
#   make N=2 MODE=1               one sweep point
#   make sweep                    every configuration the plan sweeps
#   make TESTCASE=test_sa_5_timeout_exact
#   make WAVES=1                  write pem_link.fst

SIM ?= icarus
TOPLEVEL_LANG ?= verilog
SRC_DIR = $(CURDIR)/../../../src

PROJECT_SOURCES = pem_link.sv pem_link_ctrl.sv pem_link_clk.sv pem_link_rx.sv \
                  pem_link_tx.sv pem_link_fifo.sv

N        ?= 4
CLK_HZ   ?= 50000000
SCLK_SEL ?= 0
MISO_DLY ?= 2
MODE     ?= 0
export N CLK_HZ SCLK_SEL MISO_DLY MODE

COCOTB_TOPLEVEL = pem_link
COCOTB_TEST_MODULES = test_pem_link_tx
COMPILE_ARGS += -g2012 -P$(COCOTB_TOPLEVEL).N=$(N)
SIM_BUILD = sim_build/rtl_$(N)
VERILOG_SOURCES += $(addprefix $(SRC_DIR)/,$(PROJECT_SOURCES))
COCOTB_RESULTS_FILE = results_N$(N)_M$(MODE)_S$(SCLK_SEL)_D$(MISO_DLY).xml

ifeq ($(WAVES),1)
VERILOG_SOURCES += $(CURDIR)/wave_probe.sv
COMPILE_ARGS += -s pem_link_waves
PLUSARGS += -fst
endif

.DEFAULT_GOAL := sim

VENV ?= $(HOME)/cocotb-env
ifneq ($(wildcard $(VENV)/bin/cocotb-config),)
export PATH := $(VENV)/bin:$(PATH)
endif

# Sweep points: N MODE MISO_DLY SCLK_SEL (plan: N = 1, 2, 4 x mode 0, 1; N = 3 for
# a round-robin wrap that is not a power of two; MISO_DLY 1 and 3 for the
# NACK-merge boundary cases SB-2/3; SCLK_SEL 3 for the slowest divider)
.PHONY: sweep
sweep:
	-$(MAKE) N=4 MODE=0 MISO_DLY=2 sim
	-$(MAKE) N=4 MODE=1 MISO_DLY=2 sim
	-$(MAKE) N=2 MODE=0 MISO_DLY=2 sim
	-$(MAKE) N=2 MODE=1 MISO_DLY=2 sim
	-$(MAKE) N=1 MODE=0 MISO_DLY=2 sim
	-$(MAKE) N=1 MODE=1 MISO_DLY=2 sim
	-$(MAKE) N=4 MODE=0 MISO_DLY=1 sim
	-$(MAKE) N=4 MODE=0 MISO_DLY=3 sim
	-$(MAKE) N=3 MODE=0 MISO_DLY=2 sim
	-$(MAKE) N=3 MODE=1 MISO_DLY=2 sim
	-$(MAKE) N=4 MODE=0 MISO_DLY=2 SCLK_SEL=3 sim

include $(shell PATH="$(PATH)" cocotb-config --makefiles)/Makefile.sim
