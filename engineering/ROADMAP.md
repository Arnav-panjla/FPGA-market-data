# P01 roadmap

M0 and decoded-event M1 completed 2026-12-15. Binary parsing remains M2/M3.

| ID | Gate | Acceptance |
|---|---|---|
| M0 | Specification and architecture — complete | `PROTOCOL_REFERENCE.md` plus `ARCHITECTURE.md` record data flow, stream contract, supported/unsupported messages, malformed/gap/overflow behavior, hazards, and latency points. |
| M1 | Decoded-event software reference — complete | C++ model covers `A/F/E/C/X/D/U`, aggregation, best quotes, invalid references, duplicates, excessive reductions, and fixed-price semantics. Binary malformed/gap handling remains M2/M3. |
| M2 | Network parser | Simulated Ethernet II, IPv4, UDP, and MoldUDP64 parser accepts valid frames and applies the documented malformed behavior. |
| M3 | ITCH decoder | Supported messages produce the same events as the reference. Unsupported messages follow the M0 policy. |
| M4 | Hardware order book | Single-instrument bounded book matches reference best bid and ask, including capacity overflow. |
| M5 | End-to-end verification | Randomized tests match the reference. Seed and command saved. |
| M6 | Latency optimization | Each change is compared with the M5 baseline on the defined latency metrics. |
| M7 | Synthesis and timing | Report archived with tool version, part or family actually used, constraints, clock, and utilization. |
| M8 | Final documentation | Architecture, decisions, limitations, reproducible commands, CV bullets, a two-minute explanation, at least 25 interview questions with answers, a learning guide, a walkthrough, and exercises. Every number traces to evidence. |

Directories: `rtl/network`, `rtl/itch`, `rtl/orderbook`, `rtl/memory`, `tb`, `reference`, `scripts`, `constraints`, `benchmarks`, `reports`.
