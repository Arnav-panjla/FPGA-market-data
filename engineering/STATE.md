# P01 state

Updated 2026-12-17 after Session 13 final consolidation (**P01-S13-SYNTH64**, **P01-S13-COMPARE**; integration **P01-S12-V1B**, **LAT**).

| | |
|---|---|
| Status | **`md_book`** **`94b570bc4a44814c695fcd92b1b6b05fb108cd465f9cecdc9e6783bad18183a4`**. **`md_rx_pipe`** **`47a144195b2ea3974b1e7eaff2897fe566520beb69124db86aa69735c2a7384c`**. Defaults: **`BOOK_IMPL` 0** → **`book_param`**; **`PARSER_IMPL` 0** → **`eth_ipv4_udp_rx`**. **`BOOK_IMPL` 2** and **`PARSER_IMPL` 1** selectable in integrated tops (**P01-S12-V1B** **6/6**). **`seq_track`** — **P01-S09-E1**. Ping-pong **not started**. |
| Milestone | M1 extended — slot-memory Yosys **16/32/64** |
| Last verified baseline | **P01-S09-E1**; **P01-S12-V1B**; **P01-S12-LAT**; **P01-S12-SYNTH16-RUN**, **SYNTH32-RUN**; **P01-S13-SYNTH64**; **P01-S13-COMPARE** |
| Active assignments | None |
| Outstanding bugs | Rejected-packet drain capped at 300 cycles (prior). No missing-message recovery. **P01-S12-V1** **FAIL** retained. **No new mandatory correctness open** S13. |
| Blockers | Vivado absent. **P01-S12-SYNTH16.json** is **`gate_blocked`** only — use **SYNTH16-RUN** for 16-slot metrics. |
| Verified metrics | **`book_slot_ram.sv`** **`04dcaed9c0b2237f8ca30aa16a50dd8386b577dc3485d250be81f4481c36b74d`**. **P01-S12-V1B:** **6/6** PASS. **P01-S12-LAT:** single-message medians **n=31** — baseline **30/18/19**, event-to-response **1**; **`BOOK_IMPL` 2** **30/18/36**, event-to-response **18**; parser delta **0**. **Slot synth:** **12430** LUT / **17** RAM32M (16); **12617** LUT / **17** RAM32M (32); **12944** LUT / **2852** FF / **125** CARRY4 / **136** RAM64X1S (64, **P01-S13-SYNTH64**). Standalone module map — **not** throughput claim. **Not claimed:** ns timing on integrated top, default change away from **0**, ping-pong. |

## Next action

Selectable book and parser remain in tops; defaults stay **0** (principal decision to change). Optional: integrated-top synth — not required for S13 closure.

## Links

- Spec: `engineering/SPECIFICATION.md`
- Roadmap: `engineering/ROADMAP.md`
- Architecture: `engineering/ARCHITECTURE.md`
- Decisions: `engineering/DECISIONS.md`
- Verification: `engineering/VERIFICATION.md`
- Experiments: `engineering/EXPERIMENT_INDEX.md`