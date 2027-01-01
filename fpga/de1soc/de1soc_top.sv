// -----------------------------------------------------------------------------
// de1soc_top.sv
// DE1-SoC wrapper around the unmodified Tiny Tapeout top level
// (tt_um_uoftasic_protocol_emulator, src/project.v).
//
// Everything FPGA-specific lives here; nothing under src/ is changed.
//
//   CLOCK_50        -> clk (50 MHz, the design clock, no PLL)
//   KEY[0]          -> rst_n (active low), ANDed with the MCU reset line
//   SW[5:0]         -> ui_in[7:2] (PHY 0-5)
//   LEDR[7:0]       <- uo_out
//   LEDR[8]         <- design is out of reset
//   LEDR[9]         <- clock heartbeat, about 1.5 Hz
//   GPIO_0[25..35]  <-> STM32 (see README.md)
//
// PHY pins go to devices on the board, so protocol programs talk to real peers:
//   PHY 6-8, 12     ADC: SCLK, DIN, CONVST/CS_N, DOUT
//   PHY 0-2         also read PHY 6-8 back: RMII TXD0, TXD1, TX_EN into RXD0, RXD1, CRS_DV
//   PHY 3-5, 9      SPI slave: SCLK, MOSI, CS_N, MISO, wired to an SPI port of the MCU
//   PHY 15          high: the same four wires carry the SPI master, PHY 6-8 and 12, instead
//   PHY 16          high: the MCU is a master on the I2C bus, over the same four wires
//   PHY 10, 11      I2C bus: SDA, SCL (ADV7180 TV decoder, WM8731 audio codec)
//   PHY 13, 14      the UART wires to the MCU: TX, RX (shared with the programmer)
//   PHY 15 and 16   both high: PHY 0-13 go to the Ethernet PHY of the board (RGMII) instead: 0-3 RXD,
//                   4 RX_CTL, 5 RXC, 6-9 TXD, 11 TX_CTL, 12 TXC, 13 MDC, 10 MDIO. Those pins belong to
//                   the HPS, which has to lend them: run hps/hps_pins.tcl once after power-up
//   PHY 17          high: the programmer does not hear the UART wire, so any data may be on it
// -----------------------------------------------------------------------------

`default_nettype none

module de1soc_top (
    input  wire        CLOCK_50,
    input  wire [3:0]  KEY,
    input  wire [9:0]  SW,
    output wire [9:0]  LEDR,
    output wire [6:0]  HEX0,
    output wire [6:0]  HEX1,
    output wire [6:0]  HEX2,
    output wire [6:0]  HEX3,
    output wire [6:0]  HEX4,
    output wire [6:0]  HEX5,

    // GPIO_0 header, one port per wire to the MCU. Names are from the chip's side.
    output wire        GPIO_SCLK_RX,    // GPIO_0[26]  uo_out[1]
    input  wire        GPIO_MISO,       // GPIO_0[27]  ui_in[1]
    output wire        GPIO_SCLK_TX,    // GPIO_0[28]  uo_out[2]
    output wire        GPIO_MOSI,       // GPIO_0[29]  uo_out[3]
    input  wire        GPIO_UART_RX,    // GPIO_0[30]  ui_in[0], from the MCU TX
    output wire        GPIO_UART_TX,    // GPIO_0[31]  uo_out[0], to the MCU RX
    input  wire        GPIO_MCU_RST_N,  // GPIO_0[32]  reset from the MCU, active low

    // SPI port to the MCU. PHY 15 low: a core is the slave, PHY 15 high: a core is the master
    inout  wire        GPIO_SPI_SCLK,   // GPIO_0[33]  PHY 3 (in)  or PHY 6 (out)
    inout  wire        GPIO_SPI_MOSI,   // GPIO_0[34]  PHY 4 (in)  or PHY 7 (out)
    inout  wire        GPIO_SPI_CS_N,   // GPIO_0[25]  PHY 5 (in)  or PHY 8 (out)
    inout  wire        GPIO_SPI_MISO,   // GPIO_0[35]  PHY 9 (out) or PHY 12 (in)

    // On-board ADC. The user manual lists an AD7928, the schematic an LTC2308 on the same pins.
    output wire        ADC_SCLK,
    output wire        ADC_DIN,
    output wire        ADC_CONVST,      // CS_N on the AD7928
    input  wire        ADC_DOUT,

    // On-board I2C bus, with external pull-ups
    inout  wire        FPGA_I2C_SCLK,
    inout  wire        FPGA_I2C_SDAT,
    output wire        TD_RESET_N,      // ADV7180 reset: it answers on I2C only when high

    // On-board Ethernet PHY, KSZ9021RN with RGMII, on pins of the HPS
    inout  wire        HPS_ENET_GTX_CLK,
    inout  wire [3:0]  HPS_ENET_TX_DATA,
    inout  wire        HPS_ENET_TX_EN,
    inout  wire        HPS_ENET_RX_CLK,
    inout  wire [3:0]  HPS_ENET_RX_DATA,
    inout  wire        HPS_ENET_RX_DV,
    inout  wire        HPS_ENET_MDC,
    inout  wire        HPS_ENET_MDIO
);

    wire [7:0] ui_in;
    wire [7:0] uo_out;
    wire [7:0] uio_in;
    wire [7:0] uio_out;
    wire [7:0] uio_oe;

    // The MCU line has a weak pull-up (see create_project.tcl), so an unconnected or
    // unpowered MCU does not hold the design in reset. pem_system synchronizes rst_n.
    wire rst_n = KEY[0] & GPIO_MCU_RST_N;

    // What the pins are wired to. PHY 15 and 16 are low after reset, so the FPGA drives only the MISO
    // wire of the SPI port until a program asks for more.
    wire sel_15     = uio_oe[5] & uio_out[5];
    wire sel_16     = uio_oe[6] & uio_out[6];
    wire spi_master = sel_15 & ~sel_16;
    wire mcu_i2c    = sel_16 & ~sel_15;
    wire rgmii      = sel_15 & sel_16;

    // The Ethernet pads, by HPS GPIO number. The transmit side is low while it is not in use.
    wire [27:14] eth_in;
    wire [27:14] eth_out = {4'd0, rgmii & uio_oe[1] & uio_out[1], 1'b0, rgmii & uio_oe[3] & uio_out[3],
                            uio_out[0], 1'b0, uo_out[7:4] & {4{rgmii}}, rgmii & uio_oe[2] & uio_out[2]};
    wire [27:14] eth_oe  = {4'd0, 1'b1, 1'b0, 1'b1, rgmii & uio_oe[0], 1'b0, 5'b11111};
    hps_loan_io u_eth_pads (
        .pad ({HPS_ENET_RX_DATA[3:1], HPS_ENET_RX_CLK, HPS_ENET_TX_EN, HPS_ENET_RX_DV, HPS_ENET_MDC,
               HPS_ENET_MDIO, HPS_ENET_RX_DATA[0], HPS_ENET_TX_DATA, HPS_ENET_GTX_CLK}),
        .out (eth_out),
        .oe  (eth_oe),
        .in  (eth_in)
    );

    // The UART wire is not synchronized here: pem_system and the GPIO mapping table do that.

    // MISO is NOT synchronized: miso_dly counts clocks from the SCLK falling edge to the
    // sample, so extra flops here would shift the window being measured.
    // PHY 6-8 loop back to PHY 0-2 while SW[2:0] are down, so the RMII programs can run without
    // an Ethernet PHY. No other program uses PHY 0-2. PHY 3-5 are the SPI slave inputs while
    // SW[5:3] are down.
    assign ui_in = {rgmii ? {eth_in[24], eth_in[22], eth_in[27:25], eth_in[19]} :
                    {SW[5:3] | {GPIO_SPI_CS_N, GPIO_SPI_MOSI, GPIO_SPI_SCLK}, SW[2:0] | uo_out[6:4]},
                    GPIO_MISO, GPIO_UART_RX | (uio_oe[7] & uio_out[7])};

    // PHY 16 high: the pads of the I2C bus are open-drain outputs for the MCU too. A low level on
    // the SCLK or MOSI wire pulls SCL or SDA low. The levels of SCL and SDA go back on the CS_N and
    // MISO wires. So the MCU can address an I2C slave program, and the devices on the board.
    assign GPIO_SPI_SCLK = spi_master ? uo_out[4] : 1'bz;
    assign GPIO_SPI_MOSI = spi_master ? uo_out[5] : 1'bz;
    assign GPIO_SPI_CS_N = spi_master ? uo_out[6] : mcu_i2c ? FPGA_I2C_SCLK : 1'bz;
    assign GPIO_SPI_MISO = spi_master | rgmii ? 1'bz : mcu_i2c ? FPGA_I2C_SDAT : uo_out[7];

    // PHY 10-17 (uio). PHY 10 and 11 are real tri-state pads on the I2C bus. PHY 12 and 14
    // are inputs here. The rest are not brought out: a driven pin reads back its own output.
    assign FPGA_I2C_SDAT = mcu_i2c & ~GPIO_SPI_MOSI ? 1'b0 : uio_oe[0] & ~rgmii ? uio_out[0] : 1'bz;
    assign FPGA_I2C_SCLK = mcu_i2c & ~GPIO_SPI_SCLK ? 1'b0 : uio_oe[1] & ~rgmii ? uio_out[1] : 1'bz;
    assign uio_in = {uio_out[7:5] & uio_oe[7:5], GPIO_UART_RX, uio_out[3] & uio_oe[3],
                     spi_master ? GPIO_SPI_MISO : ADC_DOUT, FPGA_I2C_SCLK,
                     rgmii ? eth_in[20] : FPGA_I2C_SDAT};

    assign ADC_SCLK   = uo_out[4] & ~rgmii;
    assign ADC_DIN    = uo_out[5] & ~rgmii;
    assign ADC_CONVST = uo_out[6] & ~rgmii;
    assign TD_RESET_N = 1'b1;

    tt_um_uoftasic_protocol_emulator u_chip (
        .ui_in   (ui_in),
        .uo_out  (uo_out),
        .uio_in  (uio_in),
        .uio_out (uio_out),
        .uio_oe  (uio_oe),
        .ena     (1'b1),
        .clk     (CLOCK_50),
        .rst_n   (rst_n)
    );

    // The programmer's TX and PHY 13 share the wire to the MCU. Both idle high, and PHY 13
    // has no effect until a program enables it, so the programmer works as before.
    assign GPIO_UART_TX = uo_out[0] & (uio_out[3] | ~uio_oe[3] | rgmii);
    assign GPIO_SCLK_RX = uo_out[1];
    assign GPIO_SCLK_TX = uo_out[2];
    assign GPIO_MOSI    = uo_out[3];

    reg [24:0] heartbeat = 25'd0;
    always @(posedge CLOCK_50) heartbeat <= heartbeat + 25'd1;

    assign LEDR = {heartbeat[24], rst_n, uo_out};

    // Seven-segment displays are active low: all off
    assign HEX0 = 7'h7F;
    assign HEX1 = 7'h7F;
    assign HEX2 = 7'h7F;
    assign HEX3 = 7'h7F;
    assign HEX4 = 7'h7F;
    assign HEX5 = 7'h7F;

    wire _unused = &{KEY[3:1], SW[9:6], 1'b0};

endmodule

`default_nettype wire
