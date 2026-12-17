# P01-S13-COMPARE — Order-book implementation evidence reconciliation

Documentation-only rollup. No RTL edits, no new Yosys runs, no simulation re-run. Numbers are copied from cited JSON artifacts only.

Gated integration tops: `md_book` `94b570bc4a44814c695fcd92b1b6b05fb108cd465f9cecdc9e6783bad18183a4`, `md_rx_pipe` `47a144195b2ea3974b1e7eaff2897fe566520beb69124db86aa69735c2a7384c`.

## Integrated path (correctness + single-message latency)

**P01-S12-V1B** exercised six `PARSER_IMPL` × `BOOK_IMPL` pairs at seed `20260421`. All six passed committed-state oracle checks (rsp_status, overflow, best bid/ask, seq-gap behavior). That is functional equivalence on the integrated `md_book` path, not cycle-matched slot internals.

**P01-S12-LAT** measured cycle latency on the same gated hashes. For workload `one_single_message_packet`, no MAC/output backpressure, `n=31` trials:

| BOOK_IMPL | Module | first / last beat → event (median) | last beat → book response (median) | event → response (median) |
|---------:|--------|-----------------------------------:|-----------------------------------:|--------------------------:|
| 0, 1 | `book_param`, `book_param_scatter` | 30 / 18 | 19 | **1** |
| 2 | `book_slot_ram` | 30 / 18 | 36 | **18** |

`PARSER_IMPL` 0 vs 1 median delta is **0** on every workload and book selection in LAT. Incremental checksum does not change simulated cycle latency here; no physical timing advantage is claimed.

Sustained `events_per_cycle` and `accepted_bytes_per_cycle` for the same single-message, no-backpressure case are copied from LAT (e.g. **0.03125** / **3.125** for BOOK_IMPL 0/1; **0.020408…** / **2.040816…** for BOOK_IMPL 2). These are simulation-derived workload statistics over the trace window, **not** hardware throughput claims.

## Order-book-only synthesis (not `md_book` integrated top)

Fast xc7 maps from **P03-S12-BOOKS** (`book_param`, `book_param_scatter`, `WINDOW=16`). Distributed memory, block RAM, and DSP are **0** on those param/scatter rows.

| ORDER_CAP | book_param LUT/FF/CARRY | book_param_scatter LUT/FF/CARRY |
|----------:|------------------------:|--------------------------------:|
| 16 | 17200 / 4346 / 123 | 13341 / 4346 / 99 |
| 32 | 24373 / 6538 / 123 | 18288 / 6538 / 99 |
| 64 | 37697 / 10922 / 123 | 26068 / 10922 / 99 |

**book_slot_ram** isolated module runs (**P01-S12-SYNTH16-RUN**, **P01-S12-SYNTH32-RUN**; not the earlier **P01-S12-SYNTH16** gate-blocked record):

| ORDER_CAP | LUT | FF | CARRY4 | Distributed RAM | Block RAM |
|----------:|----:|---:|-------:|-----------------:|----------:|
| 16 | 12430 | 2798 | 124 | 17 RAM32M | none reported |
| 32 | 12617 | 2817 | 125 | 17 RAM32M | none reported |
| 64 | 12944 | 2852 | 125 | 136 RAM64X1S | none reported |

Cap-64 slot-memory synthesis is the P01 fast map above. It uses distributed **RAM64X1S**, not the **RAM32M** cells at 16 and 32 slots, and not block RAM.

## Reconciled selection facts (no new architecture)

1. **Lowest LUT among maps with evidence** is `book_slot_ram` at cap 16, 32, and 64 (**12430**, **12617**, **12944** LUT). That is not a cycle-latency win.
2. **Lowest measured event-to-book-response** on the integrated single-message workload: **1** cycle for BOOK_IMPL **0** and **1**.
3. **Slot memory is multi-cycle**: BOOK_IMPL 2 adds **18** cycles event-to-response vs **1** for param/scatter, with **36** vs **19** cycles last-beat-to-response. Isolated lower LUT on `book_slot_ram` does **not** imply a throughput win on the integrated latency that was measured.

Default elaboration remains **BOOK_IMPL 0** (`book_param`). This note does not authorize a default change or new microarchitecture.

Machine-readable rollup: `engineering/results/P01-S13-COMPARE.json`.