# FPGA market-data accelerator

## Overview

Synthesizable SystemVerilog that accepts a 64-bit Ethernet MAC-style byte stream, parses exchange-style framing, decodes ITCH order events, and maintains a bounded hardware order book with best bid and ask outputs. The integrated top is `md_book`. Preamble, SFD, FCS, and the MAC itself are out of scope. Verification compares RTL against independent C++ reference models under Cocotb.

## Engineering problem

Market-data feeds arrive as high-rate UDP payloads with strict sequencing semantics. A useful hardware path must validate headers, unpack MoldUDP64 batches, decode order messages, detect sequence gaps, and update a capacity-limited book without software in the hot path. This project implements that pipeline for one instrument and a fixed 16-order by 16-price-bin window, with explicit stale behavior when continuity is lost.

## Architecture

```mermaid
flowchart LR
  MAC["MAC byte stream\n(64-bit AXI)"]
  PARSER["eth_ipv4_udp_rx\nor csum_inc variant"]
  MOLD["moldudp64_rx"]
  ITCH["itch_rx"]
  SEQ["seq_track"]
  BOOK["book_param /\nbook_param_scatter /\nbook_slot_ram"]
  RSP["Book response\nbest bid / ask,\nrsp_status"]

  MAC --> PARSER --> MOLD --> ITCH --> SEQ --> BOOK --> RSP
```

`md_rx_pipe` wraps the parser through ITCH and sequence tracking. `md_book` selects the book implementation and gates commands when the book is stale.

**Build-time selects:** `PARSER_IMPL` (default `0`) chooses the baseline combinational IPv4/UDP checksum parser; `1` selects `eth_ipv4_udp_rx_csum_inc` (incremental checksum). `BOOK_IMPL` (default `0`) chooses `book_param` (dense parameterized storage); `1` chooses `book_param_scatter` (scattered placement); `2` chooses `book_slot_ram` (slot memory with a multi-cycle walk). All three books use `ORDER_CAP = 16` and `WINDOW = 16` at the integrated top.

## Main features

- Ethernet II, IPv4, and UDP receive parsing with malformed-frame rejection
- MoldUDP64 datagram handling, including heartbeats and multi-message payloads
- ITCH decode for add, add-with-MPID, execute, execute-with-price, cancel, delete, and replace
- Sequence tracker: expected sequence, duplicates, gaps, out-of-order datagrams, session metadata
- `book_current` deasserts on continuity loss; updates suppressed while stale
- Independent C++ models for order book, ITCH decode, and MoldUDP64 framing

## Implementation

| Layer | Modules |
| --- | --- |
| Top | `rtl/top/md_book.sv`, `rtl/top/md_rx_pipe.sv` |
| Network | `rtl/network/eth_ipv4_udp_rx.sv`, `rtl/network/eth_ipv4_udp_rx_csum_inc.sv` |
| Feed | `rtl/itch/moldudp64_rx.sv`, `rtl/itch/itch_rx.sv`, `rtl/itch/seq_track.sv` |
| Order book | `rtl/orderbook/book_param.sv`, `rtl/orderbook/book_param_scatter.sv`, `rtl/orderbook/book_slot_ram.sv` |

Randomized integration oracles live in `tb/test_md_book_configs.py` and `tb/test_md_latency_s12.py`. Committed-state checks compare best bid/ask, `rsp_status`, overflow stickiness, and stale suppression against `reference/`.

## Variants

| `PARSER_IMPL` | Parser |
| --- | --- |
| 0 (default) | `eth_ipv4_udp_rx` |
| 1 | `eth_ipv4_udp_rx_csum_inc` |

| `BOOK_IMPL` | Book |
| --- | --- |
| 0 (default) | `book_param` |
| 1 | `book_param_scatter` |
| 2 | `book_slot_ram` (multi-cycle commit) |

Six `PARSER_IMPL` × `BOOK_IMPL` combinations were exercised in integration simulation (`engineering/results/P01-S12-V1B.json`).

## Verification

| Scope | Result | Evidence |
| --- | --- | --- |
| Ethernet / IPv4 / UDP | 19/19 | `engineering/results/P01-T009.json` |
| MoldUDP64 | 8/8 | `engineering/results/P01-T015.json` |
| ITCH | 6/6 | `engineering/results/P01-T017.json` |
| Parameterized book (2×2 and 16×16) | 10/10 | `engineering/results/P01-T021.json` |
| `md_rx_pipe` | 4/4 | `engineering/results/P01-T023.json` |
| Integrated `md_book` (legacy suite) | 12/12 | `engineering/results/P01-S07-V1.json` |
| Packet-to-book integration | 13/13 | `engineering/results/P01-S07-V1.json` |
| `seq_track` | 6/6 | `engineering/results/P01-S07-V1.json` |
| Six build variants, committed state | 6/6 PASS, seed 20260421 | `engineering/results/P01-S12-V1B.json` |

Block tests use Icarus Verilog and Cocotb. Integration variants hash-gate `md_book.sv` and `md_rx_pipe.sv` before simulation.

## Quantitative results

**Simulation latency (cycles, not nanoseconds or silicon):** from `engineering/results/P01-S12-LAT.json`, seed 20260421, 31 trials, single-message packet, no backpressure, default variants (`PARSER_IMPL=0`, `BOOK_IMPL=0` or `1`):

| Metric | Median cycles |
| --- | ---: |
| First MAC beat → decoded ITCH event | 30 |
| Last MAC beat → decoded ITCH event | 18 |
| Last MAC beat → book response | 19 |
| ITCH event → book response | 1 |

With `BOOK_IMPL=2` (`book_slot_ram`), the same workload gives median 36 cycles last-beat → book response and 18 cycles event → book response (multi-cycle book walk). `PARSER_IMPL=1` shows zero median cycle delta versus `0` on recorded workloads (`engineering/results/P01-S12-LAT.json`).

**Order-book-only Yosys mapping (Xilinx `xc7`, `abc9_builtin_fast`, not `md_book` integrated top):** `book_slot_ram` distributed memory (`engineering/results/P01-S12-SYNTH16-RUN.json`, `P01-S12-SYNTH32-RUN.json`, `P01-S13-SYNTH64.json`):

| Slots (`ORDER_CAP`) | LUT | Distributed RAM primitives |
| --- | ---: | --- |
| 16 | 12430 | 17 × RAM32M |
| 32 | 12617 | 17 × RAM32M |
| 64 | 12944 | 136 × RAM64X1S |

At 16 orders and 16 price bins, reconciled fast-map LUT estimates for `book_param` and `book_param_scatter` are 17200 and 13341 respectively (`engineering/results/P01-S13-COMPARE.json`, sourced from project P03 book profiling). Slot memory lowers isolated LUT count but is multi-cycle, so that LUT advantage is not a throughput win on integrated single-message latency.

> [!NOTE]
> `sustained_events_per_cycle` and `accepted_bytes_per_cycle` in latency JSON are simulation-derived workload metrics, not measured hardware throughput.

## Repository layout

| Path | Role |
| --- | --- |
| `rtl/network/` | IPv4/UDP parsers |
| `rtl/itch/` | MoldUDP64, ITCH, sequence tracking |
| `rtl/orderbook/` | Book implementations |
| `rtl/top/` | `md_book`, `md_rx_pipe` |
| `tb/` | Cocotb tests and Makefiles |
| `reference/` | C++ behavioral models |
| `engineering/` | Specification, verification notes, result JSON |

## Toolchain

- Icarus Verilog (`iverilog` / `vvp`)
- Cocotb (Python testbench)
- C++20 compiler for `reference/`
- Optional: OSS CAD Suite (Yosys) for order-book synthesis experiments — `source ../.tools/oss-cad-suite/environment` from this directory

Vivado and lab hardware are not required to run the documented simulations.

## Reproduction

From the project root (`01-fpga-market-data/`), with Cocotb available (portfolio virtualenv at `../.venv` if present):

```bash
cd reference && make test
```

```bash
cd tb
PATH="../../.venv/bin:$PATH" make -f Makefile.net verify-net
PATH="../../.venv/bin:$PATH" make -f Makefile.mold verify-mold
PATH="../../.venv/bin:$PATH" make -f Makefile.itch verify-itch
PATH="../../.venv/bin:$PATH" make -f Makefile.bookparam verify-bookparam
PATH="../../.venv/bin:$PATH" make -f Makefile.pipe verify-pipe
PATH="../../.venv/bin:$PATH" make -f Makefile.bookpipe verify-bookpipe
PATH="../../.venv/bin:$PATH" make -f Makefile.seq verify-seq
PATH="../../.venv/bin:$PATH" make -f Makefile.bookseq verify-bookseq
```

Six integration variants (committed-state oracles, seed 20260421):

```bash
cd tb
PATH="../../.venv/bin:$PATH" make -f Makefile.configs verify-configs-all RANDOM_SEED=20260421
PATH="../../.venv/bin:$PATH" make -f Makefile.configs sim PARSER_IMPL=1 BOOK_IMPL=1 RANDOM_SEED=20260421 \
  SIM_BUILD=sim_build/md_book_cfg_p1_b1
PATH="../../.venv/bin:$PATH" make -f Makefile.configs sim PARSER_IMPL=1 BOOK_IMPL=2 RANDOM_SEED=20260421 \
  SIM_BUILD=sim_build/md_book_cfg_p1_b2
```

Latency matrix (six configs, merges to `engineering/results/P01-S12-LAT.json`):

```bash
cd tb
PATH="../../.venv/bin:$PATH" make -f Makefile.latency_s12 verify-latency-s12 RANDOM_SEED=20260421
```

## Known limitations

> [!IMPORTANT]
> Passing Cocotb simulation does not imply synthesis signoff, timing closure, or nanosecond latency on silicon. A 64-bit interface at 156.25 MHz is an analytical stand-in for a 10 GbE-class stream, not a reported achieved clock.

> [!WARNING]
> Book capacity at the verified top is 16 resting orders and 16 price bins. Sequence gaps mark the book stale; missing messages are not reconstructed. Session changes do not automatically clear stored orders.

> [!WARNING]
> Reported LUT and RAM counts are Yosys mappings of standalone `book_slot_ram` (or reconciled P03 maps for param/scatter), not the full `md_book` netlist. Incremental checksum (`PARSER_IMPL=1`) did not reduce simulation cycle latency on recorded workloads.

## References and attribution

- NASDAQ TotalView-ITCH specification (message layouts and semantics); a copy may live in the portfolio at `../management/vendor-specs/ITCH.pdf`.
- MoldUDP64 protocol semantics as used by NASDAQ multicast feeds (see exchange MoldUDP64 documentation).
- C++ reference in `reference/` is authored for this project and is not generated from RTL.
- Verification evidence JSON under `engineering/results/` records commands, seeds, and hashes used for each claim class.