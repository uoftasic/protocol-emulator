# Makefile
# See https://docs.cocotb.org/en/stable/quickstart.html for more info

# defaults
SIM ?= icarus
PYTHON ?= python3
FUNCTIONAL_COVERAGE ?= 0
FST ?= -fst # Use more efficient FST format
TOPLEVEL_LANG ?= verilog
SRC_DIR = $(CURDIR)/../src
PROJECT_SOURCES = L1-PEm-system/L2-programmer/pem_prog_pkg.sv \
	project.v \
	L1-PEm-system/pem_system.sv \
	L1-PEm-system/pem_tx_skid.sv \
	L1-PEm-system/L2-programmer/pem_fifo.sv \
	L1-PEm-system/L2-programmer/pem_pkt_timeout.sv \
	L1-PEm-system/L2-programmer/pem_prog_engine.sv \
	L1-PEm-system/L2-programmer/pem_programmer.sv \
	L1-PEm-system/L2-PEm-link/pem_link.sv \
	L1-PEm-system/L2-PEm-link/pem_link_ctrl.sv \
	L1-PEm-system/L2-PEm-link/pem_link_clk.sv \
	L1-PEm-system/L2-PEm-link/pem_link_rx.sv \
	L1-PEm-system/L2-PEm-link/pem_link_tx.sv \
	L1-PEm-system/L2-PEm-link/pem_link_fifo.sv \
	L1-PEm-system/L2-PEm-link/pem_link_csr.sv \
	L1-PEm-system/L2-uart-controller/uart-controller.sv \
	L1-PEm-system/L2-PEm-engine/pem_engine.sv \
	L1-PEm-system/L2-PEm-engine/L3-instruction-memory/pem_imem.sv \
	L1-PEm-system/L2-PEm-engine/L3-PEm-core-array/pem_core_array.sv \
	L1-PEm-system/L2-PEm-engine/L3-PEm-core-array/L4-PEm-core/pem_core.sv \
	L1-PEm-system/L2-PEm-engine/L3-PEm-core-array/L4-PEm-core/clock_divider.sv \
	L1-PEm-system/L2-PEm-engine/L3-GPIO-mapping-table/gpio_mapping_table.sv
BLOCK_DIRS := $(sort $(patsubst %/Makefile,%,$(wildcard $(CURDIR)/block-level-tests/*/Makefile)))

VENV ?= $(HOME)/cocotb-env
ifneq ($(wildcard $(VENV)/bin/cocotb-config),)
export PATH := $(VENV)/bin:$(PATH)
endif

.PHONY: block-tests block-clean coverage $(BLOCK_DIRS)
block-tests: $(BLOCK_DIRS)

$(BLOCK_DIRS):
	$(MAKE) -C "$@" COCOTB_RESULTS_FILE=results.xml FUNCTIONAL_COVERAGE=$(FUNCTIONAL_COVERAGE)

block-clean:
	@for directory in $(BLOCK_DIRS); do $(MAKE) -C "$$directory" clean || exit $$?; done

coverage:
	$(MAKE) all FUNCTIONAL_COVERAGE=1

ifneq ($(GATES),yes)

# RTL simulation:
SIM_BUILD				= sim_build/rtl
VERILOG_SOURCES += $(addprefix $(SRC_DIR)/,$(PROJECT_SOURCES))
COMPILE_ARGS    += -g2012

else

# Gate level simulation:
SIM_BUILD				= sim_build/gl
COMPILE_ARGS    += -DGL_TEST
COMPILE_ARGS    += -DFUNCTIONAL
COMPILE_ARGS    += -DSIM
# Cell models for the PDK in $(PDK) (ihp-sg13cmos5l or ihp-sg13g2), e.g. sg13cmos5l_stdcell.v
PDK ?= ihp-sg13cmos5l
PDK_CELL_PREFIX = $(patsubst ihp-%,%,$(PDK))
PDK_LIBS_REF = $(PDK_ROOT)/$(PDK)/libs.ref
VERILOG_SOURCES += $(PDK_LIBS_REF)/$(PDK_CELL_PREFIX)_io/verilog/$(PDK_CELL_PREFIX)_io.v
# Newer PDK versions ship the UDP (user-defined primitive) models in a separate file
VERILOG_SOURCES += $(wildcard $(PDK_LIBS_REF)/$(PDK_CELL_PREFIX)_stdcell/verilog/$(PDK_CELL_PREFIX)_udp.v)
VERILOG_SOURCES += $(PDK_LIBS_REF)/$(PDK_CELL_PREFIX)_stdcell/verilog/$(PDK_CELL_PREFIX)_stdcell.v

# this gets copied in by the GDS action workflow
VERILOG_SOURCES += $(CURDIR)/gate_level_netlist.v

endif

# Allow sharing configuration between design and testbench via `include`:
COMPILE_ARGS 		+= -I$(SRC_DIR)

# Include the testbench sources:
VERILOG_SOURCES += $(CURDIR)/tb.v
TOPLEVEL = tb

# List test modules to run, separated by commas and without the .py suffix:
COCOTB_TEST_MODULES = test

# include cocotb's make rules to take care of the simulator setup
include $(shell cocotb-config --makefiles)/Makefile.sim

ifneq ($(GATES),yes)
all: block-tests
clean:: block-clean
endif
.DEFAULT_GOAL := all

