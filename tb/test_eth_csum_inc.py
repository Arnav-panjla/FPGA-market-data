# P01-S10-V1 — eth_ipv4_udp_rx vs eth_ipv4_udp_rx_csum_inc cycle equivalence (preparation only).
"""
Lockstep twin-parser verification on shared AXI stimulus.

Execute only after engineering/results/P01-S10-I1.json publishes SHA-256 for both
rtl/network/eth_ipv4_udp_rx.sv and rtl/network/eth_ipv4_udp_rx_csum_inc.sv.

Does not claim cycle-latency improvement; only functional/stream equivalence to baseline.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import NextTimeStep, ReadOnly, RisingEdge, Timer
from cocotbext.axi import AxiStreamBus, AxiStreamFrame, AxiStreamSource

from test_eth_ipv4_udp import build_frame

PROJ = Path(__file__).resolve().parents[1]
IMPL_JSON = PROJ / "engineering" / "results" / "P01-S10-I1.json"
RTL_PATHS = (
    PROJ / "rtl" / "network" / "eth_ipv4_udp_rx.sv",
    PROJ / "rtl" / "network" / "eth_ipv4_udp_rx_csum_inc.sv",
)

RANDOM_SEED = int(os.environ.get("RANDOM_SEED", "2026121616"))
CLK_PERIOD_NS = 10

_GATE_OK = False
_RECORDED_HASHES: dict[str, str] = {}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def _expected_digest(data: dict, rel: str) -> str:
    pub = data.get("published_sha256")
    if isinstance(pub, dict):
        v = pub.get(rel)
        if v:
            return str(v).lower()
    if isinstance(pub, str) and len(RTL_PATHS) == 1:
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
    read_only = data.get("read_only_dependencies") or data.get("sources") or []
    if isinstance(read_only, list):
        for item in read_only:
            if isinstance(item, dict) and item.get("path") == rel:
                d = item.get("sha256") or item.get("digest")
                if d:
                    return str(d).lower()
    raise KeyError(f"P01-S10-I1.json has no published_sha256 for {rel!r}")


def load_and_verify_s10_hash() -> dict[str, str]:
    global _GATE_OK, _RECORDED_HASHES
    if _GATE_OK and _RECORDED_HASHES:
        return dict(_RECORDED_HASHES)

    snap = Path(os.environ.get("P01_S10_I1_SNAPSHOT", str(IMPL_JSON)))
    if not snap.is_file():
        raise FileNotFoundError(
            f"missing implementer result {snap}; execute only after P01-S10-I1 publishes hashes"
        )
    data = json.loads(snap.read_text(encoding="utf-8"))
    digests: dict[str, str] = {}
    for rtl in RTL_PATHS:
        if not rtl.is_file():
            raise FileNotFoundError(f"missing RTL {rtl}")
        rel = str(rtl.relative_to(PROJ))
        expected = _expected_digest(data, rel)
        actual = sha256_file(rtl)
        if actual != expected:
            raise AssertionError(f"{rel} hash {actual} != published {expected}")
        digests[rel] = actual
    _GATE_OK = True
    _RECORDED_HASHES = digests
    log = getattr(cocotb, "log", None)
    if log is not None:
        log.info("GATE_OK P01-S10-I1 eth_csum_inc hashes %s", digests)
    return digests


def gate_main() -> int:
    try:
        digests = load_and_verify_s10_hash()
    except (FileNotFoundError, KeyError, AssertionError) as exc:
        print(f"GATE_FAIL: {exc}", file=sys.stderr)
        return 1
    for rel, d in digests.items():
        print(f"GATE_OK P01-S10-I1 {rel} sha256={d}")
    return 0


@dataclass(frozen=True)
class MasterSnap:
    tvalid: int
    tdata: int
    tkeep: int
    tlast: int
    tuser: int


def _master_snap(dut, prefix: str) -> MasterSnap:
    return MasterSnap(
        tvalid=int(getattr(dut, f"{prefix}_m_tvalid").value),
        tdata=int(getattr(dut, f"{prefix}_m_tdata").value),
        tkeep=int(getattr(dut, f"{prefix}_m_tkeep").value),
        tlast=int(getattr(dut, f"{prefix}_m_tlast").value),
        tuser=int(getattr(dut, f"{prefix}_m_tuser").value),
    )


def assert_masters_equal(dut, cycle: int, tag: str) -> None:
    b = _master_snap(dut, "base")
    i = _master_snap(dut, "inc")
    if i.tvalid and not b.tvalid:
        raise AssertionError(f"[{tag}] cycle {cycle}: inc emitted payload beat but base did not")
    for field in MasterSnap.__dataclass_fields__:
        bv = getattr(b, field)
        iv = getattr(i, field)
        assert bv == iv, (
            f"[{tag}] cycle {cycle}: m_{field} mismatch base={bv} inc={iv}"
        )


class CycleMonitor:
    def __init__(self, dut, tag: str) -> None:
        self.dut = dut
        self.tag = tag
        self.cycle = 0
        self._active = False
        self._pending_tlast_accept = False
        self._inc_ready_high_after_tlast = False

    def stop(self) -> None:
        self._active = False

    async def run(self) -> None:
        self._active = True
        while self._active:
            await RisingEdge(self.dut.clk)
            await ReadOnly()
            self.cycle += 1
            if not int(self.dut.rst_n.value):
                self._pending_tlast_accept = False
                continue

            br = int(self.dut.base_s_tready.value)
            ir = int(self.dut.inc_s_tready.value)
            assert br == ir, (
                f"[{self.tag}] cycle {self.cycle}: s_tready mismatch base={br} inc={ir}"
            )

            sv = int(self.dut.s_tvalid.value)
            sl = int(self.dut.s_tlast.value)
            sr = int(self.dut.s_tready.value)
            if sv and sl and sr:
                self._pending_tlast_accept = True
                self._inc_ready_high_after_tlast = False
            elif self._pending_tlast_accept and ir:
                self._inc_ready_high_after_tlast = True
            if self._pending_tlast_accept and self._inc_ready_high_after_tlast and not br:
                raise AssertionError(
                    f"[{self.tag}] cycle {self.cycle}: inc s_tready high after tlast "
                    "before returning to receive (base still not ready)"
                )
            if self._pending_tlast_accept and br and ir:
                self._pending_tlast_accept = False

            assert_masters_equal(self.dut, self.cycle, self.tag)
            await NextTimeStep()


async def setup_pair(dut, *, stall_out: bool = False) -> tuple[AxiStreamSource, CycleMonitor]:
    load_and_verify_s10_hash()
    cocotb.start_soon(Clock(dut.clk, CLK_PERIOD_NS, unit="ns").start())
    dut.rst_n.value = 0
    s_bus = AxiStreamBus.from_prefix(dut, "s")
    src = AxiStreamSource(s_bus, dut.clk, dut.rst_n, reset_active_level=False)
    src.pause = False
    dut.m_tready.value = 0 if stall_out else 1
    mon = CycleMonitor(dut, tag="idle")
    cocotb.start_soon(mon.run())
    await Timer(50, unit="ns")
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)
    return src, mon


async def send_frame_stallable(
    dut,
    src: AxiStreamSource,
    mon: CycleMonitor,
    frame: bytes,
    *,
    tag: str,
    tuser: int = 0,
    rng: Optional[random.Random] = None,
) -> None:
    mon.tag = tag
    fr = AxiStreamFrame(frame, tuser=tuser)
    await src.send(fr)
    if rng is None:
        await src.wait()
        return
    while not src.idle():
        if rng.random() < 0.35:
            src.pause = True
            await RisingEdge(dut.clk)
            src.pause = False
        await RisingEdge(dut.clk)
    await src.wait()


async def quiesce(dut, cycles: int = 400) -> None:
    for _ in range(cycles):
        await RisingEdge(dut.clk)
        if int(dut.base_s_tready.value) and int(dut.inc_s_tready.value):
            if not int(dut.base_m_tvalid.value) and not int(dut.inc_m_tvalid.value):
                return


async def run_scenario(
    dut,
    frame: bytes,
    *,
    tag: str,
    tuser: int = 0,
    stall_in: bool = False,
    stall_out: bool = False,
) -> None:
    src, mon = await setup_pair(dut, stall_out=stall_out)
    mon_task = cocotb.start_soon(mon.run())
    try:
        rng = random.Random(RANDOM_SEED ^ hash(tag)) if stall_in else None
        await send_frame_stallable(dut, src, mon, frame, tag=tag, tuser=tuser, rng=rng)
        if stall_out:
            seen = False
            stable: Optional[tuple[int, int]] = None
            release_ready = False
            for _ in range(500):
                await RisingEdge(dut.clk)
                await ReadOnly()
                if int(dut.inc_m_tvalid.value):
                    d = int(dut.inc_m_tdata.value)
                    k = int(dut.inc_m_tkeep.value)
                    if not seen:
                        seen = True
                        stable = (d, k)
                    else:
                        assert (int(dut.inc_m_tdata.value), int(dut.inc_m_tkeep.value)) == stable
                        assert int(dut.inc_m_tvalid.value) == 1
                    release_ready = True
                    break
            assert seen, f"[{tag}] stall-out: no payload beat on inc"
            if release_ready:
                await NextTimeStep()
                dut.m_tready.value = 1
        await quiesce(dut)
        await Timer(100, unit="ns")
    finally:
        mon.stop()
        await Timer(CLK_PERIOD_NS, unit="ns")
        mon_task.kill()


def _scenarios() -> Iterable[tuple[str, Callable[[], tuple[bytes, dict]]]]:
    def _case(**kwargs):
        payload = kwargs.pop("payload", b"chk-payload-bytes")
        return build_frame(payload, **kwargs), {}

    items: list[tuple[str, Callable[[], tuple[bytes, dict]]]] = [
        ("udp_csum_zero", lambda: _case(payload=b"no-udp-csum", udp_csum=0)),
        (
            "odd_len_nonzero_udp_csum",
            lambda: _case(payload=b"odd", udp_csum=1),
        ),
        ("good_nonzero_udp_csum", lambda: _case(payload=b"chk-ok", udp_csum=1)),
        ("bad_nonzero_udp_csum", lambda: _case(payload=b"bad-udp-csum", udp_csum=-1)),
        ("bad_ipv4_checksum", lambda: _case(payload=b"cs", ipv4_csum=0xDEAD)),
        ("truncation", lambda: (build_frame(b"")[:30], {})),
        ("trailing_bytes", lambda: _case(payload=b"pad", extra_trail=4)),
        ("tuser_reject", lambda: (build_frame(b"err"), {"tuser": 1})),
    ]
    return items


@cocotb.test()
async def test_csum_inc_lockstep_equivalence(dut):
    load_and_verify_s10_hash()
    for tag, mk in _scenarios():
        frame, extra = mk()
        tuser = int(extra.get("tuser", 0))
        await run_scenario(dut, frame, tag=tag, tuser=tuser)

    rng = random.Random(RANDOM_SEED)
    payload = bytes(rng.getrandbits(8) for _ in range(37))
    await run_scenario(
        dut,
        build_frame(payload, udp_csum=1),
        tag="random_input_stalls",
        stall_in=True,
    )
    await run_scenario(
        dut,
        build_frame(b"stall-out-bytes-xyz", udp_csum=1),
        tag="output_stable_while_stalled",
        stall_out=True,
    )


def _pre_sim_hash_gate() -> None:
    if os.environ.get("ETH_CSUM_INC_HASH_GATE_ONLY") == "1":
        load_and_verify_s10_hash()


_pre_sim_hash_gate()


if __name__ == "__main__":
    sys.exit(gate_main())