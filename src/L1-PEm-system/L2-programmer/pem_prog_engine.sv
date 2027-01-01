// =============================================================================
// pem_prog_engine : packet assembler + command decoder + data router
//
//   S_COLLECT : pop bytes from RX FIFO into a 32b shift register (big-endian,
//               so after 4 bytes: [31:24]=CMD [23:16]=ADDR [15:0]=DATA).
//               A timeout with a partial packet throws the bytes away.
//   S_EXEC    : drive the write-enable / read strobe for one cycle.
//   S_CAPTURE : address still held; build the response from the read data that
//               was registered at the end of S_EXEC (rd_q).
//   S_RESP    : push the 4 response bytes into the TX FIFO (stalls if full).
// =============================================================================

module pem_prog_engine #(
    parameter bit IMEM_READBACK = 1'b0      // 0: CMD_IMEM_RD is NACKed
) (
    input  logic                    clk,
    input  logic                    rst_n,
    input  logic                    soft_rst,

    // byte stream in (from RX FIFO)
    input  logic [7:0]              rx_data,
    input  logic                    rx_valid,
    output logic                    rx_ready,

    // byte stream out (to TX FIFO)
    output logic [7:0]              tx_data,
    output logic                    tx_valid,
    input  logic                    tx_ready,

    // packet timeout interface
    output logic                    pkt_partial,    // 1..3 bytes held
    output logic                    byte_accepted,  // a byte was taken this cycle
    input  logic                    pkt_timeout,    // drop the partial packet

    // instruction memory
    output logic [pem_prog_pkg::IMEM_AW-1:0] imem_addr,
    output logic [pem_prog_pkg::IMEM_DW-1:0] imem_din,
    output logic                    imem_we,
    input  logic [pem_prog_pkg::IMEM_DW-1:0] imem_dout,

    // CSRs
    output logic [pem_prog_pkg::CSR_AW-1:0] csr_addr,
    output logic [pem_prog_pkg::CSR_DW-1:0] csr_din,
    output logic                    csr_we,
    output logic                    csr_re,
    input  logic [pem_prog_pkg::CSR_DW-1:0] csr_dout,

    output logic                    bad_cmd
);

    typedef enum logic [1:0] {
        S_COLLECT,
        S_EXEC,
        S_CAPTURE,
        S_RESP
    } state_e;

    localparam logic [1:0] LAST_BYTE = 2'(pem_prog_pkg::PKT_BYTES - 1);

    state_e         state;
    logic [1:0]     cnt;        // bytes received (COLLECT) / bytes sent (RESP)
    logic [31:0]    pkt_q;      // assembled packet
    logic [31:0]    rsp_q;      // response shift register (MSB byte goes first)
    logic [31:0]    rsp_next;
    logic [15:0]    rd_q;       // csr_dout registered every clock, see below

    // Packet fields: fed straight to the buses, no further processing
    logic [7:0]     f_cmd;
    logic [7:0]     f_addr;
    logic [15:0]    f_data;

    assign f_cmd  = pkt_q[31:24];
    assign f_addr = pkt_q[23:16];
    assign f_data = pkt_q[15:0];

    logic           csr_cmd;
    assign csr_cmd = (state == S_EXEC || state == S_CAPTURE) &&
                     (f_cmd == pem_prog_pkg::CMD_CSR_RD || f_cmd == pem_prog_pkg::CMD_CSR_WR);

    // ------------------------------------------------------------ Data router
    // The engine drops IMEM writes while a core bank (0x20-0x5F) is on the CSR
    // bus, so the bus parks at 0x00 (CAPABILITIES) unless this is a CSR command.
    assign csr_addr  = csr_cmd ? f_addr : 8'h00;    // full 8-bit CSR space
    assign csr_din   = f_data;
    assign imem_addr = f_addr[pem_prog_pkg::IMEM_AW-1:0];  // 32 instructions -> low 5 bits
    assign imem_din  = f_data;

    assign csr_we  = (state == S_EXEC) && (f_cmd == pem_prog_pkg::CMD_CSR_WR);
    assign csr_re  = (state == S_EXEC) && (f_cmd == pem_prog_pkg::CMD_CSR_RD);
    assign imem_we = (state == S_EXEC) && (f_cmd == pem_prog_pkg::CMD_IMEM_WR);

    // -------------------------------------------------------------- Decoder
    logic cmd_known;
    always_comb begin
        case (f_cmd)
            pem_prog_pkg::CMD_PING, pem_prog_pkg::CMD_CSR_RD, pem_prog_pkg::CMD_CSR_WR,
            pem_prog_pkg::CMD_IMEM_WR: cmd_known = 1'b1;
            pem_prog_pkg::CMD_IMEM_RD: cmd_known = IMEM_READBACK;
            default:                   cmd_known = 1'b0;
        endcase
    end

    assign bad_cmd = (state == S_EXEC) && !cmd_known;

    // CSR read data, registered. csr_dout is combinational on csr_addr through the
    // whole engine readback mux, and the address is on the bus from S_EXEC on. rd_q
    // at the end of S_EXEC holds the S_EXEC read, and S_CAPTURE builds the response
    // from it, so the readback mux ends at this flop instead of running on through
    // rsp_next into rsp_q (gds #96: setup -0.209 ns at the slow corner on that path).
    // Same response, same latency. No reset: rd_q is only used in S_CAPTURE.
    always_ff @(posedge clk) begin
        rd_q <= csr_dout;
    end

    // Response built in S_CAPTURE (address is still held, read data is in rd_q)
    always_comb begin
        rsp_next = {pem_prog_pkg::RSP_NACK, f_addr, 8'h00, f_cmd};
        if (cmd_known) begin
            case (f_cmd)
                pem_prog_pkg::CMD_PING:    rsp_next = {f_cmd, f_addr, pem_prog_pkg::PING_MAGIC};
                pem_prog_pkg::CMD_CSR_RD:  rsp_next = {f_cmd, f_addr, rd_q};
                pem_prog_pkg::CMD_CSR_WR:  rsp_next = {f_cmd, f_addr, f_data};
                pem_prog_pkg::CMD_IMEM_RD: rsp_next = {f_cmd, f_addr, imem_dout};
                pem_prog_pkg::CMD_IMEM_WR: rsp_next = {f_cmd, f_addr, f_data};
                default: ;
            endcase
        end
    end

    // ------------------------------------------------------ Stream handshakes
    assign rx_ready      = (state == S_COLLECT);
    assign byte_accepted = rx_valid && rx_ready;
    assign pkt_partial   = (state == S_COLLECT) && (cnt != 2'd0);

    assign tx_valid = (state == S_RESP);
    assign tx_data  = rsp_q[31:24];

    // ------------------------------------------------------------------ FSM
    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            state <= S_COLLECT;
            cnt   <= 2'd0;
            pkt_q <= 32'd0;
            rsp_q <= 32'd0;
        end
        else if (soft_rst) begin
            state <= S_COLLECT;
            cnt   <= 2'd0;
            pkt_q <= 32'd0;
            rsp_q <= 32'd0;
        end
        else begin
            case (state)
                S_COLLECT: begin
                    if (pkt_timeout) begin
                        // Partial packet went stale -> re-align on next byte
                        cnt <= 2'd0;
                    end
                    else if (byte_accepted) begin
                        pkt_q <= {pkt_q[23:0], rx_data};
                        cnt   <= cnt + 2'd1;
                        if (cnt == LAST_BYTE) begin
                            state <= S_EXEC;
                        end
                    end
                end

                S_EXEC: begin
                    state <= S_CAPTURE;
                end

                S_CAPTURE: begin
                    rsp_q <= rsp_next;
                    cnt   <= 2'd0;
                    state <= S_RESP;
                end

                S_RESP: begin
                    if (tx_ready) begin
                        rsp_q <= {rsp_q[23:0], 8'h00};
                        cnt   <= cnt + 2'd1;
                        if (cnt == LAST_BYTE) begin
                            state <= S_COLLECT;     // cnt wraps to 0
                        end
                    end
                end

                default: begin
                    state <= S_COLLECT;
                    cnt   <= 2'd0;
                end
            endcase
        end
    end

endmodule
