# P01-T009 — independent Ethernet/IPv4/UDP parser verification (contract-built packets).
"""Cocotb tests for rtl/network/eth_ipv4_udp_rx.sv (P01-T008)."""

from __future__ import annotations

import os
import random
from typing import Iterable, List, Optional

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, Timer
from cocotbext.axi import AxiStreamBus, AxiStreamFrame, AxiStreamSink, AxiStreamSource

RANDOM_SEED = int(os.environ.get("RANDOM_SEED", "20260416"))
CLK_PERIOD_NS = 10

DST_MAC = bytes.fromhex("010203040506")
SRC_MAC = bytes.fromhex("aabbccddeeff")
SRC_IP = bytes([192, 168, 1, 1])
DST_IP = bytes([192, 168, 1, 2])
SRC_PORT = 5000
DST_PORT = 5001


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


def udp_checksum(frame: bytes, udp_len: int) -> int:
    s = 0
    s += (frame[26] << 8) | frame[27]
    s += (frame[28] << 8) | frame[29]
    s += (frame[30] << 8) | frame[31]
    s += (frame[32] << 8) | frame[33]
    s += (0 << 8) | frame[23]
    s += (frame[38] << 8) | frame[39]
    base = 34
    i = 0
    while i + 1 < udp_len:
        s += (frame[base + i] << 8) | frame[base + i + 1]
        i += 2
    if udp_len & 1:
        s += frame[base + udp_len - 1] << 8
    return (~fold16(s)) & 0xFFFF


def build_frame(
    payload: bytes,
    *,
    ethertype: int = 0x0800,
    ver_ihl: int = 0x45,
    ipv4_total: Optional[int] = None,
    udp_length: Optional[int] = None,
    ipv4_csum: Optional[int] = None,
    udp_csum: Optional[int] = 0,
    mf: bool = False,
    frag_offset: int = 0,
    extra_trail: int = 0,
) -> bytes:
    udp_len = udp_length if udp_length is not None else 8 + len(payload)
    ipl = ipv4_total if ipv4_total is not None else 20 + udp_len
    frame = bytearray()
    frame += DST_MAC + SRC_MAC
    frame += ethertype.to_bytes(2, "big")
    ipv4 = bytearray(20)
    ipv4[0] = ver_ihl
    ipv4[1] = 0
    ipv4[2:4] = ipl.to_bytes(2, "big")
    ipv4[4:6] = b"\x12\x34"
    flags_frag = ((0x20 if mf else 0) | ((frag_offset >> 8) & 0x1F)) & 0xFF
    ipv4[6] = flags_frag
    ipv4[7] = frag_offset & 0xFF
    ipv4[8] = 64
    ipv4[9] = 17
    ipv4[10:12] = b"\x00\x00"
    ipv4[12:16] = SRC_IP
    ipv4[16:20] = DST_IP
    frame += ipv4
    udp = bytearray(8 + len(payload))
    udp[0:2] = SRC_PORT.to_bytes(2, "big")
    udp[2:4] = DST_PORT.to_bytes(2, "big")
    udp[4:6] = udp_len.to_bytes(2, "big")
    udp[6:8] = b"\x00\x00"
    udp[8:] = payload
    frame += udp[:udp_len]
    if ipv4_csum is None:
        good = ipv4_checksum(bytes(frame[14:34]))
        frame[24:26] = good.to_bytes(2, "big")
    else:
        frame[24:26] = ipv4_csum.to_bytes(2, "big")
    frame[40:42] = b"\x00\x00"
    if udp_csum == -1:
        cs = udp_checksum(bytes(frame), udp_len)
        bad = cs ^ 0x00FF
        frame[40:42] = bad.to_bytes(2, "big")
    elif udp_csum not in (0, None):
        cs = udp_checksum(bytes(frame), udp_len)
        frame[40:42] = cs.to_bytes(2, "big")
    frame += b"\x00" * extra_trail
    return bytes(frame)


def mold_heartbeat_payload() -> bytes:
    hdr = bytearray(20)
    hdr[0:10] = b"SESS000001"
    hdr[10:18] = (42).to_bytes(8, "big")
    hdr[18:20] = (0).to_bytes(2, "big")
    return bytes(hdr)


def axis_io(dut) -> tuple[AxiStreamSource, AxiStreamSink]:
    s_bus = AxiStreamBus.from_prefix(dut, "s")
    m_bus = AxiStreamBus.from_prefix(dut, "m")
    src = AxiStreamSource(s_bus, dut.clk, dut.rst_n, reset_active_level=False)
    snk = AxiStreamSink(m_bus, dut.clk, dut.rst_n, reset_active_level=False)
    return src, snk


async def setup(dut) -> tuple[AxiStreamSource, AxiStreamSink]:
    cocotb.start_soon(Clock(dut.clk, CLK_PERIOD_NS, unit="ns").start())
    dut.rst_n.value = 0
    src, snk = axis_io(dut)
    snk.pause = False
    src.pause = False
    snk.bus.tready.value = 1
    await Timer(50, unit="ns")
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)
    return src, snk


async def send_frame(src: AxiStreamSource, frame: bytes, tuser: int = 0) -> None:
    fr = AxiStreamFrame(frame, tuser=tuser)
    await src.send(fr)
    await src.wait()


async def drain_payload(snk: AxiStreamSink, timeout: int = 2000) -> bytes:
    for _ in range(timeout):
        if not snk.empty():
            fr = snk.recv_nowait()
            return bytes(fr.tdata)
        await RisingEdge(snk.clock)
    return b""


async def expect_no_payload(snk: AxiStreamSink, dut, cycles: int = 300) -> None:
    snk.bus.tready.value = 1
    for _ in range(cycles):
        assert snk.empty(), "unexpected UDP payload beat on rejected frame"
        await RisingEdge(dut.clk)


async def run_case(dut, frame: bytes, expect: Optional[bytes], tuser: int = 0) -> None:
    src, snk = await setup(dut)
    await send_frame(src, frame, tuser=tuser)
    got = await drain_payload(snk)
    if expect is None:
        await expect_no_payload(snk, dut)
        assert got == b"", f"expected no payload, got {got!r}"
    else:
        assert got == expect, f"payload mismatch got={got!r} expect={expect!r}"


@cocotb.test()
async def test_valid_udp(dut):
    payload = b"hello-udp-parser"
    await run_case(dut, build_frame(payload), payload)


@cocotb.test()
async def test_heartbeat_payload(dut):
    payload = mold_heartbeat_payload()
    assert len(payload) == 20
    await run_case(dut, build_frame(payload), payload)


@cocotb.test()
async def test_two_packets_back_to_back(dut):
    p1 = b"packet-one-payload"
    p2 = b"second-udp-payload!!"
    src, snk = await setup(dut)
    await send_frame(src, build_frame(p1))
    assert await drain_payload(snk) == p1
    await send_frame(src, build_frame(p2))
    assert await drain_payload(snk) == p2


@cocotb.test()
async def test_bad_ethertype(dut):
    await run_case(dut, build_frame(b"x", ethertype=0x1234), None)


@cocotb.test()
async def test_bad_ipv4_length(dut):
    await run_case(dut, build_frame(b"x", ipv4_total=128), None)


@cocotb.test()
async def test_bad_udp_length(dut):
    await run_case(dut, build_frame(b"abcd", udp_length=32), None)


@cocotb.test()
async def test_truncation_short_frame(dut):
    frame = build_frame(b"")
    await run_case(dut, frame[:30], None)


@cocotb.test()
async def test_ipv4_fragment_mf(dut):
    await run_case(dut, build_frame(b"frag", mf=True), None)


@cocotb.test()
async def test_ipv4_fragment_offset(dut):
    await run_case(dut, build_frame(b"frag", frag_offset=8), None)


@cocotb.test()
async def test_ihl_not_five(dut):
    await run_case(dut, build_frame(b"opt", ver_ihl=0x46), None)


@cocotb.test()
async def test_vlan_ethertype(dut):
    await run_case(dut, build_frame(b"vlan", ethertype=0x8100), None)


@cocotb.test()
async def test_bad_ipv4_checksum(dut):
    await run_case(dut, build_frame(b"cs", ipv4_csum=0xDEAD), None)


@cocotb.test()
async def test_udp_checksum_zero_accept(dut):
    payload = b"no-udp-csum"
    await run_case(dut, build_frame(payload, udp_csum=0), payload)


@cocotb.test()
async def test_bad_nonzero_udp_checksum(dut):
    payload = b"bad-udp-csum"
    fr = build_frame(payload, udp_csum=-1)
    await run_case(dut, fr, None)


@cocotb.test()
async def test_good_nonzero_udp_checksum(dut):
    payload = b"chk-ok"
    fr = build_frame(payload, udp_csum=1)
    await run_case(dut, fr, payload)


@cocotb.test()
async def test_zero_length_udp_payload(dut):
    await run_case(dut, build_frame(b""), b"")


@cocotb.test()
async def test_odd_length_nonzero_udp_checksum(dut):
    payload = b"odd"
    assert len(payload) % 2 == 1
    fr = build_frame(payload, udp_csum=1)
    await run_case(dut, fr, payload)


@cocotb.test()
async def test_ipv4_total_ne_udp_plus_twenty(dut):
    """Frame size matches IPv4 total length but ipl != 20 + UDP length."""
    payload = b"ab"
    await run_case(
        dut,
        build_frame(payload, ipv4_total=28, udp_length=10),
        None,
    )


@cocotb.test()
async def test_tuser_rejects(dut):
    await run_case(dut, build_frame(b"err"), None, tuser=1)


@cocotb.test()
async def test_extra_trailing_bytes_reject(dut):
    await run_case(dut, build_frame(b"pad", extra_trail=4), None)


@cocotb.test()
async def test_random_input_stalls(dut):
    rng = random.Random(RANDOM_SEED)
    payload = bytes(rng.getrandbits(8) for _ in range(37))
    frame = build_frame(payload)
    src, snk = await setup(dut)
    fr = AxiStreamFrame(frame)
    await src.send(fr)
    while not src.idle():
        if rng.random() < 0.35:
            src.pause = True
            await RisingEdge(dut.clk)
            src.pause = False
        await RisingEdge(dut.clk)
    await src.wait()
    assert await drain_payload(snk) == payload


@cocotb.test()
async def test_output_stable_while_stalled(dut):
    payload = b"stall-out-bytes-xyz"
    src, snk = await setup(dut)
    snk.bus.tready.value = 0
    await send_frame(src, build_frame(payload))
    seen = False
    stable_data = stable_valid = None
    for _ in range(500):
        await RisingEdge(dut.clk)
        v = int(dut.m_tvalid.value)
        if v:
            d = int(dut.m_tdata.value)
            k = int(dut.m_tkeep.value)
            if not seen:
                seen = True
                stable_data, stable_valid = d, k
            else:
                assert int(dut.m_tdata.value) == stable_data
                assert int(dut.m_tkeep.value) == stable_valid
                assert int(dut.m_tvalid.value) == 1
            snk.bus.tready.value = 1
            break
    assert seen, "no payload beat observed"
    got = await drain_payload(snk)
    assert got == payload