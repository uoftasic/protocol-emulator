// -----------------------------------------------------------------------------
// temp_uart_programmer.sv
// TEMPORARY placeholder programmer: UART bytes -> pem_engine CSR / IMEM accesses.
//
// This block is a placeholder. It is replaced once the programmer command
// framing is specified. Do not build on its byte protocol beyond bring-up.
//
// Byte protocol (bytes received on UART RX; data is high byte first)
//   0x01, addr, data_hi, data_lo   one-cycle CSR write of {data_hi, data_lo} to addr
//   0x02, addr                     CSR read of addr; replies on UART TX with data_hi, then data_lo
//   0x03, addr, data_hi, data_lo   one-cycle IMEM write to addr[4:0]
//   any other command byte         ignored (stays idle)
//
// Notes
//   * No timeout: a partial command waits for its remaining bytes.
//   * RX bytes received while a read reply is being sent are ignored.
//   * Reset returns the FSM to idle with o_csr_wren, o_imem_wren and o_tx_en low.
//
// Engine timing relied on (pem_engine.sv)
//   * o_csr_dout is combinational from i_csr_addr with no read side effects
//     (always_comb, pem_engine.sv ~line 309). The read data is captured in the
//     cycle after o_csr_addr is loaded, while o_csr_addr is held.
//   * A CSR write is accepted on the clock edge where i_csr_wren is high
//     (pem_engine.sv write_req, ~line 160).
//   * An IMEM write is accepted on the clock edge where i_imem_wren is high, but
//     only when no core bank is addressed by i_csr_addr (pem_engine.sv ~line 372).
//     o_csr_addr is therefore set to 0x00 (CAPABILITIES) together with the IMEM
//     write strobe, so a previous core-bank address cannot drop the write.
//
// UART TX (uart_controller)
//   i_tx_en is accepted when i_tx_busy is low. i_tx_busy rises the clock after the
//   request is accepted, so each byte waits for busy to rise and then to fall.
// -----------------------------------------------------------------------------

`default_nettype none

module temp_uart_programmer (
    input  logic        clk,
    input  logic        rst,            // active-high synchronous reset

    // UART RX (from uart_controller)
    input  logic [7:0]  i_rx_data,
    input  logic        i_rx_ready,     // one-clock pulse: i_rx_data is valid

    // UART TX (to uart_controller)
    output logic [7:0]  o_tx_data,
    output logic        o_tx_en,        // one-clock request pulse
    input  logic        i_tx_busy,

    // pem_engine programmer CSR port
    output logic [7:0]  o_csr_addr,
    output logic [15:0] o_csr_din,
    output logic        o_csr_wren,
    input  logic [15:0] i_csr_dout,

    // pem_engine programmer IMEM port
    output logic [4:0]  o_imem_addr,
    output logic [15:0] o_imem_din,
    output logic        o_imem_wren
);

    localparam logic [7:0] CMD_CSR_WRITE  = 8'h01;
    localparam logic [7:0] CMD_CSR_READ   = 8'h02;
    localparam logic [7:0] CMD_IMEM_WRITE = 8'h03;

    // CAPABILITIES: global bank, read-only, no side effects. Not a core bank, so
    // an IMEM write issued while this address is on the bus is not dropped.
    localparam logic [7:0] CSR_IDLE_ADDR  = 8'h00;

    typedef enum logic [3:0] {
        S_IDLE    = 4'd0,   // waiting for a command byte
        S_WR_ADDR = 4'd1,   // CSR write: addr
        S_WR_HI   = 4'd2,   // CSR write: data_hi
        S_WR_LO   = 4'd3,   // CSR write: data_lo, then one-cycle wren
        S_RD_ADDR = 4'd4,   // CSR read: addr, loads o_csr_addr
        S_RD_CAP  = 4'd5,   // o_csr_addr stable; capture i_csr_dout
        S_TX_SEND = 4'd6,   // issue one TX byte when the transmitter is idle
        S_TX_BUSY = 4'd7,   // wait for i_tx_busy to rise
        S_TX_DONE = 4'd8,   // wait for i_tx_busy to fall
        S_IM_ADDR = 4'd9,   // IMEM write: addr
        S_IM_HI   = 4'd10,  // IMEM write: data_hi
        S_IM_LO   = 4'd11   // IMEM write: data_lo, then one-cycle wren
    } state_t;

    state_t      state;
    logic [7:0]  rx_hi;     // data_hi of the write commands
    logic [15:0] rd_data;   // CSR read value captured in S_RD_CAP
    logic        tx_lo;     // 0: sending data_hi, 1: sending data_lo

    always_ff @(posedge clk) begin
        if (rst) begin
            state      <= S_IDLE;
            rx_hi      <= 8'd0;
            rd_data    <= 16'd0;
            tx_lo      <= 1'b0;
            o_tx_data  <= 8'd0;
            o_tx_en    <= 1'b0;
            o_csr_addr <= CSR_IDLE_ADDR;
            o_csr_din  <= 16'd0;
            o_csr_wren <= 1'b0;
            o_imem_addr <= 5'd0;
            o_imem_din  <= 16'd0;
            o_imem_wren <= 1'b0;
        end else begin
            // Strobes are one-cycle pulses unless set again below
            o_csr_wren  <= 1'b0;
            o_imem_wren <= 1'b0;
            o_tx_en     <= 1'b0;

            case (state)
                S_IDLE: begin
                    if (i_rx_ready) begin
                        case (i_rx_data)
                            CMD_CSR_WRITE:  state <= S_WR_ADDR;
                            CMD_CSR_READ:   state <= S_RD_ADDR;
                            CMD_IMEM_WRITE: state <= S_IM_ADDR;
                            default:        state <= S_IDLE;
                        endcase
                    end
                end

                // ---------- CSR write: 0x01, addr, data_hi, data_lo ----------
                S_WR_ADDR: begin
                    if (i_rx_ready) begin
                        o_csr_addr <= i_rx_data;
                        state      <= S_WR_HI;
                    end
                end

                S_WR_HI: begin
                    if (i_rx_ready) begin
                        rx_hi <= i_rx_data;
                        state <= S_WR_LO;
                    end
                end

                S_WR_LO: begin
                    if (i_rx_ready) begin
                        o_csr_din  <= {rx_hi, i_rx_data};
                        o_csr_wren <= 1'b1;
                        state      <= S_IDLE;
                    end
                end

                // ---------- CSR read: 0x02, addr ----------
                S_RD_ADDR: begin
                    if (i_rx_ready) begin
                        o_csr_addr <= i_rx_data;
                        state      <= S_RD_CAP;
                    end
                end

                S_RD_CAP: begin
                    rd_data <= i_csr_dout;
                    tx_lo   <= 1'b0;
                    state   <= S_TX_SEND;
                end

                // ---------- Reply: data_hi then data_lo ----------
                S_TX_SEND: begin
                    if (!i_tx_busy) begin
                        o_tx_data <= tx_lo ? rd_data[7:0] : rd_data[15:8];
                        o_tx_en   <= 1'b1;
                        state     <= S_TX_BUSY;
                    end
                end

                S_TX_BUSY: begin
                    if (i_tx_busy) begin
                        state <= S_TX_DONE;
                    end
                end

                S_TX_DONE: begin
                    if (!i_tx_busy) begin
                        if (tx_lo) begin
                            state <= S_IDLE;
                        end else begin
                            tx_lo <= 1'b1;
                            state <= S_TX_SEND;
                        end
                    end
                end

                // ---------- IMEM write: 0x03, addr, data_hi, data_lo ----------
                S_IM_ADDR: begin
                    if (i_rx_ready) begin
                        o_imem_addr <= i_rx_data[4:0];
                        state       <= S_IM_HI;
                    end
                end

                S_IM_HI: begin
                    if (i_rx_ready) begin
                        rx_hi <= i_rx_data;
                        state <= S_IM_LO;
                    end
                end

                S_IM_LO: begin
                    if (i_rx_ready) begin
                        o_imem_din  <= {rx_hi, i_rx_data};
                        o_imem_wren <= 1'b1;
                        o_csr_addr  <= CSR_IDLE_ADDR;
                        state       <= S_IDLE;
                    end
                end

                default: begin
                    state <= S_IDLE;
                end
            endcase
        end
    end

endmodule

`default_nettype wire
