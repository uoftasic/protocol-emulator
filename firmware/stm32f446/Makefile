# Bring-up firmware for NUCLEO-F446ZE. Needs the Arm GNU toolchain and get_cmsis.ps1 run once.
#   make            build/firmware.bin
#   make TOOLCHAIN="C:/path/to/bin/arm-none-eabi-"
TOOLCHAIN ?= arm-none-eabi-
CC      := "$(TOOLCHAIN)gcc"
OBJCOPY := "$(TOOLCHAIN)objcopy"
SIZE    := "$(TOOLCHAIN)size"

SRCS := main.c board.c startup.c ../common/pem_link_proto.c ../common/pem_programs.c ../common/pem_eth.c ../common/pem_net.c
HDRS := board.h stage13.inc stage6.inc stage7.inc stage8.inc stage9.inc stage10.inc stage11.inc stage12.inc ../common/pem_eth.h ../common/pem_net.h ../common/pem_link_proto.h ../common/pem_programs.h
CFLAGS := -mcpu=cortex-m4 -mthumb -mfpu=fpv4-sp-d16 -mfloat-abi=hard \
          -std=gnu11 -O3 -flto -g -Wall -Wextra -ffunction-sections -fdata-sections \
          -DSTM32F446xx -isystem cmsis -I../common
# Not nano.specs: its memcpy and memset go byte by byte, too slow for Ethernet frames
LDFLAGS := -T stm32f446ze.ld -nostartfiles --specs=nosys.specs \
           -Wl,--gc-sections -Wl,-Map=build/firmware.map

build/firmware.bin: build/firmware.elf
	$(OBJCOPY) -O binary $< $@
	$(SIZE) $<

build/firmware.elf: $(SRCS) $(HDRS) stm32f446ze.ld Makefile | build
	$(CC) $(CFLAGS) $(SRCS) $(LDFLAGS) -o $@

build:
	mkdir build
