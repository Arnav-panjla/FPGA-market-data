# P01 state

Updated 2026-12-15 after P01-T004/T005 wave 1.

| | |
|---|---|
| Status | Book, ITCH decoder, and one-datagram MoldUDP64 parser verified |
| Milestone | M1 complete; MoldUDP64 framing verified; Ethernet/IPv4/UDP framing next |
| Last verified baseline | P01-T003 book; P01-T005 decoder; P01-T007 framing |
| Active assignments | None |
| Outstanding bugs | None known in book or decoder scope |
| Blockers | Vivado absent. No MoldUDP64, parser, or RTL yet. |
| Verified metrics | Book: 39,962 implementer + 20,108 independent assertions, 0 failures. Decoder: implementer smoke 89 checks; independent 23 scenarios/112 assertions, 0 failures (ASan/UBSan, GCC 16.2.1). |

## Next action

Add MoldUDP64 framing, sequence tracking, and gap detection over the verified decoder. Keep parser separate from the verified book. Schedule adversarial decode review before RTL sign-off.

## Links

- Spec: `engineering/SPECIFICATION.md`
- Roadmap: `engineering/ROADMAP.md`
- Architecture: `engineering/ARCHITECTURE.md`
- Decisions: `engineering/DECISIONS.md`
- Verification: `engineering/VERIFICATION.md`
- Experiments: `engineering/EXPERIMENT_INDEX.md`