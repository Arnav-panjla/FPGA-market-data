# P01-S12-V1 — md_book parser × book integration matrix (preparation only).
"""
Independent end-to-end packet tests for four integrated builds:
  PARSER_IMPL 0 + BOOK_IMPL 0, 1, 2
  PARSER_IMPL 1 + BOOK_IMPL 0

Frozen contract (even if RTL is not updated yet):
  BOOK_IMPL 0 → book_param; 1 → book_param_scatter; 2 → book_slot_ram (default 0).
  PARSER_IMPL 0 → eth_ipv4_udp_rx; 1 → eth_ipv4_udp_rx_csum_inc (default 0).

BOOK_IMPL 2 may take ORDER_CAP+2 cycles per command; compare committed rsp_status,
overflow_sticky, best bid/ask, and book_current — not cycle-by-cycle traces.

Execute only after engineering/results/P01-S12-I1.json exists. Published SHA-256 is
required for each changed integration top (rtl/top/md_book.sv, rtl/top/md_rx_pipe.sv)
listed in files_changed. All other compile sources are hashed from disk at run time
and recorded; missing JSON digests for unchanged parsers or books are not an error.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cocotb
from cocotb.triggers import RisingEdge

from md_packet_seq_refmodel import PacketSeqBookOracle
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
)
from test_md_book_seq import (
    mold_with_session,
    read_book_current,
    send_frame_heavy_stall,
    wait_pipe_quiet,
)

RANDOM_SEED = int(os.environ.get("RANDOM_SEED", "20260421"))
PROJ = Path(__file__).resolve().parents[1]
IMPL_JSON = PROJ / "engineering" / "results" / "P01-S12-I1.json"

PUBLISHED_GATE_PATHS: Tuple[str, ...] = (
    "rtl/top/md_book.sv",
    "rtl/top/md_rx_pipe.sv",
)

INTEGRATION_SOURCES: Tuple[str, ...] = (
    "rtl/top/md_book.sv",
    "rtl/top/md_rx_pipe.sv",
    "rtl/network/eth_ipv4_udp_rx.sv",
    "rtl/network/eth_ipv4_udp_rx_csum_inc.sv",
    "rtl/itch/moldudp64_rx.sv",
    "rtl/itch/itch_rx.sv",
    "rtl/itch/seq_track.sv",
    "rtl/orderbook/book_param.sv",
    "rtl/orderbook/book_param_scatter.sv",
    "rtl/orderbook/book_slot_ram.sv",
)

_GATE_OK = False
_RECORDED_HASHES: Dict[str, str] = {}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def _expected_digest(data: dict, rel: str) -> str:
    pub = data.get("published_sha256")
    if isinstance(pub, dict) and rel in pub:
        return str(pub[rel]).lower()
    if isinstance(pub, str) and rel.endswith("md_book.sv"):
        return pub.lower()
    sha = data.get("sha256") or {}
    if isinstance(sha, dict):
        for key in ("digests", "paths", "files"):
            tbl = sha.get(key)
            if isinstance(tbl, dict) and rel in tbl:
                entry = tbl[rel]
                if isinstance(entry, dict) and entry.get("digest"):
                    return str(entry["digest"]).lower()
                return str(entry).lower()
        digest = sha.get("digest")
        if digest and rel == data.get("sha256_path", "rtl/top/md_book.sv"):
            return str(digest).lower()
    for key in ("integration_sources", "read_only_dependencies", "sources"):
        items = data.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            path = item.get("path")
            if path != rel:
                continue
            d = item.get("sha256") or item.get("digest")
            if d:
                return str(d).lower()
    rtl_tbl = data.get("rtl_sha256_at_closure") or {}
    if isinstance(rtl_tbl, dict) and rel in rtl_tbl:
        ent = rtl_tbl[rel]
        if isinstance(ent, dict):
            return str(ent.get("expected") or ent.get("digest") or "").lower()
    raise KeyError(f"P01-S12-I1.json has no published SHA-256 for {rel!r}")


def _normalize_repo_path(entry: str) -> str:
    p = entry.strip().replace("\\", "/")
    while p.startswith("../"):
        p = p[3:]
    if p.startswith("01-fpga-market-data/"):
        p = p[len("01-fpga-market-data/") :]
    return p


def _files_changed_set(data: dict) -> set[str]:
    raw = data.get("files_changed")
    if not isinstance(raw, list):
        return set()
    return {_normalize_repo_path(str(x)) for x in raw if str(x).strip()}


def load_and_verify_s12_hash() -> Dict[str, str]:
    """Gate on published digests for changed tops; record runtime hashes for all sources."""
    global _GATE_OK, _RECORDED_HASHES
    if _GATE_OK and _RECORDED_HASHES:
        return dict(_RECORDED_HASHES)

    snap = Path(os.environ.get("P01_S12_I1_SNAPSHOT", str(IMPL_JSON)))
    if not snap.is_file():
        raise FileNotFoundError(
            f"missing implementer result {snap}; "
            "execute only after P01-S12-I1 publishes integration closure"
        )
    data = json.loads(snap.read_text(encoding="utf-8"))
    changed = _files_changed_set(data)
    recorded: Dict[str, str] = {}

    for rel in INTEGRATION_SOURCES:
        path = PROJ / rel
        if not path.is_file():
            raise FileNotFoundError(f"missing RTL {path}")
        actual = sha256_file(path)
        recorded[rel] = actual

        if rel in PUBLISHED_GATE_PATHS and rel in changed:
            try:
                expected = _expected_digest(data, rel)
            except KeyError as exc:
                raise KeyError(
                    f"{rel} is in files_changed but P01-S12-I1.json has no published SHA-256 for it"
                ) from exc
            if actual != expected:
                raise AssertionError(f"{rel} hash {actual} != published {expected}")

    verified_tops = [p for p in PUBLISHED_GATE_PATHS if p in changed]
    if not verified_tops:
        raise KeyError(
            "P01-S12-I1 files_changed lists no integration tops "
            f"({', '.join(PUBLISHED_GATE_PATHS)}); nothing to gate"
        )

    _GATE_OK = True
    _RECORDED_HASHES = recorded
    md = recorded["rtl/top/md_book.sv"]
    pipe = recorded["rtl/top/md_rx_pipe.sv"]
    if hasattr(cocotb, "log"):
        cocotb.log.info(
            "GATE_OK P01-S12-I1 parser=%s book=%s md_book=%s md_rx_pipe=%s gated=%s",
            os.environ.get("PARSER_IMPL", "0"),
            os.environ.get("BOOK_IMPL", "0"),
            md,
            pipe,
            ",".join(verified_tops),
        )
    return dict(recorded)


def gate_main() -> int:
    try:
        hashes = load_and_verify_s12_hash()
    except (FileNotFoundError, KeyError, AssertionError) as exc:
        print(f"GATE_FAIL: {exc}", file=sys.stderr)
        return 1
    print(f"GATE_OK P01-S12-I1 recorded {len(hashes)} integration source hashes")
    print(f"  md_book.sv    {hashes['rtl/top/md_book.sv']}")
    print(f"  md_rx_pipe.sv {hashes['rtl/top/md_rx_pipe.sv']}")
    return 0


def book_impl() -> int:
    return int(os.environ.get("BOOK_IMPL", "0"))


def parser_impl() -> int:
    return int(os.environ.get("PARSER_IMPL", "0"))


def book_cmd_timeout(n: int) -> int:
    """BOOK_IMPL 2 needs room for ORDER_CAP+2 (replace +1) per accepted command."""
    if book_impl() == 2:
        per = (ORDER_CAP + 4) * 12
        return max(600_000, n * per + 150_000)
    return max(200_000, n * 8_000)


def _slot_commit_tracking(book) -> Tuple[bool, bool]:
    valid = int(book.cmd_valid.value)
    ready = int(book.cmd_ready.value)
    seen_accept = bool(valid and ready)
    saw_ready_low = bool(valid and not ready)
    return seen_accept, saw_ready_low


async def wait_book_cmds(dut, n: int, timeout: Optional[int] = None) -> List["RspSnap"]:
    from test_md_book import RspSnap

    limit = timeout if timeout is not None else book_cmd_timeout(n)
    if book_impl() == 2:
        book = dut.u_book
        out: List[RspSnap] = []
        seen_accept, saw_ready_low = _slot_commit_tracking(book)
        for _ in range(limit):
            await RisingEdge(dut.clk)
            valid = int(book.cmd_valid.value)
            ready = int(book.cmd_ready.value)
            if valid and ready:
                seen_accept = True
            if seen_accept and not ready:
                saw_ready_low = True
            if saw_ready_low and ready:
                out.append(RspSnap(int(dut.rsp_status.value)))
                if len(out) >= n:
                    return out
                if valid:
                    saw_ready_low = False
                else:
                    seen_accept = False
                    saw_ready_low = False
        raise AssertionError(
            f"expected {n} slot-RAM commits, got {len(out)} (BOOK_IMPL=2)"
        )

    out: List[RspSnap] = []
    prev_fire = False
    for _ in range(limit):
        await RisingEdge(dut.clk)
        fire = int(dut.u_book.cmd_valid.value) and int(dut.u_book.cmd_ready.value)
        if fire and not prev_fire:
            await RisingEdge(dut.clk)
            out.append(RspSnap(int(dut.rsp_status.value)))
            if len(out) >= n:
                return out
        prev_fire = fire
    raise AssertionError(f"expected {n} book commands, got {len(out)} (BOOK_IMPL={book_impl()})")


@dataclass
class ConfigCheckpoint:
    tag: str
    kind: str
    rsp_status: Optional[int]
    overflow_sticky: int
    best: Dict[str, Any]
    book_current: bool
    parser_impl: int
    book_impl: int


def _snap(dut, tag: str, kind: str, rsp_status: Optional[int] = None) -> ConfigCheckpoint:
    b = read_best(dut)
    return ConfigCheckpoint(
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
        parser_impl=parser_impl(),
        book_impl=book_impl(),
    )


async def _suppressed(dut, tag: str, cycles: int = 600) -> ConfigCheckpoint:
    await expect_no_rsp(dut, cycles=cycles)
    await wait_pipe_quiet(dut, 16)
    return _snap(dut, tag, "suppressed", None)


async def run_config_packet_scenarios(dut) -> List[ConfigCheckpoint]:
    """Deterministic packet stream — same stimulus for all four integration builds."""
    trace: List[ConfigCheckpoint] = []
    ref = PacketSeqBookOracle()
    src, rng = await setup(dut)
    seq = 1_000

    def alloc_first_seq(message_count: int = 1) -> int:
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

    async def book_rsp(tag: str) -> None:
        rsps = await wait_book_cmds(dut, 1)
        trace.append(_snap(dut, tag, "book_rsp", rsps[0].status))
        assert_best(dut, ref.book)

    p_add = make_add(0x1000000000000001, SIDE_B, 120, 7)
    await send_mold(mold_with_session("BOOK000001", [p_add], alloc_first_seq(1)))
    await book_rsp("add")

    await send_mold(
        mold_with_session("BOOK000001", [make_execute(0x1000000000000001, 50)], alloc_first_seq(1))
    )
    await book_rsp("execute")

    await send_mold(mold_with_session("BOOK000001", [make_add(0x2000000000000002, SIDE_S, 90, 2)], alloc_first_seq(1)))
    await book_rsp("add_ask")
    await send_mold(
        mold_with_session("BOOK000001", [make_exec_price(0x2000000000000002, 40, 2, "Y")], alloc_first_seq(1))
    )
    await book_rsp("execute_with_price")

    await send_mold(mold_with_session("BOOK000001", [make_add(0x3000000000000003, SIDE_B, 80, 1)], alloc_first_seq(1)))
    await book_rsp("add_cancel_target")
    await send_mold(mold_with_session("BOOK000001", [make_cancel(0x3000000000000003, 30)], alloc_first_seq(1)))
    await book_rsp("cancel")
    await send_mold(mold_with_session("BOOK000001", [make_add(0x3000000000000004, SIDE_S, 60, 3)], alloc_first_seq(1)))
    await book_rsp("add_delete_target")
    await send_mold(mold_with_session("BOOK000001", [make_delete(0x3000000000000004)], alloc_first_seq(1)))
    await book_rsp("delete")

    await send_mold(mold_with_session("BOOK000001", [make_add(0x4000000000000005, SIDE_B, 100, 2)], alloc_first_seq(1)))
    await book_rsp("add_replace_orig")
    await send_mold(
        mold_with_session(
            "BOOK000001", [make_replace(0x4000000000000005, 0x4000000000000006, 70, 9)], alloc_first_seq(1)
        )
    )
    await book_rsp("replace")
    assert read_best(dut).bid_price == 9

    p1 = make_add(0x5000000000000007, SIDE_B, 10, 5)
    p2 = make_add(0x5000000000000008, SIDE_S, 20, 6)
    await send_mold(mold_with_session("BOOK000001", [p1, p2], alloc_first_seq(2)))
    rsps2 = await wait_book_cmds(dut, 2)
    trace.append(_snap(dut, "two_messages_first", "book_rsp", rsps2[0].status))
    trace.append(_snap(dut, "two_messages_second", "book_rsp", rsps2[1].status))
    assert_best(dut, ref.book)

    await send_mold(mold_with_session("BOOK000001", [make_add(0x6000000000000009, SIDE_B, 15, 4)], alloc_first_seq(1)))
    await book_rsp("two_packets_first")
    await send_mold(mold_with_session("BOOK000001", [make_add(0x600000000000000A, SIDE_S, 25, 2)], alloc_first_seq(1)))
    await book_rsp("two_packets_second")

    await send_mold(mold_with_session("BOOK000001", [make_execute(0xDEADBEEF00000001, 1)], alloc_first_seq(1)))
    rsps = await wait_book_cmds(dut, 1)
    pt = _snap(dut, "bad_reference", "book_rsp", rsps[0].status)
    assert pt.rsp_status == ST_UNKNOWN
    trace.append(pt)
    assert_best(dut, ref.book)

    cap_pls = [make_add(0x8000000000000000 + i, SIDE_B, 1 + i, i % 16) for i in range(ORDER_CAP)]
    await send_mold(mold_with_session("BOOK000001", cap_pls, alloc_first_seq(len(cap_pls))))
    await wait_book_cmds(dut, ORDER_CAP)
    before_over = read_best(dut)
    over = make_add(0x80000000000000FF, SIDE_B, 9, 0)
    await send_mold(mold_with_session("BOOK000001", [over], alloc_first_seq(1)))
    rsps = await wait_book_cmds(dut, 1)
    pt = _snap(dut, "capacity", "book_rsp", rsps[0].status)
    assert pt.rsp_status == ST_NO_SLOT
    trace.append(pt)
    assert read_best(dut) == before_over
    assert int(dut.overflow_sticky.value) == 1

    dut.rst_n.value = 0
    await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)
    ref.reset_all()
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    seq = 30_000

    good_seq = alloc_first_seq(1)
    good = mold_with_session("BOOK000001", [make_add(0xA000000000000001, SIDE_B, 1, 0)], good_seq)
    await send_mold(good)
    await book_rsp("seq_baseline")

    gap = mold_with_session("BOOK000001", [make_add(0xA000000000000002, SIDE_B, 9, 2)], good_seq + 50)
    await send_frame(dut, src, rng, build_frame(gap))
    ref.on_validated_mold_payload(gap)
    trace.append(await _suppressed(dut, "sequence_gap"))
    assert not read_book_current(dut)

    catch = mold_with_session("BOOK000001", [make_add(0xA000000000000003, SIDE_S, 3, 3)], good_seq + 1)
    await send_mold(catch)
    await book_rsp("sequence_resync")
    seq = good_seq + 2

    dup_seq = good_seq + 2
    dup = mold_with_session("BOOK000001", [make_add(0xB000000000000001, SIDE_B, 40, 2)], dup_seq)
    await send_mold(dup)
    await book_rsp("dup_baseline")
    await send_mold(dup)
    trace.append(await _suppressed(dut, "duplicate"))
    seq = dup_seq + 1

    for j in range(5):
        mold = mold_with_session(
            "BOOK000001",
            [make_add(0xC000000000000000 + j, SIDE_B if j % 2 == 0 else SIDE_S, 10 + j, j % 8)],
            alloc_first_seq(1),
        )
        await send_mold(mold, heavy=True)
        await book_rsp(f"backpressure_{j}")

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
    await book_rsp("reset_fresh_add")

    return trace


def checkpoint_payload(points: List[ConfigCheckpoint], hashes: Dict[str, str]) -> Dict[str, Any]:
    return {
        "task_id": "P01-S12-V1",
        "parser_impl": parser_impl(),
        "book_impl": book_impl(),
        "random_seed": RANDOM_SEED,
        "md_book_sha256": hashes["rtl/top/md_book.sv"],
        "source_hashes": hashes,
        "checkpoints": [asdict(p) for p in points],
    }


@cocotb.test()
async def test_md_book_integration_config(dut):
    hashes = load_and_verify_s12_hash()
    points = await run_config_packet_scenarios(dut)
    out = os.environ.get("MD_BOOK_CONFIG_TRACE_FILE")
    if out:
        path = Path(out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(checkpoint_payload(points, hashes), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    dut._log.info(
        "P01-S12-V1 config PASS parser=%d book=%d checkpoints=%d",
        parser_impl(),
        book_impl(),
        len(points),
    )


def _pre_sim_hash_gate() -> None:
    if os.environ.get("MD_BOOK_CONFIG_HASH_GATE_ONLY") == "1":
        load_and_verify_s12_hash()


_pre_sim_hash_gate()


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "hash-gate":
        raise SystemExit(gate_main())
    print("usage: test_md_book_configs.py hash-gate", file=sys.stderr)
    raise SystemExit(2)