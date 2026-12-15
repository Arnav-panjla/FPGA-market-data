# P01 state

Updated 2026-12-15 after P01-T003 and independent re-verification.

| | |
|---|---|
| Status | Protocol reference and decoded-event C++ book accepted |
| Milestone | M1 complete; M2 next |
| Last verified baseline | P01-T001/T003 C++ model |
| Active assignments | None |
| Outstanding bugs | None known in decoded-event scope |
| Blockers | Vivado absent for synthesis. No parser or RTL exists yet. |
| Verified metrics | Implementer: 17 scenarios/39,962 assertions. Independent: 9 scenarios/20,108 assertions. Zero failures under ASan/UBSan. |

## Next action

Implement a binary ITCH decoder against `PROTOCOL_REFERENCE.md`, starting with deterministic byte vectors for `A/F/E/C/X/D/U`. Then add MoldUDP64 framing and sequence/gap tests. Keep parser separate from the verified book.

## Links

- Spec: `engineering/SPECIFICATION.md`
- Roadmap: `engineering/ROADMAP.md`
- Architecture: `engineering/ARCHITECTURE.md`
- Decisions: `engineering/DECISIONS.md`
- Verification: `engineering/VERIFICATION.md`
- Experiments: `engineering/EXPERIMENT_INDEX.md`
