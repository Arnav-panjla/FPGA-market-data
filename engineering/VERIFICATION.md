# P01 verification

Decoded-event reference verification completed after P01-T003. Binary parsing and RTL remain unimplemented.

## Claim classes

Proposed, implemented, simulation verified, synthesis verified, post-route verified, hardware verified.

## Requirements

| ID | Requirement | Class | Evidence |
|---|---|---|---|
| P01-R1 | MAC-stream parser for Ethernet II, IPv4, UDP, MoldUDP64 | Proposed | — |
| P01-R2 | ITCH add, execute, cancel, delete, replace | Unit-tested | `engineering/results/P01-T003.json`: 17 scenarios, 39,962 assertions, 0 failures |
| P01-R3 | Independent C++ order book | Independently unit-tested | `engineering/results/P01-T002.json`: 9 scenarios, 20,108 assertions, 0 failures |
| P01-R4 | Single-instrument bounded book with parameterizable capacity | Proposed | — |
| P01-R5 | Price-level aggregation and best bid/ask | Independently unit-tested | `engineering/results/P01-T002.json` |
| P01-R6 | Sequence tracking, gap detection, malformed packets, overflow | Proposed | — |
| P01-R7 | Randomized end-to-end match against the reference | Proposed | — |
| P01-R8 | Latency, throughput, clock, and utilization from tool output | Proposed | — |

Implementer-written tests are not the only evidence for P01-R7.

Both C++ suites used GCC 16.2.1, C++20, warnings as errors, AddressSanitizer, UndefinedBehaviorSanitizer, and seed `20251215`. Aggregate storage is `uint64_t`; unbounded-scale overflow is a documented theoretical limit.
