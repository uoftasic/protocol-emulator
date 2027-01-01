# Makefile — block-level test: pem_tx_skid (core -> link 2-entry buffer in pem_system)
# See https://docs.cocotb.org/en/stable/quickstart.html for more info
#
# Example:
#   make

# defaults
SIM ?= icarus
TOPLEVEL_LANG ?= verilog
SRC_DIR = $(CURDIR)/../../../src/L1-PEm-system
PROJECT_SOURCES = pem_tx_skid.sv

COCOTB_TOPLEVEL = pem_tx_skid
COMPILE_ARGS += -g2012

SIM_BUILD = sim_build/rtl
VERILOG_SOURCES += $(addprefix $(SRC_DIR)/,$(PROJECT_SOURCES))

# Test modules, comma-separated, no .py
COCOTB_TEST_MODULES = test_pem_tx_skid

# Use a cocotb venv if one exists (override with: make VENV=/path/to/venv)
VENV ?= $(HOME)/cocotb-env
ifneq ($(wildcard $(VENV)/bin/cocotb-config),)
export PATH := $(VENV)/bin:$(PATH)
endif

include $(shell PATH="$(PATH)" cocotb-config --makefiles)/Makefile.sim
