# Protocol reference — P01 FPGA market data

Targeted extracts for MoldUDP64 (transport) and TotalView-ITCH 5.0 (payload). Full specs: `management/SPEC_SOURCES.md`.

---

## MoldUDP64 Protocol Specification V 1.00

### Session (Overview → Session, PDF p. 2)

- A **session** is a sequence of one or more application messages.
- After termination, **no more messages** may be sent on that session; receivers may still **re-request** from a terminated session depending on deployment.

### Downstream packet header (Downstream Packet → Header, PDF pp. 3–4)

Fixed **20-byte** header:

| Field | Offset | Length | Semantics |
|-------|--------|--------|-----------|
| Session | 0 | 10 | ASCII session id (`ANUM`) |
| Sequence Number | 10 | 8 | `NUM`, big-endian; sequence number of the **first** message in the packet |
| Message Count | 18 | 2 | `NUM`, big-endian; count of message blocks in the packet |

**Sequence numbering:** Additional messages in the packet are implicitly numbered sequentially after the first (PDF p. 3).

**Message count special values (PDF p. 3):**

- `0` → heartbeat (typically ~1 Hz; carries next expected sequence number, PDF p. 4).
- `0xFFFF` (65535) → **end of session** (PDF pp. 3–4).

### Message blocks (PDF p. 3)

- Each block: **Message Length** (2 bytes, `NUM`, big-endian) + **Message Data** (variable).
- Length counts data bytes **only** (excludes the 2-byte length field); total block size = length + 2.
- First block starts at byte offset 20; subsequent blocks follow the previous block.
- Application data may be zero-length; MoldUDP messages are theoretically up to 64 KB but should stay UDP-friendly (Assumptions, PDF p. 2).

### End of session (PDF p. 4)

- When a session completes, downstream packets with **Message Count = 0xFFFF** are sent briefly **instead of heartbeats**, still carrying the next expected sequence number.
- While end-of-session packets persist, **re-requests** on the session remain possible; last chance to confirm receipt.

### Request / gap recovery (PDF pp. 4–5)

- Request packet header mirrors downstream layout; **Requested Message Count** limits retransmit batch size to one UDP payload; additional requests needed for overflow (PDF p. 5).

### Receiver example — sequencing rules (PDF pp. 5–6)

1. Join multicast; on restart, configure expected **session** and **sequence**.
2. If first packet **session ≠ expected** → **abort and report error** (PDF p. 5).
3. If **sequence ≠ expected** → send Request Packet; wait and re-check.
4. Process messages; on **Message Count = end of session**, handle end-of-session event.

### Malformed / truncated datagrams

**Not explicitly specified.** The spec defines binary field endianness, block lengths, and receiver sequencing (PDF pp. 2–3, 5–6). Implementations should treat UDP payloads shorter than 20 bytes, inconsistent block lengths vs. UDP length, or sequence/session violations per the receiver flow (gap request or session abort).

### Numeric encoding (Assumptions, PDF p. 2)

- MoldUDP64 header/count/length fields: **big-endian** unsigned binary.
- Message Data content endianness is **application-defined** (ITCH is big-endian).

---

## NASDAQ TotalView-ITCH 5.0 (03/06/2015)

### Common data rules (§3 Data Types, spec PAGE 2)

| Topic | Rule |
|-------|------|
| Integers | Big-endian unsigned unless noted |
| Alpha | ASCII, left-justified, space-padded right |
| Price | Integer with **Price (4)** → **4 decimal places**; max **200,000.0000** |
| Timestamp | Nanoseconds since midnight |
| Message framing | Feed is sequenced messages; each message length **varies by type** (§4 intro, PAGE 2) |

### Order lifecycle messages

Byte lengths below are from field tables (offsets + lengths); all fields per §3 unless noted.

#### Add Order — no MPID (§4.3.1, type `A`, **36 bytes**, PAGE 10)

| Offset | Len | Field | Notes |
|--------|-----|-------|-------|
| 0 | 1 | Message Type | `A` |
| 1 | 2 | Stock Locate | |
| 3 | 2 | Tracking Number | |
| 5 | 6 | Timestamp | ns since midnight |
| 11 | 8 | Order Reference Number | Day-unique |
| 19 | 1 | Buy/Sell | `B` / `S` |
| 20 | 4 | Shares | Display quantity added |
| 24 | 8 | Stock | Symbol, space-padded |
| 32 | 4 | Price | Price (4) |

Displayable book add; unattributed orders (MPID display suggestion `NSDQ` in prose).

#### Add Order with MPID (§4.3.2, type `F`, **40 bytes**, PAGE 11)

Same as `A` through Price at offset 32, plus:

| Offset | Len | Field | Notes |
|--------|-----|-------|-------|
| 36 | 4 | Attribution | MPID |

#### Order Executed (§4.4.1, type `E`, **31 bytes**, PAGE 12)

| Offset | Len | Field | Notes |
|--------|-----|-------|-------|
| 0 | 1 | Type | `E` |
| 1 | 2 | Stock Locate | |
| 3 | 2 | Tracking Number | |
| 5 | 6 | Timestamp | |
| 11 | 8 | Order Reference Number | |
| 19 | 4 | Executed Shares | Partial/full; cumulative per ref |
| 23 | 8 | Match Number | Ties to trade break / broken trade |

No price field (at original display price). Combine with `C` and Trade (`P`) for non-cross execution view.

#### Order Executed With Price (§4.4.2, type `C`, **36 bytes**, PAGE 12)

Same as `E` through Match Number at 23, plus:

| Offset | Len | Field | Notes |
|--------|-----|-------|-------|
| 31 | 1 | Printable | `Y` printable / `N` non-printable |
| 32 | 4 | Execution Price | Price (4) |

**Printable / volume:** Non-printable executions may appear later in bulk prints; for time-and-sales/volume, NASDAQ recommends **ignoring non-printable** to avoid double counting (§4.4.2, PAGE 12).

#### Order Cancel (§4.4.3, type `X`, **23 bytes**, PAGE 13)

Partial cancel reducing **display** size:

| Offset | Len | Field |
|--------|-----|-------|
| 0 | 1 | `X` |
| 1–18 | … | Locate, tracking, timestamp (as above) |
| 11 | 8 | Order Reference Number |
| 19 | 4 | Canceled Shares |

Modify messages are **cumulative** vs. original Add shares; at zero display shares order is dead (§4.4 intro).

#### Order Delete (§4.4.4, type `D`, **19 bytes**, PAGE 13)

Full removal from book:

| Offset | Len | Field |
|--------|-----|-------|
| 0 | 1 | `D` |
| 1–18 | … | Locate, tracking, timestamp |
| 11 | 8 | Order Reference Number |

#### Order Replace (§4.4.5, type `U`, **35 bytes**, PAGE 13–14)

Cancel-replace: retire original ref; **new** reference used forward; **side, symbol, MPID** unchanged (retain from original Add):

| Offset | Len | Field |
|--------|-----|-------|
| 0 | 1 | `U` |
| 11 | 8 | Original Order Reference Number |
| 19 | 8 | New Order Reference Number |
| 27 | 4 | Shares (new display qty) |
| 31 | 4 | Price (4) |

### Administrative / scope limitations (reference model)

| Topic | Citation | Impact on book reference model |
|-------|----------|--------------------------------|
| End of System `E` | §4.1 System Event Codes, PAGE 2 | After `E`, new orders not accepted; **Broken Trade** and **Order Delete** may still arrive |
| Broken Trade `B` | §4.5.3, PAGE 14+ | Reverses a prior match by **Match Number**; **required** for time-and-sales/stats; **book-only consumers may ignore** |
| Non-printable executions | §4.4.2 | Exclude from T&S/volume if following NASDAQ guidance |
| Hidden / non-display trades | §4.5.1 Trade `P` | Affects execution stats, not display book |
| Variable message length | §2 / §4 intro | Parser must dispatch on message type byte |

### ITCH inside MoldUDP64

- One MoldUDP **message block** payload is typically one ITCH message (length-prefixed by 2-byte MoldUDP Message Length).
- Validate MoldUDP session/sequence before ITCH decode; ITCH ordering follows MoldUDP implicit per-packet sequencing.