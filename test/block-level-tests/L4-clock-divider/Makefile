# Makefile — block-level test: clock_divider
# See https://docs.cocotb.org/en/stable/quickstart.html for more info

# defaults
.DEFAULT_GOAL := sim
SIM ?= icarus
TOPLEVEL_LANG ?= verilog
SRC_DIR = $(CURDIR)/../../../src/L1-PEm-system/L2-PEm-engine/L3-PEm-core-array/L4-PEm-core/

# RTL simulation only (gate-level is done at the top level)
SIM_BUILD = sim_build/rtl
VERILOG_SOURCES += $(SRC_DIR)/clock_divider.sv

# Allow `include files from the source dir
COMPILE_ARGS += -I$(SRC_DIR)
ifeq ($(SIM),icarus)
COMPILE_ARGS += -g2012
endif

# No tb.v wrapper needed: cocotb drives the module directly
COCOTB_TOPLEVEL = clock_divider

# Test modules, comma-separated, no .py
COCOTB_TEST_MODULES = test_clock_divider

# Use a cocotb venv if one exists (override with: make VENV=/path/to/venv)
VENV ?= $(HOME)/cocotb-env
ifneq ($(wildcard $(VENV)/bin/cocotb-config),)
export PATH := $(VENV)/bin:$(PATH)
endif

include $(shell PATH="$(PATH)" cocotb-config --makefiles)/Makefile.sim