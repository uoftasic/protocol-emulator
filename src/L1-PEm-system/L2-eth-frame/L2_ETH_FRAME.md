# L2: Ethernet frame builder (experiment)

`pem_eth_frame` ([pem_eth_frame.sv](pem_eth_frame.sv)) builds Ethernet frames on the chip. The MCU
sends a 2-byte prefix and the payload. The block adds the byte count that the TX programs read
first, a stored 14-byte header, the zero padding to 60 bytes and the frame check sequence (FCS).
The RMII and RGMII TX programs in `firmware/common/pem_programs.c` are unchanged. They still read
"byte count minus 1, then the bytes". The block now produces those bytes.

It sits in `pem_system` on the stream from PEm Link to one core (link RX FIFO to engine
`i_tx_fifo_*`). CSR 0x6D, ETH_CFG, chooses the SM. While the block is off it acts as a plain wire.

```text
 MCU -> link FIFO:   P0 P1 payload ...                          (L bytes)
 block -> TX core:   N-1 (2 bytes)  [header, 14]  payload  [zeros]  FCS (4)
                     N = max(14*HDR + L, 60) + 4
```

## Why not in the instruction set

The RGMII programs use 29 of the 32 IMEM words. In the TX program, every path between two OUT
instructions to the pins takes exactly 10 cycles. CRC, padding and a header loop do not fit in 3
words, and extra instructions would break that timing. On the byte stream the work is the same
for RMII and RGMII, and the TX programs that were tested on the board stay as they are.

## Prefix

Two bytes, low byte first.

| Bits | Name | Meaning |
| ---- | ---- | ------- |
| [10:0] | L | Payload bytes, 0 to 2047 |
| [13:11] | | Reserved, write 0 |
| [14] | LOAD | The next 14 bytes become the stored header. No frame is sent, and L is ignored |
| [15] | HDR | The stored header goes in front of the payload |

- With HDR, the payload starts after the EtherType. For a standard frame, L can be up to 1500.
- Without HDR, the payload is the whole frame from the destination address on, so L can be up to
  1514. The block still adds padding and the FCS.
- The block does not check L against these limits. The MCU has to.
- The stored header has no reset value. Load it before the first frame with HDR. It is kept across
  an SM reset and while the block is off.

## Behavior

| State | Link FIFO | To the core |
| ----- | --------- | ----------- |
| P0, P1 | Takes the prefix | Nothing |
| LOAD | Takes 14 header bytes | Nothing |
| CNT0, CNT1 | Waits | N-1, low byte then high byte |
| HDR | Waits | Stored header, FCS updated |
| DATA | Passed through combinationally | Payload, FCS updated |
| TAIL | Waits | Zeros until 60 body bytes have been sent, then the 4 FCS bytes (complemented CRC, low byte first) |

- The CRC-32 is updated one byte per transfer: 8 steps of the reflected polynomial 0xEDB88320,
  unrolled. At 10 Mbit/s the next byte comes at least 20 clocks later.
- During DATA, `o_valid` follows `i_valid` and `o_ready` follows `i_ready` with no flop in
  between. The core takes payload bytes as fast as it did before.
- `i_clear` returns the block to P0. It is LINK_SM_RST of that SM, or the 1024-clock stretch of a
  soft reset. ETH_CFG[0] = 0 does the same. A reset of the SM therefore also resynchronizes the
  frame stream.

## ETH_CFG, CSR 0x6D

Held in `pem_system` (not in `pem_link_csr`). It was reserved in the Link CSR space before.

| Bits | Meaning |
| ---- | ------- |
| [0] | Builder on. An SM index at or above NUM_CORES leaves it off |
| [2:1] | SM whose link to core stream goes through the builder |

The reset value is 0. A soft reset does not change it, the same as the Link registers. A write to
0x6D is never rejected. The reserved Link addresses are now 0x6E and 0x6F.

## Area

Yosys 0.62, `synth -noabc` and IHP flops, measured with the method in the team notes:

| | Flops | Generic gates | Estimate after placement |
| - | ----- | ------------- | ------------------------ |
| `pem_eth_frame` | 184 (header 112, CRC 32) | about 1,140 | about 19,000 um² |
| Whole design with it | 2,696 | | about 340,000 um² of the 8x4 area (about 1,000,000 um²) |

The 14 header bytes are the largest part. A fixed source MAC, or a header in IMEM, would make it
smaller.

## Tests

- Block: [test/block-level-tests/L2-eth-frame](../../../test/block-level-tests/L2-eth-frame/).
  It compares the output against a Python model with zlib's CRC. The test covers L = 0, 1, 13,
  45 to 47, 59 to 61, 255, 256, 1500, 1514 and 2047, with and without HDR, a header reload between
  frames, and random stalls on both sides (up to 70 %). It also checks a clear in the middle of a
  frame, the wire mode, and that the header is kept.
- System: `firmware/cosim/run.sh` scenarios `rmii_tx_build`, `rgmii_tx_build`, `rgmii_duplex_build`
  and `rgmii_duplex_build_board`. These run the unchanged TX programs on the full chip and check
  every frame on the wire byte for byte, including the FCS and the TXD timing.

## Not done

- **Receive side.** The MCU still checks the FCS of received frames. A checker on the core to link
  stream could do it on the chip. It would add one status byte after each frame and find the end
  of a frame by a time-out.
- **IP and UDP.** The header could cover IPv4 and UDP (42 bytes). The chip would then fill in the
  lengths and the IP header checksum. That needs 3 times the header storage.
- **Other link partners.** On the boards the builder has run at 10 Mbit/s with one PC and one cable.
  See [the firmware README](../../../firmware/README.md).
