# Timing constraints for de1soc_top

create_clock -name CLOCK_50 -period 20.000 [get_ports CLOCK_50]
derive_clock_uncertainty

# ---- SPI link pins ----
# The link is a round trip: SCLK leaves the FPGA, the STM32 answers on MISO tv(SO) later,
# and pem_link samples MISO miso_dly clocks (20 / 40 / 60 ns) after the SCLK falling edge.
# Bounding both FPGA legs leaves a known budget for the MCU and the wires:
#   clock to SCLK pad   <= 20 - 6 = 14 ns   (output delay 6 ns)
#   MISO pad to flop    <= 20 - 12 = 8 ns   (input delay 12 ns)
set_output_delay -clock CLOCK_50 -max 6.0 [get_ports {GPIO_SCLK_RX GPIO_SCLK_TX GPIO_MOSI}]
set_output_delay -clock CLOCK_50 -min 0.0 [get_ports {GPIO_SCLK_RX GPIO_SCLK_TX GPIO_MOSI}]
set_input_delay  -clock CLOCK_50 -max 12.0 [get_ports GPIO_MISO]
set_input_delay  -clock CLOCK_50 -min 0.0 [get_ports GPIO_MISO]
# MISO only changes after an SCLK falling edge, at least one clock away from the sample
# before it (SCLK low time is at least 2 clocks), so there is no hold relation to check.
set_false_path -hold -from [get_ports GPIO_MISO]

# ---- Asynchronous or slow pins ----
# UART RX goes to a two-flop synchronizers in pem_system and the GPIO mapping table, reset to one in pem_system.
set_false_path -from [get_ports {GPIO_UART_RX GPIO_MCU_RST_N KEY[*] SW[*]}]
set_false_path -to   [get_ports {GPIO_UART_TX LEDR[*] HEX0[*] HEX1[*] HEX2[*] HEX3[*] HEX4[*] HEX5[*]}]
# SPI port to the MCU: the inputs go to the two-flop synchronizers in the GPIO mapping table. MISO
# is part of the reply time of a slave, so clock to pad is kept to 15 ns, as for the other outputs.
set_false_path -from [get_ports {GPIO_SPI_*}]
set_output_delay -clock CLOCK_50 -max 5.0 [get_ports {GPIO_SPI_*}]
set_output_delay -clock CLOCK_50 -min 0.0 [get_ports {GPIO_SPI_*}]
# ADC (3 MHz) and I2C (100 kHz): inputs go to the two-flop synchronizers in the GPIO mapping
# table, and every bit phase is at least 8 clocks long.
set_false_path -from [get_ports {ADC_DOUT FPGA_I2C_SCLK FPGA_I2C_SDAT}]
set_false_path -to   [get_ports {ADC_SCLK ADC_DIN ADC_CONVST FPGA_I2C_SCLK FPGA_I2C_SDAT TD_RESET_N}]
# RGMII at 2.5 MHz: the programs leave 100 ns of setup and hold, far more than any skew between these
# paths. The inputs go to the two-flop synchronizers in the GPIO mapping table.
set_false_path -from [get_ports {HPS_ENET_*}]
set_false_path -to   [get_ports {HPS_ENET_*}]
