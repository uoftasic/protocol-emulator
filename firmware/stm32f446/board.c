/*
 * Pins (UM1974 table 18, DS10693 table 11)
 *   PA5  AF5 SPI1_SCK   <- SCLK_RX      (AF1 TIM2_ETR while counting edges)
 *   PA6  AF5 SPI1_MISO  -> MISO
 *   PC10 AF6 SPI3_SCK   <- SCLK_TX
 *   PC12 AF6 SPI3_MOSI  <- MOSI
 *   PD5  AF7 USART2_TX  -> chip UART RX
 *   PD6  AF7 USART2_RX  <- chip UART TX
 *   PD4  open drain     -> chip reset, active low (pull-up in the FPGA)
 *   PD8 / PD9 AF7 USART3, ST-LINK virtual COM port
 *   PE2  AF5 SPI4_SCK   -> SCLK of the SPI slave program    <- or of the SPI master program
 *   PE6  AF5 SPI4_MOSI  -> its MOSI                         <-
 *   PE5  AF5 SPI4_MISO  <- its MISO                         ->
 *   PE4  output         -> its CS_N                         <- AF5 SPI4_NSS, EXTI4
 *   PB0 green, PB7 blue, PB14 red LED
 *
 *   PE2 -> SCL, PE6 -> SDA (low = pull low), PE4 <- SCL, PE5 <- SDA, for the I2C slave program
 *
 * DMA (RM0390 request mapping): USART2_RX and TX = DMA1 streams 5 and 6 channel 4,
 * SPI1_TX = DMA2 stream 3 channel 3,
 * SPI3_RX = DMA1 stream 0 channel 0, SPI4_RX = DMA2 stream 0 channel 4, SPI4_TX = DMA2 stream 1
 * channel 4.
 */
#include "board.h"

#include "stm32f4xx.h"

#define APB1_HZ 45000000u

volatile uint8_t miso_ring[MISO_RING_SIZE];
volatile uint8_t mosi_ring[MOSI_RING_SIZE];

static volatile uint32_t ms_ticks;

void SysTick_Handler(void) { ms_ticks++; }
uint32_t millis(void) { return ms_ticks; }
uint32_t cycles(void) { return DWT->CYCCNT; }

void delay_us(uint32_t us)
{
    uint32_t start = cycles();
    while (cycles() - start < us * (SYSCLK_HZ / 1000000u)) {
    }
}

/* mode: 0 input, 1 output, 2 alternate. speed: 0 low .. 3 very high */
static void pin_setup(GPIO_TypeDef *port, uint32_t pin, uint32_t mode, uint32_t af, uint32_t speed,
                      bool open_drain, bool pull_up)
{
    port->AFR[pin / 8] = (port->AFR[pin / 8] & ~(0xFu << (4 * (pin % 8)))) | (af << (4 * (pin % 8)));
    port->OSPEEDR = (port->OSPEEDR & ~(3u << (2 * pin))) | (speed << (2 * pin));
    port->OTYPER = (port->OTYPER & ~(1u << pin)) | ((open_drain ? 1u : 0u) << pin);
    port->PUPDR = (port->PUPDR & ~(3u << (2 * pin))) | ((pull_up ? 1u : 0u) << (2 * pin));
    port->MODER = (port->MODER & ~(3u << (2 * pin))) | (mode << (2 * pin));
}

/* 180 MHz from the 8 MHz ST-LINK MCO on OSC_IN (bypass), with over-drive */
static void clock_init(void)
{
    RCC->APB1ENR |= RCC_APB1ENR_PWREN;
    (void)RCC->APB1ENR;
    PWR->CR |= PWR_CR_VOS;                      /* scale 1 */

    RCC->CR |= RCC_CR_HSEBYP;
    RCC->CR |= RCC_CR_HSEON;
    while (!(RCC->CR & RCC_CR_HSERDY)) {
    }
    /* 8 MHz / 4 * 180 / 2 = 180 MHz */
    RCC->PLLCFGR = (4u << RCC_PLLCFGR_PLLM_Pos) | (180u << RCC_PLLCFGR_PLLN_Pos) |
                   (0u << RCC_PLLCFGR_PLLP_Pos) | (8u << RCC_PLLCFGR_PLLQ_Pos) |
                   (2u << RCC_PLLCFGR_PLLR_Pos) | RCC_PLLCFGR_PLLSRC_HSE;
    RCC->CR |= RCC_CR_PLLON;

    PWR->CR |= PWR_CR_ODEN;
    while (!(PWR->CSR & PWR_CSR_ODRDY)) {
    }
    PWR->CR |= PWR_CR_ODSWEN;
    while (!(PWR->CSR & PWR_CSR_ODSWRDY)) {
    }
    while (!(RCC->CR & RCC_CR_PLLRDY)) {
    }

    FLASH->ACR = FLASH_ACR_ICEN | FLASH_ACR_DCEN | FLASH_ACR_PRFTEN | FLASH_ACR_LATENCY_5WS;
    while ((FLASH->ACR & FLASH_ACR_LATENCY) != FLASH_ACR_LATENCY_5WS) {
    }
    RCC->CFGR = RCC_CFGR_PPRE1_DIV4 | RCC_CFGR_PPRE2_DIV2;  /* APB1 45 MHz, APB2 90 MHz */
    RCC->CFGR |= RCC_CFGR_SW_PLL;
    while ((RCC->CFGR & RCC_CFGR_SWS) != RCC_CFGR_SWS_PLL) {
    }
}

static void uart_init(USART_TypeDef *u, uint32_t baud)
{
    u->BRR = (APB1_HZ + baud / 2) / baud;
    u->CR1 = USART_CR1_TE | USART_CR1_RE | USART_CR1_UE;
}

void board_init(void)
{
    SCB->CPACR |= 0xFu << 20;                   /* FPU */
    clock_init();

    CoreDebug->DEMCR |= CoreDebug_DEMCR_TRCENA_Msk;
    DWT->CYCCNT = 0;
    DWT->CTRL |= DWT_CTRL_CYCCNTENA_Msk;
    SysTick_Config(SYSCLK_HZ / 1000u);

    RCC->AHB1ENR |= RCC_AHB1ENR_GPIOAEN | RCC_AHB1ENR_GPIOBEN | RCC_AHB1ENR_GPIOCEN |
                    RCC_AHB1ENR_GPIODEN | RCC_AHB1ENR_GPIOEEN | RCC_AHB1ENR_DMA1EN | RCC_AHB1ENR_DMA2EN;
    RCC->APB1ENR |= RCC_APB1ENR_USART2EN | RCC_APB1ENR_USART3EN | RCC_APB1ENR_SPI3EN |
                    RCC_APB1ENR_TIM2EN;
    RCC->APB2ENR |= RCC_APB2ENR_SPI1EN | RCC_APB2ENR_SPI4EN;
    (void)RCC->APB2ENR;

    pin_setup(GPIOB, 0, 1, 0, 0, false, false);
    pin_setup(GPIOB, 7, 1, 0, 0, false, false);
    pin_setup(GPIOB, 14, 1, 0, 0, false, false);

    chip_reset_pin(false);
    pin_setup(GPIOD, 4, 1, 0, 0, true, false);

    pin_setup(GPIOD, 5, 2, 7, 1, false, false);
    pin_setup(GPIOD, 6, 2, 7, 1, false, true);
    pin_setup(GPIOD, 8, 2, 7, 1, false, false);
    pin_setup(GPIOD, 9, 2, 7, 1, false, true);
    uart_init(USART2, CHIP_BAUD);
    uart_init(USART3, 115200u);

    /* MISO needs the fastest output: its delay is part of the miso_dly window */
    pin_setup(GPIOA, 5, 2, 5, 3, false, false);
    pin_setup(GPIOA, 6, 2, 5, 3, false, false);
    pin_setup(GPIOC, 10, 2, 6, 3, false, false);
    pin_setup(GPIOC, 12, 2, 6, 3, false, false);
    spim_release();
}

void board_sysclk(uint32_t mhz)
{
    while (!(USART2->SR & USART_SR_TC) || !(USART3->SR & USART_SR_TC)) {
    }
    RCC->CFGR = (RCC->CFGR & ~RCC_CFGR_SW) | RCC_CFGR_SW_HSE;
    while ((RCC->CFGR & RCC_CFGR_SWS) != RCC_CFGR_SWS_HSE) {
    }
    RCC->CR &= ~RCC_CR_PLLON;
    while (RCC->CR & RCC_CR_PLLRDY) {
    }
    RCC->PLLCFGR = (RCC->PLLCFGR & ~RCC_PLLCFGR_PLLN) | (mhz << RCC_PLLCFGR_PLLN_Pos);
    RCC->CR |= RCC_CR_PLLON;
    while (!(RCC->CR & RCC_CR_PLLRDY)) {
    }
    RCC->CFGR = (RCC->CFGR & ~RCC_CFGR_SW) | RCC_CFGR_SW_PLL;
    while ((RCC->CFGR & RCC_CFGR_SWS) != RCC_CFGR_SWS_PLL) {
    }
    SysTick_Config(mhz * 1000u);
    uint32_t apb1 = mhz * 250000u;
    USART2->BRR = (apb1 + CHIP_BAUD / 2) / CHIP_BAUD;
    USART3->BRR = (apb1 + 57600u) / 115200u;
}

void board_cpu_half(bool half)
{
    uint32_t div = half ? RCC_CFGR_HPRE_DIV2 | RCC_CFGR_PPRE1_DIV2 | RCC_CFGR_PPRE2_DIV1
                        : RCC_CFGR_HPRE_DIV1 | RCC_CFGR_PPRE1_DIV4 | RCC_CFGR_PPRE2_DIV2;
    RCC->CFGR = (RCC->CFGR & ~(RCC_CFGR_HPRE | RCC_CFGR_PPRE1 | RCC_CFGR_PPRE2)) | div;
    SysTick_Config(SYSCLK_HZ / (half ? 2000u : 1000u));
}

void leds(bool green, bool blue, bool red)
{
    GPIOB->BSRR = (green ? 1u << 0 : 1u << 16) | (blue ? 1u << 7 : 1u << 23) |
                  (red ? 1u << 14 : 1u << 30);
}

/* ---- UARTs ---- */

bool console_ready(void) { return (USART3->SR & USART_SR_TXE) != 0; }

void console_putc(char c)
{
    while (!(USART3->SR & USART_SR_TXE)) {
    }
    USART3->DR = (uint8_t)c;
}

static int uart_getc(USART_TypeDef *u)
{
    /* Reading SR then DR also clears overrun and framing errors */
    if (!(u->SR & (USART_SR_RXNE | USART_SR_ORE)))
        return -1;
    return (int)(u->DR & 0xFFu);
}

int console_getc(void) { return uart_getc(USART3); }
int chip_uart_getc(void) { return uart_getc(USART2); }
bool chip_uart_tx_ready(void) { return (USART2->SR & USART_SR_TXE) != 0; }
void chip_uart_putc(uint8_t b) { USART2->DR = b; }

void chip_reset_pin(bool assert_reset)
{
    GPIOD->BSRR = assert_reset ? 1u << (4 + 16) : 1u << 4;
}

/* ---- SPI slaves ---- */

static void dma_disable(DMA_Stream_TypeDef *s)
{
    s->CR &= ~DMA_SxCR_EN;
    while (s->CR & DMA_SxCR_EN) {
    }
}

void spi_stop(void)
{
    dma_disable(DMA2_Stream3);
    dma_disable(DMA1_Stream0);
    /* Resetting the peripherals clears the bit counters: this is the re-alignment */
    RCC->APB2RSTR |= RCC_APB2RSTR_SPI1RST;
    RCC->APB1RSTR |= RCC_APB1RSTR_SPI3RST;
    (void)RCC->APB1RSTR;
    RCC->APB2RSTR &= ~RCC_APB2RSTR_SPI1RST;
    RCC->APB1RSTR &= ~RCC_APB1RSTR_SPI3RST;
    (void)RCC->APB1RSTR;
}

void spi_start(void)
{
    spi_stop();

    DMA2->LIFCR = 0x3Fu << 22;                  /* stream 3 flags */
    DMA2_Stream3->PAR = (uint32_t)&SPI1->DR;
    DMA2_Stream3->M0AR = (uint32_t)miso_ring;
    DMA2_Stream3->NDTR = MISO_RING_SIZE;
    DMA2_Stream3->FCR = 0;                      /* direct mode */
    DMA2_Stream3->CR = (3u << DMA_SxCR_CHSEL_Pos) | (3u << DMA_SxCR_PL_Pos) | DMA_SxCR_MINC |
                       DMA_SxCR_CIRC | (1u << DMA_SxCR_DIR_Pos);

    DMA1->LIFCR = 0x3Fu;                        /* stream 0 flags */
    DMA1_Stream0->PAR = (uint32_t)&SPI3->DR;
    DMA1_Stream0->M0AR = (uint32_t)mosi_ring;
    DMA1_Stream0->NDTR = MOSI_RING_SIZE;
    DMA1_Stream0->FCR = 0;
    DMA1_Stream0->CR = (0u << DMA_SxCR_CHSEL_Pos) | (3u << DMA_SxCR_PL_Pos) | DMA_SxCR_MINC |
                       DMA_SxCR_CIRC;

    DMA2_Stream3->CR |= DMA_SxCR_EN;
    DMA1_Stream0->CR |= DMA_SxCR_EN;

    /* Mode 0 slaves, 8 bits, MSB first, software NSS with SSI = 0 (selected) */
    SPI3->CR2 = SPI_CR2_RXDMAEN;
    SPI3->CR1 = SPI_CR1_SSM | SPI_CR1_RXONLY;
    SPI3->CR1 |= SPI_CR1_SPE;

    SPI1->CR1 = SPI_CR1_SSM;
    SPI1->CR2 = SPI_CR2_TXDMAEN;
    SPI1->CR1 |= SPI_CR1_SPE;
    /* The DMA fills DR at once, so bit 7 of the first byte is on MISO before SCLK starts */
    delay_us(2);
}

uint32_t miso_dma_index(void *ctx)
{
    (void)ctx;
    return (MISO_RING_SIZE - DMA2_Stream3->NDTR) % MISO_RING_SIZE;
}

/* The DMA counts a received item before it writes it to memory: read at once, about half of the newest
 * bytes were still the old ones. Take the count, then give the write time to finish. */
static uint32_t dma_received(const DMA_Stream_TypeDef *stream, uint32_t size)
{
    uint32_t left = stream->NDTR;
    for (uint32_t start = DWT->CYCCNT; DWT->CYCCNT - start < 64;) {
    }
    __DMB();
    return (size - left) % size;
}

uint32_t mosi_dma_index(void) { return dma_received(DMA1_Stream0, MOSI_RING_SIZE); }

/* ---- SCLK_RX edge counter ---- */

void sclk_count_start(void)
{
    pin_setup(GPIOA, 5, 2, 1, 3, false, false); /* AF1: TIM2_ETR */
    TIM2->CR1 = 0;
    TIM2->ARR = 0xFFFFFFFFu;
    TIM2->SMCR = TIM_SMCR_ECE;                  /* external clock mode 2, rising edge */
    TIM2->EGR = TIM_EGR_UG;
    TIM2->CNT = 0;
    TIM2->CR1 = TIM_CR1_CEN;
}

uint32_t sclk_count(void) { return TIM2->CNT; }

void sclk_count_stop(void)
{
    TIM2->CR1 = 0;
    pin_setup(GPIOA, 5, 2, 5, 3, false, false);
}

uint32_t spi_pin_levels(void)
{
    return ((GPIOA->IDR >> 5) & 1u) | (((GPIOC->IDR >> 10) & 1u) << 1) |
           (((GPIOC->IDR >> 12) & 1u) << 2);
}

/* ---- SPI master for the SPI slave program ---- */

void spim_wires(uint32_t levels)
{
    static const uint8_t pins[3] = {2, 6, 4};
    for (int i = 0; i < 3; i++) {
        GPIOE->BSRR = levels >> i & 1u ? 1u << pins[i] : 1u << (pins[i] + 16);
        pin_setup(GPIOE, pins[i], 1, 0, 1, false, false);
    }
}

bool spim_miso(void) { return (GPIOE->IDR >> 5 & 1u) != 0; }
void spim_select(bool on) { GPIOE->BSRR = on ? 1u << (4 + 16) : 1u << 4; }

void spim_start(uint8_t mode, uint8_t br)
{
    dma_disable(DMA2_Stream0);
    dma_disable(DMA2_Stream1);
    RCC->APB2RSTR |= RCC_APB2RSTR_SPI4RST;
    (void)RCC->APB2RSTR;
    RCC->APB2RSTR &= ~RCC_APB2RSTR_SPI4RST;
    (void)RCC->APB2RSTR;

    DMA2_Stream0->PAR = DMA2_Stream1->PAR = (uint32_t)&SPI4->DR;
    DMA2_Stream0->FCR = DMA2_Stream1->FCR = 0;
    DMA2_Stream0->CR = (4u << DMA_SxCR_CHSEL_Pos) | (2u << DMA_SxCR_PL_Pos) | DMA_SxCR_MINC;
    DMA2_Stream1->CR = (4u << DMA_SxCR_CHSEL_Pos) | (1u << DMA_SxCR_PL_Pos) | DMA_SxCR_MINC |
                       (1u << DMA_SxCR_DIR_Pos);

    SPI4->CR2 = SPI_CR2_RXDMAEN | SPI_CR2_TXDMAEN;
    SPI4->CR1 = SPI_CR1_MSTR | SPI_CR1_SSM | SPI_CR1_SSI | ((uint32_t)br << SPI_CR1_BR_Pos) | (mode & 3u);
    SPI4->CR1 |= SPI_CR1_SPE;           /* SCK takes its idle level */
    spim_select(false);
    pin_setup(GPIOE, 2, 2, 5, 1, false, false);
    pin_setup(GPIOE, 6, 2, 5, 1, false, false);
    pin_setup(GPIOE, 5, 2, 5, 0, false, true);
}

void spim_transfer(const uint8_t *tx, uint8_t *rx, uint32_t len)
{
    DMA2->LIFCR = 0x3Fu | 0x3Fu << 6;   /* streams 0 and 1 */
    DMA2_Stream0->M0AR = (uint32_t)rx;
    DMA2_Stream1->M0AR = (uint32_t)tx;
    DMA2_Stream0->NDTR = DMA2_Stream1->NDTR = len;
    __DMB();
    DMA2_Stream0->CR |= DMA_SxCR_EN;
    DMA2_Stream1->CR |= DMA_SxCR_EN;
}

bool spim_busy(void) { return (DMA2_Stream0->CR & DMA_SxCR_EN) || (SPI4->SR & SPI_SR_BSY); }

void spim_release(void)
{
    NVIC_DisableIRQ(EXTI4_IRQn);
    dma_disable(DMA2_Stream0);
    dma_disable(DMA2_Stream1);
    for (uint32_t pin = 2; pin <= 6; pin++)
        if (pin != 3)
            pin_setup(GPIOE, pin, 0, 0, 0, false, true);
    SPI4->CR1 = 0;
}

/* ---- I2C bus over the same wires ---- */

void i2cm_start(void)
{
    spim_release();
    i2cm_drive(true, true);
    pin_setup(GPIOE, 2, 1, 0, 1, false, false);
    pin_setup(GPIOE, 6, 1, 0, 1, false, false);
}

void i2cm_drive(bool scl, bool sda)
{
    GPIOE->BSRR = (scl ? 1u << 2 : 1u << 18) | (sda ? 1u << 6 : 1u << 22);
}

uint32_t i2cm_levels(void) { return GPIOE->IDR >> 4 & 3u; }

/* ---- UART to the chip at other rates: DMA1 stream 5 (RX) and 6 (TX), channel 4 ---- */

volatile uint8_t uart_ring[UART_RING_SIZE];

void chip_uart_fast(uint32_t brr)
{
    while (!(USART2->SR & USART_SR_TC)) {
    }
    USART2->BRR = brr;
    (void)USART2->SR;
    (void)USART2->DR;
    DMA1->HIFCR = 0x3Fu << 6 | 0x3Fu << 16;
    DMA1_Stream5->PAR = DMA1_Stream6->PAR = (uint32_t)&USART2->DR;
    DMA1_Stream5->M0AR = (uint32_t)uart_ring;
    DMA1_Stream5->NDTR = UART_RING_SIZE;
    DMA1_Stream5->FCR = DMA1_Stream6->FCR = 0;
    DMA1_Stream5->CR = (4u << DMA_SxCR_CHSEL_Pos) | (2u << DMA_SxCR_PL_Pos) | DMA_SxCR_MINC | DMA_SxCR_CIRC;
    DMA1_Stream6->CR = (4u << DMA_SxCR_CHSEL_Pos) | (1u << DMA_SxCR_PL_Pos) | DMA_SxCR_MINC |
                       (1u << DMA_SxCR_DIR_Pos);
    DMA1_Stream5->CR |= DMA_SxCR_EN;
    USART2->CR3 = USART_CR3_DMAR | USART_CR3_DMAT;
}

void chip_uart_normal(void)
{
    while ((DMA1_Stream6->CR & DMA_SxCR_EN) || !(USART2->SR & USART_SR_TC)) {
    }
    USART2->CR3 = 0;
    dma_disable(DMA1_Stream5);
    USART2->BRR = (APB1_HZ + CHIP_BAUD / 2) / CHIP_BAUD;
    (void)USART2->SR;
    (void)USART2->DR;
}

uint32_t chip_uart_index(void) { return dma_received(DMA1_Stream5, UART_RING_SIZE); }

bool chip_uart_send(const uint8_t *data, uint32_t len)
{
    if (DMA1_Stream6->CR & DMA_SxCR_EN)
        return false;
    DMA1->HIFCR = 0x3Fu << 16;
    DMA1_Stream6->M0AR = (uint32_t)data;
    DMA1_Stream6->NDTR = len;
    USART2->SR = ~USART_SR_TC;
    __DMB();
    DMA1_Stream6->CR |= DMA_SxCR_EN;
    return true;
}

/* ---- SPI slave for the SPI master program ---- */

volatile uint8_t spis_ring[SPIS_RING_SIZE];
static volatile uint32_t frame_count;
static volatile uint16_t frame_end[64];

uint32_t spis_index(void) { return (SPIS_RING_SIZE - DMA2_Stream0->NDTR) % SPIS_RING_SIZE; }
uint32_t spis_frames(void) { return frame_count; }
uint32_t spis_frame_end(uint32_t n) { return frame_end[n % 64]; }

/* CS_N went high. The next byte takes at least 2 us, so the DMA index is still that of the frame end. */
void EXTI4_IRQHandler(void)
{
    EXTI->PR = 1u << 4;
    frame_end[frame_count % 64] = (uint16_t)spis_index();
    frame_count++;
    __DSB();
}

void spis_start(uint8_t mode, const uint8_t *tx, uint32_t len)
{
    spim_release();
    RCC->APB2RSTR |= RCC_APB2RSTR_SPI4RST;
    (void)RCC->APB2RSTR;
    RCC->APB2RSTR &= ~RCC_APB2RSTR_SPI4RST;
    (void)RCC->APB2RSTR;
    for (uint32_t pin = 2; pin <= 6; pin++)
        if (pin != 3)
            pin_setup(GPIOE, pin, 2, 5, pin == 5 ? 2 : 0, false, true);

    DMA2->LIFCR = 0x3Fu | 0x3Fu << 6;
    DMA2_Stream0->PAR = DMA2_Stream1->PAR = (uint32_t)&SPI4->DR;
    DMA2_Stream0->FCR = DMA2_Stream1->FCR = 0;
    DMA2_Stream0->M0AR = (uint32_t)spis_ring;
    DMA2_Stream0->NDTR = SPIS_RING_SIZE;
    DMA2_Stream1->M0AR = (uint32_t)tx;
    DMA2_Stream1->NDTR = len;
    DMA2_Stream0->CR = (4u << DMA_SxCR_CHSEL_Pos) | (3u << DMA_SxCR_PL_Pos) | DMA_SxCR_MINC | DMA_SxCR_CIRC;
    DMA2_Stream1->CR = (4u << DMA_SxCR_CHSEL_Pos) | (3u << DMA_SxCR_PL_Pos) | DMA_SxCR_MINC | DMA_SxCR_CIRC |
                       (1u << DMA_SxCR_DIR_Pos);
    DMA2_Stream0->CR |= DMA_SxCR_EN;
    DMA2_Stream1->CR |= DMA_SxCR_EN;
    SPI4->CR2 = SPI_CR2_RXDMAEN | SPI_CR2_TXDMAEN;
    SPI4->CR1 = mode & 3u;                      /* slave, NSS from the pin */
    SPI4->CR1 |= SPI_CR1_SPE;

    frame_count = 0;
    RCC->APB2ENR |= RCC_APB2ENR_SYSCFGEN;
    (void)RCC->APB2ENR;
    SYSCFG->EXTICR[1] = (SYSCFG->EXTICR[1] & ~0xFu) | 4u;      /* EXTI4 = PE4 */
    EXTI->RTSR |= 1u << 4;
    EXTI->IMR |= 1u << 4;
    EXTI->PR = 1u << 4;     /* set by the edges of the run before */
    (void)EXTI->PR;         /* the flag must be clear before the NVIC is, or it sets it again */
    __DSB();
    NVIC_ClearPendingIRQ(EXTI4_IRQn);
    NVIC_EnableIRQ(EXTI4_IRQn);
}
