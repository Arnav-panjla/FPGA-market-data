# P01-T027 — independent seq_track verification (P01-T026 contract).
"""Cocotb tests for rtl/itch/seq_track.sv. Oracle from management/tasks/P01-T026.md."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge

RANDOM_SEED = int(os.environ.get("RANDOM_SEED", "20260421"))
CLK_PERIOD_NS = 10
K_EOS = 65535

PROJ = Path(__file__).resolve().parents[1]
RTL_PATH = PROJ / "rtl" / "itch" / "seq_track.sv"
IMPL_JSON = PROJ / "engineering" / "results" / "P01-T026.json"


def pack_session(text: str) -> int:
    padded = (text + " " * 10)[:10]
    value = 0
    for i, ch in enumerate(padded):
        value |= ord(ch) << (8 * i)
    return value


def is_special(count: int) -> bool:
    return count == 0 or count == K_EOS


def advance_expected(first_sequence: int, message_count: int) -> int:
    if is_special(message_count):
        return first_sequence & ((1 << 64) - 1)
    return (first_sequence + message_count) & ((1 << 64) - 1)


@dataclass
class Flags:
    stale: int
    gap: int
    duplicate: int
    session_change: int


class SeqOracle:
    """Behavioral model keyed to P01-T026 task text."""

    def __init__(self) -> None:
        self.armed = False
        self.expected = 0
        self.session = 0
        self.stale_latched = False

    def on_meta(self, session: int, first_sequence: int, message_count: int) -> Flags:
        session_change = 0
        gap = 0
        duplicate = 0

        if not self.armed:
            self.armed = True
            self.session = session
            self.expected = advance_expected(first_sequence, message_count)
            self.stale_latched = False
            return Flags(0, 0, 0, 0)

        if session != self.session:
            session_change = 1
            self.stale_latched = True
            self.session = session
            self.expected = advance_expected(first_sequence, message_count)
            return Flags(1, 0, 0, session_change)

        if first_sequence == self.expected:
            self.expected = advance_expected(first_sequence, message_count)
            if self.stale_latched:
                self.stale_latched = False
            return Flags(0, 0, 0, 0)

        if first_sequence > self.expected:
            gap = 1
            self.stale_latched = True
            if is_special(message_count):
                self.expected = first_sequence & ((1 << 64) - 1)
            return Flags(1, gap, 0, 0)

        duplicate = 1
        return Flags(1 if self.stale_latched else 0, 0, duplicate, 0)

    def reset(self) -> None:
        self.armed = False
        self.expected = 0
        self.session = 0
        self.stale_latched = False


def load_and_verify_hash() -> str:
    if not IMPL_JSON.is_file():
        raise FileNotFoundError(f"missing implementer result {IMPL_JSON}")
    if not RTL_PATH.is_file():
        raise FileNotFoundError(f"missing RTL {RTL_PATH}")
    data = json.loads(IMPL_JSON.read_text())
    published = data.get("published_sha256") or data.get("sha256", {}).get("digest")
    if not published:
        raise KeyError("P01-T026.json has no published_sha256")
    digest = hashlib.sha256(RTL_PATH.read_bytes()).hexdigest()
    if digest != published:
        raise AssertionError(f"RTL hash {digest} != published {published}")
    return published


async def reset_dut(dut) -> None:
    dut.rst_n.value = 0
    dut.meta_valid.value = 0
    dut.session.value = 0
    dut.first_sequence.value = 0
    dut.message_count.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)


async def drive_meta(dut, oracle: SeqOracle, session: int, first_sequence: int, message_count: int) -> Flags:
    expected = oracle.on_meta(session, first_sequence, message_count)
    dut.session.value = session
    dut.first_sequence.value = first_sequence
    dut.message_count.value = message_count
    dut.meta_valid.value = 1
    await RisingEdge(dut.clk)
    dut.meta_valid.value = 0
    await RisingEdge(dut.clk)
    assert int(dut.stale.value) == expected.stale, (
        f"stale seq={first_sequence} count={message_count}: "
        f"rtl={int(dut.stale.value)} oracle={expected.stale}"
    )
    assert int(dut.gap.value) == expected.gap, (
        f"gap seq={first_sequence} count={message_count}: "
        f"rtl={int(dut.gap.value)} oracle={expected.gap}"
    )
    assert int(dut.duplicate.value) == expected.duplicate, (
        f"duplicate seq={first_sequence} count={message_count}: "
        f"rtl={int(dut.duplicate.value)} oracle={expected.duplicate}"
    )
    assert int(dut.session_change.value) == expected.session_change, (
        f"session_change seq={first_sequence}: "
        f"rtl={int(dut.session_change.value)} oracle={expected.session_change}"
    )
    return expected


@cocotb.test()
async def test_reset_and_first_datagram(dut):
    load_and_verify_hash()
    cocotb.start_soon(Clock(dut.clk, CLK_PERIOD_NS, unit="ns").start())
    oracle = SeqOracle()
    await reset_dut(dut)
    sa = pack_session("NASDAQ0001")
    # Arbitrary start sequence must not gap on the first metadata beat.
    await drive_meta(dut, oracle, sa, 1_000_000, 3)
    await drive_meta(dut, oracle, sa, 1_000_003, 1)


@cocotb.test()
async def test_heartbeat_and_end_of_session(dut):
    load_and_verify_hash()
    cocotb.start_soon(Clock(dut.clk, CLK_PERIOD_NS, unit="ns").start())
    oracle = SeqOracle()
    await reset_dut(dut)
    sa = pack_session("NASDAQ0001")
    await drive_meta(dut, oracle, sa, 100, 2)
    await drive_meta(dut, oracle, sa, 102, 0)
    await drive_meta(dut, oracle, sa, 150, 2)
    await drive_meta(dut, oracle, sa, 152, K_EOS)
    await drive_meta(dut, oracle, sa, 200, 1)


@cocotb.test()
async def test_duplicate(dut):
    load_and_verify_hash()
    cocotb.start_soon(Clock(dut.clk, CLK_PERIOD_NS, unit="ns").start())
    oracle = SeqOracle()
    await reset_dut(dut)
    sa = pack_session("NASDAQ0001")
    await drive_meta(dut, oracle, sa, 50, 1)
    await drive_meta(dut, oracle, sa, 50, 1)
    await drive_meta(dut, oracle, sa, 51, 1)


@cocotb.test()
async def test_gap(dut):
    load_and_verify_hash()
    cocotb.start_soon(Clock(dut.clk, CLK_PERIOD_NS, unit="ns").start())
    oracle = SeqOracle()
    await reset_dut(dut)
    sa = pack_session("NASDAQ0001")
    await drive_meta(dut, oracle, sa, 10, 2)
    await drive_meta(dut, oracle, sa, 20, 1)
    assert int(dut.gap.value) == 1
    assert int(dut.stale.value) == 1
    await drive_meta(dut, oracle, sa, 12, 1)
    assert int(dut.gap.value) == 0
    assert int(dut.stale.value) == 0


@cocotb.test()
async def test_session_change(dut):
    load_and_verify_hash()
    cocotb.start_soon(Clock(dut.clk, CLK_PERIOD_NS, unit="ns").start())
    oracle = SeqOracle()
    await reset_dut(dut)
    sa = pack_session("NASDAQ0001")
    sb = pack_session("NASDAQ0002")
    await drive_meta(dut, oracle, sa, 100, 1)
    await drive_meta(dut, oracle, sb, 5_000, 2)
    assert int(dut.session_change.value) == 1
    assert int(dut.stale.value) == 1
    await drive_meta(dut, oracle, sb, 5_002, 1)
    assert int(dut.stale.value) == 0


@cocotb.test()
async def test_reset_clears_tracking(dut):
    load_and_verify_hash()
    cocotb.start_soon(Clock(dut.clk, CLK_PERIOD_NS, unit="ns").start())
    oracle = SeqOracle()
    await reset_dut(dut)
    sa = pack_session("NASDAQ0001")
    await drive_meta(dut, oracle, sa, 10, 1)
    await drive_meta(dut, oracle, sa, 99, 1)
    assert int(dut.gap.value) == 1
    oracle.reset()
    await reset_dut(dut)
    await drive_meta(dut, oracle, sa, 7_000_000, 1)
    assert int(dut.gap.value) == 0


def _pre_sim_hash_gate() -> None:
    """Fail fast before elaboration when env requests gate only."""
    if os.environ.get("SEQ_TRACK_HASH_GATE_ONLY") == "1":
        load_and_verify_hash()


_pre_sim_hash_gate()