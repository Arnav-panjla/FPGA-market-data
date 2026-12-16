# P01-T021 — independent book_param verification.
"""Cocotb tests for rtl/orderbook/book_param.sv (P01-T020)."""

from __future__ import annotations

import os
import random
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge

ORDER_CAP = int(os.environ.get("ORDER_CAP", "16"))
WINDOW = int(os.environ.get("WINDOW", str(ORDER_CAP)))
RANDOM_SEED = int(os.environ.get("RANDOM_SEED", "20251216"))
CLK_PERIOD_NS = 10
K_MAX_PRICE = 2_000_000_000

OP_ADD = 0
OP_EXECUTE = 1
OP_EXEC_PX = 2
OP_CANCEL = 3
OP_DELETE = 4
OP_REPLACE = 5

ST_OK = 0
ST_UNKNOWN = 2
ST_NO_SLOT = 10
ST_PRICE_WIN = 9

SIDE_B = ord("B")
SIDE_S = ord("S")


@dataclass
class BookView:
    slots: List[Optional[Tuple[int, int, int, int]]]
    bids: List[int]
    asks: List[int]
    sticky: bool


@dataclass
class Rsp:
    status: int
    display_valid: bool
    display_price: int
    remaining: int
    removed: bool
    exec_valid: bool
    exec_price: int
    printable: bool


@dataclass
class OracleResult:
    status: int
    display_valid: bool = False
    display_price: int = 0
    remaining: int = 0
    removed: bool = False
    exec_valid: bool = False
    exec_price: int = 0
    printable: bool = False


class WindowOracle:
    def __init__(self, order_cap: int, window: int) -> None:
        self.order_cap = order_cap
        self.window = window
        self.orders: Dict[int, Tuple[int, int, int]] = {}
        self.levels: Dict[Tuple[int, int], int] = {}

    def price_ok(self, price: int) -> bool:
        return 0 <= price < self.window

    def snapshot(self) -> BookView:
        slots: List[Optional[Tuple[int, int, int, int]]] = [None] * self.order_cap
        for i, ref in enumerate(sorted(self.orders)[: self.order_cap]):
            sb, sh, px = self.orders[ref]
            slots[i] = (ref, sb, sh, px)
        bids = [self.levels.get((SIDE_B, p), 0) for p in range(self.window)]
        asks = [self.levels.get((SIDE_S, p), 0) for p in range(self.window)]
        return BookView(slots=slots, bids=bids, asks=asks, sticky=False)

    def add(self, ref: int, side_b: int, shares: int, price: int) -> OracleResult:
        if shares == 0 or price > K_MAX_PRICE:
            return OracleResult(status=3 if shares == 0 else 8)
        if ref in self.orders:
            return OracleResult(status=1)
        if not self.price_ok(price):
            return OracleResult(status=ST_PRICE_WIN)
        if len(self.orders) >= self.order_cap:
            return OracleResult(status=ST_NO_SLOT)
        self.orders[ref] = (side_b, shares, price)
        key = (side_b, price)
        self.levels[key] = self.levels.get(key, 0) + shares
        return OracleResult(
            status=ST_OK,
            display_valid=True,
            display_price=price,
            remaining=shares,
        )

    def delete_order(self, ref: int) -> OracleResult:
        if ref not in self.orders:
            return OracleResult(status=ST_UNKNOWN)
        sb, rem, price = self.orders[ref]
        key = (sb, price)
        self.levels[key] -= rem
        if self.levels[key] == 0:
            del self.levels[key]
        del self.orders[ref]
        return OracleResult(
            status=ST_OK,
            display_valid=True,
            display_price=price,
            remaining=0,
            removed=True,
        )

    def execute(self, ref: int, shares: int) -> OracleResult:
        if ref not in self.orders:
            return OracleResult(status=ST_UNKNOWN)
        sb, rem, price = self.orders[ref]
        if shares > rem:
            return OracleResult(status=4)
        rem -= shares
        key = (sb, price)
        self.levels[key] -= shares
        if self.levels[key] == 0:
            del self.levels[key]
        if rem == 0:
            del self.orders[ref]
        else:
            self.orders[ref] = (sb, rem, price)
        return OracleResult(
            status=ST_OK,
            display_valid=True,
            display_price=price,
            remaining=rem,
            removed=rem == 0,
        )


async def setup(dut):
    cocotb.start_soon(Clock(dut.clk, CLK_PERIOD_NS, units="ns").start())
    dut.rst_n.value = 0
    dut.cmd_valid.value = 0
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


def _unpack_lsb(vec: int, idx: int, width: int) -> int:
    mask = (1 << width) - 1
    return (vec >> (idx * width)) & mask


def read_view(dut) -> BookView:
    slots: List[Optional[Tuple[int, int, int, int]]] = []
    valid_vec = int(dut.slot_valid.value)
    ref_vec = int(dut.slot_ref.value)
    side_vec = int(dut.slot_side.value)
    sh_vec = int(dut.slot_shares.value)
    px_vec = int(dut.slot_price.value)
    bid_vec = int(dut.bid_shares.value)
    ask_vec = int(dut.ask_shares.value)
    for i in range(ORDER_CAP):
        if not ((valid_vec >> i) & 1):
            slots.append(None)
            continue
        slots.append(
            (
                _unpack_lsb(ref_vec, i, 64),
                _unpack_lsb(side_vec, i, 8),
                _unpack_lsb(sh_vec, i, 32),
                _unpack_lsb(px_vec, i, 32),
            )
        )
    bids = [_unpack_lsb(bid_vec, i, 64) for i in range(WINDOW)]
    asks = [_unpack_lsb(ask_vec, i, 64) for i in range(WINDOW)]
    return BookView(
        slots=slots,
        bids=bids,
        asks=asks,
        sticky=bool(dut.overflow_sticky.value),
    )


def read_rsp(dut) -> Rsp:
    return Rsp(
        status=int(dut.rsp_status.value),
        display_valid=bool(dut.rsp_display_valid.value),
        display_price=int(dut.rsp_display_price.value),
        remaining=int(dut.rsp_remaining.value),
        removed=bool(dut.rsp_removed.value),
        exec_valid=bool(dut.rsp_exec_valid.value),
        exec_price=int(dut.rsp_exec_price.value),
        printable=bool(dut.rsp_printable.value),
    )


async def drive_cmd(
    dut,
    *,
    op: int,
    ref: int = 0,
    new_ref: int = 0,
    side: int = SIDE_B,
    shares: int = 0,
    price: int = 0,
    printable: bool = False,
) -> Rsp:
    dut.cmd_op.value = op
    dut.cmd_ref.value = ref
    dut.cmd_new_ref.value = new_ref
    dut.cmd_side.value = side
    dut.cmd_shares.value = shares
    dut.cmd_price.value = price
    dut.cmd_printable.value = 1 if printable else 0
    dut.cmd_valid.value = 1
    await RisingEdge(dut.clk)
    dut.cmd_valid.value = 0
    await RisingEdge(dut.clk)
    return read_rsp(dut)


def views_equal(a: BookView, b: BookView) -> bool:
    return a.slots == b.slots and a.bids == b.bids and a.asks == b.asks and a.sticky == b.sticky


async def apply_add(dut, oracle: WindowOracle, ref: int, side: int, shares: int, price: int) -> OracleResult:
    exp = oracle.add(ref, side, shares, price)
    got = await drive_cmd(dut, op=OP_ADD, ref=ref, side=side, shares=shares, price=price)
    assert got.status == exp.status
    if exp.status == ST_OK:
        v = read_view(dut)
        o = oracle.snapshot()
        assert v.bids == o.bids and v.asks == o.asks
    return exp


@cocotb.test()
async def test_proof_2x2_matches_core_vectors(dut):
    if ORDER_CAP != 2 or WINDOW != 2:
        return
    await setup(dut)
    oracle = WindowOracle(2, 2)
    await apply_add(dut, oracle, 1, SIDE_B, 1, 0)
    await apply_add(dut, oracle, 2, SIDE_B, 2, 1)
    before = read_view(dut)
    got = await drive_cmd(dut, op=OP_ADD, ref=3, side=SIDE_B, shares=3, price=0)
    assert got.status == ST_NO_SLOT
    after = read_view(dut)
    assert after.slots == before.slots
    assert after.bids == before.bids
    assert after.asks == before.asks
    assert after.sticky and not before.sticky


@cocotb.test()
async def test_default_16x16_in_window_levels(dut):
    if ORDER_CAP != 16 or WINDOW != 16:
        return
    await setup(dut)
    oracle = WindowOracle(16, 16)
    for ref, px in ((1, 0), (2, 8), (3, 15)):
        await apply_add(dut, oracle, ref, SIDE_B, 10 + ref, px)
    v = read_view(dut)
    assert v.bids[0] == 11
    assert v.bids[8] == 12
    assert v.bids[15] == 13
    assert int(dut.best_bid_valid.value) == 1
    assert int(dut.best_bid_price.value) == 15


@cocotb.test()
async def test_capacity_overflow_unchanged(dut):
    await setup(dut)
    oracle = WindowOracle(ORDER_CAP, WINDOW)
    for i in range(ORDER_CAP):
        await apply_add(dut, oracle, 100 + i, SIDE_S, 1 + i, i % WINDOW)
    before = read_view(dut)
    got = await drive_cmd(dut, op=OP_ADD, ref=9999, side=SIDE_S, shares=1, price=0)
    assert got.status == ST_NO_SLOT
    after = read_view(dut)
    assert after.slots == before.slots
    assert after.bids == before.bids
    assert after.asks == before.asks
    assert after.sticky


@cocotb.test()
async def test_price_outside_window_unchanged(dut):
    await setup(dut)
    oracle = WindowOracle(ORDER_CAP, WINDOW)
    await apply_add(dut, oracle, 1, SIDE_B, 4, 0)
    before = read_view(dut)
    out_px = WINDOW
    got = await drive_cmd(dut, op=OP_ADD, ref=2, side=SIDE_B, shares=1, price=out_px)
    assert got.status == ST_PRICE_WIN
    after = read_view(dut)
    assert after.slots == before.slots
    assert after.bids == before.bids
    assert after.asks == before.asks
    assert after.sticky


@cocotb.test()
async def test_random_in_window_sequence(dut):
    random.seed(RANDOM_SEED)
    await setup(dut)
    oracle = WindowOracle(ORDER_CAP, WINDOW)
    refs = list(range(1, ORDER_CAP * 3 + 1))
    steps = 120 if ORDER_CAP <= 2 else 200
    for _ in range(steps):
        if len(oracle.orders) < ORDER_CAP and random.random() < 0.45:
            ref = random.choice(refs)
            if ref in oracle.orders:
                continue
            px = random.randrange(WINDOW)
            side = random.choice([SIDE_B, SIDE_S])
            sh = random.randint(1, 30)
            await apply_add(dut, oracle, ref, side, sh, px)
        elif oracle.orders:
            ref = random.choice(list(oracle.orders))
            sh = random.randint(1, max(1, oracle.orders[ref][1]))
            exp = oracle.execute(ref, sh)
            got = await drive_cmd(dut, op=OP_EXECUTE, ref=ref, shares=sh)
            assert got.status == exp.status
            if exp.status == ST_OK:
                v = read_view(dut)
                o = oracle.snapshot()
                assert v.bids == o.bids and v.asks == o.asks