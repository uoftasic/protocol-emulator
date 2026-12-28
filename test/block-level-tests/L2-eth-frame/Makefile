# Makefile — block-level test: pem_eth_frame (Ethernet frame builder on the link -> core stream)
#   make

SIM ?= icarus
TOPLEVEL_LANG ?= verilog
SRC_DIR = $(CURDIR)/../../../src/L1-PEm-system/L2-eth-frame
PROJECT_SOURCES = pem_eth_frame.sv

COCOTB_TOPLEVEL = pem_eth_frame
COMPILE_ARGS += -g2012
VERILOG_SOURCES += $(addprefix $(SRC_DIR)/,$(PROJECT_SOURCES))
COCOTB_TEST_MODULES = test_pem_eth_frame

VENV ?= $(HOME)/cocotb-env
ifneq ($(wildcard $(VENV)/bin/cocotb-config),)
export PATH := $(VENV)/bin:$(PATH)
endif

include $(shell PATH="$(PATH)" cocotb-config --makefiles)/Makefile.sim
