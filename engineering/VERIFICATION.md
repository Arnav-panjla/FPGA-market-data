# P01 verification

Decoded-event reference and ITCH decoder software verification completed through P01-T005. MoldUDP64, parser integration, and RTL remain unimplemented.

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
| P01-R9 | ITCH `A/F/E/C/X/D/U` decode at documented lengths | Independently unit-tested | `engineering/results/P01-T005.json`: 23 scenarios, 112 assertions, 0 failures; implementer smoke `P01-T004.json`: 89 checks, 0 failures |

Implementer-written tests are not the only evidence for P01-R7 or P01-R9 independent class.

Book suites used seed `20251215`. Decoder independent suite: GCC 16.2.1, C++20, warnings as errors, AddressSanitizer, UndefinedBehaviorSanitizer. P01-T005 review class: same-model-family; principal adversarial review not yet performed.

Aggregate storage is `uint64_t`; unbounded-scale overflow is a documented theoretical limit.