# P01-T025 — independent md_book verification (Ethernet → book).
"""Cocotb tests for rtl/top/md_book.sv at published P01-S08 SHA-256."""

from __future__ import annotations

import hashlib
import json
import os
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, Timer
from cocotbext.axi import AxiStreamBus, AxiStreamFrame, AxiStreamSource

from test_md_rx_pipe import (  # shared frame builders (P01-T023 verifier)
    CLK_PERIOD_NS,
    K_HDR,
    K_SEQ,
    K_SESSION,
    build_frame,
    put_be,
    put_chars,
    put_u16,
)

RANDOM_SEED = int(os.environ.get("RANDOM_SEED", "20260421"))
PUBLISHED_SHA256 = "eebfbe0c2d85edd0ac78e6523f871c65cb20d910246586c4f56a4a16aeea06bb"
RTL_PATH = Path(__file__).resolve().parents[1] / "rtl" / "top" / "md_book.sv"
S08_I1_JSON = Path(__file__).resolve().parents[1] / "engineering" / "results" / "P01-S08-I1.json"
T024_JSON = Path(__file__).resolve().parents[1] / "engineering" / "results" / "P01-T024.json"
S07_I1_JSON = Path(__file__).resolve().parents[1] / "engineering" / "results" / "P01-S07-I1.json"

ORDER_CAP = 16
WINDOW = 16
K_MAX_PRICE = 2_000_000_000

ST_OK = 0
ST_UNKNOWN = 2
ST_NO_SLOT = 10
ST_PRICE_WIN = 9

SIDE_B = ord("B")
SIDE_S = ord("S")

LENGTHS = {
    ord("A"): 36,
    ord("F"): 40,
    ord("E"): 31,
    ord("C"): 36,
    ord("X"): 23,
    ord("D"): 19,
    ord("U"): 35,
}


def verify_published_sha() -> str:
    assert RTL_PATH.is_file(), f"missing {RTL_PATH}"
    published = PUBLISHED_SHA256
    if S08_I1_JSON.is_file():
        data = json.loads(S08_I1_JSON.read_text(encoding="utf-8"))
        published = str(
            data.get("published_sha256") or data.get("sha256", {}).get("digest") or published
        ).lower()
    elif S07_I1_JSON.is_file():
        data = json.loads(S07_I1_JSON.read_text(encoding="utf-8"))
        published = str(
            data.get("published_sha256") or data.get("sha256", {}).get("digest") or published
        ).lower()
    elif T024_JSON.is_file():
        data = json.loads(T024_JSON.read_text(encoding="utf-8"))
        published = str(data.get("published_sha256") or data.get("sha256") or published).lower()
    recomputed = hashlib.sha256(RTL_PATH.read_bytes()).hexdigest().lower()
    assert recomputed == published, f"RTL hash {recomputed} != published {published}"
    return recomputed


@dataclass
class RspSnap:
    status: int


@dataclass
class BestSnap:
    bid_valid: bool
    bid_price: int
    bid_shares: int
    ask_valid: bool
    ask_price: int
    ask_shares: int


class BookOracle:
    """16×16 window book — independent of RTL implementation."""

    def __init__(self) -> None:
        self.orders: Dict[int, Tuple[int, int, int]] = {}
        self.levels: Dict[Tuple[int, int], int] = {}
        self.sticky = False

    def _in_window(self, price: int) -> bool:
        return 0 <= price < WINDOW

    def best(self) -> BestSnap:
        bid_v, bid_p, bid_s = False, 0, 0
        for p in range(WINDOW - 1, -1, -1):
            sh = self.levels.get((SIDE_B, p), 0)
            if sh:
                bid_v, bid_p, bid_s = True, p, sh
                break
        ask_v, ask_p, ask_s = False, 0, 0
        for p in range(WINDOW):
            sh = self.levels.get((SIDE_S, p), 0)
            if sh:
                ask_v, ask_p, ask_s = True, p, sh
                break
        return BestSnap(bid_v, bid_p, bid_s, ask_v, ask_p, ask_s)

    def add(self, ref: int, side: int, shares: int, price: int) -> RspSnap:
        if shares == 0 or price > K_MAX_PRICE:
            return RspSnap(3 if shares == 0 else 8)
        if ref in self.orders:
            return RspSnap(1)
        if not self._in_window(price):
            self.sticky = True
            return RspSnap(ST_PRICE_WIN)
        if len(self.orders) >= ORDER_CAP:
            self.sticky = True
            return RspSnap(ST_NO_SLOT)
        self.orders[ref] = (side, shares, price)
        key = (side, price)
        self.levels[key] = self.levels.get(key, 0) + shares
        return RspSnap(ST_OK)

    def _reduce(self, ref: int, shares: int) -> RspSnap:
        if ref not in self.orders:
            return RspSnap(ST_UNKNOWN)
        side, rem, price = self.orders[ref]
        if shares > rem:
            return RspSnap(4)
        rem -= shares
        key = (side, price)
        self.levels[key] -= shares
        if self.levels[key] == 0:
            del self.levels[key]
        if rem == 0:
            del self.orders[ref]
        else:
            self.orders[ref] = (side, rem, price)
        return RspSnap(ST_OK)

    def execute(self, ref: int, shares: int) -> RspSnap:
        return self._reduce(ref, shares)

    def cancel(self, ref: int, shares: int) -> RspSnap:
        return self._reduce(ref, shares)

    def delete_order(self, ref: int) -> RspSnap:
        if ref not in self.orders:
            return RspSnap(ST_UNKNOWN)
        side, rem, price = self.orders[ref]
        key = (side, price)
        self.levels[key] -= rem
        if self.levels[key] == 0:
            del self.levels[key]
        del self.orders[ref]
        return RspSnap(ST_OK)

    def replace(self, orig: int, repl: int, shares: int, price: int) -> RspSnap:
        if orig not in self.orders:
            return RspSnap(ST_UNKNOWN)
        if shares == 0 or price > K_MAX_PRICE:
            return RspSnap(3 if shares == 0 else 8)
        if not self._in_window(price):
            self.sticky = True
            return RspSnap(ST_PRICE_WIN)
        if repl == orig or repl in self.orders:
            return RspSnap(5)
        side, old_rem, old_px = self.orders[orig]
        key_old = (side, old_px)
        self.levels[key_old] -= old_rem
        if self.levels[key_old] == 0:
            del self.levels[key_old]
        del self.orders[orig]
        self.orders[repl] = (side, shares, price)
        key_new = (side, price)
        self.levels[key_new] = self.levels.get(key_new, 0) + shares
        return RspSnap(ST_OK)


def fill_hdr(buf: bytearray) -> None:
    put_be(buf, 1, 0x0102, 2)
    put_be(buf, 3, 0x0304, 2)
    put_be(buf, 5, 0xAA, 6)


def make_add(ref: int, side: int, shares: int, price: int) -> bytes:
    buf = bytearray(LENGTHS[ord("A")])
    buf[0] = ord("A")
    fill_hdr(buf)
    put_be(buf, 11, ref, 8)
    buf[19] = side
    put_be(buf, 20, shares, 4)
    put_chars(buf, 24, "SYM1", 8)
    put_be(buf, 32, price, 4)
    return bytes(buf)


def make_execute(ref: int, shares: int) -> bytes:
    buf = bytearray(LENGTHS[ord("E")])
    buf[0] = ord("E")
    fill_hdr(buf)
    put_be(buf, 11, ref, 8)
    put_be(buf, 19, shares, 4)
    put_be(buf, 23, 0x1111222233334444, 8)
    return bytes(buf)


def make_exec_price(ref: int, shares: int, exec_px: int, printable: str = "N") -> bytes:
    buf = bytearray(LENGTHS[ord("C")])
    buf[0] = ord("C")
    fill_hdr(buf)
    put_be(buf, 11, ref, 8)
    put_be(buf, 19, shares, 4)
    put_be(buf, 23, 0x5555666677778888, 8)
    buf[31] = ord(printable)
    put_be(buf, 32, exec_px, 4)
    return bytes(buf)


def make_cancel(ref: int, shares: int) -> bytes:
    buf = bytearray(LENGTHS[ord("X")])
    buf[0] = ord("X")
    fill_hdr(buf)
    put_be(buf, 11, ref, 8)
    put_be(buf, 19, shares, 4)
    return bytes(buf)


def make_delete(ref: int) -> bytes:
    buf = bytearray(LENGTHS[ord("D")])
    buf[0] = ord("D")
    fill_hdr(buf)
    put_be(buf, 11, ref, 8)
    return bytes(buf)


def make_replace(orig: int, repl: int, shares: int, price: int) -> bytes:
    buf = bytearray(LENGTHS[ord("U")])
    buf[0] = ord("U")
    fill_hdr(buf)
    put_be(buf, 11, orig, 8)
    put_be(buf, 19, repl, 8)
    put_be(buf, 27, shares, 4)
    put_be(buf, 31, price, 4)
    return bytes(buf)


def mold_datagram(payloads: List[bytes], seq: int = 1) -> bytes:
    dg = bytearray(K_HDR)
    put_chars(dg, 0, "BOOK000001", K_SESSION)
    put_be(dg, K_SESSION, seq, K_SEQ)
    put_u16(dg, K_SESSION + K_SEQ, len(payloads))
    for pl in payloads:
        base = len(dg)
        dg.extend(b"\x00\x00")
        put_u16(dg, base, len(pl))
        dg.extend(pl)
    return bytes(dg)


def read_best(dut) -> BestSnap:
    return BestSnap(
        bool(int(dut.best_bid_valid.value)),
        int(dut.best_bid_price.value),
        int(dut.best_bid_shares.value),
        bool(int(dut.best_ask_valid.value)),
        int(dut.best_ask_price.value),
        int(dut.best_ask_shares.value),
    )


def assert_best(dut, oracle: BookOracle) -> None:
    exp = oracle.best()
    got = read_best(dut)
    assert got.bid_valid == exp.bid_valid, f"bid_valid {got} vs {exp}"
    if exp.bid_valid:
        assert got.bid_price == exp.bid_price and got.bid_shares == exp.bid_shares
    assert got.ask_valid == exp.ask_valid
    if exp.ask_valid:
        assert got.ask_price == exp.ask_price and got.ask_shares == exp.ask_shares


async def setup(dut) -> Tuple[AxiStreamSource, random.Random]:
    cocotb.start_soon(Clock(dut.clk, CLK_PERIOD_NS, unit="ns").start())
    dut.rst_n.value = 0
    s_bus = AxiStreamBus.from_prefix(dut, "s")
    src = AxiStreamSource(s_bus, dut.clk, dut.rst_n, reset_active_level=False)
    src.pause = False
    rng = random.Random(RANDOM_SEED)
    await Timer(50, unit="ns")
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)
    return src, rng


async def send_frame(dut, src: AxiStreamSource, rng: random.Random, frame: bytes) -> None:
    fr = AxiStreamFrame(frame)
    await src.send(fr)
    while not src.idle():
        if rng.random() < 0.25:
            src.pause = True
            await RisingEdge(dut.clk)
            src.pause = False
        await RisingEdge(dut.clk)
    await src.wait()


async def send_packets(dut, frames: List[bytes]) -> Tuple[AxiStreamSource, random.Random]:
    src, rng = await setup(dut)
    for fr in frames:
        await send_frame(dut, src, rng, fr)
    return src, rng


async def wait_book_cmds(dut, n: int, timeout: int = 200_000) -> List[RspSnap]:
    """Wait for n accepted book_param commands (rsp_valid is sticky high)."""
    out: List[RspSnap] = []
    prev_fire = False
    for _ in range(timeout):
        await RisingEdge(dut.clk)
        fire = int(dut.u_book.cmd_valid.value) and int(dut.u_book.cmd_ready.value)
        if fire and not prev_fire:
            await RisingEdge(dut.clk)
            out.append(RspSnap(int(dut.rsp_status.value)))
            if len(out) >= n:
                return out
        prev_fire = fire
    raise AssertionError(f"expected {n} book commands, got {len(out)}")


async def expect_no_rsp(dut, cycles: int = 800) -> None:
    for _ in range(cycles):
        await RisingEdge(dut.clk)
        fire = int(dut.u_book.cmd_valid.value) and int(dut.u_book.cmd_ready.value)
        assert not fire, "unexpected book command"


def oracle_step(oracle: BookOracle, payload: bytes) -> RspSnap:
    op = payload[0]
    if op == ord("A"):
        ref = int.from_bytes(payload[11:19], "big")
        return oracle.add(ref, payload[19], int.from_bytes(payload[20:24], "big"), int.from_bytes(payload[32:36], "big"))
    if op == ord("E"):
        return oracle.execute(int.from_bytes(payload[11:19], "big"), int.from_bytes(payload[19:23], "big"))
    if op == ord("C"):
        return oracle.execute(int.from_bytes(payload[11:19], "big"), int.from_bytes(payload[19:23], "big"))
    if op == ord("X"):
        return oracle.cancel(int.from_bytes(payload[11:19], "big"), int.from_bytes(payload[19:23], "big"))
    if op == ord("D"):
        return oracle.delete_order(int.from_bytes(payload[11:19], "big"))
    if op == ord("U"):
        return oracle.replace(
            int.from_bytes(payload[11:19], "big"),
            int.from_bytes(payload[19:27], "big"),
            int.from_bytes(payload[27:31], "big"),
            int.from_bytes(payload[31:35], "big"),
        )
    raise ValueError(f"unhandled itch type {op!r}")


async def step_itch(
    dut,
    src: AxiStreamSource,
    rng: random.Random,
    oracle: BookOracle,
    payload: bytes,
    seq: int,
) -> RspSnap:
    exp = oracle_step(oracle, payload)
    await send_frame(dut, src, rng, build_frame(mold_datagram([payload], seq=seq)))
    got = (await wait_book_cmds(dut, 1))[0]
    assert got.status == exp.status
    assert_best(dut, oracle)
    return got


@cocotb.test()
async def test_add_order_updates_best_bid(dut):
    verify_published_sha()
    oracle = BookOracle()
    ref, px, sh = 0x1000000000000001, 7, 120
    payload = make_add(ref, SIDE_B, sh, px)
    exp = oracle.add(ref, SIDE_B, sh, px)
    await send_packets(dut, [build_frame(mold_datagram([payload]))])
    got = (await wait_book_cmds(dut, 1))[0]
    assert got.status == exp.status
    assert_best(dut, oracle)


@cocotb.test()
async def test_execute_reduces_level(dut):
    verify_published_sha()
    oracle = BookOracle()
    ref = 0x2000000000000002
    src, rng = await setup(dut)
    await step_itch(dut, src, rng, oracle, make_add(ref, SIDE_B, 200, 4), 1)
    await step_itch(dut, src, rng, oracle, make_execute(ref, 50), 2)


@cocotb.test()
async def test_execute_with_price(dut):
    verify_published_sha()
    oracle = BookOracle()
    ref = 0x3000000000000003
    src, rng = await setup(dut)
    await step_itch(dut, src, rng, oracle, make_add(ref, SIDE_S, 90, 2), 3)
    await step_itch(dut, src, rng, oracle, make_exec_price(ref, 40, 2, "Y"), 4)


@cocotb.test()
async def test_cancel_and_delete(dut):
    verify_published_sha()
    oracle = BookOracle()
    r1, r2 = 0x4000000000000004, 0x4000000000000005
    src, rng = await setup(dut)
    await step_itch(dut, src, rng, oracle, make_add(r1, SIDE_B, 80, 1), 5)
    await step_itch(dut, src, rng, oracle, make_cancel(r1, 30), 6)
    await step_itch(dut, src, rng, oracle, make_add(r2, SIDE_S, 60, 3), 7)
    await step_itch(dut, src, rng, oracle, make_delete(r2), 8)


@cocotb.test()
async def test_replace_moves_order(dut):
    verify_published_sha()
    oracle = BookOracle()
    orig, repl = 0x5000000000000006, 0x5000000000000007
    src, rng = await setup(dut)
    await step_itch(dut, src, rng, oracle, make_add(orig, SIDE_B, 100, 2), 9)
    await step_itch(dut, src, rng, oracle, make_replace(orig, repl, 70, 9), 10)
    assert read_best(dut).bid_price == 9


@cocotb.test()
async def test_two_itch_messages_one_datagram(dut):
    verify_published_sha()
    oracle = BookOracle()
    p1 = make_add(0x6000000000000008, SIDE_B, 10, 5)
    p2 = make_add(0x6000000000000009, SIDE_S, 20, 6)
    oracle.add(0x6000000000000008, SIDE_B, 10, 5)
    oracle.add(0x6000000000000009, SIDE_S, 20, 6)
    await send_packets(dut, [build_frame(mold_datagram([p1, p2], seq=11))])
    rsps = await wait_book_cmds(dut, 2)
    assert rsps[0].status == ST_OK and rsps[1].status == ST_OK
    assert_best(dut, oracle)


@cocotb.test()
async def test_two_ethernet_packets(dut):
    verify_published_sha()
    oracle = BookOracle()
    src, rng = await setup(dut)
    oracle.add(0x700000000000000A, SIDE_B, 15, 4)
    await send_frame(
        dut,
        src,
        rng,
        build_frame(mold_datagram([make_add(0x700000000000000A, SIDE_B, 15, 4)], seq=12)),
    )
    assert (await wait_book_cmds(dut, 1))[0].status == ST_OK
    oracle.add(0x700000000000000B, SIDE_S, 25, 2)
    await send_frame(
        dut,
        src,
        rng,
        build_frame(mold_datagram([make_add(0x700000000000000B, SIDE_S, 25, 2)], seq=13)),
    )
    assert (await wait_book_cmds(dut, 1))[0].status == ST_OK
    assert_best(dut, oracle)


@cocotb.test()
async def test_bad_checksum_no_book_pulse(dut):
    verify_published_sha()
    src, rng = await setup(dut)
    before = read_best(dut)
    frame = build_frame(mold_datagram([make_add(0x800000000000000C, SIDE_B, 1, 0)]))
    bad = bytearray(frame)
    bad[24:26] = b"\xDE\xAD"
    await send_frame(dut, src, rng, bytes(bad))
    await expect_no_rsp(dut)
    assert read_best(dut) == before


@cocotb.test()
async def test_unknown_order_rejected(dut):
    verify_published_sha()
    oracle = BookOracle()
    await send_packets(dut, [build_frame(mold_datagram([make_execute(0xDEADBEEF00000001, 1)], seq=14))])
    got = (await wait_book_cmds(dut, 1))[0]
    assert got.status == ST_UNKNOWN
    assert_best(dut, oracle)


@cocotb.test()
async def test_seventeenth_order_rejected(dut):
    verify_published_sha()
    oracle = BookOracle()
    payloads = []
    for i in range(ORDER_CAP):
        ref = 0x9000000000000000 + i
        payloads.append(make_add(ref, SIDE_B, 1 + i, i % WINDOW))
        oracle.add(ref, SIDE_B, 1 + i, i % WINDOW)
    src, rng = await setup(dut)
    await send_frame(dut, src, rng, build_frame(mold_datagram(payloads, seq=20)))
    await wait_book_cmds(dut, ORDER_CAP)
    before = read_best(dut)
    over = make_add(0x90000000000000FF, SIDE_B, 9, 0)
    oracle.add(0x90000000000000FF, SIDE_B, 9, 0)
    await send_frame(dut, src, rng, build_frame(mold_datagram([over], seq=36)))
    got = (await wait_book_cmds(dut, 1))[0]
    assert got.status == ST_NO_SLOT
    assert read_best(dut) == before
    assert int(dut.overflow_sticky.value) == 1


@cocotb.test()
async def test_reset_clears_book(dut):
    verify_published_sha()
    oracle = BookOracle()
    src, rng = await setup(dut)
    await step_itch(dut, src, rng, oracle, make_add(0xA000000000000001, SIDE_B, 50, 8), 22)
    dut.rst_n.value = 0
    await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    oracle = BookOracle()
    assert not read_best(dut).bid_valid
    await expect_no_rsp(dut, cycles=200)


@cocotb.test()
async def test_best_bid_ask_sixteen_bin_rule(dut):
    verify_published_sha()
    oracle = BookOracle()
    specs = [
        (0xB000000000000001, SIDE_B, 100, 3),
        (0xB000000000000002, SIDE_B, 200, 12),
        (0xB000000000000003, SIDE_B, 50, 15),
        (0xB000000000000004, SIDE_S, 80, 1),
        (0xB000000000000005, SIDE_S, 40, 8),
    ]
    pls = []
    for ref, side, sh, px in specs:
        pls.append(make_add(ref, side, sh, px))
        oracle.add(ref, side, sh, px)
    await send_packets(dut, [build_frame(mold_datagram(pls, seq=30))])
    await wait_book_cmds(dut, len(pls))
    best = read_best(dut)
    exp = oracle.best()
    assert best.bid_price == 15 and best.bid_shares == 50
    assert best.ask_price == 1 and best.ask_shares == 80
    assert_best(dut, oracle)