# P01 — FPGA market-data accelerator

Synthesizable FPGA path from an Ethernet MAC stream to a hardware order book and best bid/ask updates. Nothing in `rtl/`, `tb/`, or `reference/` is implemented.

| | |
|---|---|
| Status | M1 complete; decoded-event C++ reference independently verified |
| Spec | `engineering/SPECIFICATION.md` |
| State | `engineering/STATE.md` |
| Roadmap | `engineering/ROADMAP.md` |

Roles: FPGA engineer, HFT hardware engineer, networking ASIC engineer.

The 64-bit, 156.25 MHz line rate is an analytical 10 GbE-class target, not a measured frequency.
