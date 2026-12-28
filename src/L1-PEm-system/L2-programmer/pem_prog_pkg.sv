// =============================================================================
// pem_prog_pkg.sv
// Protocol Emulator (PEm) - Programmer shared definitions
//
// UART DATAGRAM (host -> PEm), always exactly 4 bytes, sent in this order:
//
//      byte 0     byte 1     byte 2       byte 3
//    +--------+  +--------+  +----------+  +----------+
//    |  CMD   |  |  ADDR  |  | DATA[15:8]| | DATA[7:0] |
//    +--------+  +--------+  +----------+  +----------+
//
//    DATA is BIG-ENDIAN (MSB first) so a hex dump reads naturally:
//        C1 05 12 34   ->  write 16'h1234 to CSR 8'h05
//
//    For commands that carry no data (reads, PING) bytes 2-3 are still sent
//    (value ignored) so every packet is the same length and alignment is trivial.
//
// RESPONSE (PEm -> host), always exactly 4 bytes, same layout:
//
//    STATUS, ADDR (echo), DATA[15:8], DATA[7:0]
//
//    STATUS = the command byte echoed back on success, RSP_NACK on unknown cmd.
//
//    CMD          | Hex  | Action                          | Response data
//    -------------+------+---------------------------------+------------------
//    CMD_PING     | 0xA5 | none                            | PING_MAGIC ("PE")
//    CMD_CSR_RD   | 0xC0 | read  CSR[ADDR]  (8-bit addr)   | CSR[ADDR]
//    CMD_CSR_WR   | 0xC1 | write CSR[ADDR] <= DATA         | DATA (echo)
//    CMD_IMEM_RD  | 0x10 | read  IMEM[ADDR[4:0]]  (*)      | IMEM[ADDR[4:0]]
//    CMD_IMEM_WR  | 0x11 | write IMEM[ADDR[4:0]] <= DATA   | DATA (echo)
//    (anything)   |      | none                            | STATUS=0xEE,
//                 |      |                                 | DATA={8'h00, CMD}
//
//    (*) NACKed unless pem_programmer has IMEM_READBACK = 1.
//
//    Mnemonic: high nibble = target (C = CSR, 1 ~ "I" = IMEM), bit 0 = write.
//    0x00 / 0xFF are deliberately NOT commands (line break / idle-line junk
//    gets NACKed instead of doing something).
//
// Resetting / halting the PEm is done by writing the relevant CSRs.
//
// Use these names as pem_prog_pkg::NAME. The Yosys in the gds flow (0.62) does not
// parse "import". This file must come before its users in every source list.
// =============================================================================

package pem_prog_pkg;
    /* verilator lint_off UNUSEDPARAM */  // not every module uses every constant

    // Packet geometry
    localparam int PKT_BYTES  = 4;

    // CSR bus (global CSR address space is the full 8 bits)
    localparam int CSR_AW     = 8;
    localparam int CSR_DW     = 16;

    // Instruction memory (32 x 16b -> only 5 address bits are used)
    localparam int IMEM_AW    = 5;
    localparam int IMEM_DW    = 16;
    localparam int IMEM_DEPTH = 32;

    // Command encoding (byte 0 of every host packet)
    typedef enum logic [7:0] {
        CMD_IMEM_RD = 8'h10,
        CMD_IMEM_WR = 8'h11,
        CMD_PING    = 8'hA5,
        CMD_CSR_RD  = 8'hC0,
        CMD_CSR_WR  = 8'hC1
    } prog_cmd_e;

    // Response constants
    localparam logic [7:0]  RSP_NACK   = 8'hEE;
    localparam logic [15:0] PING_MAGIC = 16'h5045;   // ASCII "PE"
    /* verilator lint_on UNUSEDPARAM */

endpackage
