# Block-level test: pem_programmer with the real uart_controller and pem_engine
.DEFAULT_GOAL := sim
SIM ?= icarus
TOPLEVEL_LANG ?= verilog

L1_DIR   = $(CURDIR)/../../../src/L1-PEm-system
PROG_DIR ?= $(L1_DIR)/L2-programmer
ENG_DIR  = $(L1_DIR)/L2-PEm-engine
CORE_DIR = $(ENG_DIR)/L3-PEm-core-array/L4-PEm-core

COCOTB_TOPLEVEL = pem_programmer_tb
COCOTB_TEST_MODULES = test_pem_programmer
SIM_BUILD = sim_build/rtl

# The package must come first
VERILOG_SOURCES += $(PROG_DIR)/pem_prog_pkg.sv \
                   $(PROG_DIR)/pem_fifo.sv \
                   $(PROG_DIR)/pem_pkt_timeout.sv \
                   $(PROG_DIR)/pem_prog_engine.sv \
                   $(PROG_DIR)/pem_programmer.sv \
                   $(L1_DIR)/L2-uart-controller/uart-controller.sv \
                   $(ENG_DIR)/pem_engine.sv \
                   $(ENG_DIR)/L3-instruction-memory/pem_imem.sv \
                   $(ENG_DIR)/L3-PEm-core-array/pem_core_array.sv \
                   $(CORE_DIR)/pem_core.sv \
                   $(CORE_DIR)/clock_divider.sv \
                   $(ENG_DIR)/L3-GPIO-mapping-table/gpio_mapping_table.sv \
                   $(CURDIR)/pem_programmer_tb.sv
COMPILE_ARGS += -I$(CORE_DIR)
ifeq ($(SIM),icarus)
COMPILE_ARGS += -g2012
endif
ifeq ($(SIM),verilator)
COMPILE_ARGS += -Wno-fatal
endif

VENV ?= $(HOME)/cocotb-env
ifneq ($(wildcard $(VENV)/bin/cocotb-config),)
export PATH := $(VENV)/bin:$(PATH)
endif

include $(shell PATH="$(PATH)" cocotb-config --makefiles)/Makefile.sim
