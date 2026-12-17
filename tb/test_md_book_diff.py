# P01-S08-V1 — md_book BOOK_IMPL param vs scatter equivalence (preparation only).
"""Record comparable packet traces per BOOK_IMPL build; Makefile runs both images and
compares accepted book events, responses, best bid/ask, and ordering.

Execute only after engineering/results/P01-S08-I1.json publishes published_sha256 for
rtl/top/md_book.sv (frozen contract: parameter BOOK_IMPL=0 → book_param, 1 → scatter)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import cocotb
from cocotb.triggers import RisingEdge

from md_packet_seq_refmodel import PacketSeqBookOracle, SeqFlags
from test_md_book import (
    ORDER_CAP,
    SIDE_B,
    SIDE_S,
    ST_NO_SLOT,
    ST_UNKNOWN,
    assert_best,
    build_frame,
    expect_no_rsp,
    make_add,
    make_cancel,
    make_delete,
    make_exec_price,
    make_execute,
    make_replace,
    read_best,
    send_frame,
    setup,
    wait_book_cmds,
)
from test_md_book_seq import (
    mold_with_session,
    read_book_current,
    read_seq_flags,
    send_frame_heavy_stall,
    wait_pipe_quiet,
)
from test_md_rx_pipe import truncated_mold_datagram

RANDOM_SEED = int(os.environ.get("RANDOM_SEED", "20260421"))
PROJ = Path(__file__).resolve().parents[1]
RTL_PATH = PROJ / "rtl" / "top" / "md_book.sv"
IMPL_JSON = PROJ / "engineering" / "results" / "P01-S08-I1.json"


def load_and_verify_s08_hash() -> str:
    if not IMPL_JSON.is_file():
        raise FileNotFoundError(
            f"missing implementer result {IMPL_JSON}; "
            "execute only after P01-S08-I1 publishes published_sha256"
        )
    if not RTL_PATH.is_file():
        raise FileNotFoundError(f"missing RTL {RTL_PATH}")
    data = json.loads(IMPL_JSON.read_text(encoding="utf-8"))
    published = str(
        data.get("published_sha256") or data.get("sha256", {}).get("digest") or ""
    ).lower()
    if not published:
        raise KeyError("P01-S08-I1.json has no published_sha256")
    digest = hashlib.sha256(RTL_PATH.read_bytes()).hexdigest().lower()
    if digest != published:
        raise AssertionError(f"md_book.sv hash {digest} != published {published}")
    return digest


@dataclass
class TracePoint:
    tag: str
    kind: str  # book_rsp | suppressed | checkpoint
    rsp_status: Optional[int]
    overflow_sticky: int
    best: Dict[str, Any]
    book_current: bool
    seq: Dict[str, bool]


def _snap(dut, tag: str, kind: str, rsp_status: Optional[int] = None) -> TracePoint:
    b = read_best(dut)
    return TracePoint(
        tag=tag,
        kind=kind,
        rsp_status=rsp_status,
        overflow_sticky=int(dut.overflow_sticky.value),
        best={
            "bid_valid": b.bid_valid,
            "bid_price": b.bid_price,
            "bid_shares": b.bid_shares,
            "ask_valid": b.ask_valid,
            "ask_price": b.ask_price,
            "ask_shares": b.ask_shares,
        },
        book_current=read_book_current(dut),
        seq=asdict(read_seq_flags(dut)),
    )


async def _book_rsp(dut, tag: str) -> TracePoint:
    rsps = await wait_book_cmds(dut, 1)
    return _snap(dut, tag, "book_rsp", rsps[0].status)


async def _suppressed(dut, tag: str, cycles: int = 600) -> TracePoint:
    await expect_no_rsp(dut, cycles=cycles)
    await wait_pipe_quiet(dut, 16)
    return _snap(dut, tag, "suppressed", None)


async def run_shared_packet_scenarios(dut) -> List[TracePoint]:
    """One deterministic stream used for both BOOK_IMPL simulator images."""
    trace: List[TracePoint] = []
    ref = PacketSeqBookOracle()
    src, rng = await setup(dut)
    seq = 1_000

    def alloc_first_seq(message_count: int = 1) -> int:
        """Next datagram first_sequence; advance by ITCH message count (MoldUDP64 data)."""
        nonlocal seq
        s = seq
        seq += message_count
        return s

    async def send_mold(mold: bytes, heavy: bool = False) -> None:
        ref.on_validated_mold_payload(mold)
        frame = build_frame(mold)
        if heavy:
            await send_frame_heavy_stall(dut, src, rng, frame)
        else:
            await send_frame(dut, src, rng, frame)

    # Baseline add + best bid
    p_add = make_add(0x1000000000000001, SIDE_B, 120, 7)
    await send_mold(mold_with_session("BOOK000001", [p_add], alloc_first_seq(1)))
    trace.append(await _book_rsp(dut, "add_best_bid"))
    assert_best(dut, ref.book)

    # Execute
    await send_mold(mold_with_session("BOOK000001", [make_execute(0x1000000000000001, 50)], alloc_first_seq(1)))
    trace.append(await _book_rsp(dut, "execute"))
    assert_best(dut, ref.book)

    # Execute-with-price (add ask, exec-price)
    await send_mold(mold_with_session("BOOK000001", [make_add(0x2000000000000002, SIDE_S, 90, 2)], alloc_first_seq(1)))
    trace.append(await _book_rsp(dut, "add_ask"))
    await send_mold(
        mold_with_session("BOOK000001", [make_exec_price(0x2000000000000002, 40, 2, "Y")], alloc_first_seq(1))
    )
    trace.append(await _book_rsp(dut, "execute_with_price"))
    assert_best(dut, ref.book)

    # Cancel + delete
    await send_mold(mold_with_session("BOOK000001", [make_add(0x3000000000000003, SIDE_B, 80, 1)], alloc_first_seq(1)))
    trace.append(await _book_rsp(dut, "add_cancel_target"))
    await send_mold(mold_with_session("BOOK000001", [make_cancel(0x3000000000000003, 30)], alloc_first_seq(1)))
    trace.append(await _book_rsp(dut, "cancel"))
    await send_mold(mold_with_session("BOOK000001", [make_add(0x3000000000000004, SIDE_S, 60, 3)], alloc_first_seq(1)))
    trace.append(await _book_rsp(dut, "add_delete_target"))
    await send_mold(mold_with_session("BOOK000001", [make_delete(0x3000000000000004)], alloc_first_seq(1)))
    trace.append(await _book_rsp(dut, "delete"))
    assert_best(dut, ref.book)

    # Replace
    await send_mold(mold_with_session("BOOK000001", [make_add(0x4000000000000005, SIDE_B, 100, 2)], alloc_first_seq(1)))
    trace.append(await _book_rsp(dut, "add_replace_orig"))
    await send_mold(
        mold_with_session(
            "BOOK000001", [make_replace(0x4000000000000005, 0x4000000000000006, 70, 9)], alloc_first_seq(1)
        )
    )
    trace.append(await _book_rsp(dut, "replace"))
    assert read_best(dut).bid_price == 9

    # Multiple ITCH messages in one datagram
    p1 = make_add(0x5000000000000007, SIDE_B, 10, 5)
    p2 = make_add(0x5000000000000008, SIDE_S, 20, 6)
    mold_multi = mold_with_session("BOOK000001", [p1, p2], alloc_first_seq(2))
    await send_mold(mold_multi)
    trace.append(await _book_rsp(dut, "multi_msg_first"))
    trace.append(await _book_rsp(dut, "multi_msg_second"))
    assert_best(dut, ref.book)

    # Multiple Ethernet packets (same session, consecutive seq)
    await send_mold(mold_with_session("BOOK000001", [make_add(0x6000000000000009, SIDE_B, 15, 4)], alloc_first_seq(1)))
    trace.append(await _book_rsp(dut, "packet_two_first"))
    await send_mold(mold_with_session("BOOK000001", [make_add(0x600000000000000A, SIDE_S, 25, 2)], alloc_first_seq(1)))
    trace.append(await _book_rsp(dut, "packet_two_second"))
    assert_best(dut, ref.book)

    # Best bid / ask across several bins
    specs = [
        (0x7000000000000001, SIDE_B, 100, 3),
        (0x7000000000000002, SIDE_B, 200, 12),
        (0x7000000000000003, SIDE_B, 50, 15),
        (0x7000000000000004, SIDE_S, 80, 1),
        (0x7000000000000005, SIDE_S, 40, 8),
    ]
    pls = [make_add(r, s, sh, px) for r, s, sh, px in specs]
    await send_mold(mold_with_session("BOOK000001", pls, alloc_first_seq(len(pls))))
    for i in range(len(pls)):
        trace.append(await _book_rsp(dut, f"best_bins_{i}"))
    best = read_best(dut)
    assert best.bid_price == 15 and best.ask_price == 1
    assert_best(dut, ref.book)

    # Invalid reference
    await send_mold(mold_with_session("BOOK000001", [make_execute(0xDEADBEEF00000001, 1)], alloc_first_seq(1)))
    pt = await _book_rsp(dut, "unknown_order")
    assert pt.rsp_status == ST_UNKNOWN
    assert_best(dut, ref.book)

    # Capacity exhaustion (17th order)
    cap_pls = []
    for i in range(ORDER_CAP):
        ref_cap = 0x8000000000000000 + i
        cap_pls.append(make_add(ref_cap, SIDE_B, 1 + i, i % 16))
    await send_mold(mold_with_session("BOOK000001", cap_pls, alloc_first_seq(len(cap_pls))))
    for i in range(ORDER_CAP):
        trace.append(await _book_rsp(dut, f"cap_fill_{i}"))
    before_over = read_best(dut)
    over = make_add(0x80000000000000FF, SIDE_B, 9, 0)
    await send_mold(mold_with_session("BOOK000001", [over], alloc_first_seq(1)))
    pt = await _book_rsp(dut, "cap_reject")
    assert pt.rsp_status == ST_NO_SLOT
    assert read_best(dut) == before_over
    assert int(dut.overflow_sticky.value) == 1

    # Near-max per-level quantity packing (both impls must agree; may not reach status 11 at packet depth)
    dut.rst_n.value = 0
    await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)
    ref.reset_all()
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    seq = 20_000
    heavy_pls = [make_add(0x9000000000000000 + i, SIDE_B, 0xFFFF_FFFF, 3) for i in range(ORDER_CAP)]
    await send_mold(mold_with_session("BOOK000001", heavy_pls, alloc_first_seq(len(heavy_pls))), heavy=True)
    for i in range(ORDER_CAP):
        trace.append(await _book_rsp(dut, f"qty_pack_{i}"))
    trace.append(_snap(dut, "qty_pack_checkpoint", "checkpoint"))

    # Sequence / malformed / stale policy (md_book header contract)
    dut.rst_n.value = 0
    await RisingEdge(dut.clk)
    ref.reset_all()
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    seq = 30_000

    good_seq = alloc_first_seq(1)
    good = mold_with_session("BOOK000001", [make_add(0xA000000000000001, SIDE_B, 1, 0)], good_seq)
    await send_mold(good)
    trace.append(await _book_rsp(dut, "seq_good"))
    before_seq = read_seq_flags(dut)
    before_best = read_best(dut)
    frame = build_frame(good)
    bad = bytearray(frame)
    bad[24:26] = b"\xDE\xAD"
    await send_frame(dut, src, rng, bytes(bad))
    await send_frame(dut, src, rng, build_frame(truncated_mold_datagram()))
    trace.append(await _suppressed(dut, "malformed_no_book"))
    assert read_seq_flags(dut) == before_seq
    assert read_best(dut) == before_best

    gap = mold_with_session("BOOK000001", [make_add(0xA000000000000002, SIDE_B, 9, 2)], good_seq + 50)
    await send_frame(dut, src, rng, build_frame(gap))
    trace.append(await _suppressed(dut, "seq_gap"))
    assert not read_book_current(dut)

    catch = mold_with_session("BOOK000001", [make_add(0xA000000000000003, SIDE_S, 3, 3)], good_seq + 1)
    await send_mold(catch)
    trace.append(await _book_rsp(dut, "seq_resync"))
    assert read_book_current(dut)
    seq = good_seq + 2

    # Duplicate datagram — no book pulse
    dup_seq = good_seq + 2
    dup = mold_with_session("BOOK000001", [make_add(0xB000000000000001, SIDE_B, 40, 2)], dup_seq)
    await send_mold(dup)
    trace.append(await _book_rsp(dut, "dup_baseline"))
    await send_mold(dup)
    trace.append(await _suppressed(dut, "duplicate_suppressed"))
    seq = dup_seq + 1

    # Backpressure on an in-order mini stream
    for j in range(5):
        mold = mold_with_session(
            "BOOK000001",
            [make_add(0xC000000000000000 + j, SIDE_B if j % 2 == 0 else SIDE_S, 10 + j, j % 8)],
            alloc_first_seq(1),
        )
        await send_mold(mold, heavy=True)
        trace.append(await _book_rsp(dut, f"stall_{j}"))
    assert read_book_current(dut)

    # Reset clears book + seq; fresh first datagram
    dut.rst_n.value = 0
    await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)
    ref.reset_all()
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    trace.append(_snap(dut, "post_reset_idle", "checkpoint"))
    assert not read_book_current(dut)
    seq = 99_999
    fresh = mold_with_session("BOOK000001", [make_add(0xD000000000000001, SIDE_B, 5, 1)], alloc_first_seq(1))
    await send_mold(fresh)
    trace.append(await _book_rsp(dut, "post_reset_add"))
    assert read_book_current(dut)

    return trace


def trace_to_dict(points: List[TracePoint], digest: str) -> Dict[str, Any]:
    return {
        "book_impl": int(os.environ.get("BOOK_IMPL", "0")),
        "random_seed": RANDOM_SEED,
        "md_book_sha256": digest,
        "events": [asdict(p) for p in points],
    }


def write_trace(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def compare_trace_files(path_a: Path, path_b: Path) -> None:
    a = json.loads(path_a.read_text(encoding="utf-8"))
    b = json.loads(path_b.read_text(encoding="utf-8"))
    if a.get("md_book_sha256") != b.get("md_book_sha256"):
        raise AssertionError("md_book SHA mismatch between trace recordings")
    if a.get("random_seed") != b.get("random_seed"):
        raise AssertionError("random_seed mismatch between trace recordings")
    ev_a, ev_b = a.get("events", []), b.get("events", [])
    assert len(ev_a) == len(ev_b), f"event count {len(ev_a)} vs {len(ev_b)}"
    for i, (ea, eb) in enumerate(zip(ev_a, ev_b)):
        key_fields = ("tag", "kind", "rsp_status", "overflow_sticky", "best", "book_current", "seq")
        pa = {k: ea.get(k) for k in key_fields}
        pb = {k: eb.get(k) for k in key_fields}
        if pa != pb:
            raise AssertionError(f"trace diverged at index {i} tag={ea.get('tag')!r}: param={pa} scatter={pb}")
    assert a.get("book_impl") != b.get("book_impl"), "compare expects param (0) and scatter (1) recordings"


@cocotb.test()
async def test_record_md_book_diff_trace(dut):
    digest = load_and_verify_s08_hash()
    points = await run_shared_packet_scenarios(dut)
    out = os.environ.get("MD_BOOK_DIFF_TRACE_FILE")
    assert out, "MD_BOOK_DIFF_TRACE_FILE must be set by Makefile.bookdiff"
    write_trace(Path(out), trace_to_dict(points, digest))
    dut._log.info("Recorded %d trace points for BOOK_IMPL=%s → %s", len(points), os.environ.get("BOOK_IMPL"), out)


def _pre_sim_hash_gate() -> None:
    if os.environ.get("MD_BOOK_DIFF_HASH_GATE_ONLY") == "1":
        load_and_verify_s08_hash()


_pre_sim_hash_gate()


def _cli_compare() -> None:
    if len(sys.argv) >= 3 and sys.argv[1] == "--compare":
        compare_trace_files(Path(sys.argv[2]), Path(sys.argv[3]))
        print("md_book_diff traces match (param vs scatter)")
        return
    print("usage: test_md_book_diff.py --compare <param_trace.json> <scatter_trace.json>", file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__" and "--compare" in sys.argv:
    _cli_compare()