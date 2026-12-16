# FPGA market-data accelerator

Synthesizable path from an Ethernet MAC stream to a bounded hardware order book. `md_book` connects Ethernet/IPv4/UDP parsing, MoldUDP64 framing, ITCH decoding, sequence tracking, and a 16-slot by 16-price-bin book, then publishes best bid and ask.

The MAC, preamble, SFD, and FCS are outside this design. One instrument, one clock, and a bounded price window. This is not the unrestricted software order book, and it does not recover missing market data.

> [!IMPORTANT]
> Passing simulation is not synthesis, timing closure, or measured nanosecond latency. A 64-bit stream at 156.25 MHz is an analytical 10 GbE stand-in, not an achieved clock.

## Features

- Ethernet II, IPv4, and UDP parser with malformed-frame rejection
- MoldUDP64 datagram parser, including heartbeats and multi-message payloads
- ITCH decoder for add, add-with-MPID, execute, execute-with-price, cancel, delete, and replace
- Sequence tracker: expected sequence, duplicates, gaps, out-of-order datagrams, and session changes
- `book_current` falls when continuity is lost. Stale clears on reset or the exact missing expected sequence
- Book updates are suppressed while the book is stale
- C++ reference models for the order book, ITCH, and MoldUDP64

## Project structure

| Path | Description |
| --- | --- |
| `rtl/network/` | `eth_ipv4_udp_rx` |
| `rtl/itch/` | `moldudp64_rx`, `itch_rx`, `seq_track` |
| `rtl/orderbook/` | `book_core`, parameterized `book_param` |
| `rtl/top/` | `md_rx_pipe`, integrated `md_book` |
| `tb/` | Cocotb tests and per-block Makefiles |
| `reference/` | Independent C++ models |
| `engineering/` | Specification, state, and result JSON |

## Prerequisites

- Icarus Verilog
- Cocotb on `PATH`
- A C++20 compiler for `reference/`
- OSS CAD Suite in this workspace: `source ../.tools/oss-cad-suite/environment`

Vivado is not installed. No board is required.

## Getting started

From `reference/`:

```bash
make test
```

From `tb/`, with Cocotb available:

```bash
make -f Makefile.net verify-net
make -f Makefile.mold verify-mold
make -f Makefile.itch verify-itch
make -f Makefile.bookparam verify-bookparam
make -f Makefile.pipe verify-pipe
make -f Makefile.bookpipe verify-bookpipe
make -f Makefile.seq verify-seq
make -f Makefile.bookseq verify-bookseq
make -f Makefile.latency verify-latency
```

`verify-bookpipe` is the integrated book regression. `verify-bookseq` is the packet-to-book sequence suite. `verify-latency` reports simulation cycles only.

## Verification

| Block | Result | Evidence |
| --- | --- | --- |
| Ethernet / IPv4 / UDP | 22 tests | `engineering/results/P01-T009.json` |
| MoldUDP64 | 8/8 | `engineering/results/P01-T013.json` |
| ITCH | 6/6 | `engineering/results/P01-T015.json` |
| Parameterized book, 2×2 and 16×16 | 5/5 | `engineering/results/P01-T020.json` |
| Receive pipeline | 4/4 | `engineering/results/P01-T023.json` |
| Integrated book | 12/12, seed 20260421 | `engineering/results/P01-S07-V1.json` |
| Sequence tracker | 6/6 | `engineering/results/P01-S07-V1.json` |
| Packet-to-book sequence integration | 13/13 | `engineering/results/P01-S07-V1.json` |

Integrated `md_book.sv` SHA-256: `487f5b993022bec8e0f7c063d30214d1dada4ce87fdcb243a33f0b29df256f1b`.

`seq_track.sv` SHA-256: `529f1297148ed4d8bb593a032953b7ff9e8427e594c0451ed5e9fa2ead785e4f`.

One accepted message, no backpressure, simulation cycles only: first beat to ITCH 30, last beat to ITCH 18, last beat to book 19. Those three numbers are that schedule, not a universal pipeline latency. Full distributions are in `engineering/results/P01-S07-E1.json`.

## Current limits

- Book capacity is 16 orders and 16 price bins in the verified top
- A gap does not advance the expected sequence and does not reconstruct missing messages
- A session change does not wipe stored orders
- Checksum logic is still the combinational baseline. No parser optimization is in the verified top
- No LUT, flip-flop, timing, or power result belongs to this repository's own flow

Design rules and open work: `engineering/SPECIFICATION.md`, `engineering/STATE.md`.
