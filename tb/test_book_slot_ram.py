# P01-S10-V2 — book_slot_ram vs book_param committed-result equivalence (preparation only).
"""
Functional reference is rtl/orderbook/book_param.sv (u_ref). DUT is book_slot_ram (u_slot).
Compare overflow_sticky, rsp_*, level arrays, and best bid/ask after each command commits.
Do not diff cycle-by-cycle internal state. Slot-RAM holds cmd_ready low for about ORDER_CAP+2
cycles per command (+1 when replace writes two slot addresses).

Execute only after engineering/results/P01-S10-I2.json publishes SHA-256 for
rtl/orderbook/book_slot_ram.sv. Does not assert 30/18/19 md_book pipeline latency.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import List

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge

PROJ = Path(__file__).resolve().parents[1]
IMPL_JSON = PROJ / "engineering" / "results" / "P01-S10-I2.json"
RTL_SLOT_RAM = PROJ / "rtl" / "orderbook" / "book_slot_ram.sv"

ORDER_CAP = int(os.environ.get("ORDER_CAP", "4"))
WINDOW = int(os.environ.get("WINDOW", "4"))
CLK_PERIOD_NS = 10
K_MAX_PRICE = 2_000_000_000

OP_ADD = 0
OP_EXECUTE = 1
OP_EXEC_PX = 2
OP_CANCEL = 3
OP_DELETE = 4
OP_REPLACE = 5

ST_OK = 0
ST_DUP_ID = 1
ST_UNKNOWN = 2
ST_ZERO = 3
ST_EXCESS = 4
ST_DUP_REPL = 5
ST_BAD_SIDE = 6
ST_PRICE_MAX = 8
ST_PRICE_WIN = 9
ST_NO_SLOT = 10
ST_LEVEL_WRAP = 11

SIDE_B = ord("B")
SIDE_S = ord("S")

_GATE_OK = False
_RECORDED_HASH: str | None = None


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
    if isinstance(pub, str) and rel.endswith("book_slot_ram.sv"):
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
        if rel in sha:
            return str(sha[rel]).lower()
    rtl_tbl = data.get("rtl_sha256_at_closure") or {}
    if isinstance(rtl_tbl, dict) and rel in rtl_tbl:
        ent = rtl_tbl[rel]
        if isinstance(ent, dict):
            return str(ent.get("expected") or ent.get("digest") or "").lower()
    alt = data.get("book_slot_ram_sha256")
    if alt:
        return str(alt).lower()
    raise KeyError(f"P01-S10-I2.json has no published SHA-256 for {rel!r}")


def load_and_verify_s10_i2_hash() -> str:
    global _GATE_OK, _RECORDED_HASH
    if _GATE_OK and _RECORDED_HASH:
        return _RECORDED_HASH

    snap = Path(os.environ.get("P01_S10_I2_SNAPSHOT", str(IMPL_JSON)))
    if not snap.is_file():
        raise FileNotFoundError(
            f"missing implementer result {snap}; execute only after P01-S10-I2 publishes hashes"
        )
    if not RTL_SLOT_RAM.is_file():
        raise FileNotFoundError(f"missing RTL {RTL_SLOT_RAM}")

    rel = "rtl/orderbook/book_slot_ram.sv"
    data = json.loads(snap.read_text(encoding="utf-8"))
    expected = _expected_digest(data, rel)
    actual = sha256_file(RTL_SLOT_RAM)
    if actual != expected:
        raise AssertionError(f"{rel} hash {actual} != published {expected}")

    _GATE_OK = True
    _RECORDED_HASH = actual
    if hasattr(cocotb, "log"):
        cocotb.log.info("GATE_OK P01-S10-I2 book_slot_ram sha256=%s", actual)
    return actual


def gate_main() -> int:
    try:
        digest = load_and_verify_s10_i2_hash()
    except (FileNotFoundError, KeyError, AssertionError) as exc:
        print(f"GATE_FAIL: {exc}", file=sys.stderr)
        return 1
    print(f"GATE_OK P01-S10-I2 book_slot_ram sha256={digest}")
    return 0


@dataclass
class Best:
    bid_valid: bool
    bid_price: int
    bid_shares: int
    ask_valid: bool
    ask_price: int
    ask_shares: int


@dataclass
class CommitSnap:
    rsp_valid: bool
    status: int
    display_valid: bool
    display_price: int
    remaining: int
    removed: bool
    exec_valid: bool
    exec_price: int
    printable: bool
    sticky: bool
    bids: List[int]
    asks: List[int]
    best: Best


def _unpack_lsb(vec: int, idx: int, width: int) -> int:
    mask = (1 << width) - 1
    return (vec >> (idx * width)) & mask


def read_commit(book) -> CommitSnap:
    bid_vec = int(book.bid_shares.value)
    ask_vec = int(book.ask_shares.value)
    bids = [_unpack_lsb(bid_vec, i, 64) for i in range(WINDOW)]
    asks = [_unpack_lsb(ask_vec, i, 64) for i in range(WINDOW)]
    return CommitSnap(
        rsp_valid=bool(book.rsp_valid.value),
        status=int(book.rsp_status.value),
        display_valid=bool(book.rsp_display_valid.value),
        display_price=int(book.rsp_display_price.value),
        remaining=int(book.rsp_remaining.value),
        removed=bool(book.rsp_removed.value),
        exec_valid=bool(book.rsp_exec_valid.value),
        exec_price=int(book.rsp_exec_price.value),
        printable=bool(book.rsp_printable.value),
        sticky=bool(book.overflow_sticky.value),
        bids=bids,
        asks=asks,
        best=Best(
            bid_valid=bool(book.best_bid_valid.value),
            bid_price=int(book.best_bid_price.value),
            bid_shares=int(book.best_bid_shares.value),
            ask_valid=bool(book.best_ask_valid.value),
            ask_price=int(book.best_ask_price.value),
            ask_shares=int(book.best_ask_shares.value),
        ),
    )


def assert_committed_equal(ref: CommitSnap, slot: CommitSnap, tag: str) -> None:
    for field in (
        "rsp_valid",
        "status",
        "display_valid",
        "display_price",
        "remaining",
        "removed",
        "exec_valid",
        "exec_price",
        "printable",
        "sticky",
    ):
        rv = getattr(ref, field)
        sv = getattr(slot, field)
        assert rv == sv, f"[{tag}] {field}: ref={rv!r} slot={sv!r}"
    assert ref.bids == slot.bids, f"[{tag}] bid levels differ"
    assert ref.asks == slot.asks, f"[{tag}] ask levels differ"
    assert ref.best == slot.best, f"[{tag}] best mismatch ref={ref.best} slot={slot.best}"


def assert_best_unchanged(before: CommitSnap, after: CommitSnap, tag: str) -> None:
    assert before.best == after.best, f"[{tag}] best changed on reject: {before.best} -> {after.best}"


async def setup(dut):
    cocotb.start_soon(Clock(dut.clk, CLK_PERIOD_NS, unit="ns").start())
    dut.rst_n.value = 0
    dut.ref_cmd_valid.value = 0
    dut.slot_cmd_valid.value = 0
    dut.cmd_op.value = 0
    dut.cmd_ref.value = 0
    dut.cmd_new_ref.value = 0
    dut.cmd_side.value = SIDE_B
    dut.cmd_shares.value = 0
    dut.cmd_price.value = 0
    dut.cmd_printable.value = 0
    for _ in range(4):
        await RisingEdge(dut.clk)
    dut.rst_n.value = 1
    for _ in range(2):
        await RisingEdge(dut.clk)


async def pulse_reset(dut):
    dut.ref_cmd_valid.value = 0
    dut.slot_cmd_valid.value = 0
    dut.rst_n.value = 0
    await RisingEdge(dut.clk)
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)


async def force_level(
    dut,
    book,
    *,
    bid: int | None = None,
    ask: int | None = None,
    price: int = 0,
):
    from cocotb.types import LogicArray

    width = 64 * WINDOW
    if bid is not None:
        vec = (bid & ((1 << 64) - 1)) << (64 * price)
        book.bid_shares.value = LogicArray.from_unsigned(vec, width)
    if ask is not None:
        vec = (ask & ((1 << 64) - 1)) << (64 * price)
        book.ask_shares.value = LogicArray.from_unsigned(vec, width)
    await RisingEdge(dut.clk)


@dataclass
class IssueResult:
    busy_cycles: int
    ref: CommitSnap
    slot: CommitSnap


async def issue_command(
    dut,
    *,
    op: int,
    ref: int = 0,
    new_ref: int = 0,
    side: int = SIDE_B,
    shares: int = 0,
    price: int = 0,
    printable: bool = False,
    tag: str = "",
) -> IssueResult:
    dut.cmd_op.value = op
    dut.cmd_ref.value = ref
    dut.cmd_new_ref.value = new_ref
    dut.cmd_side.value = side
    dut.cmd_shares.value = shares
    dut.cmd_price.value = price
    dut.cmd_printable.value = 1 if printable else 0

    dut.slot_cmd_valid.value = 0
    dut.ref_cmd_valid.value = 1
    while True:
        await RisingEdge(dut.clk)
        if int(dut.ref_cmd_valid.value) and int(dut.ref_cmd_ready.value):
            dut.ref_cmd_valid.value = 0
            break

    # Pulse slot_cmd_valid for the accepting edge only. Holding valid through
    # commit lets cmd_ready high on the next idle cycle accept the same command again.
    while not int(dut.slot_cmd_ready.value):
        await RisingEdge(dut.clk)
    dut.slot_cmd_valid.value = 1
    await RisingEdge(dut.clk)
    dut.slot_cmd_valid.value = 0

    saw_ready_low = False
    busy = 0
    while True:
        await RisingEdge(dut.clk)
        if not int(dut.slot_cmd_ready.value):
            saw_ready_low = True
            busy += 1
        elif saw_ready_low and int(dut.slot_cmd_ready.value):
            break

    await RisingEdge(dut.clk)
    ref_snap = read_commit(dut.u_ref)
    slot_snap = read_commit(dut.u_slot)
    assert_committed_equal(ref_snap, slot_snap, tag or f"op{op}")
    return IssueResult(busy_cycles=busy, ref=ref_snap, slot=slot_snap)


async def run_matrix(dut):
    load_and_verify_s10_i2_hash()

    await setup(dut)
    base = read_commit(dut.u_ref)
    assert_committed_equal(base, read_commit(dut.u_slot), "reset_idle")

    # Add — builds book and checks initiation interval (not md_book latency).
    r = await issue_command(
        dut, op=OP_ADD, ref=10, side=SIDE_B, shares=5, price=1, tag="add_bid"
    )
    assert r.ref.status == ST_OK
    assert r.ref.best.bid_valid and r.ref.best.bid_price == 1 and r.ref.best.bid_shares == 5
    assert r.busy_cycles >= ORDER_CAP, f"expected long cmd_ready deassert; busy={r.busy_cycles}"

    r = await issue_command(
        dut, op=OP_ADD, ref=11, side=SIDE_S, shares=3, price=0, tag="add_ask"
    )
    assert r.ref.status == ST_OK
    assert r.ref.best.ask_valid and r.ref.best.ask_price == 0

    before = read_commit(dut.u_ref)
    r_dup = await issue_command(
        dut, op=OP_ADD, ref=10, side=SIDE_B, shares=1, price=2, tag="dup_add"
    )
    assert r_dup.ref.status == ST_DUP_ID
    assert_best_unchanged(before, r_dup.ref, "dup_add")

    r = await issue_command(dut, op=OP_EXECUTE, ref=10, shares=2, tag="execute")
    assert r.ref.status == ST_OK
    assert r.ref.remaining == 3 and not r.ref.removed

    r = await issue_command(
        dut,
        op=OP_EXEC_PX,
        ref=10,
        shares=1,
        price=99,
        printable=True,
        tag="execute_with_price",
    )
    assert r.ref.status == ST_OK and r.ref.exec_valid and r.ref.exec_price == 99 and r.ref.printable

    r = await issue_command(dut, op=OP_CANCEL, ref=11, shares=1, tag="cancel")
    assert r.ref.status == ST_OK and r.ref.remaining == 2

    await issue_command(dut, op=OP_ADD, ref=12, side=SIDE_B, shares=4, price=2, tag="add_for_delete")
    r = await issue_command(dut, op=OP_DELETE, ref=12, tag="delete")
    assert r.ref.status == ST_OK and r.ref.removed

    before_unk = read_commit(dut.u_ref)
    r = await issue_command(dut, op=OP_DELETE, ref=404, tag="unknown_ref")
    assert r.ref.status == ST_UNKNOWN
    assert_best_unchanged(before_unk, r.ref, "unknown_ref")

    # Same-slot replace (lowest free after clearing hit is the hit index).
    await issue_command(
        dut, op=OP_ADD, ref=20, side=SIDE_B, shares=6, price=1, tag="repl_same_add"
    )
    r_same = await issue_command(
        dut,
        op=OP_REPLACE,
        ref=20,
        new_ref=21,
        shares=7,
        price=1,
        tag="replace_same_slot",
    )
    busy_same = r_same.busy_cycles
    # ref 10 still has 2 shares at price 1; replace 20->21 leaves 7 at that bin.
    assert r_same.ref.status == ST_OK and r_same.ref.best.bid_shares == 9

    # Replace that moves to another slot / price bin.
    await issue_command(
        dut, op=OP_ADD, ref=30, side=SIDE_S, shares=2, price=1, tag="repl_move_add"
    )
    r_move = await issue_command(
        dut,
        op=OP_REPLACE,
        ref=30,
        new_ref=31,
        shares=4,
        price=3,
        side=SIDE_S,
        tag="replace_moves_slot",
    )
    busy_move = r_move.busy_cycles
    assert r_move.ref.asks[3] == 4
    assert r_move.ref.best.ask_price == 0 and r_move.ref.best.ask_shares == 2
    assert busy_move >= busy_same, "move replace may need an extra slot write"

    # Capacity exhaustion.
    await pulse_reset(dut)
    for i in range(ORDER_CAP):
        await issue_command(
            dut,
            op=OP_ADD,
            ref=100 + i,
            side=SIDE_B if i % 2 == 0 else SIDE_S,
            shares=1 + i,
            price=i % WINDOW,
            tag=f"fill_{i}",
        )
    before_cap = read_commit(dut.u_ref)
    r = await issue_command(
        dut, op=OP_ADD, ref=200, side=SIDE_B, shares=1, price=0, tag="capacity"
    )
    assert r.ref.status == ST_NO_SLOT and r.ref.sticky
    assert_best_unchanged(before_cap, r.ref, "capacity")

    # Level wrap rejection on add (levels on both books forced identically).
    await pulse_reset(dut)
    await force_level(dut, dut.u_ref, bid=(1 << 64) - 1, price=0)
    await force_level(dut, dut.u_slot, bid=(1 << 64) - 1, price=0)
    before_wrap = read_commit(dut.u_ref)
    r = await issue_command(
        dut, op=OP_ADD, ref=300, side=SIDE_B, shares=1, price=0, tag="level_wrap"
    )
    assert r.ref.status == ST_LEVEL_WRAP and r.ref.sticky
    assert r.ref.bids == before_wrap.bids
    assert_best_unchanged(before_wrap, r.ref, "level_wrap")

    # Reset then lookup.
    await pulse_reset(dut)
    assert not read_commit(dut.u_ref).sticky
    await issue_command(dut, op=OP_ADD, ref=1, side=SIDE_B, shares=9, price=WINDOW - 1, tag="post_rst")
    await issue_command(dut, op=OP_ADD, ref=2, side=SIDE_S, shares=4, price=0, tag="post_rst_ask")
    lk = read_commit(dut.u_ref)
    assert lk.best.bid_price == WINDOW - 1 and lk.best.ask_price == 0
    assert_committed_equal(lk, read_commit(dut.u_slot), "reset_lookup")

    # Two commands back-to-back (second only after first slot commit).
    await pulse_reset(dut)
    await issue_command(dut, op=OP_ADD, ref=40, side=SIDE_B, shares=2, price=1, tag="back1")
    await issue_command(dut, op=OP_ADD, ref=41, side=SIDE_B, shares=3, price=2, tag="back2")
    pair = read_commit(dut.u_ref)
    assert pair.bids[1] == 2 and pair.bids[2] == 3
    assert pair.best.bid_price == 2
    assert_committed_equal(pair, read_commit(dut.u_slot), "back_to_back")

    # Window reject must not move best.
    before_win = read_commit(dut.u_ref)
    r = await issue_command(
        dut,
        op=OP_ADD,
        ref=50,
        side=SIDE_B,
        shares=1,
        price=WINDOW,
        tag="price_window",
    )
    assert r.ref.status == ST_PRICE_WIN
    assert_best_unchanged(before_win, r.ref, "price_window")


@cocotb.test()
async def test_book_slot_ram_committed_matrix(dut):
    if ORDER_CAP < 4 or WINDOW < 4:
        cocotb.log.info("matrix requires ORDER_CAP>=4 WINDOW>=4; skipping")
        return
    await run_matrix(dut)


def _pre_sim_hash_gate() -> None:
    if os.environ.get("BOOK_SLOT_RAM_HASH_GATE_ONLY") == "1":
        load_and_verify_s10_i2_hash()


_pre_sim_hash_gate()


if __name__ == "__main__":
    sys.exit(gate_main())