# Makefile — block-level test: pem_link_csr (Link CSR bank, 0x60-0x6F)
# See https://docs.cocotb.org/en/stable/quickstart.html for more info
#
# Examples:
#   make                     (N=4)
#   make N=2                 (SM blocks s >= N read 0 and reject writes)
#   make SOFT_RST_CYCLES=40  (short soft-reset stretch)

# defaults
SIM ?= icarus
TOPLEVEL_LANG ?= verilog
SRC_DIR = $(CURDIR)/../../../src/L1-PEm-system/L2-PEm-link
PROJECT_SOURCES = pem_link_csr.sv

# DUT parameters
N               ?= 4
SOFT_RST_CYCLES ?= 1024
export N SOFT_RST_CYCLES

COCOTB_TOPLEVEL = pem_link_csr
COMPILE_ARGS += -g2012
COMPILE_ARGS += -P$(COCOTB_TOPLEVEL).N=$(N)
COMPILE_ARGS += -P$(COCOTB_TOPLEVEL).SOFT_RST_CYCLES=$(SOFT_RST_CYCLES)

# Separate build dir per config so parameter changes always recompile.
SIM_BUILD = sim_build/rtl_$(N)_$(SOFT_RST_CYCLES)
VERILOG_SOURCES += $(addprefix $(SRC_DIR)/,$(PROJECT_SOURCES))

# Test modules, comma-separated, no .py
COCOTB_TEST_MODULES = test_pem_link_csr

# Use a cocotb venv if one exists (override with: make VENV=/path/to/venv)
VENV ?= $(HOME)/cocotb-env
ifneq ($(wildcard $(VENV)/bin/cocotb-config),)
export PATH := $(VENV)/bin:$(PATH)
endif

include $(shell PATH="$(PATH)" cocotb-config --makefiles)/Makefile.sim
