# P01-T013 — independent book_core verification (proof window + C++ rules).
"""Cocotb tests for rtl/orderbook/book_core.sv (P01-T012)."""

from __future__ import annotations

import os
import random
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge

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


@dataclass
class BookView:
    slots: List[Optional[Tuple[int, int, int, int]]]  # ref, side, shares, price
    bid0: int
    bid1: int
    ask0: int
    ask1: int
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
class CppResult:
    status: int
    display_valid: bool = False
    display_price: int = 0
    remaining: int = 0
    removed: bool = False
    exec_valid: bool = False
    exec_price: int = 0
    printable: bool = False


class CppProofOracle:
    """In-window semantics aligned with reference/order_book.hpp (single symbol)."""

    def __init__(self) -> None:
        self.orders: Dict[int, Tuple[int, int, int]] = {}  # ref -> side_b, shares, price
        self.levels: Dict[Tuple[int, int], int] = {}  # (side_b, price) -> uint64 sum

    def _agg(self, side_b: int, price: int) -> int:
        return self.levels.get((side_b, price), 0)

    def _best(self, side_b: int) -> Tuple[bool, int, int]:
        prices = [p for (sb, p) in self.levels if sb == side_b and self.levels[(sb, p)] > 0]
        if not prices:
            return False, 0, 0
        pick = max(prices) if side_b == SIDE_B else min(prices)
        return True, pick, self.levels[(side_b, pick)]

    def snapshot(self) -> BookView:
        slots: List[Optional[Tuple[int, int, int, int]]] = [None, None]
        refs = sorted(self.orders)
        for i, ref in enumerate(refs[:2]):
            sb, sh, px = self.orders[ref]
            slots[i] = (ref, sb, sh, px)
        return BookView(
            slots=slots,
            bid0=self._agg(SIDE_B, 0),
            bid1=self._agg(SIDE_B, 1),
            ask0=self._agg(SIDE_S, 0),
            ask1=self._agg(SIDE_S, 1),
            sticky=False,
        )

    def _reject(self, st: int) -> CppResult:
        return CppResult(status=st)

    def add(self, ref: int, side_b: int, shares: int, price: int) -> CppResult:
        if side_b not in (SIDE_B, SIDE_S):
            return self._reject(ST_BAD_SIDE)
        if shares == 0:
            return self._reject(ST_ZERO)
        if price > K_MAX_PRICE:
            return self._reject(ST_PRICE_MAX)
        if ref in self.orders:
            return self._reject(ST_DUP_ID)
        self.orders[ref] = (side_b, shares, price)
        key = (side_b, price)
        self.levels[key] = self.levels.get(key, 0) + shares
        return CppResult(
            status=ST_OK,
            display_valid=True,
            display_price=price,
            remaining=shares,
        )

    def _reduce(self, ref: int, shares: int, exec_px: Optional[int], printable: Optional[bool]) -> CppResult:
        if shares == 0:
            return self._reject(ST_ZERO)
        if exec_px is not None and exec_px > K_MAX_PRICE:
            return self._reject(ST_PRICE_MAX)
        if ref not in self.orders:
            return self._reject(ST_UNKNOWN)
        sb, rem, price = self.orders[ref]
        if shares > rem:
            return self._reject(ST_EXCESS)
        rem -= shares
        key = (sb, price)
        self.levels[key] -= shares
        if self.levels[key] == 0:
            del self.levels[key]
        removed = rem == 0
        if removed:
            del self.orders[ref]
        else:
            self.orders[ref] = (sb, rem, price)
        r = CppResult(
            status=ST_OK,
            display_valid=True,
            display_price=price,
            remaining=rem,
            removed=removed,
        )
        if exec_px is not None:
            r.exec_valid = True
            r.exec_price = exec_px
            r.printable = bool(printable)
        return r

    def execute(self, ref: int, shares: int) -> CppResult:
        return self._reduce(ref, shares, None, None)

    def execute_with_price(self, ref: int, shares: int, exec_px: int, printable: bool) -> CppResult:
        return self._reduce(ref, shares, exec_px, printable)

    def cancel(self, ref: int, shares: int) -> CppResult:
        return self._reduce(ref, shares, None, None)

    def delete_order(self, ref: int) -> CppResult:
        if ref not in self.orders:
            return self._reject(ST_UNKNOWN)
        sb, rem, price = self.orders[ref]
        key = (sb, price)
        self.levels[key] -= rem
        if self.levels[key] == 0:
            del self.levels[key]
        del self.orders[ref]
        return CppResult(
            status=ST_OK,
            display_valid=True,
            display_price=price,
            remaining=0,
            removed=True,
        )

    def replace(self, orig: int, repl: int, shares: int, price: int) -> CppResult:
        if orig not in self.orders:
            return self._reject(ST_UNKNOWN)
        if shares == 0:
            return self._reject(ST_ZERO)
        if price > K_MAX_PRICE:
            return self._reject(ST_PRICE_MAX)
        if repl == orig or repl in self.orders:
            return self._reject(ST_DUP_REPL)
        sb, _, old_px = self.orders[orig]
        old_rem = self.orders[orig][1]
        key_old = (sb, old_px)
        self.levels[key_old] -= old_rem
        if self.levels[key_old] == 0:
            del self.levels[key_old]
        del self.orders[orig]
        self.orders[repl] = (sb, shares, price)
        key_new = (sb, price)
        self.levels[key_new] = self.levels.get(key_new, 0) + shares
        return CppResult(
            status=ST_OK,
            display_valid=True,
            display_price=price,
            remaining=shares,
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


def read_view(dut) -> BookView:
  def slot(i: int) -> Optional[Tuple[int, int, int, int]]:
      valid = int(getattr(dut, f"slot{i}_valid").value)
      if not valid:
          return None
      return (
          int(getattr(dut, f"slot{i}_ref").value),
          int(getattr(dut, f"slot{i}_side").value),
          int(getattr(dut, f"slot{i}_shares").value),
          int(getattr(dut, f"slot{i}_price").value),
      )

  return BookView(
      slots=[slot(0), slot(1)],
      bid0=int(dut.bid0_shares.value),
      bid1=int(dut.bid1_shares.value),
      ask0=int(dut.ask0_shares.value),
      ask1=int(dut.ask1_shares.value),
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


def assert_rsp_matches(got: Rsp, exp: CppResult, msg: str = "") -> None:
    assert got.status == exp.status, f"{msg} status {got.status} != {exp.status}"
    assert got.display_valid == exp.display_valid, msg
    if exp.display_valid:
        assert got.display_price == exp.display_price, msg
        assert got.remaining == exp.remaining, msg
        assert got.removed == exp.removed, msg
    assert got.exec_valid == exp.exec_valid, msg
    if exp.exec_valid:
        assert got.exec_price == exp.exec_price, msg
        assert got.printable == exp.printable, msg


def assert_view_matches(dut, oracle: CppProofOracle, sticky: bool = False, msg: str = "") -> None:
    v = read_view(dut)
    o = oracle.snapshot()
    assert v.bid0 == o.bid0, f"{msg} bid0"
    assert v.bid1 == o.bid1, f"{msg} bid1"
    assert v.ask0 == o.ask0, f"{msg} ask0"
    assert v.ask1 == o.ask1, f"{msg} ask1"
    assert v.sticky == sticky, f"{msg} sticky"
    live = [s for s in v.slots if s is not None]
    orefs = sorted(oracle.orders)
    assert len(live) == len(orefs), f"{msg} slot count"
    for slot in live:
        ref, sb, sh, px = slot
        assert ref in oracle.orders, msg
        osb, osh, opx = oracle.orders[ref]
        assert (sb, sh, px) == (osb, osh, opx), f"{msg} slot {ref}"


async def apply_oracle_cmd(dut, oracle: CppProofOracle, op: int, **kwargs) -> CppResult:
    if op == OP_ADD:
        exp = oracle.add(kwargs["ref"], kwargs["side"], kwargs["shares"], kwargs["price"])
    elif op == OP_EXECUTE:
        exp = oracle.execute(kwargs["ref"], kwargs["shares"])
    elif op == OP_EXEC_PX:
        exp = oracle.execute_with_price(
            kwargs["ref"], kwargs["shares"], kwargs["price"], kwargs.get("printable", False)
        )
    elif op == OP_CANCEL:
        exp = oracle.cancel(kwargs["ref"], kwargs["shares"])
    elif op == OP_DELETE:
        exp = oracle.delete_order(kwargs["ref"])
    elif op == OP_REPLACE:
        exp = oracle.replace(kwargs["ref"], kwargs["new_ref"], kwargs["shares"], kwargs["price"])
    else:
        raise ValueError(op)
    got = await drive_cmd(dut, op=op, **kwargs)
    assert_rsp_matches(got, exp)
    assert_view_matches(dut, oracle)
    return exp


@cocotb.test()
async def test_active_low_reset_clears_book(dut):
    await setup(dut)
    oracle = CppProofOracle()
    await apply_oracle_cmd(dut, oracle, OP_ADD, ref=1, side=SIDE_B, shares=10, price=0)
    await apply_oracle_cmd(dut, oracle, OP_ADD, ref=2, side=SIDE_S, shares=5, price=1)
    dut.rst_n.value = 0
    await RisingEdge(dut.clk)
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)
    v = read_view(dut)
    assert not v.sticky
    assert v.bid0 == v.bid1 == v.ask0 == v.ask1 == 0
    assert not v.slots[0] and not v.slots[1]
    assert not dut.rsp_valid.value


@cocotb.test()
async def test_both_sides_in_window_lifecycle(dut):
    for side in (SIDE_B, SIDE_S):
        await setup(dut)
        oracle = CppProofOracle()
        await apply_oracle_cmd(dut, oracle, OP_ADD, ref=10, side=side, shares=100, price=0)
        await apply_oracle_cmd(dut, oracle, OP_ADD, ref=11, side=side, shares=40, price=1)
        await apply_oracle_cmd(dut, oracle, OP_EXECUTE, ref=10, shares=30)
        await apply_oracle_cmd(dut, oracle, OP_CANCEL, ref=11, shares=15)
        await apply_oracle_cmd(
            dut, oracle, OP_EXEC_PX, ref=10, shares=70, price=0, printable=True
        )
        assert 10 not in oracle.orders
        await apply_oracle_cmd(dut, oracle, OP_DELETE, ref=11)


@cocotb.test()
async def test_partial_execute(dut):
    await setup(dut)
    oracle = CppProofOracle()
    await apply_oracle_cmd(dut, oracle, OP_ADD, ref=1, side=SIDE_B, shares=50, price=1)
    await apply_oracle_cmd(dut, oracle, OP_EXECUTE, ref=1, shares=20)
    assert oracle.orders[1][1] == 30


@cocotb.test()
async def test_execute_with_price_keeps_resting(dut):
    await setup(dut)
    oracle = CppProofOracle()
    await apply_oracle_cmd(dut, oracle, OP_ADD, ref=7, side=SIDE_S, shares=10, price=1)
    got = await drive_cmd(dut, op=OP_EXEC_PX, ref=7, shares=3, price=0, printable=False)
    exp = oracle.execute_with_price(7, 3, 0, False)
    assert_rsp_matches(got, exp)
    assert oracle.orders[7][2] == 1
    assert_view_matches(dut, oracle)


@cocotb.test()
async def test_cancel_delete_replace(dut):
    await setup(dut)
    oracle = CppProofOracle()
    await apply_oracle_cmd(dut, oracle, OP_ADD, ref=5, side=SIDE_B, shares=30, price=0)
    await apply_oracle_cmd(dut, oracle, OP_CANCEL, ref=5, shares=10)
    await apply_oracle_cmd(dut, oracle, OP_REPLACE, ref=5, new_ref=6, shares=12, price=1)
    await apply_oracle_cmd(dut, oracle, OP_DELETE, ref=6)


@cocotb.test()
async def test_duplicate_reference_rejected(dut):
    await setup(dut)
    oracle = CppProofOracle()
    await apply_oracle_cmd(dut, oracle, OP_ADD, ref=42, side=SIDE_B, shares=5, price=0)
    before = read_view(dut)
    got = await drive_cmd(dut, op=OP_ADD, ref=42, side=SIDE_S, shares=1, price=1)
    assert got.status == ST_DUP_ID
    after = read_view(dut)
    assert after.bid0 == before.bid0 and after.ask1 == before.ask1
    assert after.slots == before.slots


@cocotb.test()
async def test_third_order_overflow_unchanged(dut):
    await setup(dut)
    oracle = CppProofOracle()
    await apply_oracle_cmd(dut, oracle, OP_ADD, ref=1, side=SIDE_B, shares=1, price=0)
    await apply_oracle_cmd(dut, oracle, OP_ADD, ref=2, side=SIDE_B, shares=2, price=1)
    before = read_view(dut)
    got = await drive_cmd(dut, op=OP_ADD, ref=3, side=SIDE_B, shares=3, price=0)
    assert got.status == ST_NO_SLOT
    after = read_view(dut)
    assert after.slots == before.slots
    assert after.bid0 == before.bid0 and after.bid1 == before.bid1
    assert after.sticky and not before.sticky


@cocotb.test()
async def test_price_two_overflow_unchanged(dut):
    await setup(dut)
    oracle = CppProofOracle()
    await apply_oracle_cmd(dut, oracle, OP_ADD, ref=1, side=SIDE_S, shares=4, price=0)
    before = read_view(dut)
    got = await drive_cmd(dut, op=OP_ADD, ref=9, side=SIDE_S, shares=1, price=2)
    assert got.status == ST_PRICE_WIN
    after = read_view(dut)
    assert after.slots == before.slots
    assert after.ask0 == before.ask0
    assert after.sticky


@cocotb.test()
async def test_best_bid_ask_bins(dut):
    await setup(dut)
    oracle = CppProofOracle()
    await apply_oracle_cmd(dut, oracle, OP_ADD, ref=1, side=SIDE_B, shares=5, price=0)
    await apply_oracle_cmd(dut, oracle, OP_ADD, ref=2, side=SIDE_B, shares=7, price=1)
    assert int(dut.best_bid_valid.value) == 1
    assert int(dut.best_bid_price.value) == 1
    assert int(dut.best_bid_shares.value) == 7
    await apply_oracle_cmd(dut, oracle, OP_DELETE, ref=1)
    await apply_oracle_cmd(dut, oracle, OP_DELETE, ref=2)
    await apply_oracle_cmd(dut, oracle, OP_ADD, ref=3, side=SIDE_S, shares=4, price=1)
    await apply_oracle_cmd(dut, oracle, OP_ADD, ref=4, side=SIDE_S, shares=2, price=0)
    assert int(dut.best_ask_valid.value) == 1
    assert int(dut.best_ask_price.value) == 0
    assert int(dut.best_ask_shares.value) == 2


@cocotb.test()
async def test_random_in_window_matches_cpp_oracle(dut):
    random.seed(RANDOM_SEED)
    await setup(dut)
    oracle = CppProofOracle()
    refs = [1, 2, 3, 4, 5]
    for _ in range(120):
        op = random.choice([OP_ADD, OP_EXECUTE, OP_EXEC_PX, OP_CANCEL, OP_DELETE, OP_REPLACE])
        ref = random.choice(refs)
        if op == OP_ADD:
            if len(oracle.orders) >= 2:
                continue
            side = random.choice([SIDE_B, SIDE_S])
            sh = random.randint(1, 40)
            px = random.choice([0, 1])
            await apply_oracle_cmd(dut, oracle, op, ref=ref, side=side, shares=sh, price=px)
        elif op == OP_REPLACE:
            new_ref = random.choice(refs)
            sh = random.randint(1, 40)
            px = random.choice([0, 1])
            if ref not in oracle.orders:
                got = await drive_cmd(
                    dut, op=op, ref=ref, new_ref=new_ref, shares=sh, price=px
                )
                assert got.status == ST_UNKNOWN
                continue
            exp = oracle.replace(ref, new_ref, sh, px)
            got = await drive_cmd(dut, op=op, ref=ref, new_ref=new_ref, shares=sh, price=px)
            if exp.status != ST_OK:
                before = oracle.snapshot()
                assert_rsp_matches(got, exp)
                assert_view_matches(dut, oracle)
            else:
                assert_rsp_matches(got, exp)
                assert_view_matches(dut, oracle)
        elif op == OP_EXEC_PX:
            sh = random.randint(1, 20)
            epx = random.choice([0, 1, 500])
            if ref not in oracle.orders:
                got = await drive_cmd(dut, op=op, ref=ref, shares=sh, price=epx)
                assert got.status == ST_UNKNOWN
                continue
            await apply_oracle_cmd(
                dut, oracle, op, ref=ref, shares=sh, price=epx, printable=bool(random.getrandbits(1))
            )
        elif op == OP_DELETE:
            if ref not in oracle.orders:
                got = await drive_cmd(dut, op=op, ref=ref)
                assert got.status == ST_UNKNOWN
                continue
            await apply_oracle_cmd(dut, oracle, op, ref=ref)
        else:
            sh = random.randint(1, 25)
            if ref not in oracle.orders:
                got = await drive_cmd(dut, op=op, ref=ref, shares=sh)
                assert got.status in (ST_UNKNOWN, ST_ZERO) or got.status == ST_UNKNOWN
                continue
            await apply_oracle_cmd(dut, oracle, op, ref=ref, shares=sh)