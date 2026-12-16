# P01-T023 — independent md_rx_pipe verification (Ethernet → MoldUDP64 → ITCH).
"""Cocotb tests for rtl/top/md_rx_pipe.sv at published SHA-256 (P01-T022)."""

from __future__ import annotations

import hashlib
import os
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, Timer
from cocotbext.axi import AxiStreamBus, AxiStreamFrame, AxiStreamSource

RANDOM_SEED = int(os.environ.get("RANDOM_SEED", "20260419"))
CLK_PERIOD_NS = 10
PUBLISHED_SHA256 = (
    "55a464335f0c700e10c986080d5fcfbf1ef80041b25cf9d2fa8d0873428eeeea"
)
RTL_PATH = Path(__file__).resolve().parents[1] / "rtl" / "top" / "md_rx_pipe.sv"

K_SESSION = 10
K_SEQ = 8
K_HDR = 20
ADD_A_LEN = 36


def verify_published_sha() -> None:
    digest = hashlib.sha256(RTL_PATH.read_bytes()).hexdigest()
    assert digest == PUBLISHED_SHA256, f"RTL hash {digest} != published {PUBLISHED_SHA256}"


def fold16(sum_: int) -> int:
    s = sum_ & 0xFFFFFFFF
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return s & 0xFFFF


def ipv4_checksum(hdr20: bytes) -> int:
    assert len(hdr20) == 20
    s = 0
    for i in range(0, 20, 2):
        s += (hdr20[i] << 8) | hdr20[i + 1]
    return (~fold16(s)) & 0xFFFF


def build_frame(payload: bytes, *, ipv4_csum: Optional[int] = None) -> bytes:
    udp_len = 8 + len(payload)
    ipl = 20 + udp_len
    frame = bytearray()
    frame += bytes.fromhex("010203040506") + bytes.fromhex("aabbccddeeff")
    frame += (0x0800).to_bytes(2, "big")
    ipv4 = bytearray(20)
    ipv4[0] = 0x45
    ipv4[2:4] = ipl.to_bytes(2, "big")
    ipv4[4:6] = b"\x12\x34"
    ipv4[8] = 64
    ipv4[9] = 17
    ipv4[12:16] = bytes([192, 168, 1, 1])
    ipv4[16:20] = bytes([192, 168, 1, 2])
    frame += ipv4
    udp = bytearray(8 + len(payload))
    udp[0:2] = (5000).to_bytes(2, "big")
    udp[2:4] = (5001).to_bytes(2, "big")
    udp[4:6] = udp_len.to_bytes(2, "big")
    udp[8:] = payload
    frame += udp[:udp_len]
    if ipv4_csum is None:
        good = ipv4_checksum(bytes(frame[14:34]))
        frame[24:26] = good.to_bytes(2, "big")
    else:
        frame[24:26] = ipv4_csum.to_bytes(2, "big")
    frame[40:42] = b"\x00\x00"
    return bytes(frame)


def put_chars(buf: bytearray, off: int, text: str, width: int) -> None:
    for i in range(width):
        buf[off + i] = ord(text[i]) if i < len(text) else ord(" ")


def put_be(buf: bytearray, off: int, value: int, width: int) -> None:
    for i in range(width):
        shift = (width - 1 - i) * 8
        buf[off + i] = (value >> shift) & 0xFF


def put_u16(buf: bytearray, off: int, value: int) -> None:
    buf[off] = (value >> 8) & 0xFF
    buf[off + 1] = value & 0xFF


def make_add_a_payload() -> bytes:
    buf = bytearray(ADD_A_LEN)
    buf[0] = ord("A")
    put_u16(buf, 1, 0x0102)
    put_u16(buf, 3, 0x0304)
    put_be(buf, 5, 0xAA, 6)
    put_be(buf, 11, 0x1000000000000001, 8)
    buf[19] = ord("B")
    put_be(buf, 20, 100, 4)
    put_chars(buf, 24, "ZZZZ", 8)
    put_be(buf, 32, 42_000_000, 4)
    return bytes(buf)


def mold_datagram_one_add() -> bytes:
    dg = bytearray(K_HDR)
    put_chars(dg, 0, "PIPE000001", K_SESSION)
    put_be(dg, K_SESSION, 77, K_SEQ)
    put_u16(dg, K_SESSION + K_SEQ, 1)
    payload = make_add_a_payload()
    base = len(dg)
    dg.extend(b"\x00\x00")
    put_u16(dg, base, len(payload))
    dg.extend(payload)
    return bytes(dg)


def truncated_mold_datagram() -> bytes:
    """Header claims one 36-byte block but payload ends early."""
    dg = mold_datagram_one_add()
    return dg[: K_HDR + 3]


@dataclass
class ItchEvent:
    msg_type: int
    side: int
    shares: int
    price: int
    reference: int


def expected_add_order() -> ItchEvent:
    return ItchEvent(
        msg_type=ord("A"),
        side=ord("B"),
        shares=100,
        price=42_000_000,
        reference=0x1000000000000001,
    )


async def setup(dut) -> AxiStreamSource:
    cocotb.start_soon(Clock(dut.clk, CLK_PERIOD_NS, unit="ns").start())
    dut.rst_n.value = 0
    dut.out_ready.value = 1
    s_bus = AxiStreamBus.from_prefix(dut, "s")
    src = AxiStreamSource(s_bus, dut.clk, dut.rst_n, reset_active_level=False)
    src.pause = False
    await Timer(50, unit="ns")
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)
    return src


async def send_frame(src: AxiStreamSource, frame: bytes, tuser: int = 0) -> None:
    await src.send(AxiStreamFrame(frame, tuser=tuser))
    await src.wait()


def read_event(dut) -> Optional[ItchEvent]:
    if not int(dut.out_valid.value):
        return None
    return ItchEvent(
        msg_type=int(dut.out_type.value),
        side=int(dut.out_side.value),
        shares=int(dut.out_shares.value),
        price=int(dut.out_price.value),
        reference=int(dut.out_reference.value),
    )


async def wait_one_event(dut, timeout: int = 4000) -> ItchEvent:
    for _ in range(timeout):
        await RisingEdge(dut.clk)
        ev = read_event(dut)
        if ev is not None:
            return ev
    raise AssertionError("timeout waiting for ITCH out_valid")


async def expect_no_event(dut, cycles: int = 600) -> None:
    for _ in range(cycles):
        await RisingEdge(dut.clk)
        assert not int(dut.out_valid.value), "unexpected ITCH event"


@cocotb.test()
async def test_valid_udp_one_add_order(dut):
    verify_published_sha()
    src = await setup(dut)
    await send_frame(src, build_frame(mold_datagram_one_add()))
    ev = await wait_one_event(dut)
    exp = expected_add_order()
    assert ev.msg_type == exp.msg_type
    assert ev.side == exp.side
    assert ev.shares == exp.shares
    assert ev.price == exp.price
    assert ev.reference == exp.reference
    dut.out_ready.value = 1
    await RisingEdge(dut.clk)
    await expect_no_event(dut, cycles=200)


@cocotb.test()
async def test_bad_ipv4_checksum_no_itch(dut):
    verify_published_sha()
    src = await setup(dut)
    frame = build_frame(mold_datagram_one_add(), ipv4_csum=0xDEAD)
    await send_frame(src, frame)
    await expect_no_event(dut)


@cocotb.test()
async def test_truncated_mold_no_itch(dut):
    verify_published_sha()
    src = await setup(dut)
    await send_frame(src, build_frame(truncated_mold_datagram()))
    await expect_no_event(dut)


@cocotb.test()
async def test_random_input_stalls(dut):
    """Seed-driven MAC backpressure; valid add-order frame must still decode."""
    rng = random.Random(RANDOM_SEED)
    verify_published_sha()
    src = await setup(dut)
    fr = AxiStreamFrame(build_frame(mold_datagram_one_add()))
    await src.send(fr)
    while not src.idle():
        if rng.random() < 0.35:
            src.pause = True
            await RisingEdge(dut.clk)
            src.pause = False
        await RisingEdge(dut.clk)
    await src.wait()
    ev = await wait_one_event(dut)
    exp = expected_add_order()
    assert ev.reference == exp.reference and ev.price == exp.price