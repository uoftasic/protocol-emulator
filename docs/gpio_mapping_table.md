# GPIO Mapping Table

Module: `gpio_mapping_table`

RTL: `src/L1-PEm-system/L2-PEm-engine/L3-GPIO-mapping-table/gpio_mapping_table.sv`

The table connects each physical slot to at most one core/VIO endpoint.
Enabled `(core_id,vio)` endpoints are unique across all physical pad types.
Mapping writes validate a candidate before replacing the active connection.

## Parameters and ports

NUM_CORES defaults to four and accepts 1-256. NUM_PHY defaults to 18 and
accepts 1-20. PHY_TYPES contains a fixed two-bit type per physical slot,
with slot p in `[2*p +: 2]`: 0 absent, 1 input-only, 2 output-only,
3 bidirectional. The default type vector is zero; the wrapper supplies the
actual allocation. Invalid counts produce a parameter-range diagnostic.

All public ports are flat. Core c/VIO v occupies bit `8*c+v` of virtual
buses; physical slot p occupies bit p of physical buses.

| Ports | Contract |
| --- | --- |
| `clk`, `rst` | Common clock and active-high synchronous full reset. |
| `i_csr_addr`, `i_csr_din`, `i_csr_wren` | Five-bit global-bank offset, 16-bit write data, one request per asserted rising edge. |
| `o_csr_dout`, `o_csr_error` | Combinational read data; registered immediate-rejection or final-duplicate error indication. |
| `i_map_write_allowed` | Permission already established by the controller: all cores safely halted, no pending STEP, starts inhibited. |
| `o_mapping_hold` | Core interlock covering valid mapping acceptance and the complete validation interval. |
| `i_phy_in` | Raw physical pad samples, including bidirectional pads while driven. |
| `o_phy_out`, `o_phy_outen` | Routed physical data and drive controls. |
| `i_virt_out`, `i_virt_outen` | Retained core output levels and directions. |
| `o_virt_in` | Routed synchronized input levels; unmapped lanes are zero. |

The controller establishes permission independently of the current hold output.
It combines hold with other halt/freeze sources and fans the result to every
core's existing halt input. Core halt/STEP eligibility comes from architectural
CSR readback; there are no added core status wires.

## Mapping registers and lookup

Each present slot owns `CORE_ID_W+4` register bits: the core/VIO key and enable.
Absent slots contribute constant-zero entries. Each register bank has a fixed
slot address; reset clears it, disable clears only enable, and successful
validation updates key/enable together.

CSR readback and the serial scanner select from a packed combinational bus.
Its per-slot stride is the next power of two at least as large as the entry;
spare bits are zero wiring and do not add storage or alter CSR encoding.
The scanner selects one entry before the shared key comparison.

## Physical input sampling and routing

Every input-capable physical pad has exactly two sampling flops on the common
clock, before mapping selection:

```text
raw pad -> first flop -> second flop -> active mapping -> (pem_engine: virt_in_q) -> core VIO
```

The first flop feeds only the second; routing uses only the second. Both sample
continuously during halt, mapping BUSY, disabled/unmapped periods, and
bidirectional output drive. Full rst clears both; mapping/PIN_DIR changes,
core soft reset, and divider enable do not gate or reset sampling.

A pad value captured by the first flop at edge n reaches routed VIO after
n+1 settles. A same-clock core can sample that VIO at n+2 when its execution
enable permits it.

In `pem_engine` the routed VIO (`o_virt_in`) is registered once more
(`virt_in_q`) before the core array, to keep the mapping and routing logic out
of the core's timing paths. So inside the engine a pad value captured at edge
n is in `virt_in_q` after n+2 and a same-clock core can sample it at n+3. A
mapping change also reaches the cores one clock after it commits; all cores are
held or safe-idle across a mapping write, so no core observes the extra clock.
The GMT block itself and its block tests keep the two-flop timing above. Mapping commit uses the current second-stage sample. This
is level sampling, without pulse stretching or a coherent bus handshake.

| Pad type | Input to core | Physical output data / enable |
| --- | --- | --- |
| Absent | Zero. | Zero / zero. |
| Input-only | Synchronized pad sample while mapped. | Zero / zero. |
| Output-only | Zero. | Selected output level while mapped, otherwise zero / constant one. |
| Bidirectional | Synchronized pad sample while mapped, including while driven. | Selected output level when mapped and direction=1, otherwise zero / mapping-enable AND direction. |

Output-only pads ignore PIN_DIR and always drive, including zero when
disabled. Bidirectional pads release when disabled or direction=0; their input
path samples the actual pad, without substituting the output latch. Pad cells
and the physical bidirectional connection belong to the wrapper.

Each mapped input contributes its synchronized sample at the selected virtual
bit, and the contributions are ORed. Unique enabled keys ensure contributions
occupy different lanes. Output routing selects the retained core level and
direction directly, with no additional registered phase.

## CSR map

All values are 16 bits. Reads have no side effects and remain available during
validation. Unsupported reads and absent/out-of-width slot reads return zero.

| Address | Register | Access |
| --- | --- | --- |
| 0x07 | GMT_STATUS | BUSY [0], sticky errors [4:1]; errors are W1C. |
| 0x08+p | PHY_MAP[p] | Physical slot p; addresses cover p=0-19. |
| 0x1C | PHY_TYPES_0 | Read-only types for slots 0-7. |
| 0x1D | PHY_TYPES_1 | Read-only types for slots 8-15. |
| 0x1E | PHY_TYPES_2 | Read-only types for slots 16-19; upper byte zero. |

PHY_MAP uses `CORE_ID_W=max(1,ceil(log2(NUM_CORES)))`:

```text
VIO:     bits [2:0]
CORE_ID: bits [CORE_ID_W+2:3]
ENABLE:  bit  CORE_ID_W+3
value = (1 << (CORE_ID_W+3)) | (core_id << 3) | vio
```

Reserved map bits are ignored on write and zero on read. Four-core ENABLE is
bit 5; eight-core ENABLE is bit 6; 256-core ENABLE is bit 11. IDs are compared
in full, so cores 0 and 4 select distinct endpoints. Relative synchronization
flag addressing is a separate core instruction rule.

GMT_STATUS bits:

| Bit | Name | Meaning |
| --- | --- | --- |
| 0 | BUSY | Live enabled-candidate validation; read-only. |
| 1 | DUPLICATE | Candidate endpoint is enabled in another physical slot. |
| 2 | INVALID_SELECTION | Absent/out-of-width slot, invalid enabled core ID, or read-only/unsupported write. |
| 3 | WRITE_WHILE_RUNNING | Mapping permission was not established. |
| 4 | WRITE_WHILE_BUSY | Another mapping scan was active. |

Only bits 1-4 clear on write-one; BUSY/reserved writes are ignored. New error
events win simultaneous clears. Read-only and unsupported writes reject
independently of mapping permission/BUSY and do not disturb a scan.

## Mapping requests and timing

Checks use pre-edge state, in this order: BUSY, permission, present physical
slot, disabled request, valid enabled core ID. Only the first failing mapping
check sets its error. A disabled request clears enable immediately, ignores
candidate selector fields, and retains the stored key. Disabled keys do not
reserve endpoints.

An enabled request accepted at edge A captures a pending target/key. The full
old active entry remains in readback and routing. One comparator scans slot 0
at A+1 through slot NUM_PHY-1 at A+NUM_PHY, without early termination. It
ignores the target and disabled entries and includes the last slot's result.

On the final scan edge, success commits key/enable together; a duplicate
preserves every active entry and sets DUPLICATE. There is no extra commit
state. A second mapping write on that final edge still sees BUSY and rejects.
Permission changes after acceptance do not abort the original scan.

Hold is `!rst && (BUSY || accept_map_write)`, including accepted disables.
Queued STEP/run requests remain blocked through acceptance and the final scan
edge; release permits work on a later eligible core edge. Other freeze sources
remain independent. Errors are registered for each rejection/final duplicate;
consecutive events may keep the error output high across consecutive cycles.

Full reset clears maps, pending state, input stages, and errors; it suppresses
same-edge writes/commit/errors. Core soft reset preserves the table and scanning.
Fixed output-only enable bits remain one after reset; output data is zero.

## Programmer sequence

```text
Establish all cores halted with no pending STEP; keep starts inhibited.
Wait for GMT_STATUS.BUSY=0.
Write GMT_STATUS=0x001E to clear recorded old errors.
Write PHY_MAP[p] with the desired enabled endpoint.
After acknowledged acceptance, wait for BUSY=0.
Check status and active mapping readback for final success.
```

To move an endpoint, disable its old physical slot before enabling the new
one. An acceptance acknowledgment alone does not establish success: duplicate
rejection occurs on the final scan edge.

