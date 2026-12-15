# P01 architecture

M0 baseline. Detailed pipeline stages remain open.

## Data flow

MAC stream in. Parse Ethernet II, then IPv4, then UDP, then MoldUDP64. Decode supported ITCH messages. Update one instrument's order book. Emit best bid and ask.

The C++ reference book consumes the same decoded events through a test harness. It is not on the FPGA data path.

## Modules

| Path | Responsibility |
|---|---|
| `rtl/network/` | Ethernet II, IPv4, UDP, MoldUDP64. Sequence and gap detection. Malformed-packet behavior. |
| `rtl/itch/` | Supported ITCH decode. Unsupported-message policy from M0. |
| `rtl/orderbook/` | Add, execute, cancel, delete, replace. Price-level aggregation. Best bid and ask. Overflow behavior. |
| `rtl/memory/` | Parameterizable BRAM or LUTRAM order storage. |
| `reference/` | Independent C++ order book. |
| `tb/` | Cocotb or Verilator tests, including randomized end-to-end cases. |

## Interfaces

Normalize the external MAC stream to 64-bit `data`, 8-bit byte-valid `keep`, `valid`, `ready`, end-of-frame `last`, and frame-error input. One clock and synchronous processing baseline. The MAC itself is outside P01.

MoldUDP64 is accepted only after the complete UDP payload is structurally valid. Payload shorter than 20 bytes, truncated message blocks, trailing bytes inconsistent with message count, or frame error drops the datagram and raises a malformed counter. Session mismatch raises a session error. Sequence mismatch raises a gap event and does not apply later ITCH messages until recovery policy supplies the expected sequence.

Supported ITCH book events are `A`, `F`, `E`, `C`, `X`, `D`, and `U`, with lengths and fields from `engineering/PROTOCOL_REFERENCE.md`. Other messages are length-checked and skipped without book mutation. System Event end-of-messages prevents new adds; delete remains permitted as documented. Broken Trade and trade statistics are outside the display-book baseline.

Hardware capacity overflow rejects the event atomically, leaves the book unchanged, and sets sticky status. The C++ reference model is unbounded except for host memory; bounded-capacity comparison belongs to M4.

## Hazards

Baseline policy stalls a dependent order-reference event until the prior update commits. Read-after-write forwarding is an M6 experiment after correctness. Independent references may proceed only when memory banking proves no collision.

## Latency points

- First-beat latency: first accepted Ethernet beat through accepted best-quote output.
- Final-required-beat latency: acceptance of the last byte needed for the decoded event through accepted output.
- Initiation interval: accepted supported ITCH event starts.

Minimum, average, maximum, throughput, clock, and utilization require actual simulation or synthesis evidence.
