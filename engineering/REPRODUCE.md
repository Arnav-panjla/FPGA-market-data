# P01 reproduction notes

This document describes how to re-check published evidence on a machine that already holds this tree, the portfolio Python venv, and (for synthesis artifacts) a local OSS CAD Suite. It does **not** claim clean-room or bit-identical reproduction across hosts. It does **not** authorize re-running full regression sweeps or heavy Yosys jobs recorded as one-off evidence.

## Tools and versions (recorded on host)

| Tool | Version seen |
| --- | --- |
| Python | 3.14.10 (`python3 --version`) |
| Cocotb | 2.1.0 (portfolio `../../.venv`, `cocotb-config --version`) |
| Icarus Verilog | 13.0 stable (`/usr/bin/iverilog`, `vvp -V`) |
| Yosys | 0.71+245 (git sha1 db1aa28dd, Release) — system `yosys -V` and `../.tools/oss-cad-suite/bin/yosys -V` matched on the recording host |
| OpenROAD | not invoked (absent from PATH) |

Use **system Icarus 13** for Cocotb (`PATH=../../.venv/bin:/usr/bin:$PATH` from `tb/`). OSS CAD Suite **iverilog 14** has broken Cocotb embedding on this portfolio; do not put OSS CAD `bin` ahead of `/usr/bin` for simulation.

## OSS CAD Suite (not committed)

From the **project root** (`01-fpga-market-data/`):

```bash
source ../.tools/oss-cad-suite/environment
```

The suite lives under the portfolio at `.tools/oss-cad-suite/` and is **not** in git. Adjust only the relative prefix if your checkout layout differs.

## Source revision pins

| Artifact | SHA-256 |
| --- | --- |
| `rtl/top/md_book.sv` | `94b570bc4a44814c695fcd92b1b6b05fb108cd465f9cecdc9e6783bad18183a4` |
| `rtl/top/md_rx_pipe.sv` | `47a144195b2ea3974b1e7eaff2897fe566520beb69124db86aa69735c2a7384c` |
| `rtl/orderbook/book_slot_ram.sv` | `04dcaed9c0b2237f8ca30aa16a50dd8386b577dc3485d250be81f4481c36b74d` |

Confirm with `sha256sum` on the paths above before comparing to result JSON.

## Lightweight commands (from existing Makefiles)

All simulation commands assume `cd tb` and `export PATH=../../.venv/bin:/usr/bin:$PATH` unless noted.

**C++ reference model**

```bash
cd reference && make test
```

**Integrated config matrix (four builds, seed 20260421 default in Makefile)**

```bash
make -f Makefile.configs verify-configs-all
```

**Latency matrix (six PARSER_IMPL×BOOK_IMPL configs; seed 20260421)**

```bash
make -f Makefile.latency_s12 verify-latency-s12
```

**Checksum-increment network path**

```bash
make -f Makefile.csum_inc verify-csum-inc
```

**Standalone `book_param`**

```bash
make -f Makefile.bookparam verify-bookparam
```

## Do not re-run (published synthesis)

| Job | Policy | Evidence |
| --- | --- | --- |
| `book_slot_ram` **ORDER_CAP=64** Yosys map | **Do not re-run** | `engineering/results/P01-S13-SYNTH64.json`, `engineering/results/P01-book-profile/slot64_fast.{ys,log,coarse.json,netlist.json}` |
| Slot **16/32** fast maps | **Do not re-run** unless explicitly assigned | `P01-S12-SYNTH16-RUN.json`, `P01-S12-SYNTH32-RUN.json`, matching `P01-book-profile/slot{16,32}_fast.*` |

Historical **Yosys** wall times on the recording host (`runtime_seconds` in JSON): cap **16** → **20.537** s; cap **32** → **24.883** s; cap **64** → **15.712** s (`P01-S13-SYNTH64.json`). Integrated-top timing and FPGA utilization are **not** claimed.

## Seeds (result JSON)

| Task | Seed | Field |
| --- | --- | --- |
| P01-S12-LAT / per-config metrics | **20260421** | `random_seed` in `P01-S12-LAT.json` and `P01-S12-LAT-p*_b*-metrics.json` |
| P01-S12 integration configs | **20260421** | `RANDOM_SEED` default in `tb/Makefile.configs` |
| P01-S13-COMPARE reconciliation | **20260421** | `integration_summary.random_seed` |

## Expected evidence files

- Integration: `engineering/results/P01-S12-V1B.json`, traces under `tb/sim_build/md_book_cfg_*`
- Latency bundle: `engineering/results/P01-S12-LAT.json` and six `P01-S12-LAT-p*_b*-metrics.json`
- Synthesis (read-only): `engineering/results/P01-S13-SYNTH64.json`, `P01-S13-COMPARE.json`
- Reconciliation: `engineering/STATE.md`

## Platform limits

- **Memory gate** for cap-64 synth (historical): `MemAvailable` ≥ **6291456 KiB** documented in `P01-S13-SYNTH64.json` (host reported **8187044 KiB**).
- **Single heavy Yosys** at a time; cap-64 used **timeout 1800** s in the recorded command.
- Vivado is **not** installed; maps are Yosys `synth_xilinx -family xc7` only, not placed-and-routed bitstreams.