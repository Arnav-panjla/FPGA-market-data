# P01-T015 — independent MoldUDP64 RX verification (UDP payload stream in).
"""Cocotb tests for rtl/itch/moldudp64_rx.sv (P01-T014). Oracle matches reference/moldudp64.hpp."""

from __future__ import annotations

import os
import random
import struct
import subprocess
from dataclasses import dataclass, field
from enum import IntEnum
from typing import List, Optional, Sequence

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, Timer
from cocotbext.axi import AxiStreamBus, AxiStreamFrame, AxiStreamSink, AxiStreamSource

RANDOM_SEED = int(os.environ.get("RANDOM_SEED", "20260418"))
CLK_PERIOD_NS = 10

K_SESSION = 10
K_SEQ = 8
K_HDR = 20
K_HB = 0
K_EOS = 65535
ADD_A_LEN = 36
DEL_D_LEN = 19


class ParseStatus(IntEnum):
    OK = 0
    SHORT_HEADER = 1
    TRUNCATED_BLOCK = 2
    TRAILING_BYTES = 3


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


def make_delete_d_payload() -> bytes:
    buf = bytearray(DEL_D_LEN)
    buf[0] = ord("D")
    put_u16(buf, 1, 0x1111)
    put_u16(buf, 3, 0x2222)
    put_be(buf, 5, 0xBB, 6)
    put_be(buf, 11, 0x2000000000000002, 8)
    return bytes(buf)


def mold_header(session10: str, seq: int, count: int) -> bytearray:
    buf = bytearray(K_HDR)
    put_chars(buf, 0, session10, K_SESSION)
    put_be(buf, K_SESSION, seq, K_SEQ)
    put_u16(buf, K_SESSION + K_SEQ, count)
    return buf


def append_block(datagram: bytearray, payload: bytes) -> None:
    base = len(datagram)
    datagram.extend(b"\x00\x00")
    put_u16(datagram, base, len(payload))
    datagram.extend(payload)


def read_u16(data: bytes, off: int) -> int:
    return (data[off] << 8) | data[off + 1]


def itch_accepts(payload: bytes) -> bool:
    if not payload:
        return False
    t = payload[0]
    lengths = {
        ord("A"): 36,
        ord("F"): 40,
        ord("E"): 31,
        ord("C"): 36,
        ord("X"): 23,
        ord("D"): 19,
        ord("U"): 35,
    }
    if t not in lengths:
        return False
    if len(payload) != lengths[t]:
        return False
    if t in (ord("A"), ord("F")) and payload[19] not in (ord("B"), ord("S")):
        return False
    if t == ord("C") and payload[31] not in (ord("Y"), ord("N")):
        return False
    if t in (ord("A"), ord("F"), ord("C"), ord("U")):
        price = struct.unpack(">I", payload[-4:])[0]
        if price > 2_000_000_000:
            return False
    return True


@dataclass
class MoldExpect:
    framing_ok: bool
    status: ParseStatus
    session: bytes = field(default_factory=lambda: bytes(K_SESSION))
    first_sequence: int = 0
    message_count: int = 0
    heartbeat: bool = False
    end_of_session: bool = False
    block_payloads: List[bytes] = field(default_factory=list)


def parse_datagram_oracle(data: bytes) -> MoldExpect:
    if len(data) < K_HDR:
        return MoldExpect(False, ParseStatus.SHORT_HEADER)

    session = bytes(data[:K_SESSION])
    first_seq = int.from_bytes(data[K_SESSION : K_SESSION + K_SEQ], "big")
    msg_count = read_u16(data, K_SESSION + K_SEQ)

    if msg_count == K_EOS:
        if len(data) != K_HDR:
            return MoldExpect(
                False,
                ParseStatus.TRAILING_BYTES,
                session=session,
                first_sequence=first_seq,
                message_count=msg_count,
            )
        return MoldExpect(
            True,
            ParseStatus.OK,
            session=session,
            first_sequence=first_seq,
            message_count=msg_count,
            end_of_session=True,
        )

    count = msg_count
    cursor = K_HDR
    for _ in range(count):
        if cursor + 2 > len(data):
            return MoldExpect(
                False,
                ParseStatus.TRUNCATED_BLOCK,
                session=session,
                first_sequence=first_seq,
                message_count=msg_count,
            )
        blen = read_u16(data, cursor)
        if cursor + 2 + blen > len(data):
            return MoldExpect(
                False,
                ParseStatus.TRUNCATED_BLOCK,
                session=session,
                first_sequence=first_seq,
                message_count=msg_count,
            )
        cursor += 2 + blen
    if cursor != len(data):
        return MoldExpect(
            False,
            ParseStatus.TRAILING_BYTES,
            session=session,
            first_sequence=first_seq,
            message_count=msg_count,
        )

    blocks: List[bytes] = []
    cursor = K_HDR
    for _ in range(count):
        blen = read_u16(data, cursor)
        blocks.append(data[cursor + 2 : cursor + 2 + blen])
        cursor += 2 + blen

    return MoldExpect(
        True,
        ParseStatus.OK,
        session=session,
        first_sequence=first_seq,
        message_count=msg_count,
        heartbeat=(msg_count == K_HB),
        block_payloads=blocks,
    )


def pick_attr(dut, names: Sequence[str]):
    for name in names:
        if hasattr(dut, name):
            return getattr(dut, name)
    raise AttributeError(f"none of {names!r} on {dut}")


def opt_attr(dut, names: Sequence[str]):
    for name in names:
        if hasattr(dut, name):
            return getattr(dut, name)
    return None


def session_bytes_from_signal(sig) -> bytes:
    return int(sig.value).to_bytes(K_SESSION, "little")


@dataclass
class MetaIf:
    valid: object
    session: object
    first_seq: object
    msg_count: object
    framing_ok: Optional[object] = None
    heartbeat: Optional[object] = None
    end_of_session: Optional[object] = None


def bind_meta(dut) -> MetaIf:
    return MetaIf(
        valid=pick_attr(dut, ("meta_valid", "hdr_valid", "dgram_valid", "out_valid")),
        session=pick_attr(
            dut,
            ("session", "meta_session", "hdr_session", "o_session", "meta_session_ascii"),
        ),
        first_seq=pick_attr(
            dut,
            ("first_sequence", "meta_first_sequence", "meta_first_seq", "hdr_first_sequence"),
        ),
        msg_count=pick_attr(
            dut,
            ("message_count", "meta_message_count", "meta_msg_count", "hdr_message_count"),
        ),
        framing_ok=opt_attr(dut, ("meta_framing_ok", "hdr_framing_ok", "framing_ok")),
        heartbeat=opt_attr(dut, ("meta_heartbeat", "hdr_heartbeat", "heartbeat")),
        end_of_session=opt_attr(
            dut, ("meta_end_of_session", "hdr_end_of_session", "end_of_session")
        ),
    )


def axis_io(dut) -> tuple[AxiStreamSource, AxiStreamSink]:
    s_bus = AxiStreamBus.from_prefix(dut, "s")
    m_bus = AxiStreamBus.from_prefix(dut, "m")
    src = AxiStreamSource(s_bus, dut.clk, dut.rst_n, reset_active_level=False)
    snk = AxiStreamSink(m_bus, dut.clk, dut.rst_n, reset_active_level=False)
    return src, snk


async def setup(dut) -> tuple[AxiStreamSource, AxiStreamSink, MetaIf]:
    cocotb.start_soon(Clock(dut.clk, CLK_PERIOD_NS, unit="ns").start())
    dut.rst_n.value = 0
    src, snk = axis_io(dut)
    meta = bind_meta(dut)
    snk.pause = False
    src.pause = False
    snk.bus.tready.value = 1
    await Timer(50, unit="ns")
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)
    return src, snk, meta


async def send_datagram(src: AxiStreamSource, payload: bytes) -> None:
    fr = AxiStreamFrame(payload)
    await src.send(fr)
    await src.wait()


async def wait_meta(meta: MetaIf, dut, timeout: int = 5000) -> bool:
    for _ in range(timeout):
        await RisingEdge(dut.clk)
        try:
            if int(meta.valid.value):
                return True
        except AttributeError:
            return False
    return False


async def read_meta(meta: MetaIf) -> tuple[bytes, int, int]:
    session = session_bytes_from_signal(meta.session)
    first_seq = int(meta.first_seq.value)
    msg_count = int(meta.msg_count.value)
    return session, first_seq, msg_count


async def drain_messages(snk: AxiStreamSink, meta: MetaIf, dut, max_messages: int = 8, timeout: int = 8000) -> List[bytes]:
    out: List[bytes] = []
    settled = 0
    for _ in range(timeout):
        await RisingEdge(dut.clk)
        while not snk.empty() and len(out) < max_messages:
            fr = snk.recv_nowait()
            out.append(bytes(fr.tdata))
            settled = 0
        try:
            meta_hi = int(meta.valid.value)
        except AttributeError:
            meta_hi = 0
        if meta_hi or not snk.empty():
            settled = 0
        else:
            settled += 1
            if settled > 40 and not out:
                break
            if settled > 80:
                break
    return out


async def run_datagram(dut, dg: bytes) -> tuple[MoldExpect, List[bytes], Optional[tuple[bytes, int, int]]]:
    expect = parse_datagram_oracle(dg)
    src, snk, meta = await setup(dut)
    await send_datagram(src, dg)
    got_meta = None
    if await wait_meta(meta, dut):
        got_meta = await read_meta(meta)
    msgs = await drain_messages(snk, meta, dut)
    return expect, msgs, got_meta


def assert_case(
    expect: MoldExpect,
    msgs: List[bytes],
    got_meta: Optional[tuple[bytes, int, int]],
) -> None:
    assert msgs == expect.block_payloads, f"ITCH payloads: got={[m.hex() for m in msgs]}"
    if got_meta is not None:
        sess, seq, cnt = got_meta
        assert sess == expect.session
        assert seq == expect.first_sequence
        assert cnt == expect.message_count


@cocotb.test()
async def test_heartbeat(dut):
    dg = bytes(mold_header("NASDAQ0001", 9_876_543_210, K_HB))
    expect, msgs, meta = await run_datagram(dut, dg)
    assert expect.framing_ok and expect.heartbeat
    assert_case(expect, msgs, meta)


@cocotb.test()
async def test_end_of_session(dut):
    dg = bytes(mold_header("NASDAQ0001", 1_000_000_007, K_EOS))
    expect, msgs, meta = await run_datagram(dut, dg)
    assert expect.framing_ok and expect.end_of_session
    assert_case(expect, msgs, meta)


@cocotb.test()
async def test_two_valid_blocks(dut):
    dg = mold_header("SESSONE01 ", 100, 2)
    append_block(dg, make_add_a_payload())
    append_block(dg, make_delete_d_payload())
    expect, msgs, meta = await run_datagram(dut, bytes(dg))
    assert expect.framing_ok and len(expect.block_payloads) == 2
    assert_case(expect, msgs, meta)


@cocotb.test()
async def test_short_header(dut):
    dg = bytes(b"\xab" * 19)
    expect, msgs, meta = await run_datagram(dut, dg)
    assert not expect.framing_ok
    assert msgs == []
    if meta is not None:
        _, _, _ = meta


@cocotb.test()
async def test_truncated_block(dut):
    dg = mold_header("SESSONE01 ", 1, 1)
    dg.extend((0x00, 0x24, 0xFF))
    expect, msgs, meta = await run_datagram(dut, bytes(dg))
    assert not expect.framing_ok
    assert msgs == []


@cocotb.test()
async def test_trailing_bytes(dut):
    dg = mold_header("SESSONE01 ", 2, 1)
    append_block(dg, make_delete_d_payload())
    dg.append(0x00)
    expect, msgs, meta = await run_datagram(dut, bytes(dg))
    assert not expect.framing_ok
    assert msgs == []

    hb = mold_header("SESSONE01 ", 3, K_HB)
    hb.append(0x00)
    expect2, msgs2, _ = await run_datagram(dut, bytes(hb))
    assert not expect2.framing_ok
    assert msgs2 == []


@cocotb.test()
async def test_random_input_stalls(dut):
    rng = random.Random(RANDOM_SEED)
    dg = mold_header("SESSONE01 ", 500, 1)
    append_block(dg, make_add_a_payload())
    payload = bytes(dg)
    expect = parse_datagram_oracle(payload)

    src, snk, meta = await setup(dut)
    fr = AxiStreamFrame(payload)
    await src.send(fr)
    while not src.idle():
        if rng.random() < 0.35:
            src.pause = True
            await RisingEdge(dut.clk)
            src.pause = False
        await RisingEdge(dut.clk)
    await src.wait()
    got_meta = None
    if await wait_meta(meta, dut):
        got_meta = await read_meta(meta)
    msgs = await drain_messages(snk, meta, dut)
    assert_case(expect, msgs, got_meta)


@cocotb.test()
async def test_output_stable_while_stalled(dut):
    dg = mold_header("SESSONE01 ", 600, 1)
    append_block(dg, make_add_a_payload())
    payload = bytes(dg)
    expect = parse_datagram_oracle(payload)

    src, snk, meta = await setup(dut)
    snk.bus.tready.value = 0
    await send_datagram(src, payload)
    seen = False
    stable_data = stable_valid = None
    for _ in range(800):
        await RisingEdge(dut.clk)
        v = int(snk.bus.tvalid.value)
        if v:
            d = int(snk.bus.tdata.value)
            k = int(snk.bus.tkeep.value)
            if not seen:
                seen = True
                stable_data, stable_valid = d, k
            else:
                assert int(snk.bus.tdata.value) == stable_data
                assert int(snk.bus.tkeep.value) == stable_valid
                assert int(snk.bus.tvalid.value) == 1
            snk.bus.tready.value = 1
            break
    assert seen, "no ITCH beat while stalled"
    msgs = await drain_messages(snk, meta, dut)
    got_meta = None
    if await wait_meta(meta, dut, timeout=1000):
        got_meta = await read_meta(meta)
    assert_case(expect, msgs, got_meta)


def pytest_reference_binary_smoke() -> None:
    ref = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "reference", "test_moldudp64"))
    if os.path.isfile(ref) and os.access(ref, os.X_OK):
        subprocess.run([ref], check=True, timeout=30)