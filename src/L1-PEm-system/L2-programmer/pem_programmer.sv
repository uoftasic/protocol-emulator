// =============================================================================
// pem_programmer.sv
// Protocol Emulator (PEm) - Programmer block (L2)
//
//                 +--------------------------------------------------+
//                 |  pem_programmer                                  |
//   UART RX  ---> |  [RX FIFO] --> +---------------------------+     |
//   (rdy/vld)     |                | pem_prog_engine           | --> | IMEM bus
//                 |                |  packet assembler         |     |
//   UART TX  <--- |  [TX FIFO] <-- |  + decoder + data router  | --> | CSR bus
//   (rdy/vld)     |                +---------------------------+     |
//                 |  [pem_pkt_timeout] <--> engine                   |
//                 +--------------------------------------------------+
//
// Protocol / command encoding: see pem_prog_pkg.sv header.
//
// Resets (both reset the whole programmer to its idle state):
//   rst_n    : ASYNCHRONOUS, active-low hard reset. Assert any time; the
//              top level should de-assert it synchronously (reset synchronizer).
//   soft_rst : SYNCHRONOUS, active-high soft reset. Flushes the FIFOs and any
//              half-assembled packet. Do NOT drive this from the PEm soft-reset
//              CSR: a host write to that CSR would then kill its own ACK.
//
// UART side uses a standard ready/valid handshake: a byte moves when
// valid && ready are both high on a rising clock edge. With uart_controller:
// uart_rx_valid = o_rx_ready, uart_tx_ready = !o_tx_busy.
//
// IMEM / CSR buses are named from the MEMORY's point of view (like the
// director's "Data In / Address / Write Enable / Data Out"):
//   *_addr, *_din (data written INTO memory), *_we, *_dout (data read OUT).
// Both are expected to be async-read / sync-write. The engine holds the address
// for two cycles and samples *_dout on the second, so a 1-cycle registered-read
// CSR block also works unchanged.
// =============================================================================

module pem_programmer #(
    // Clocks with a partial packet and no new byte before the assembler drops it.
    // Pick >> one UART byte time + host/USB latency. 1M @ 50 MHz = 20 ms.
    parameter int unsigned TIMEOUT_CYCLES = 1_000_000,
    parameter int unsigned FIFO_DEPTH     = 8,         // power of 2, >= 2
    // 1 only if imem_dout is really driven. pem_engine has no IMEM read port, so
    // CMD_IMEM_RD is NACKed by default (tie imem_dout to 0).
    parameter bit          IMEM_READBACK  = 1'b0
) (
    input  logic                    clk,
    input  logic                    rst_n,          // async, active-low
    input  logic                    soft_rst,       // sync,  active-high

    // ---------------- UART controller ----------------
    input  logic [7:0]              uart_rx_data,   // byte received from host
    input  logic                    uart_rx_valid,
    output logic                    uart_rx_ready,

    output logic [7:0]              uart_tx_data,   // byte to send to host
    output logic                    uart_tx_valid,
    input  logic                    uart_tx_ready,

    // ---------------- Instruction memory (programmer R/W port) -------------
    output logic [pem_prog_pkg::IMEM_AW-1:0] imem_addr,
    output logic [pem_prog_pkg::IMEM_DW-1:0] imem_din,
    output logic                    imem_we,
    input  logic [pem_prog_pkg::IMEM_DW-1:0] imem_dout,

    // ---------------- Global CSRs ----------------
    output logic [pem_prog_pkg::CSR_AW-1:0] csr_addr,
    output logic [pem_prog_pkg::CSR_DW-1:0] csr_din,
    output logic                    csr_we,
    output logic                    csr_re,         // 1-cycle read strobe (optional use)
    input  logic [pem_prog_pkg::CSR_DW-1:0] csr_dout,

    // ---------------- Debug / status (1-cycle pulses, may be left open) ------
    output logic                    pkt_timeout,    // partial packet was dropped
    output logic                    bad_cmd         // unknown command was NACKed
);

    // RX FIFO <-> engine
    logic [7:0] rxf_data;
    logic       rxf_valid, rxf_ready;

    // engine <-> TX FIFO
    logic [7:0] txf_data;
    logic       txf_valid, txf_ready;

    // engine <-> timeout
    logic       pkt_partial, byte_accepted;

    // ---------------------------------------------------------------- FIFOs
    pem_fifo #(.WIDTH(8), .DEPTH(FIFO_DEPTH)) u_rx_fifo (
        .clk       (clk),
        .rst_n     (rst_n),
        .soft_rst  (soft_rst),
        .in_data   (uart_rx_data),
        .in_valid  (uart_rx_valid),
        .in_ready  (uart_rx_ready),
        .out_data  (rxf_data),
        .out_valid (rxf_valid),
        .out_ready (rxf_ready)
    );

    pem_fifo #(.WIDTH(8), .DEPTH(FIFO_DEPTH)) u_tx_fifo (
        .clk       (clk),
        .rst_n     (rst_n),
        .soft_rst  (soft_rst),
        .in_data   (txf_data),
        .in_valid  (txf_valid),
        .in_ready  (txf_ready),
        .out_data  (uart_tx_data),
        .out_valid (uart_tx_valid),
        .out_ready (uart_tx_ready)
    );

    // ------------------------------------------------------- Packet timeout
    pem_pkt_timeout #(.TIMEOUT_CYCLES(TIMEOUT_CYCLES)) u_timeout (
        .clk      (clk),
        .rst_n    (rst_n),
        .soft_rst (soft_rst),
        .armed    (pkt_partial),
        .kick     (byte_accepted),
        .expired  (pkt_timeout)
    );

    // ------------------------- Packet assembler + decoder + data router
    pem_prog_engine #(.IMEM_READBACK(IMEM_READBACK)) u_engine (
        .clk           (clk),
        .rst_n         (rst_n),
        .soft_rst      (soft_rst),

        .rx_data       (rxf_data),
        .rx_valid      (rxf_valid),
        .rx_ready      (rxf_ready),

        .tx_data       (txf_data),
        .tx_valid      (txf_valid),
        .tx_ready      (txf_ready),

        .pkt_partial   (pkt_partial),
        .byte_accepted (byte_accepted),
        .pkt_timeout   (pkt_timeout),

        .imem_addr     (imem_addr),
        .imem_din      (imem_din),
        .imem_we       (imem_we),
        .imem_dout     (imem_dout),

        .csr_addr      (csr_addr),
        .csr_din       (csr_din),
        .csr_we        (csr_we),
        .csr_re        (csr_re),
        .csr_dout      (csr_dout),

        .bad_cmd       (bad_cmd)
    );

endmodule
