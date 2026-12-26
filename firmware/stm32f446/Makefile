# Bring-up firmware for NUCLEO-F446ZE. Needs the Arm GNU toolchain and get_cmsis.ps1 run once.
#   make            build/firmware.bin
#   make TOOLCHAIN="C:/path/to/bin/arm-none-eabi-"
TOOLCHAIN ?= arm-none-eabi-
CC      := "$(TOOLCHAIN)gcc"
OBJCOPY := "$(TOOLCHAIN)objcopy"
SIZE    := "$(TOOLCHAIN)size"

SRCS := main.c board.c startup.c ../common/pem_link_proto.c
HDRS := board.h ../common/pem_link_proto.h
CFLAGS := -mcpu=cortex-m4 -mthumb -mfpu=fpv4-sp-d16 -mfloat-abi=hard \
          -std=gnu11 -O2 -g -Wall -Wextra -ffunction-sections -fdata-sections \
          -DSTM32F446xx -isystem cmsis -I../common
LDFLAGS := -T stm32f446ze.ld -nostartfiles --specs=nano.specs --specs=nosys.specs \
           -Wl,--gc-sections -Wl,-Map=build/firmware.map

build/firmware.bin: build/firmware.elf
	$(OBJCOPY) -O binary $< $@
	$(SIZE) $<

build/firmware.elf: $(SRCS) $(HDRS) stm32f446ze.ld Makefile | build
	$(CC) $(CFLAGS) $(SRCS) $(LDFLAGS) -o $@

build:
	mkdir build
