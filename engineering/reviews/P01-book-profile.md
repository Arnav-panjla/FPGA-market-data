# P01 book update profile and reversible variant

The dominant structural cost is the update write network, especially variable-index packed-array writes and replacement's temporary whole-level arrays. The experiment reduces that network without adding a hash table, banking, a pipeline stage, or a dependency. Linear order lookup and best-price selection remain unchanged. The published `md_book.sv`, `book_param.sv`, parser, and sequence tracker are unchanged.

The alternative is `rtl/orderbook/book_param_scatter.sv`. Its command case produces shared write intents. Constant-index loops apply slot clear/reduce/insert and old/new level writes once. Replacement calculates its old-level subtraction and checks the destination before committing either write. A same-bin replacement uses the subtracted old level for overflow checking, then lets the new value win. The existing lowest-free-slot scan and all validation priorities are retained.

`rtl/top/md_book_scatter.sv` is a separate integration top. Apart from its explanatory comment, it changes only the top module name and the book module instantiated by the published top. Selecting the original top and source list restores the baseline; no production source selection was changed.

## Measurement and results

All synthesis points use 16 price bins and preserve every public book output, including full slot/level storage and responses, as in the earlier book experiment. These are book-only primitive counts, not full Ethernet-to-book utilization. The integration tests exercise the real parser and sequence-gated command path.

Yosys: `0.71+245`, git `db1aa28dd`, slang frontend. Each matched point uses `synth_xilinx -family xc7` with the built-in fast ABC9 script selected by `scratchpad -copy abc9.script.default.fast abc9.script`. The logs confirm `&if -W 300 -v`. This bounded mapping flow completed both designs at all three capacities. The ordinary ABC9 optimization runs for the variant were stopped without mapped counts once the matched sweep completed.

| Slots | Baseline LUT | Variant LUT | Reduction | FF, both | CARRY4, baseline / variant | MUXF, baseline / variant |
|---:|---:|---:|---:|---:|---:|---:|
| 16 | 17,200 | 13,341 | 22.44% | 4,346 | 123 / 99 | 114 / 99 |
| 32 | 24,373 | 18,288 | 24.97% | 6,538 | 123 / 99 | 26 / 103 |
| 64 | 37,697 | 26,068 | 30.85% | 10,922 | 123 / 99 | 9 / 168 |

LUT is the sum of LUT1–LUT6 cells; MUXF is reported separately. No distributed memory, BRAM, or DSP is inferred. MUXF use increases at 32 and 64 slots; LUT, carry, and combined LUT/FF/carry/MUXF primitive counts still decrease. These are primitive groups, not slice occupancy.

The historical 18,730 LUT / 4,346 FF and 24,080 LUT / 6,538 FF results used wrapped tops and the default mapping script. They are context, not the denominator of the table above. A fresh direct-top default-mapper 16-slot baseline produced 19,041 LUT / 4,346 FF; it also remains separate. There is no completed historical default-mapper baseline at 64 slots.

## Path separation

The update path is registered slot state, reference comparison and priority selection, selected order payload, level read/arithmetic/validation, then slot/level writeback at the accepting edge. Best selection is a separate combinational cone from the registered levels. It does not feed the book update state.

The script profiles the actual elaborated RTL after `proc; opt`, stopping dependency traversal at registers. Lookup includes reference comparisons, lowest-hit/free selection and selected side/share/price reads. Aggregation includes the level-register data/enable/reset cones; the downstream view subtracts the lookup cone. Slot writeback includes its validation dependencies. Best selection traverses only the best-price outputs. Cones overlap and must not be added together. Operator output widths are structural diagnostics, not estimated LUTs or delays.

At 16 slots:

| Cone | Baseline `$mux` output bits | Variant `$mux` output bits |
|---|---:|---:|
| Lookup and payload selection | 269 | 265 |
| Aggregation after removing lookup | 61,632 | 10,158 |
| Slot writeback, inclusive | 78,388 | 6,587 |
| Best bid/ask selection | 2,178 | 2,178 |

Baseline aggregation also contains 10,240 `$bwmux` output bits, and slot writeback contains 6,912; both become zero. The baseline aggregation mux width after removing lookup remains 61,632 at 32 and 64 slots; the variant remains 10,158. Baseline slot-writeback mux width grows to 140,392 and 264,564, versus 11,603 and 21,824. These measurements support changing writeback before adding a more complex lookup structure.

Mapped best-selection cones contain 1,643 LUTs in all three fast-mapped baselines. The variant has 1,646 at 16 slots and 1,643 at 32 and 64. Thus the measured savings are in update logic; best selection was not optimized in this variant. Lookup still uses a linear comparison/priority network. No timing report establishes which cone is the critical path.

## Verification and reproduction

Both baseline and variant pass the unchanged 31-case regression: 12 pipe-to-book cases, 13 sequence integration cases, and 6 standalone sequence-tracker cases, seed `20260421`. The six unchanged tracker cases are shared between the two totals. Existing published-source hash gates remain active. The new runner additionally verifies the experimental integration top's exact relationship to the published top and records both book hashes.

A differential harness checks every public output and every storage bit after each edge at 2×2, 3×3, 16×16, 32×16, and 64×16. It covers 20,267 cycles total, continuous commands, full capacity, rejection, lowest-hole replacement, all status codes, resets during traffic, idle response holds, and randomized operations. Explicit level deposits exercise uint64 overflow on both sides, same-bin replacement, failed moves to another bin, and execution-price rejection without sticky overflow. Deposits reach overflow cases that legal small-capacity traffic cannot reach. This is simulation evidence, not exhaustive formal equivalence.

With cocotb on `PATH`:

```sh
python3 scripts/test_book_scatter.py
python3 scripts/profile_book.py --variant baseline --capacity 16 --fast-map
python3 scripts/profile_book.py --variant scatter --capacity 16 --fast-map
```

Repeat the last two commands at capacities 32 and 64. Set `YOSYS` if the sibling OSS CAD Suite is installed elsewhere. Omit `--fast-map` to reproduce the ordinary optimization experiment; its completion is not claimed here. Use `--coarse-only` for the elaborated cone profile without mapping. The scripts retain per-run source hashes, commands, primitive types, cone counts, logs, and simulation XML under `engineering/results/P01-book-profile/`; large regenerable netlists are ignored by Git. Consolidated evidence is `engineering/results/P01-book-profile.json`.

No timing, Fmax, nanosecond latency, routed utilization, power, or hardware improvement is claimed. The original design remains the default. No hash table, banking, or speculative feature was added.
