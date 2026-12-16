# P01-S07-V1 — independent packet-level sequence + book reference (prepared, not executed).
"""Validated Ethernet/MoldUDP64 packet acceptance drives seq semantics (P01-T026)
and gates ITCH book updates per P01-S07-I1 safe policy."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from test_md_book import (  # reuse frame/message builders only
    BookOracle,
    K_HDR,
    K_SEQ,
    K_SESSION,
    oracle_step,
)

K_EOS = 65535


def pack_session(text: str) -> int:
    padded = (text + " " * 10)[:10]
    value = 0
    for i, ch in enumerate(padded):
        value |= ord(ch) << (8 * i)
    return value


def session_from_mold_bytes(hdr10: bytes) -> int:
    return pack_session(hdr10.decode("latin-1"))


def is_special(count: int) -> bool:
    return count == 0 or count == K_EOS


def advance_expected(first_sequence: int, message_count: int) -> int:
    if is_special(message_count):
        return first_sequence & ((1 << 64) - 1)
    return (first_sequence + message_count) & ((1 << 64) - 1)


@dataclass
class SeqFlags:
    stale: bool
    gap: bool
    duplicate: bool
    session_change: bool


class SeqTrackerOracle:
    """Standalone seq_track behavioral model (P01-T026 / rtl/itch/seq_track.sv)."""

    def __init__(self) -> None:
        self.armed = False
        self.expected = 0
        self.session = 0
        self.stale_latched = False
        self.gap = False
        self.duplicate = False
        self.session_change = False

    def on_packet_meta(self, session: int, first_sequence: int, message_count: int) -> SeqFlags:
        session_change = False
        gap = False
        duplicate = False

        if not self.armed:
            self.armed = True
            self.session = session
            self.expected = advance_expected(first_sequence, message_count)
            self.stale_latched = False
            self.gap = self.duplicate = self.session_change = False
            return SeqFlags(False, False, False, False)

        if session != self.session:
            session_change = True
            self.stale_latched = True
            self.session = session
            self.expected = advance_expected(first_sequence, message_count)
            self.gap = False
            self.duplicate = False
            self.session_change = True
            return SeqFlags(True, False, False, True)

        if first_sequence == self.expected:
            self.expected = advance_expected(first_sequence, message_count)
            self.stale_latched = False
            self.gap = self.duplicate = self.session_change = False
            return SeqFlags(False, False, False, False)

        if first_sequence > self.expected:
            gap = True
            self.stale_latched = True
            if is_special(message_count):
                self.expected = first_sequence & ((1 << 64) - 1)
            self.gap = True
            self.duplicate = False
            return SeqFlags(True, True, False, False)

        duplicate = True
        self.duplicate = True
        return SeqFlags(self.stale_latched, False, True, False)

    def reset(self) -> None:
        self.armed = False
        self.expected = 0
        self.session = 0
        self.stale_latched = True
        self.gap = self.duplicate = self.session_change = False


def split_mold_udp_payload(payload: bytes) -> Tuple[int, int, int, List[bytes]]:
    """Parse a validated MoldUDP64 UDP payload into meta and ITCH message bodies."""
    if len(payload) < K_HDR:
        raise ValueError("mold payload shorter than header")
    session = session_from_mold_bytes(payload[0:K_SESSION])
    first_seq = int.from_bytes(payload[K_SESSION : K_SESSION + K_SEQ], "big")
    msg_count = int.from_bytes(payload[K_SESSION + K_SEQ : K_HDR], "big")
    bodies: List[bytes] = []
    if not is_special(msg_count):
        off = K_HDR
        for _ in range(msg_count):
            if off + 2 > len(payload):
                raise ValueError("truncated mold block length")
            blen = int.from_bytes(payload[off : off + 2], "big")
            off += 2
            if off + blen > len(payload):
                raise ValueError("truncated mold block payload")
            bodies.append(payload[off : off + blen])
            off += blen
        if off != len(payload):
            raise ValueError("trailing mold bytes")
    elif len(payload) != K_HDR:
        raise ValueError("heartbeat/EOS payload must be exactly 20 bytes")
    return session, first_seq, msg_count, bodies


@dataclass
class PacketStepResult:
    seq: SeqFlags
    book_current: bool
    itch_applied: int
    itch_suppressed: int


class PacketSeqBookOracle:
    """
    Packet acceptance boundary:
    - Malformed frames/datagrams are out of scope (caller must not invoke).
    - One seq update per validated MoldUDP64 datagram (meta at acceptance).
    - Suppress all ITCH in a datagram when stale after meta, on duplicate meta,
      or when meta reported gap/session_change on that beat (P01-S07-I1 safe policy).
    """

    def __init__(self) -> None:
        self.seq = SeqTrackerOracle()
        self.book = BookOracle()
        self.book_current = False

    def reset_all(self) -> None:
        self.seq.reset()
        self.book = BookOracle()
        self.book_current = False

    def on_validated_mold_payload(self, mold_payload: bytes) -> PacketStepResult:
        session, first_seq, msg_count, bodies = split_mold_udp_payload(mold_payload)
        flags = self.seq.on_packet_meta(session, first_seq, msg_count)
        self.book_current = not flags.stale

        suppress = flags.stale or flags.duplicate or flags.gap or flags.session_change
        applied = 0
        suppressed = 0
        if not suppress and bodies:
            for body in bodies:
                oracle_step(self.book, body)
                applied += 1
        else:
            suppressed = len(bodies)

        return PacketStepResult(flags, self.book_current, applied, suppressed)

