# P01 specification

Status: requirements only. No module has been designed in RTL or measured.

## Objective

Build a synthesizable FPGA market-data accelerator that receives Ethernet market data, decodes financial messages, maintains a hardware order book, and publishes best bid and ask updates with low deterministic latency.

## Roles

FPGA engineer, HFT hardware engineer, networking ASIC engineer.

## Stack

SystemVerilog, Vivado, Verilator, Cocotb, a C++ reference model, Python, Linux. Vivado availability is unknown. Do not assume a board or a proprietary market-data capture is present.

## Baseline scope

- External Ethernet MAC streaming interface. The MAC itself is out of scope.
- Parse Ethernet II, IPv4, and UDP.
- Parse MoldUDP64 framing.
- Decode NASDAQ TotalView-ITCH messages required for add, execute, cancel, delete, and replace.
- Document every unsupported ITCH message and market behavior instead of silently ignoring it.
- Maintain one instrument and a bounded price range.
- Store orders in BRAM or LUTRAM. Capacity is a parameter.
- Aggregate price levels and discover best bid and ask.
- Track packet sequence numbers and detect gaps.
- Define explicit behavior for a malformed packet and for capacity overflow.
- Handle pipeline hazards, including read-after-write if the pipeline can observe a stale order.
- Provide an independent C++ reference order book. The RTL is compared against it. The reference is not generated from the RTL.
- Randomized end-to-end tests.

Field layouts, opcodes, and the bounded price map are M0 research outputs. Do not invent them in implementation tasks. Cite the document actually read. If the ITCH or MoldUDP64 specification is not in the workspace, say so.

## After a correct baseline

Investigate only against the recorded baseline: hash-based order lookup, memory banking, hierarchical priority encoders, bitmap price discovery, read-after-write forwarding, parallel field extraction, and pipeline depth. Each item needs a comparison, not a rewrite for its own sake.

## Latency and cost metrics

Define the measurement points in M0. Report them only from a run.

- First input beat to output.
- Final required input beat to output.
- Minimum, average, and maximum latency.
- Initiation interval.
- Sustained message throughput.
- Achieved clock frequency.
- LUT, FF, and BRAM utilization.

A 64-bit interface at 156.25 MHz is the initial analytical stand-in for a 10 GbE-class stream. It is not a guaranteed achieved clock.

## Out of scope until a later decision

Multiple instruments, a full ITCH feed, a host software stack, and a claim of exchange-certification compliance.

## Claim rule

A compiling design is not a verified order book. Classes are listed in `engineering/VERIFICATION.md`.
