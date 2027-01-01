/* NUCLEO-F446ZE board layer: clocks, UARTs, the two SPI slaves with DMA, SCLK counter. */
#ifndef BOARD_H
#define BOARD_H

#include <stdbool.h>
#include <stdint.h>

#define SYSCLK_HZ       180000000u
#define CHIP_CLK_HZ     50000000u   /* PEm system clock on the FPGA */
#define CHIP_BAUD       115200u     /* PEm clock / 434 */

/* DMA rings. Powers of two. One lap at SCLK 12.5 MHz takes 2.6 ms. MISO
 * must hold two Ethernet frames. */
#define MISO_RING_SIZE  4096u
#define MOSI_RING_SIZE  4096u
extern volatile uint8_t miso_ring[MISO_RING_SIZE];
extern volatile uint8_t mosi_ring[MOSI_RING_SIZE];

void board_init(void);
uint32_t millis(void);
uint32_t cycles(void);              /* CPU cycle counter, 180 MHz */
void delay_us(uint32_t us);
/* Run the core at 90 MHz instead of 180. Peripheral clocks and millis() stay the same;
 * cycles() and delay_us() then run at half speed. */
void board_cpu_half(bool half);
/* Change the system clock, 100 to 180 MHz, to get SPI master rates between the powers of two. The
 * UARTs and millis() are adjusted; cycles() and delay_us() are not. */
void board_sysclk(uint32_t mhz);
void leds(bool green, bool blue, bool red);

/* Debug console: USART3 on the ST-LINK virtual COM port, 115200 8N1 */
void console_putc(char c);
bool console_ready(void);           /* console_putc() will not wait */
int console_getc(void);             /* -1 if nothing was received */

/* UART to the chip: USART2, PD5 (TX) and PD6 (RX) */
void chip_uart_putc(uint8_t b);
bool chip_uart_tx_ready(void);
int chip_uart_getc(void);           /* -1 if nothing was received */

/* Chip reset on PD4, open drain */
void chip_reset_pin(bool assert_reset);

/* SPI slaves: SPI1 sends MISO (SCLK_RX), SPI3 receives MOSI (SCLK_TX). Both use a software
 * NSS that stays selected. spi_start() resets both peripherals, which is also the
 * re-alignment step of section 4.2, and leaves the first MISO byte on the pin. Call it
 * while SCLK is stopped. */
void spi_start(void);
void spi_stop(void);
uint32_t miso_dma_index(void *ctx);
uint32_t mosi_dma_index(void);

/* Count SCLK_RX rising edges on PA5 with TIM2 (external clock). SPI1 loses its clock pin
 * until sclk_count_stop(). */
void sclk_count_start(void);
uint32_t sclk_count(void);
void sclk_count_stop(void);
/* Pin levels: bit 0 SCLK_RX, bit 1 SCLK_TX, bit 2 MOSI */
uint32_t spi_pin_levels(void);

/* SPI4 as the master of an SPI slave program: PE2 SCK, PE6 MOSI, PE5 MISO, PE4 CS_N (GPIO).
 * SCK = system clock / 2^(br + 2). */
void spim_start(uint8_t mode, uint8_t br);
void spim_select(bool on);
void spim_transfer(const uint8_t *tx, uint8_t *rx, uint32_t len);   /* returns at once */
bool spim_busy(void);
/* Release the four wires: inputs with pull-ups. Do this before the chip drives them. */
void spim_release(void);

/* SPI4 as the slave of an SPI master program, same pins, hardware NSS. Received bytes go to a ring.
 * Transmitted bytes repeat tx[0..len-1]. */
#define SPIS_RING_SIZE  2048u
extern volatile uint8_t spis_ring[SPIS_RING_SIZE];
void spis_start(uint8_t mode, const uint8_t *tx, uint32_t len);
uint32_t spis_index(void);
/* The number of frames so far, and the ring index at the end of frame n (the last 64 are kept) */
uint32_t spis_frames(void);
uint32_t spis_frame_end(uint32_t n);

/* The I2C bus of the FPGA board over the same four wires (PHY 16 of the chip high): PE2 pulls SCL low
 * and PE6 SDA, PE4 and PE5 read them. Levels: bit 0 SCL, bit 1 SDA. */
void i2cm_start(void);              /* spim_release() ends it */
void i2cm_drive(bool scl, bool sda);
uint32_t i2cm_levels(void);

/* UART to the chip at another rate, with DMA: chip_uart_getc() and chip_uart_putc() do not work
 * until chip_uart_normal(). */
#define UART_RING_SIZE  1024u
extern volatile uint8_t uart_ring[UART_RING_SIZE];
void chip_uart_fast(uint32_t brr);  /* baud = 45 MHz / brr, brr at least 16 */
void chip_uart_normal(void);
uint32_t chip_uart_index(void);     /* where the next received byte goes in uart_ring */
bool chip_uart_send(const uint8_t *data, uint32_t len);     /* false while the last block is sent */

/* Wire test: drive the three outputs as plain GPIOs (bit 0 SCK, 1 MOSI, 2 CS_N), read MISO */
void spim_wires(uint32_t levels);
bool spim_miso(void);

#endif
