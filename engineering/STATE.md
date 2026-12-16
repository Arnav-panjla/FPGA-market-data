# P01 state

Updated 2026-12-16 after Wave 6 (P01-T024–T029).

| | |
|---|---|
| Status | **`md_book`** top integrates `md_rx_pipe` → MoldUDP64/ITCH → **`book_param` 16×16**; independent cocotb **12/12**. **`seq_track`** implemented and verified **standalone** — **not connected to `md_book`**. Cycle latency matrix recorded (P01-T028). Ethernet/parser RTL **unchanged** (P01-T029 research notes only). |
| Milestone | M1 extended — end-to-end book top sim-verified at 16×16; sequence tracking module exists but off the main path |
| Last verified baseline | Wave 5 parser/pipe/book unit tests; **Wave 6:** P01-T024 **`md_book`**, P01-T025 verifier, P01-T026/T027 **`seq_track`**, P01-T028 latency |
| Active assignments | None |
| Outstanding bugs | Rejected-packet drain capped at 300 cycles (prior). **`seq_track` not wired.** Combinational checksum + replay stall behavior unchanged per P01-T018/T029. |
| Blockers | Vivado absent. No synthesis/timing claims. |
| Verified metrics | **Software (P01-T011):** order book 17 / 39,962; ITCH 23 / 112; MoldUDP64 7 / 48 — 0 failures. **RTL (prior waves):** MoldUDP64 **8/8** (`63a08b65…`); ITCH **6/6** (`31ecc266…`); RX pipe **4/4** (`55a46433…`). **Wave 6:** **`md_book.sv`** hash **`65c8342eaef2099cc39a1c7ce456f9e9ae29273549c3743bd422dd0ff9d2f5a7`** (`65c8342e…`); **P01-T025** **12/12**, seed **20260421** (pipe→book_param 16×16). **`seq_track.sv`** hash **`529f1297148ed4d8bb593a032953b7ff9e8427e594c0451ed5e9fa2ead785e4f`** (`529f1297…`); **P01-T027** **6/6**, seed **20260421**. **P01-T028 (cycles only):** one-message no-backpressure — first beat→ITCH **30**, last beat→ITCH **18**, last beat→book **19**; two-packet scenarios may show **negative** last-beat→ITCH/book (last beat on packet 2). **P01-T029:** per-beat checksum vs two-buffer replay options documented — **no RTL**. **Not claimed:** synthesis, timing, hardware latency in nanoseconds. |

## Next action

Integrate `seq_track` on the path into or alongside `md_book`. Principal review of T029 options before changing `eth_ipv4_udp_rx` or book commit timing.

## Links

- Spec: `engineering/SPECIFICATION.md`
- Roadmap: `engineering/ROADMAP.md`
- Architecture: `engineering/ARCHITECTURE.md`
- Decisions: `engineering/DECISIONS.md`
- Verification: `engineering/VERIFICATION.md`
- Experiments: `engineering/EXPERIMENT_INDEX.md`