# Block-level black-box tests: pem_engine
.DEFAULT_GOAL := sim
SIM ?= icarus
TOPLEVEL_LANG ?= verilog
NUM_CORES ?= 4
NUM_PHY ?= 18

SRC_DIR = $(CURDIR)/../../../src/L1-PEm-system/L2-PEm-engine
ARRAY_DIR = $(SRC_DIR)/L3-PEm-core-array
CORE_SRC_DIR = $(ARRAY_DIR)/L4-PEm-core
COCOTB_TOPLEVEL = pem_engine
COCOTB_TEST_MODULES = test_pem_engine
export PEM_ENGINE_NUM_CORES := $(NUM_CORES)
export PEM_ENGINE_NUM_PHY := $(NUM_PHY)

SIM_BUILD = sim_build/rtl_$(NUM_CORES)_$(NUM_PHY)

VERILOG_SOURCES += $(SRC_DIR)/pem_engine.sv \
                   $(SRC_DIR)/L3-instruction-memory/pem_imem.sv \
                   $(ARRAY_DIR)/pem_core_array.sv \
                   $(CORE_SRC_DIR)/pem_core.sv \
                   $(CORE_SRC_DIR)/clock_divider.sv \
                   $(SRC_DIR)/L3-GPIO-mapping-table/gpio_mapping_table.sv
COMPILE_ARGS += -I$(CORE_SRC_DIR)
ifeq ($(SIM),icarus)
COMPILE_ARGS += -g2012
COMPILE_ARGS += -P$(COCOTB_TOPLEVEL).NUM_CORES=$(NUM_CORES)
COMPILE_ARGS += -P$(COCOTB_TOPLEVEL).NUM_PHY=$(NUM_PHY)
endif
ifeq ($(SIM),verilator)
COMPILE_ARGS += -Wno-fatal -GNUM_CORES=$(NUM_CORES) -GNUM_PHY=$(NUM_PHY)
endif

VENV ?= $(HOME)/cocotb-env
ifneq ($(wildcard $(VENV)/bin/cocotb-config),)
export PATH := $(VENV)/bin:$(PATH)
endif

include $(shell PATH="$(PATH)" cocotb-config --makefiles)/Makefile.sim
