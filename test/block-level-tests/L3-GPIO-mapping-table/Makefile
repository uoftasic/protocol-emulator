# Block-level black-box tests: GPIO Mapping Table
.DEFAULT_GOAL := all
SIM ?= icarus
TOPLEVEL_LANG ?= verilog
PYTHON ?= python3
VERILATOR ?= verilator
NUM_CORES ?= 4
NUM_PHY ?= 18
PHY_LAYOUT ?= mixed
TEST_MODE ?= standalone
COCOTB_RESULTS_FILE ?= results.xml

SRC_DIR = $(CURDIR)/../../../src/L1-PEm-system/L2-PEm-engine
TABLE_SOURCE = $(SRC_DIR)/L3-GPIO-mapping-table/gpio_mapping_table.sv
ARRAY_DIR = $(SRC_DIR)/L3-PEm-core-array
SIM_BUILD = sim_build/$(TEST_MODE)_$(NUM_CORES)_$(NUM_PHY)_$(PHY_LAYOUT)
PHY_VALUE = $(shell $(PYTHON) test_gpio_mapping_table.py --phy-types $(NUM_PHY) $(PHY_LAYOUT))
COCOTB_TEST_MODULES = test_gpio_mapping_table
export GPIO_NUM_CORES := $(NUM_CORES)
export GPIO_NUM_PHY := $(NUM_PHY)
export GPIO_PHY_LAYOUT := $(PHY_LAYOUT)
export GPIO_TEST_MODE := $(TEST_MODE)

ifeq ($(TEST_MODE),integration)
COCOTB_TOPLEVEL = gpio_mapping_table_array_tb
VERILOG_SOURCES = $(TABLE_SOURCE) $(CURDIR)/gpio_mapping_table_array_tb.sv \
                 $(ARRAY_DIR)/pem_core_array.sv $(ARRAY_DIR)/L4-PEm-core/pem_core.sv \
                 $(ARRAY_DIR)/L4-PEm-core/clock_divider.sv
else
COCOTB_TOPLEVEL = gpio_mapping_table
VERILOG_SOURCES = $(TABLE_SOURCE)
endif

ifeq ($(SIM),icarus)
COMPILE_ARGS += -g2012 -P$(COCOTB_TOPLEVEL).NUM_CORES=$(NUM_CORES)
COMPILE_ARGS += -P$(COCOTB_TOPLEVEL).NUM_PHY=$(NUM_PHY)
COMPILE_ARGS += "-P$(COCOTB_TOPLEVEL).PHY_TYPES=$(PHY_VALUE)"
endif
ifeq ($(SIM),verilator)
COMPILE_ARGS += -GNUM_CORES=$(NUM_CORES) -GNUM_PHY=$(NUM_PHY) "-GPHY_TYPES=$(PHY_VALUE)"
endif

.PHONY: all matrix parameter-checks lint integration
all:
	+MAKE="$(MAKE)" $(PYTHON) test_gpio_mapping_table.py --regression "$(abspath $(COCOTB_RESULTS_FILE))"

matrix:
	$(PYTHON) test_gpio_mapping_table.py --matrix

parameter-checks:
	$(PYTHON) test_gpio_mapping_table.py --parameter-checks

lint:
	VERILATOR="$(VERILATOR)" $(PYTHON) test_gpio_mapping_table.py --lint

integration:
	$(MAKE) sim TEST_MODE=integration COCOTB_RESULTS_FILE=$(abspath sim_build/integration_$(NUM_CORES)_$(NUM_PHY)_$(PHY_LAYOUT))/results.xml

VENV ?= $(HOME)/cocotb-env
ifneq ($(wildcard $(VENV)/bin/cocotb-config),)
export PATH := $(VENV)/bin:$(PATH)
endif

ifneq ($(filter-out all matrix parameter-checks lint integration,$(or $(MAKECMDGOALS),all)),)
include $(shell PATH="$(PATH)" cocotb-config --makefiles)/Makefile.sim

clean::
	$(RM) -r sim_build/integration_$(NUM_CORES)_$(NUM_PHY)_$(PHY_LAYOUT)
endif

