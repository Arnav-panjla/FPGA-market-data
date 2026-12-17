# P01-S14 audit

No functional RTL defect was found. SHA-256 was not recomputed in the audit pass. The cited result JSON files still gate `md_book` `94b570bc…`, `md_rx_pipe` `47a14419…`, and `book_slot_ram` `04dcaed9…`. `P01-S13-SYNTH64.json` records a recomputed match for `book_slot_ram.sv`.

`BOOK_IMPL` and `PARSER_IMPL` default to 0. Values 1 and 2 select the scatter book and `book_slot_ram` at `ORDER_CAP` 16 and `WINDOW` 16. The parser value 1 selects the incremental checksum parser.

The path accepts untagged IPv4/UDP only. ITCH types in the decoder are A, F, E, C, X, D, and U. Sequence match is exact. A session change does not wipe resting orders. Two comments disagree with the RTL and do not change elaboration: `md_book.sv` says stale clears on reset, while `seq_track` sets stale on reset; `md_book_scatter.sv` says it instantiates `book_param` and the instance is `book_param_scatter`.

`P01-S12-V1B.json` is 6/6 committed-state PASS, seed 20260421. The latency figures are simulation cycles. Single-message medians, n=31: books 0 and 1 are 30/18/19 with event-to-response 1. Book 2 is 30/18/36 with event-to-response 18. Parser delta is 0. The event-to-commit field of 0 is the accepting handshake, not the end of the slot walk.

The 64-slot LUT comparison to 37,697 and 26,068 is the same fast xc7 flow, Yosys 0.71, `ORDER_CAP` 64, and `WINDOW` 16. The slot result is 12,944 LUT, 2,852 flip-flops, 125 carry, and 136 `RAM64X1S`. The 16- and 32-slot maps use 17 `RAM32M`. No block-RAM cells are in those top-module counts. These are not maps of the integrated `md_book` top and they are not timing. On the integrated single-message workload the slot book is slower, about 0.020 events per cycle versus 0.031.

A README may report the six-config simulation, those cycle medians, the seven ITCH types, the 16-by-16 top, and these standalone LUT counts. It must not claim hardware measurement, production readiness, timing closure, block RAM, a full ITCH feed, or a throughput win from the LUT drop.

`P01-S13-COMPARE.json` originally left the 64-slot slot map absent. That ranking was updated after `P01-S13-SYNTH64.json` existed.
