/*
 * Copyright (c) 2024 Your Name
 * SPDX-License-Identifier: Apache-2.0
 */

`default_nettype none

// Pin map (Tiny Tapeout pin -> pem_system port)
//   ui_in[0]     in   i_uart_rx
//   ui_in[1]     in   i_spi_miso
//   ui_in[7:2]   in   i_phy_in[5:0]     input-only PHY pins 0-5
//   uo_out[0]    out  o_uart_tx
//   uo_out[1]    out  o_spi_sclk_rx
//   uo_out[2]    out  o_spi_sclk_tx
//   uo_out[3]    out  o_spi_mosi
//   uo_out[7:4]  out  o_phy_out[9:6]    output-only PHY pins 6-9 (i_phy_in[9:6] = 0)
//   uio[7:0]     bidir PHY pins 10-17:
//                  uio_in  = i_phy_in[17:10]
//                  uio_out = o_phy_out[17:10]
//                  uio_oe  = o_phy_outen[17:10]
//   ena          unused (always 1 when powered)
//   clk, rst_n   -> pem_system clk and i_rst_n

module tt_um_uoftasic_protocol_emulator (
    input  wire [7:0] ui_in,    // Dedicated inputs
    output wire [7:0] uo_out,   // Dedicated outputs
    input  wire [7:0] uio_in,   // IOs: Input path
    output wire [7:0] uio_out,  // IOs: Output path
    output wire [7:0] uio_oe,   // IOs: Enable path (active high: 0=input, 1=output)
    input  wire       ena,      // always 1 when the design is powered, so you can ignore it
    input  wire       clk,      // clock
    input  wire       rst_n     // reset_n - low to reset
);

  // PHY bus between the pins and pem_system (18 PHY pins)
  wire [17:0] phy_in;
  wire [17:0] phy_out;
  wire [17:0] phy_outen;

  // Dedicated-pin signals from pem_system
  wire        uart_tx;
  wire        spi_sclk_rx;
  wire        spi_sclk_tx;
  wire        spi_mosi;

  // Input-only PHY pins 0-5 come from ui_in[7:2]; PHY pins 6-9 are output-only (no input);
  // PHY pins 10-17 are bidirectional and read from uio_in.
  assign phy_in = {uio_in, 4'b0000, ui_in[7:2]};

  pem_system u_system (
      .clk           (clk),
      .i_rst_n       (rst_n),
      .i_uart_rx     (ui_in[0]),
      .o_uart_tx     (uart_tx),
      .i_spi_miso    (ui_in[1]),
      .o_spi_sclk_rx (spi_sclk_rx),
      .o_spi_sclk_tx (spi_sclk_tx),
      .o_spi_mosi    (spi_mosi),
      .i_phy_in      (phy_in),
      .o_phy_out     (phy_out),
      .o_phy_outen   (phy_outen)
  );

  assign uo_out[0]   = uart_tx;
  assign uo_out[1]   = spi_sclk_rx;
  assign uo_out[2]   = spi_sclk_tx;
  assign uo_out[3]   = spi_mosi;
  assign uo_out[7:4] = phy_out[9:6];

  assign uio_out = phy_out[17:10];
  assign uio_oe  = phy_outen[17:10];

  // List all unused signals to prevent warnings
  wire _unused = &{ena, phy_out[5:0], phy_outen[9:0], 1'b0};

endmodule

`default_nettype wire
