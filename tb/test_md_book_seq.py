# P01-S07-V1 — independent md_book + seq_track packet integration (prepared).
"""Cocotb packet-level verification. Execute only after implementer publishes
integrated md_book SHA-256 in engineering/results/P01-S07-I1.json."""

from __future__ import annotations

import hashlib
import json
import os
import random
from pathlib import Path
from typing import List, Optional, Tuple

import cocotb
from cocotb.triggers import RisingEdge
from cocotbext.axi import AxiStreamFrame, AxiStreamSource

from md_packet_seq_refmodel import PacketSeqBookOracle, SeqFlags
from test_md_book import (
    SIDE_B,
    SIDE_S,
    assert_best,
    build_frame,
    expect_no_rsp,
    make_add,
    mold_datagram,
    read_best,
    send_frame,
    send_packets,
    setup,
    wait_book_cmds,
)
from test_md_rx_pipe import truncated_mold_datagram

RANDOM_SEED = int(os.environ.get("RANDOM_SEED", "20260421"))
PROJ = Path(__file__).resolve().parents[1]
RTL_PATH = PROJ / "rtl" / "top" / "md_book.sv"
SEQ_RTL_PATH = PROJ / "rtl" / "itch" / "seq_track.sv"
IMPL_JSON = PROJ / "engineering" / "results" / "P01-S07-I1.json"
VERIFIED_SEQ_HASH = "529f1297148ed4d8bb593a032953b7ff9e8427e594c0451ed5e9fa2ead785e4f"


def load_and_verify_integrated_hash() -> str:
    if not IMPL_JSON.is_file():
        raise FileNotFoundError(
            f"missing implementer result {IMPL_JSON}; "
            "execute only after P01-S07-I1 publishes published_sha256"
        )
    if not RTL_PATH.is_file():
        raise FileNotFoundError(f"missing RTL {RTL_PATH}")
    data = json.loads(IMPL_JSON.read_text(encoding="utf-8"))
    published = str(
        data.get("published_sha256") or data.get("sha256", {}).get("digest") or ""
    ).lower()
    if not published:
        raise KeyError("P01-S07-I1.json has no published_sha256")
    digest = hashlib.sha256(RTL_PATH.read_bytes()).hexdigest().lower()
    if digest != published:
        raise AssertionError(f"md_book.sv hash {digest} != published {published}")
    if SEQ_RTL_PATH.is_file():
        seq_digest = hashlib.sha256(SEQ_RTL_PATH.read_bytes()).hexdigest().lower()
        if seq_digest != VERIFIED_SEQ_HASH:
            raise AssertionError(
                f"seq_track.sv changed ({seq_digest}) vs verified baseline {VERIFIED_SEQ_HASH}"
            )
    return digest


def read_book_current(dut) -> bool:
    if hasattr(dut, "book_current"):
        return bool(int(dut.book_current.value))
    if hasattr(dut, "stale"):
        return not bool(int(dut.stale.value))
    for path in ("u_seq", "u_seq_track", "seq_track_inst"):
        if hasattr(dut, path) and hasattr(getattr(dut, path), "stale"):
            return not bool(int(getattr(dut, path).stale.value))
    raise AttributeError("cannot locate book_current or stale on DUT")


def read_seq_flags(dut) -> SeqFlags:
    node = dut
    for path in ("", "u_seq", "u_seq_track"):
        if path:
            if not hasattr(node, path):
                continue
            node = getattr(node, path)
        if hasattr(node, "stale"):
            return SeqFlags(
                bool(int(node.stale.value)),
                bool(int(node.gap.value)) if hasattr(node, "gap") else False,
                bool(int(node.duplicate.value)) if hasattr(node, "duplicate") else False,
                bool(int(node.session_change.value)) if hasattr(node, "session_change") else False,
            )
    raise AttributeError("cannot locate seq_track outputs on DUT")


async def send_frame_heavy_stall(
    dut, src: AxiStreamSource, rng: random.Random, frame: bytes
) -> None:
    """Randomized backpressure (independent of default send_frame pause rate)."""
    fr = AxiStreamFrame(frame)
    await src.send(fr)
    while not src.idle():
        if rng.random() < 0.4:
            src.pause = True
            await RisingEdge(dut.clk)
            src.pause = False
        await RisingEdge(dut.clk)
    await src.wait()


async def wait_pipe_quiet(dut, cycles: int = 64) -> None:
    for _ in range(cycles):
        await RisingEdge(dut.clk)


def mold_with_session(session: str, payloads: List[bytes], seq: int) -> bytes:
    dg = mold_datagram(payloads, seq=seq)
    buf = bytearray(dg)
    for i, ch in enumerate((session + " " * 10)[:10]):
        buf[i] = ord(ch)
    return bytes(buf)


def assert_seq_matches(dut, ref: SeqFlags) -> None:
    got = read_seq_flags(dut)
    assert got.stale == ref.stale, f"stale rtl={got} ref={ref}"
    assert got.gap == ref.gap, f"gap rtl={got} ref={ref}"
    assert got.duplicate == ref.duplicate, f"duplicate rtl={got} ref={ref}"
    assert got.session_change == ref.session_change, f"session_change rtl={got} ref={ref}"
    assert read_book_current(dut) == (not ref.stale), "book_current must be !stale"


@cocotb.test()
async def test_initial_session_first_datagram(dut):
    load_and_verify_integrated_hash()
    ref = PacketSeqBookOracle()
    src, rng = await setup(dut)
    p = make_add(0x1000000000000001, SIDE_B, 50, 3)
    mold = mold_with_session("BOOK000001", [p], seq=1_000)
    step = ref.on_validated_mold_payload(mold)
    await send_frame(dut, src, rng, build_frame(mold))
    await wait_book_cmds(dut, 1)
    await wait_pipe_quiet(dut)
    assert_seq_matches(dut, step.seq)
    assert step.itch_applied == 1
    assert_best(dut, ref.book)


@cocotb.test()
async def test_consecutive_packets_in_order(dut):
    load_and_verify_integrated_hash()
    ref = PacketSeqBookOracle()
    src, rng = await setup(dut)
    p1 = make_add(0x2000000000000001, SIDE_B, 10, 1)
    p2 = make_add(0x2000000000000002, SIDE_S, 20, 2)
    m1 = mold_with_session("BOOK000001", [p1], 100)
    m2 = mold_with_session("BOOK000001", [p2], 101)
    ref.on_validated_mold_payload(m1)
    await send_frame(dut, src, rng, build_frame(m1))
    await wait_book_cmds(dut, 1)
    ref.on_validated_mold_payload(m2)
    await send_frame(dut, src, rng, build_frame(m2))
    await wait_book_cmds(dut, 1)
    await wait_pipe_quiet(dut)
    assert read_book_current(dut)
    assert_best(dut, ref.book)


@cocotb.test()
async def test_multiple_messages_one_datagram(dut):
    load_and_verify_integrated_hash()
    ref = PacketSeqBookOracle()
    p1 = make_add(0x3000000000000001, SIDE_B, 5, 4)
    p2 = make_add(0x3000000000000002, SIDE_S, 15, 5)
    mold = mold_with_session("BOOK000001", [p1, p2], 200)
    ref.on_validated_mold_payload(mold)
    await send_packets(dut, [build_frame(mold)])
    await wait_book_cmds(dut, 2)
    assert_best(dut, ref.book)


@cocotb.test()
async def test_heartbeat_no_book_pulse(dut):
    load_and_verify_integrated_hash()
    ref = PacketSeqBookOracle()
    src, rng = await setup(dut)
    mold_data = mold_with_session("BOOK000001", [make_add(0x4000000000000001, SIDE_B, 1, 0)], 10)
    ref.on_validated_mold_payload(mold_data)
    await send_frame(dut, src, rng, build_frame(mold_data))
    await wait_book_cmds(dut, 1)
    hb = mold_with_session("BOOK000001", [], 11)
    ref.on_validated_mold_payload(hb)
    before = read_best(dut)
    await send_frame(dut, src, rng, build_frame(hb))
    await expect_no_rsp(dut, cycles=600)
    assert read_best(dut) == before
    assert read_book_current(dut)


@cocotb.test()
async def test_duplicate_datagram_suppresses_book(dut):
    load_and_verify_integrated_hash()
    ref = PacketSeqBookOracle()
    src, rng = await setup(dut)
    p = make_add(0x5000000000000001, SIDE_B, 40, 2)
    mold = mold_with_session("BOOK000001", [p], 50)
    ref.on_validated_mold_payload(mold)
    await send_frame(dut, src, rng, build_frame(mold))
    await wait_book_cmds(dut, 1)
    before = read_best(dut)
    dup = ref.on_validated_mold_payload(mold)
    assert dup.seq.duplicate
    await send_frame(dut, src, rng, build_frame(mold))
    await expect_no_rsp(dut, cycles=800)
    assert read_best(dut) == before
    assert_seq_matches(dut, dup.seq)


@cocotb.test()
async def test_missing_sequence_gap_suppresses_until_exact_expected(dut):
    load_and_verify_integrated_hash()
    ref = PacketSeqBookOracle()
    src, rng = await setup(dut)
    ref.on_validated_mold_payload(mold_with_session("BOOK000001", [make_add(0x6000000000000001, SIDE_B, 1, 1)], 10))
    await send_frame(
        dut, src, rng, build_frame(mold_with_session("BOOK000001", [make_add(0x6000000000000001, SIDE_B, 1, 1)], 10))
    )
    await wait_book_cmds(dut, 1)
    gap_mold = mold_with_session("BOOK000001", [make_add(0x6000000000000002, SIDE_B, 9, 2)], 20)
    gap_step = ref.on_validated_mold_payload(gap_mold)
    await send_frame(dut, src, rng, build_frame(gap_mold))
    await expect_no_rsp(dut, cycles=800)
    assert_seq_matches(dut, gap_step.seq)
    assert not read_book_current(dut)
    catch_mold = mold_with_session("BOOK000001", [make_add(0x6000000000000003, SIDE_S, 3, 3)], 11)
    ok_step = ref.on_validated_mold_payload(catch_mold)
    await send_frame(dut, src, rng, build_frame(catch_mold))
    await wait_book_cmds(dut, 1)
    assert read_book_current(dut)
    assert_best(dut, ref.book)


@cocotb.test()
async def test_out_of_order_is_duplicate_no_book(dut):
    load_and_verify_integrated_hash()
    ref = PacketSeqBookOracle()
    src, rng = await setup(dut)
    a = mold_with_session("BOOK000001", [make_add(0x7000000000000001, SIDE_B, 5, 1)], 5)
    b = mold_with_session("BOOK000001", [make_add(0x7000000000000002, SIDE_S, 6, 2)], 6)
    ref.on_validated_mold_payload(a)
    await send_frame(dut, src, rng, build_frame(a))
    await wait_book_cmds(dut, 1)
    ref.on_validated_mold_payload(b)
    await send_frame(dut, src, rng, build_frame(b))
    await wait_book_cmds(dut, 1)
    back = mold_with_session("BOOK000001", [make_add(0x7000000000000099, SIDE_B, 1, 0)], 6)
    step = ref.on_validated_mold_payload(back)
    await send_frame(dut, src, rng, build_frame(back))
    await expect_no_rsp(dut, cycles=800)
    assert step.seq.duplicate
    assert_seq_matches(dut, step.seq)


@cocotb.test()
async def test_session_change_suppresses_then_resync(dut):
    load_and_verify_integrated_hash()
    ref = PacketSeqBookOracle()
    src, rng = await setup(dut)
    sa = "BOOK000001"
    sb = "BOOK000002"
    ref.on_validated_mold_payload(mold_with_session(sa, [make_add(0x8000000000000001, SIDE_B, 1, 1)], 100))
    await send_frame(
        dut, src, rng, build_frame(mold_with_session(sa, [make_add(0x8000000000000001, SIDE_B, 1, 1)], 100))
    )
    await wait_book_cmds(dut, 1)
    chg = mold_with_session(sb, [make_add(0x8000000000000002, SIDE_S, 2, 2)], 5_000)
    chg_step = ref.on_validated_mold_payload(chg)
    await send_frame(dut, src, rng, build_frame(chg))
    await expect_no_rsp(dut, cycles=800)
    assert chg_step.seq.session_change
    assert not read_book_current(dut)
    ok = mold_with_session(sb, [make_add(0x8000000000000003, SIDE_S, 3, 3)], 5_001)
    ref.on_validated_mold_payload(ok)
    await send_frame(dut, src, rng, build_frame(ok))
    await wait_book_cmds(dut, 1)
    assert read_book_current(dut)
    assert_best(dut, ref.book)


@cocotb.test()
async def test_malformed_packets_no_seq_no_book(dut):
    load_and_verify_integrated_hash()
    ref = PacketSeqBookOracle()
    src, rng = await setup(dut)
    good = mold_with_session("BOOK000001", [make_add(0x9000000000000001, SIDE_B, 1, 0)], 1)
    ref.on_validated_mold_payload(good)
    await send_frame(dut, src, rng, build_frame(good))
    await wait_book_cmds(dut, 1)
    before_seq = read_seq_flags(dut)
    before_best = read_best(dut)
    # bad IPv4 checksum
    frame = build_frame(good)
    bad = bytearray(frame)
    bad[24:26] = b"\xDE\xAD"
    await send_frame(dut, src, rng, bytes(bad))
    trunc = build_frame(truncated_mold_datagram())
    await send_frame(dut, src, rng, trunc)
    await expect_no_rsp(dut, cycles=400)
    assert read_seq_flags(dut) == before_seq
    assert read_best(dut) == before_best


@cocotb.test()
async def test_reset_clears_seq_and_book(dut):
    load_and_verify_integrated_hash()
    ref = PacketSeqBookOracle()
    src, rng = await setup(dut)
    mold = mold_with_session("BOOK000001", [make_add(0xA000000000000001, SIDE_B, 10, 2)], 1)
    ref.on_validated_mold_payload(mold)
    await send_frame(dut, src, rng, build_frame(mold))
    await wait_book_cmds(dut, 1)
    dut.rst_n.value = 0
    await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)
    ref.reset_all()
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    assert not read_book_current(dut)
    assert not read_best(dut).bid_valid
    p = make_add(0xA000000000000002, SIDE_B, 5, 1)
    fresh = mold_with_session("BOOK000001", [p], 9_999)
    ref.on_validated_mold_payload(fresh)
    await send_frame(dut, src, rng, build_frame(fresh))
    await wait_book_cmds(dut, 1)
    assert read_book_current(dut)


@cocotb.test()
async def test_stale_suppresses_intermediate_updates(dut):
    load_and_verify_integrated_hash()
    ref = PacketSeqBookOracle()
    src, rng = await setup(dut)
    ref.on_validated_mold_payload(mold_with_session("BOOK000001", [make_add(0xB000000000000001, SIDE_B, 1, 1)], 1))
    await send_frame(
        dut, src, rng, build_frame(mold_with_session("BOOK000001", [make_add(0xB000000000000001, SIDE_B, 1, 1)], 1))
    )
    await wait_book_cmds(dut, 1)
    gap = mold_with_session("BOOK000001", [make_add(0xB000000000000002, SIDE_B, 99, 2)], 50)
    ref.on_validated_mold_payload(gap)
    await send_frame(dut, src, rng, build_frame(gap))
    mid = mold_with_session("BOOK000001", [make_add(0xB000000000000099, SIDE_S, 1, 3)], 51)
    # still stale / not exact expected — oracle suppresses
    ref.on_validated_mold_payload(mid)
    await send_frame(dut, src, rng, build_frame(mid))
    await expect_no_rsp(dut, cycles=500)
    assert not read_book_current(dut)


@cocotb.test()
async def test_randomized_stalls_in_order_stream(dut):
    load_and_verify_integrated_hash()
    ref = PacketSeqBookOracle()
    src, rng = await setup(dut)
    rng = random.Random(RANDOM_SEED ^ 0xA5A5)
    molds: List[bytes] = []
    seq = 1_000
    for i in range(6):
        p = make_add(0xC000000000000000 + i, SIDE_B if i % 2 == 0 else SIDE_S, 10 + i, i % 8)
        molds.append(mold_with_session("BOOK000001", [p], seq))
        ref.on_validated_mold_payload(molds[-1])
        seq += 1
    for mold in molds:
        await send_frame_heavy_stall(dut, src, rng, build_frame(mold))
        await wait_book_cmds(dut, 1)
    assert read_book_current(dut)
    assert_best(dut, ref.book)


@cocotb.test()
async def test_book_current_tracks_stale_transitions(dut):
    load_and_verify_integrated_hash()
    ref = PacketSeqBookOracle()
    src, rng = await setup(dut)
    assert not read_book_current(dut)
    mold = mold_with_session("BOOK000001", [make_add(0xD000000000000001, SIDE_B, 1, 0)], 42)
    step = ref.on_validated_mold_payload(mold)
    await send_frame(dut, src, rng, build_frame(mold))
    await wait_book_cmds(dut, 1)
    assert read_book_current(dut) == step.book_current
    gap = mold_with_session("BOOK000001", [make_add(0xD000000000000002, SIDE_B, 1, 1)], 99)
    g = ref.on_validated_mold_payload(gap)
    await send_frame(dut, src, rng, build_frame(gap))
    await wait_pipe_quiet(dut)
    assert read_book_current(dut) is False
    assert g.seq.stale


def _pre_sim_hash_gate() -> None:
    if os.environ.get("MD_BOOK_SEQ_HASH_GATE_ONLY") == "1":
        load_and_verify_integrated_hash()


_pre_sim_hash_gate()