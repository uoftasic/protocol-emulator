# Makefile — block-level test: pem_core
# See https://docs.cocotb.org/en/stable/quickstart.html for more info

# defaults
.DEFAULT_GOAL := sim
SIM ?= icarus
TOPLEVEL_LANG ?= verilog
PYTHON ?= python3
VERILATOR ?= verilator
YOSYS ?= yosys
DOT ?= dot
CORE_ID ?= 0
FUNCTIONAL_COVERAGE ?= 0
export CORE_ID
SRC_DIR = $(CURDIR)/../../../src/L1-PEm-system/L2-PEm-engine/L3-PEm-core-array/L4-PEm-core/

# RTL simulation only (gate-level is done at the top level)
SIM_BUILD = sim_build/rtl_$(CORE_ID)
DIVIDER_SOURCE = $(SRC_DIR)/clock_divider.sv
VERILOG_SOURCES += $(SRC_DIR)/pem_core.sv $(DIVIDER_SOURCE)
export PEM_CORE_COVERAGE := $(FUNCTIONAL_COVERAGE)
export PEM_CORE_COVERAGE_DIR := $(abspath $(SIM_BUILD))/coverage

# Allow `include files from the source dir
COMPILE_ARGS += -I$(SRC_DIR)
ifeq ($(SIM),icarus)
COMPILE_ARGS += -g2012
COMPILE_ARGS += -P$(COCOTB_TOPLEVEL).CORE_ID=$(CORE_ID)
endif
ifeq ($(SIM),verilator)
COMPILE_ARGS += -Wno-fatal
COMPILE_ARGS += -GCORE_ID=$(CORE_ID)
endif

# No tb.v wrapper needed: cocotb drives the module directly
COCOTB_TOPLEVEL = pem_core

# Test modules, comma-separated, no .py
COCOTB_TEST_MODULES = test_pem_core

# Simulation-only aliases for instruction timing and individual virtual lanes.
ifeq ($(SIM),icarus)
ifeq ($(WAVES),1)
WAVE_SOURCE = $(abspath $(SIM_BUILD))/pem_core_wave.sv
WAVE_DECODERS = $(CURDIR)/../../../.surfer/decoders/PEm/pem.toml \
                $(CURDIR)/../../../.surfer/decoders/PEm-Phase/phase.toml
VERILOG_SOURCES += $(WAVE_SOURCE)
COMPILE_ARGS += -s pem_core_wave
$(WAVE_SOURCE): test_pem_core.py $(WAVE_DECODERS)
	$(PYTHON) test_pem_core.py --write-wave-probes $@
endif
endif

.PHONY: lint synth coverage
lint:
	VERILATOR="$(VERILATOR)" $(PYTHON) lint_pem_core.py

synth:
	YOSYS="$(YOSYS)" DOT="$(DOT)" $(PYTHON) synth_pem_core.py --core-id $(CORE_ID)

coverage:
	$(MAKE) sim FUNCTIONAL_COVERAGE=1

# Use a cocotb venv if one exists (override with: make VENV=/path/to/venv)
VENV ?= $(HOME)/cocotb-env
ifneq ($(wildcard $(VENV)/bin/cocotb-config),)
export PATH := $(VENV)/bin:$(PATH)
endif

ifneq ($(filter-out lint synth coverage,$(or $(MAKECMDGOALS),sim)),)
include $(shell PATH="$(PATH)" cocotb-config --makefiles)/Makefile.sim
endif

