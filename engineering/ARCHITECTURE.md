# P01 architecture

Proposed boundaries only. Ports, widths, and pipeline stages are not designed.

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

One external interface is required: a streaming Ethernet MAC. Clock, reset, and ready/valid details belong to M0. No other project may instantiate these modules until a portfolio decision says so.

## Hazards

Any pipeline that updates and then reads an order in a later beat must define forwarding or a stall. That policy is an M0 output, not an implicit bypass.
