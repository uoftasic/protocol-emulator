# Makefile -- pem_link TX tests (cocotb + Icarus)
# Plan: local_docs/zh/pem_link_tx_testplan.md
#
#   make                          N=4, mode 0, /4, MISO_DLY 2
#   make N=2 MODE=1               one sweep point
#   make sweep                    every configuration the plan sweeps
#   make TESTCASE=test_sa_5_timeout_exact
#   make WAVES=1                  write pem_link.fst (Icarus)
#   make SIM=questa CODE_COV=1    code coverage, UCDB in cov/ (needs vsim on PATH)
#   make cov-sweep cov-report     every sweep point under Questa, merged report

SIM ?= icarus
TOPLEVEL_LANG ?= verilog
SRC_DIR = $(CURDIR)/../../../src/L1-PEm-system/L2-PEm-link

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
VERILOG_SOURCES += $(addprefix $(SRC_DIR)/,$(PROJECT_SOURCES))
CFG_TAG = N$(N)_M$(MODE)_S$(SCLK_SEL)_D$(MISO_DLY)
COCOTB_RESULTS_FILE = results_$(CFG_TAG).xml

ifeq ($(SIM),icarus)
COMPILE_ARGS += -g2012 -P$(COCOTB_TOPLEVEL).N=$(N)
SIM_BUILD = sim_build/rtl_$(N)
else
# Questa: N is set at elaboration
SIM_ARGS += -gN=$(N)
SIM_BUILD = sim_build/questa_$(CFG_TAG)
ifeq ($(CODE_COV),1)
COMPILE_ARGS += +cover=bcesf
SIM_ARGS += -coverage -do {coverage save -onexit $(CURDIR)/cov/$(CFG_TAG).ucdb}
$(shell mkdir -p $(CURDIR)/cov)
endif
endif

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

# Code coverage over the sweep points (Questa). About 25 min per point with
# coverage on, so the /32 point runs one E2E test only (it adds the divider branches).
.PHONY: cov-sweep cov-report
cov-sweep:
	-$(MAKE) SIM=questa CODE_COV=1 N=4 MODE=0 MISO_DLY=2 sim
	-$(MAKE) SIM=questa CODE_COV=1 N=4 MODE=1 MISO_DLY=2 sim
	-$(MAKE) SIM=questa CODE_COV=1 N=2 MODE=0 MISO_DLY=2 sim
	-$(MAKE) SIM=questa CODE_COV=1 N=2 MODE=1 MISO_DLY=2 sim
	-$(MAKE) SIM=questa CODE_COV=1 N=1 MODE=0 MISO_DLY=2 sim
	-$(MAKE) SIM=questa CODE_COV=1 N=1 MODE=1 MISO_DLY=2 sim
	-$(MAKE) SIM=questa CODE_COV=1 N=4 MODE=0 MISO_DLY=1 sim
	-$(MAKE) SIM=questa CODE_COV=1 N=4 MODE=0 MISO_DLY=3 sim
	-$(MAKE) SIM=questa CODE_COV=1 N=3 MODE=0 MISO_DLY=2 sim
	-$(MAKE) SIM=questa CODE_COV=1 N=3 MODE=1 MISO_DLY=2 sim
	-$(MAKE) SIM=questa CODE_COV=1 N=4 MODE=0 MISO_DLY=2 SCLK_SEL=3 TESTCASE=test_e2e_1_mode0_random sim

# Designs built with different N do not merge line by line, so merge per N.
cov-report:
	for n in 1 2 3 4; do \
	  vcover merge -out cov/merged_N$$n.ucdb cov/N$${n}_*.ucdb && \
	  vcover report -summary -output cov/summary_N$$n.txt cov/merged_N$$n.ucdb && \
	  vcover report -details -zeros -output cov/misses_N$$n.txt cov/merged_N$$n.ucdb; \
	done

include $(shell PATH="$(PATH)" cocotb-config --makefiles)/Makefile.sim
