# P01-T017 — independent itch_rx verification.
"""Cocotb tests for rtl/itch/itch_rx.sv. Event oracle cross-checked with reference/itch_decode.cpp."""

from __future__ import annotations

import hashlib
import os
import random
import struct
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge

RANDOM_SEED = int(os.environ.get("RANDOM_SEED", "20260418"))
CLK_PERIOD_NS = 10
PRICE_MAX = 2_000_000_000
PUBLISHED_SHA256 = (
    "31ecc266d9aa6a5c5815e8c8e14b2cfcf0b9d66972b09945036660da0a257c3b"
)
RTL_PATH = Path(__file__).resolve().parents[1] / "rtl" / "itch" / "itch_rx.sv"
REF_DIR = Path(__file__).resolve().parents[1] / "reference"

LENGTHS = {
    ord("A"): 36,
    ord("F"): 40,
    ord("E"): 31,
    ord("C"): 36,
    ord("X"): 23,
    ord("D"): 19,
    ord("U"): 35,
}


@dataclass
class RtlEvent:
    valid: bool
    msg_type: int = 0
    side: int = 0
    shares: int = 0
    price: int = 0
    reference: int = 0
    new_reference: int = 0
    printable: int = 0


_CPP_ORACLE: Optional[Path] = None


def _ensure_cpp_oracle() -> Path:
    global _CPP_ORACLE
    if _CPP_ORACLE is not None:
        return _CPP_ORACLE
    out = Path(tempfile.gettempdir()) / "p01_itch_rx_cpp_oracle"
    src = out.with_suffix(".cpp")
    src.write_text(
        r"""
#include "itch_decode.hpp"
#include <cstdint>
#include <fstream>
#include <iostream>
#include <variant>
#include <vector>

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    std::ifstream in(argv[1], std::ios::binary);
    std::vector<std::uint8_t> buf((std::istreambuf_iterator<char>(in)), {});
    const itch::DecodeResult dr = itch::decode_message(buf.data(), buf.size());
  if (!dr.accepted()) {
    std::cout << "reject " << itch::decode_status_name(dr.status) << "\n";
    return 0;
  }
  const itch::ItchMessage& m = *dr.message;
  std::uint8_t type = static_cast<std::uint8_t>(itch::message_type(m));
  std::uint8_t side = 0;
  std::uint32_t shares = 0;
  std::uint32_t price = 0;
  std::uint64_t ref = 0;
  std::uint64_t new_ref = 0;
  int printable = 0;
  if (const auto* a = std::get_if<itch::AddOrder>(&m)) {
    side = static_cast<std::uint8_t>(a->side);
    shares = a->shares;
    price = a->price;
    ref = a->order_reference;
  } else if (const auto* f = std::get_if<itch::AddOrderMpid>(&m)) {
    side = static_cast<std::uint8_t>(f->side);
    shares = f->shares;
    price = f->price;
    ref = f->order_reference;
  } else if (const auto* e = std::get_if<itch::OrderExecuted>(&m)) {
    shares = e->executed_shares;
    ref = e->order_reference;
  } else if (const auto* c = std::get_if<itch::OrderExecutedWithPrice>(&m)) {
    shares = c->executed_shares;
    price = c->execution_price;
    ref = c->order_reference;
    printable = c->printable ? 1 : 0;
  } else if (const auto* x = std::get_if<itch::OrderCancel>(&m)) {
    shares = x->canceled_shares;
    ref = x->order_reference;
  } else if (const auto* d = std::get_if<itch::OrderDelete>(&m)) {
    ref = d->order_reference;
  } else if (const auto* u = std::get_if<itch::OrderReplace>(&m)) {
    shares = u->shares;
    price = u->price;
    ref = u->original_order_reference;
    new_ref = u->new_order_reference;
  }
  std::cout << "accept " << int(type) << " " << int(side) << " " << shares << " "
            << price << " " << ref << " " << new_ref << " " << printable << "\n";
  return 0;
}
""",
        encoding="utf-8",
    )
    compile = subprocess.run(
        [
            "c++",
            "-std=c++20",
            "-Wall",
            "-Wextra",
            "-I",
            str(REF_DIR),
            str(src),
            str(REF_DIR / "itch_decode.cpp"),
            "-o",
            str(out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if compile.returncode != 0:
        raise RuntimeError(f"cpp oracle build failed: {compile.stderr}")
    _CPP_ORACLE = out
    return out


def cpp_oracle(payload: bytes) -> RtlEvent:
    exe = _ensure_cpp_oracle()
    with tempfile.NamedTemporaryFile(delete=False) as tmp:
        tmp.write(payload)
        path = tmp.name
    try:
        proc = subprocess.run([str(exe), path], capture_output=True, text=True, check=True)
    finally:
        os.unlink(path)
    line = proc.stdout.strip().splitlines()[-1]
    if line.startswith("reject"):
        return RtlEvent(valid=False)
    parts = line.split()
    assert parts[0] == "accept"
    return RtlEvent(
        valid=True,
        msg_type=int(parts[1]),
        side=int(parts[2]),
        shares=int(parts[3]),
        price=int(parts[4]),
        reference=int(parts[5]),
        new_reference=int(parts[6]),
        printable=int(parts[7]),
    )


def put_be(buf: bytearray, off: int, value: int, width: int) -> None:
  for i in range(width):
    shift = (width - 1 - i) * 8
    buf[off + i] = (value >> shift) & 0xFF


def put_u32(buf: bytearray, off: int, value: int) -> None:
  put_be(buf, off, value, 4)


def put_chars(buf: bytearray, off: int, text: str, width: int) -> None:
  for i in range(width):
    buf[off + i] = ord(text[i]) if i < len(text) else ord(" ")


def fill_common(buf: bytearray) -> None:
  put_be(buf, 1, 0x1234, 2)
  put_be(buf, 3, 0x5678, 2)
  put_be(buf, 5, 0x000001020304, 6)


def make_add_a(side: str, price: int) -> bytes:
  buf = bytearray(LENGTHS[ord("A")])
  buf[0] = ord("A")
  fill_common(buf)
  put_be(buf, 11, 0x0A0B0C0D0E0F1011, 8)
  buf[19] = ord(side)
  put_u32(buf, 20, 1500)
  put_chars(buf, 24, "AAPL", 8)
  put_u32(buf, 32, price)
  return bytes(buf)


def make_add_f(side: str) -> bytes:
  buf = bytearray(LENGTHS[ord("F")])
  buf[0] = ord("F")
  fill_common(buf)
  put_be(buf, 11, 0x1111222233334444, 8)
  buf[19] = ord(side)
  put_u32(buf, 20, 200)
  put_chars(buf, 24, "MSFT", 8)
  put_u32(buf, 32, 250_000_000)
  put_chars(buf, 36, "NITE", 4)
  return bytes(buf)


def make_executed_e() -> bytes:
  buf = bytearray(LENGTHS[ord("E")])
  buf[0] = ord("E")
  fill_common(buf)
  put_be(buf, 11, 0xDEADBEEFCAFEBABE, 8)
  put_u32(buf, 19, 50)
  put_be(buf, 23, 0xAABBCCDDEEFF0011, 8)
  return bytes(buf)


def make_executed_c(printable: str, exec_price: int) -> bytes:
  buf = bytearray(LENGTHS[ord("C")])
  buf[0] = ord("C")
  fill_common(buf)
  put_be(buf, 11, 0x1020304050607080, 8)
  put_u32(buf, 19, 75)
  put_be(buf, 23, 0x9988776655443322, 8)
  buf[31] = ord(printable)
  put_u32(buf, 32, exec_price)
  return bytes(buf)


def make_cancel_x() -> bytes:
  buf = bytearray(LENGTHS[ord("X")])
  buf[0] = ord("X")
  fill_common(buf)
  put_be(buf, 11, 0xCA11C0DE00000001, 8)
  put_u32(buf, 19, 10)
  return bytes(buf)


def make_delete_d() -> bytes:
  buf = bytearray(LENGTHS[ord("D")])
  buf[0] = ord("D")
  fill_common(buf)
  put_be(buf, 11, 0xFEEDFACE00000002, 8)
  return bytes(buf)


def make_replace_u(price: int) -> bytes:
  buf = bytearray(LENGTHS[ord("U")])
  buf[0] = ord("U")
  fill_common(buf)
  put_be(buf, 11, 0xAAAABBBBCCCCDDDD, 8)
  put_be(buf, 19, 0xEEEEFFFF00001111, 8)
  put_u32(buf, 27, 3000)
  put_u32(buf, 31, price)
  return bytes(buf)


def payload_beats(payload: bytes) -> List[Tuple[int, int, bool]]:
  beats: List[Tuple[int, int, bool]] = []
  idx = 0
  while idx < len(payload):
    chunk = payload[idx : idx + 8]
    n = len(chunk)
    last = idx + n >= len(payload)
    data = sum(b << (8 * lane) for lane, b in enumerate(chunk))
    keep = (1 << n) - 1 if last else 0xFF
    beats.append((data, keep, last))
    idx += 8
  return beats


def read_rtl_event(dut) -> RtlEvent:
  return RtlEvent(
    valid=bool(int(dut.out_valid.value)),
    msg_type=int(dut.out_type.value),
    side=int(dut.out_side.value),
    shares=int(dut.out_shares.value),
    price=int(dut.out_price.value),
    reference=int(dut.out_reference.value),
    new_reference=int(dut.out_new_reference.value),
    printable=int(dut.out_printable.value),
  )


async def setup(dut) -> None:
  cocotb.start_soon(Clock(dut.clk, CLK_PERIOD_NS, unit="ns").start())
  dut.rst_n.value = 0
  dut.in_valid.value = 0
  dut.in_last.value = 0
  dut.in_keep.value = 0
  dut.in_data.value = 0
  dut.out_ready.value = 1
  await RisingEdge(dut.clk)
  dut.rst_n.value = 1
  await RisingEdge(dut.clk)


async def send_beats(dut, beats: Sequence[Tuple[int, int, bool]]) -> None:
  for data, keep, last in beats:
    while not int(dut.in_ready.value):
      await RisingEdge(dut.clk)
    dut.in_data.value = data
    dut.in_keep.value = keep
    dut.in_last.value = 1 if last else 0
    dut.in_valid.value = 1
    await RisingEdge(dut.clk)
  dut.in_valid.value = 0
  dut.in_last.value = 0
  dut.in_keep.value = 0


async def wait_event(dut, timeout: int = 32) -> RtlEvent:
  for _ in range(timeout):
    await RisingEdge(dut.clk)
    ev = read_rtl_event(dut)
    if ev.valid:
      return ev
  raise AssertionError("timeout waiting for out_valid")


async def wait_quiet(dut, timeout: int = 16) -> None:
  for _ in range(timeout):
    await RisingEdge(dut.clk)
    if not int(dut.out_valid.value) and int(dut.in_ready.value):
      return
  raise AssertionError("timeout waiting for idle")


def assert_match(ev: RtlEvent, ref: RtlEvent, label: str) -> None:
  assert ev.valid == ref.valid, f"{label}: valid {ev.valid} vs {ref.valid}"
  if not ref.valid:
    assert not ev.valid
    assert ev.shares == 0 and ev.price == 0 and ev.reference == 0
    return
  assert ev.msg_type == ref.msg_type, label
  assert ev.side == ref.side, label
  assert ev.shares == ref.shares, label
  assert ev.price == ref.price, label
  assert ev.reference == ref.reference, label
  assert ev.new_reference == ref.new_reference, label
  assert ev.printable == ref.printable, label


async def run_payload(dut, payload: bytes) -> RtlEvent:
  await send_beats(dut, payload_beats(payload))
  ref = cpp_oracle(payload)
  if ref.valid:
    ev = await wait_event(dut)
  else:
    await wait_quiet(dut)
    ev = read_rtl_event(dut)
  assert_match(ev, ref, "rtl_vs_cpp")
  return ev


def verify_published_sha() -> None:
  digest = hashlib.sha256(RTL_PATH.read_bytes()).hexdigest()
  assert digest == PUBLISHED_SHA256, f"RTL hash {digest} != published {PUBLISHED_SHA256}"


@cocotb.test()
async def test_published_sha256_gate(dut) -> None:
  verify_published_sha()
  await setup(dut)


@cocotb.test()
async def test_seven_types_and_sides(dut) -> None:
  verify_published_sha()
  await setup(dut)
  vectors = [
    make_add_a("B", 42_000_000),
    make_add_a("S", PRICE_MAX),
    make_add_f("B"),
    make_add_f("S"),
    make_executed_e(),
    make_executed_c("Y", 99_000_000),
    make_executed_c("N", 1),
    make_cancel_x(),
    make_delete_d(),
    make_replace_u(PRICE_MAX),
  ]
  for payload in vectors:
    await run_payload(dut, payload)
    dut.out_ready.value = 1
    await RisingEdge(dut.clk)
    while int(dut.out_valid.value):
      await RisingEdge(dut.clk)
    await wait_quiet(dut)


@cocotb.test()
async def test_truncated_overlong_and_semantic_rejects(dut) -> None:
  verify_published_sha()
  await setup(dut)
  rejects = [
    b"\x41",
    make_add_a("B", 1)[: LENGTHS[ord("A")] - 1],
    make_add_a("B", 1) + b"\x00",
    bytes([ord("P")] + [0] * 35),
    make_add_a("X", 1),
    make_executed_c("Q", 1),
    make_add_a("B", PRICE_MAX + 1),
    make_replace_u(PRICE_MAX + 1),
  ]
  for payload in rejects:
    await run_payload(dut, payload)


@cocotb.test()
async def test_illegal_last_keep(dut) -> None:
  verify_published_sha()
  await setup(dut)
  payload = make_add_a("B", 1)
  beats = payload_beats(payload)
  data, _, last = beats[-1]
  beats = list(beats[:-1]) + [(data, 0x18, last)]
  await send_beats(dut, beats)
  await wait_quiet(dut)
  assert not read_rtl_event(dut).valid


@cocotb.test()
async def test_out_ready_stall_holds_fields(dut) -> None:
  verify_published_sha()
  await setup(dut)
  payload = make_add_f("S")
  ref = cpp_oracle(payload)
  dut.out_ready.value = 0
  await send_beats(dut, payload_beats(payload))
  ev = await wait_event(dut)
  assert_match(ev, ref, "stall_initial")
  for _ in range(8):
    await RisingEdge(dut.clk)
    held = read_rtl_event(dut)
    assert_match(held, ref, "stall_hold")
    assert not int(dut.in_ready.value)
  dut.out_ready.value = 1
  await RisingEdge(dut.clk)
  while int(dut.out_valid.value):
    await RisingEdge(dut.clk)
  await wait_quiet(dut)
  dut.out_ready.value = 1
  await run_payload(dut, make_delete_d())


@cocotb.test()
async def test_seeded_random_accept_reject_mix(dut) -> None:
  verify_published_sha()
  rng = random.Random(RANDOM_SEED)
  await setup(dut)

  def random_valid() -> bytes:
    kind = rng.choice(["A", "F", "E", "C", "X", "D", "U"])
    if kind == "A":
      return make_add_a(rng.choice(["B", "S"]), rng.randint(0, PRICE_MAX))
    if kind == "F":
      return make_add_f(rng.choice(["B", "S"]))
    if kind == "E":
      p = bytearray(make_executed_e())
      put_u32(p, 19, rng.randint(0, 1_000_000))
      return bytes(p)
    if kind == "C":
      return make_executed_c(rng.choice(["Y", "N"]), rng.randint(0, PRICE_MAX))
    if kind == "X":
      p = bytearray(make_cancel_x())
      put_u32(p, 19, rng.randint(0, 500_000))
      return bytes(p)
    if kind == "D":
      return make_delete_d()
    return make_replace_u(rng.randint(0, PRICE_MAX))

  for _ in range(24):
    if rng.random() < 0.75:
      payload = random_valid()
    else:
      base = random_valid()
      if rng.random() < 0.5:
        payload = base[: max(1, len(base) - rng.randint(1, 3))]
      else:
        payload = base + bytes(rng.randint(0, 255) for _ in range(rng.randint(1, 4)))
    await run_payload(dut, payload)
    dut.out_ready.value = 1
    if int(dut.out_valid.value):
      await RisingEdge(dut.clk)
    while int(dut.out_valid.value):
      await RisingEdge(dut.clk)
    await wait_quiet(dut)