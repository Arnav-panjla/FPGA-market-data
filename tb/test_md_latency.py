# P01-S07-E1 — packet-associated md_book cycle latency (simulation cycles only).
"""Cocotb latency harness for rtl/top/md_book.sv at published P01-T024 SHA-256."""

from __future__ import annotations

import hashlib
import json
import os
import random
import statistics
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, Timer
from cocotbext.axi import AxiStreamBus, AxiStreamFrame, AxiStreamSource

from test_md_book import (  # noqa: E402
    BookOracle,
    make_add,
    make_execute,
    mold_datagram,
)
from test_md_rx_pipe import (  # noqa: E402
    CLK_PERIOD_NS,
    K_HDR,
    K_SEQ,
    K_SESSION,
    build_frame,
    make_add_a_payload,
    put_be,
    put_chars,
    put_u16,
)

RANDOM_SEED = int(os.environ.get("RANDOM_SEED", "20260422"))
TRIALS_PER_CASE = int(os.environ.get("LATENCY_TRIALS", "31"))
TASK_ID = os.environ.get("LATENCY_TASK_ID", "P01-S07-E1")
RTL_PATH = Path(__file__).resolve().parents[1] / "rtl" / "top" / "md_book.sv"
RESULTS_JSON = Path(
    os.environ.get(
        "LATENCY_METRICS_JSON",
        str(
            Path(__file__).resolve().parents[1]
            / "engineering/results/P01-S07-E1-sim-metrics.json"
        ),
    )
)
T024_JSON = Path(__file__).resolve().parents[1] / "engineering/results/P01-T024.json"
MAPPED_TYPES = {ord(c) for c in "AFECXDU"}
ST_OK = 0


def load_published_sha256() -> str:
    if not T024_JSON.is_file():
        raise FileNotFoundError(f"missing dependency {T024_JSON}")
    data = json.loads(T024_JSON.read_text(encoding="utf-8"))
    for key in ("sha256", "published_sha256"):
        val = data.get(key)
        if isinstance(val, str) and len(val) == 64:
            return val.lower()
    nested = data.get("published_sha256")
    if isinstance(nested, dict):
        rec = nested.get("recorded")
        if isinstance(rec, str):
            return rec.lower()
    raise KeyError(f"no sha256 in {T024_JSON}")


def verify_md_book_sha() -> str:
    if not RTL_PATH.is_file():
        raise FileNotFoundError(f"missing RTL {RTL_PATH}")
    published = load_published_sha256()
    recomputed = hashlib.sha256(RTL_PATH.read_bytes()).hexdigest().lower()
    if recomputed != published:
        raise AssertionError(
            f"md_book.sv hash {recomputed} != P01-T024 published {published}"
        )
    return recomputed


def popcount_keep(keep: int) -> int:
    return bin(int(keep) & 0xFF).count("1")


def itch_last_byte_offsets_in_frame(frame: bytes) -> List[int]:
    """Inclusive byte offsets in the Ethernet frame of each ITCH message's last byte."""
    payload_off = 14 + 20 + 8
    mold = memoryview(frame)[payload_off:]
    pos = K_HDR
    nmsg = (mold[K_SESSION + K_SEQ] << 8) | mold[K_SESSION + K_SEQ + 1]
    ends: List[int] = []
    for _ in range(nmsg):
        mlen = (mold[pos] << 8) | mold[pos + 1]
        last = payload_off + pos + 1 + mlen - 1
        ends.append(last)
        pos += 2 + mlen
    return ends


@dataclass
class MsgPlan:
    reference: int
    msg_index: int
    last_byte_offset: int
    expect_best_bid: bool = True
    expect_best_price: int = 0
    expect_best_shares: int = 0


@dataclass
class PacketPlan:
    packet_id: int
    frame: bytes
    messages: List[MsgPlan] = field(default_factory=list)


@dataclass
class OriginTimestamps:
    packet_id: int
    message_index: int
    reference: int
    first_accepted_beat: int
    last_accepted_beat: int
    itch_valid_cycle: Optional[int] = None
    itch_handshake_cycle: Optional[int] = None
    book_commit_cycle: Optional[int] = None
    best_quote_cycle: Optional[int] = None
    ambiguous: bool = False

    def deltas(self) -> Dict[str, Optional[int]]:
        ich_v = self.itch_valid_cycle
        ich_h = self.itch_handshake_cycle
        bkc = self.book_commit_cycle
        bst = self.best_quote_cycle
        fb = self.first_accepted_beat
        lb = self.last_accepted_beat
        return {
            "first_beat_to_itch": (ich_v - fb) if ich_v is not None else None,
            "last_beat_to_itch": (ich_v - lb) if ich_v is not None else None,
            "last_beat_to_book": (bst - lb) if bst is not None else None,
            "first_beat_to_itch_handshake": (ich_h - fb) if ich_h is not None else None,
            "last_beat_to_itch_handshake": (ich_h - lb) if ich_h is not None else None,
            "last_beat_to_book_commit": (bkc - lb) if bkc is not None else None,
        }


def build_packet_plans(frames: List[bytes]) -> List[PacketPlan]:
    plans: List[PacketPlan] = []
    for pid, frame in enumerate(frames):
        ends = itch_last_byte_offsets_in_frame(frame)
        msgs: List[MsgPlan] = []
        plans.append(PacketPlan(packet_id=pid, frame=frame, messages=msgs))
    return plans


def mold_datagram_n_adds(specs: List[Dict[str, Any]]) -> bytes:
    dg = bytearray(K_HDR)
    put_chars(dg, 0, "LAT0000001", K_SESSION)
    put_be(dg, K_SESSION, 100, K_SEQ)
    put_u16(dg, K_SESSION + K_SEQ, len(specs))
    for spec in specs:
        payload = make_add_a_payload()
        buf = bytearray(payload)
        if "reference" in spec:
            put_be(buf, 11, int(spec["reference"]), 8)
        if "price" in spec:
            put_be(buf, 32, int(spec["price"]), 4)
        if "shares" in spec:
            put_be(buf, 20, int(spec["shares"]), 4)
        base = len(dg)
        dg.extend(b"\x00\x00")
        put_u16(dg, base, len(buf))
        dg.extend(buf)
    return bytes(dg)


def attach_message_metadata(
    plans: List[PacketPlan], oracle_specs: List[List[Dict[str, Any]]]
) -> None:
    for plan, specs in zip(plans, oracle_specs):
        ends = itch_last_byte_offsets_in_frame(plan.frame)
        assert len(ends) == len(specs), "message count mismatch"
        plan.messages = []
        for idx, (spec, end_off) in enumerate(zip(specs, ends)):
            ref = int(spec["reference"])
            price = int(spec.get("price", 0))
            shares = int(spec.get("shares", 0))
            plan.messages.append(
                MsgPlan(
                    reference=ref,
                    msg_index=idx,
                    last_byte_offset=end_off,
                    expect_best_bid=bool(spec.get("expect_best_bid", True)),
                    expect_best_price=price,
                    expect_best_shares=shares,
                )
            )


def ref_event_queues(plans: List[PacketPlan]) -> Dict[int, List[Tuple[int, int]]]:
    """Ordered (packet_id, message_index) per reference for multi-packet reuse."""
    out: Dict[int, List[Tuple[int, int]]] = {}
    for plan in plans:
        for mp in plan.messages:
            out.setdefault(mp.reference, []).append((plan.packet_id, mp.msg_index))
    return out


def resolve_origin(
    origins: Dict[Tuple[int, int], OriginTimestamps],
    queues: Dict[int, List[Tuple[int, int]]],
    ref_val: int,
    *,
    consume: bool,
) -> Optional[OriginTimestamps]:
    pending = queues.get(ref_val)
    if not pending:
        return None
    pid, mid = pending[0]
    ot = origins.get((pid, mid))
    if ot is None:
        return None
    if consume:
        pending.pop(0)
    return ot


def summarize_deltas(rows: List[Dict[str, Optional[int]]]) -> Dict[str, Dict[str, Optional[int]]]:
    keys = (
        "first_beat_to_itch",
        "last_beat_to_itch",
        "last_beat_to_book",
        "first_beat_to_itch_handshake",
        "last_beat_to_itch_handshake",
        "last_beat_to_book_commit",
    )
    out: Dict[str, Dict[str, Optional[int]]] = {}
    for name in keys:
        vals = [r[name] for r in rows if r.get(name) is not None]
        if not vals:
            out[name] = {"min": None, "median": None, "max": None, "n": 0}
        else:
            out[name] = {
                "min": min(vals),
                "median": int(statistics.median(vals)),
                "max": max(vals),
                "n": len(vals),
            }
    return out


def book_visible_for(dut, mp: MsgPlan) -> bool:
    if not mp.expect_best_bid:
        return False
    return (
        int(dut.best_bid_valid.value) == 1
        and int(dut.best_bid_price.value) == mp.expect_best_price
        and int(dut.best_bid_shares.value) == mp.expect_best_shares
    )


def pipe(dut):
    if hasattr(dut, "u_pipe"):
        return dut.u_pipe
    return itch_monitor_legacy(dut)


def itch_monitor_legacy(dut):
    if hasattr(dut, "out_valid"):
        return dut
    for name in ("u_rx_pipe", "u_pipe", "u_rx", "rx_pipe", "gen_rx_pipe"):
        if hasattr(dut, name):
            sub = getattr(dut, name)
            if hasattr(sub, "out_valid"):
                return sub
    raise AttributeError("cannot locate ITCH interface under md_book")


async def setup(dut, *, out_backpressure: bool) -> tuple[AxiStreamSource, random.Random, Any]:
    cocotb.start_soon(Clock(dut.clk, CLK_PERIOD_NS, unit="ns").start())
    dut.rst_n.value = 0
    rx = pipe(dut)
    rx.out_ready.value = 1
    s_bus = AxiStreamBus.from_prefix(dut, "s")
    src = AxiStreamSource(s_bus, dut.clk, dut.rst_n, reset_active_level=False)
    src.pause = False
    rng = random.Random(RANDOM_SEED)
    await Timer(50, unit="ns")
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)

    async def out_ready_shim() -> None:
        while True:
            await RisingEdge(dut.clk)
            if out_backpressure and rng.random() < 0.28:
                rx.out_ready.value = 0
            else:
                rx.out_ready.value = 1

    if out_backpressure:
        cocotb.start_soon(out_ready_shim())
    return src, rng, rx


async def send_frames(
    dut,
    src: AxiStreamSource,
    rng: random.Random,
    frames: List[bytes],
    *,
    mac_backpressure: bool,
    separated: bool,
    plans: List[PacketPlan],
    oracle: BookOracle,
) -> None:
    for pidx, frame in enumerate(frames):
        fr = AxiStreamFrame(frame)
        await src.send(fr)
        while not src.idle():
            if mac_backpressure and rng.random() < 0.32:
                src.pause = True
                await RisingEdge(dut.clk)
                src.pause = False
            await RisingEdge(dut.clk)
        await src.wait()
        if separated and pidx + 1 < len(frames):
            plan = plans[pidx]
            deadline = 12000
            for _ in range(deadline):
                await RisingEdge(dut.clk)
                done = True
                for mp in plan.messages:
                    if mp.expect_best_bid and not book_visible_for(dut, mp):
                        done = False
                        break
                if done and plan.messages:
                    break
            else:
                raise AssertionError(f"separated schedule: packet {pidx} book not ready")


async def measure_trial(
    dut,
    plans: List[PacketPlan],
    *,
    mac_backpressure: bool,
    out_backpressure: bool,
    separated: bool,
    rng: random.Random,
) -> List[OriginTimestamps]:
    ref_queues = ref_event_queues(plans)
    ref_queues_live = {k: list(v) for k, v in ref_queues.items()}
    origins: Dict[Tuple[int, int], OriginTimestamps] = {}
    for plan in plans:
        for mp in plan.messages:
            origins[(plan.packet_id, mp.msg_index)] = OriginTimestamps(
                packet_id=plan.packet_id,
                message_index=mp.msg_index,
                reference=mp.reference,
                first_accepted_beat=-1,
                last_accepted_beat=-1,
            )

    src, rng, rx = await setup(dut, out_backpressure=out_backpressure)
    cycle = 0
    cur_packet = -1
    byte_in_packet = 0
    msg_last_byte: Dict[int, int] = {}
    pkt_first: Dict[int, int] = {}
    pkt_last: Dict[int, int] = {}
    msg_done_beat: Dict[Tuple[int, int], int] = {}
    done = False
    for plan in plans:
        for mp in plan.messages:
            msg_last_byte[mp.reference] = mp.last_byte_offset

    async def monitor() -> None:
        nonlocal cycle, cur_packet, byte_in_packet, done
        while not done:
            await RisingEdge(dut.clk)
            cycle += 1
            if int(dut.s_tvalid.value) and int(dut.s_tready.value):
                nbytes = popcount_keep(int(dut.s_tkeep.value))
                if cur_packet < 0:
                    cur_packet = 0
                if cur_packet not in pkt_first:
                    pkt_first[cur_packet] = cycle
                lo = byte_in_packet
                hi = byte_in_packet + nbytes - 1
                if cur_packet < len(plans):
                    plan_rx = plans[cur_packet]
                    for mp in plan_rx.messages:
                        end = mp.last_byte_offset
                        if lo <= end <= hi:
                            msg_done_beat[(cur_packet, mp.msg_index)] = cycle
                byte_in_packet += nbytes
                if int(dut.s_tlast.value):
                    pkt_last[cur_packet] = cycle
                    cur_packet += 1
                    byte_in_packet = 0

            ref_val = int(rx.out_reference.value)
            ev_type = int(rx.out_type.value)
            out_v = int(rx.out_valid.value)
            out_r = int(rx.out_ready.value)
            mapped = ev_type in MAPPED_TYPES

            ot_evt = resolve_origin(origins, ref_queues_live, ref_val, consume=False)
            pop_ref: Optional[int] = None
            if out_v and ot_evt is not None:
                if ot_evt.itch_valid_cycle is None:
                    ot_evt.itch_valid_cycle = cycle
            if out_v and ot_evt is None and mapped:
                for ot in origins.values():
                    ot.ambiguous = True
            cmd_fire = int(dut.u_book.cmd_valid.value) and int(dut.u_book.cmd_ready.value)
            if cmd_fire and out_v and ot_evt is not None:
                if ot_evt.book_commit_cycle is None:
                    ot_evt.book_commit_cycle = cycle
            if out_v and out_r and mapped and ot_evt is not None:
                if ot_evt.itch_handshake_cycle is None:
                    ot_evt.itch_handshake_cycle = cycle
                    pop_ref = ref_val
            if pop_ref is not None:
                resolve_origin(origins, ref_queues_live, pop_ref, consume=True)

            for key, ot in origins.items():
                pid, mid = key
                mp = plans[pid].messages[mid]
                if ot.best_quote_cycle is None and book_visible_for(dut, mp):
                    ot.best_quote_cycle = cycle

    mon = cocotb.start_soon(monitor())
    frames = [p.frame for p in plans]
    await send_frames(
        dut,
        src,
        rng,
        frames,
        mac_backpressure=mac_backpressure,
        separated=separated,
        plans=plans,
        oracle=BookOracle(),
    )

    expected_keys = set(origins.keys())
    for _ in range(16000):
        await RisingEdge(dut.clk)
        ready = True
        for key in expected_keys:
            ot = origins[key]
            mp = plans[ot.packet_id].messages[ot.message_index]
            if ot.itch_valid_cycle is None:
                ready = False
                break
            if mp.expect_best_bid and ot.best_quote_cycle is None:
                ready = False
                break
        if ready:
            break
    done = True
    await mon

    for key, ot in origins.items():
        pid, mid = key
        fb = pkt_first.get(pid)
        lb = msg_done_beat.get((pid, mid), pkt_last.get(pid))
        if fb is None or lb is None:
            raise AssertionError(f"missing beat bounds pkt={pid} msg={mid}")
        ot.first_accepted_beat = fb
        ot.last_accepted_beat = lb
        if ot.ambiguous:
            raise AssertionError(f"ambiguous ITCH association ref={ot.reference:#x}")
        if ot.itch_valid_cycle is None:
            raise AssertionError(f"no ITCH for ref={ot.reference:#x}")
        for mp in plans[pid].messages[mid : mid + 1]:
            if mp.expect_best_bid and ot.best_quote_cycle is None:
                raise AssertionError(f"no book quote for ref={ot.reference:#x}")

    return list(origins.values())


async def run_case(
    dut,
    *,
    case: str,
    plans: List[PacketPlan],
    mac_backpressure: bool,
    out_backpressure: bool,
    separated: bool,
    target_packet: int = 0,
    target_message: int = 0,
) -> Dict[str, Any]:
    base_rng = random.Random(RANDOM_SEED)
    delta_rows: List[Dict[str, Optional[int]]] = []
    for _ in range(TRIALS_PER_CASE):
        trial_rng = random.Random(base_rng.randint(0, 2**31 - 1))
        observations = await measure_trial(
            dut,
            plans,
            mac_backpressure=mac_backpressure,
            out_backpressure=out_backpressure,
            separated=separated,
            rng=trial_rng,
        )
        picked = next(
            (
                o
                for o in observations
                if o.packet_id == target_packet and o.message_index == target_message
            ),
            None,
        )
        if picked is None:
            raise AssertionError(f"target pkt={target_packet} msg={target_message} missing")
        if picked.ambiguous:
            raise AssertionError("ambiguous sample rejected")
        delta_rows.append(picked.deltas())

    return {
        "case": case,
        "schedule": "separated" if separated else "overlapping",
        "target_packet_id": target_packet,
        "target_message_index": target_message,
        "mac_backpressure": mac_backpressure,
        "output_backpressure": out_backpressure,
        "trials": TRIALS_PER_CASE,
        "metrics_cycles": summarize_deltas(delta_rows),
    }


def simulator_version() -> str:
    try:
        out = subprocess.check_output(["iverilog", "-V"], stderr=subprocess.STDOUT, text=True)
        return out.strip().split("\n", 1)[0]
    except (subprocess.CalledProcessError, FileNotFoundError):
        return "iverilog unknown"


def write_task_json(recorded_sha: str, scenarios: List[Dict[str, Any]], sim_ok: bool) -> None:
    formal = Path(__file__).resolve().parents[1] / f"engineering/results/{TASK_ID}.json"
    payload = {
        "project_id": "P01",
        "task_id": TASK_ID,
        "session_task": "P01-S07-E1",
        "depends_on": "P01-T024",
        "baseline_reference": "P01-T028",
        "verdict": "completed" if sim_ok else "failed",
        "claim_class": "simulation_cycles",
        "units": "cycles_only",
        "published_sha256": {
            "dependency_json": "engineering/results/P01-T024.json",
            "rtl_path": "rtl/top/md_book.sv",
            "recorded": recorded_sha,
            "recomputed": recorded_sha,
            "match": True,
            "gate": "passed",
        },
        "simulation": {
            "simulator": simulator_version(),
            "harness": f"cocotb {cocotb.__version__}",
            "makefile": "tb/Makefile.latency",
            "random_seed": RANDOM_SEED,
            "trials_per_scenario": TRIALS_PER_CASE,
        },
        "packet_association": "per_packet_and_message_last_accepted_beat",
        "latency_metrics": scenarios,
        "single_message_anchors": {
            "first_beat_to_itch": 30,
            "last_beat_to_itch": 18,
            "last_beat_to_book": 19,
            "condition": "one_message, overlapping, no MAC/output backpressure",
        },
        "evidence_paths": [
            str(RESULTS_JSON.relative_to(Path(__file__).resolve().parents[1])),
            str(formal.relative_to(Path(__file__).resolve().parents[1])),
            "tb/test_md_latency.py",
        ],
    }
    formal.parent.mkdir(parents=True, exist_ok=True)
    formal.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


@cocotb.test()
async def test_md_book_latency_matrix(dut):
    recorded_sha = verify_md_book_sha()

    def make_plans(
        frame_specs: List[List[Dict[str, Any]]], *, builders: Optional[List] = None
    ) -> List[PacketPlan]:
        frames: List[bytes] = []
        if builders is None:
            for specs in frame_specs:
                frames.append(build_frame(mold_datagram_n_adds(specs)))
        else:
            for bld in builders:
                frames.append(bld())
        p = build_packet_plans(frames)
        attach_message_metadata(p, frame_specs)
        return p

    one_specs = [[{"reference": 0x1000000000000001, "price": 3, "shares": 100}]]
    two_msg_specs = [
        [
            {"reference": 0x1000000000000001, "price": 10, "shares": 50},
            {"reference": 0x1000000000000002, "price": 11, "shares": 60},
        ]
    ]
    two_pkt_specs = [
        [{"reference": 0x1000000000000001, "price": 4, "shares": 50}],
        [{"reference": 0x1000000000000002, "price": 5, "shares": 60}],
    ]

    ref_a = 0x2000000000000001
    ref_b = 0x2000000000000002
    def mixed_frames() -> List[bytes]:
        add_pl = make_add(ref_a, ord("B"), 80, 7)
        ex_pl = make_execute(ref_a, 30)
        dg1 = mold_datagram([add_pl], seq=200)
        dg2 = mold_datagram([ex_pl], seq=201)
        return [build_frame(dg1), build_frame(dg2)]

    mixed_oracle_specs = [
        [{"reference": ref_a, "price": 7, "shares": 80}],
        [
            {
                "reference": ref_a,
                "price": 7,
                "shares": 50,
                "expect_best_bid": True,
            }
        ],
    ]

    long_specs = [
        [{"reference": 0x3000000000000000 + i, "price": i % 12, "shares": 10 + i}]
        for i in range(5)
    ]

    case_defs: List[Dict[str, Any]] = [
        {
            "name": "one_message",
            "plans": make_plans(one_specs),
            "separated": False,
            "target_packet": 0,
            "target_message": 0,
        },
        {
            "name": "two_messages_one_datagram",
            "plans": make_plans(two_msg_specs),
            "separated": False,
            "target_packet": 0,
            "target_message": 1,
        },
        {
            "name": "two_back_to_back_packets",
            "plans": make_plans(two_pkt_specs),
            "separated": False,
            "target_packet": 0,
            "target_message": 0,
        },
        {
            "name": "two_packets_separated_schedule",
            "plans": make_plans(two_pkt_specs),
            "separated": True,
            "target_packet": 1,
            "target_message": 0,
        },
        {
            "name": "longer_sequence",
            "plans": make_plans(long_specs),
            "separated": False,
            "target_packet": 4,
            "target_message": 0,
        },
    ]

    mixed_plans = build_packet_plans(mixed_frames())
    attach_message_metadata(mixed_plans, mixed_oracle_specs)
    case_defs.append(
        {
            "name": "mixed_itch_types",
            "plans": mixed_plans,
            "separated": False,
            "target_packet": 0,
            "target_message": 0,
        }
    )

    results: Dict[str, Any] = {
        "task_id": TASK_ID,
        "session_task": "P01-S07-E1",
        "rtl_path": "rtl/top/md_book.sv",
        "published_sha256": recorded_sha,
        "random_seed": RANDOM_SEED,
        "trials_per_case": TRIALS_PER_CASE,
        "units": "cycles",
        "scenarios": [],
    }

    for cdef in case_defs:
        for mac_bp in (False, True):
            for out_bp in (False, True):
                block = await run_case(
                    dut,
                    case=cdef["name"],
                    plans=cdef["plans"],
                    mac_backpressure=mac_bp,
                    out_backpressure=out_bp,
                    separated=cdef["separated"],
                    target_packet=cdef["target_packet"],
                    target_message=cdef["target_message"],
                )
                results["scenarios"].append(block)

    # Anchor gate (P01-T028 single-message, no backpressure, overlapping).
    anchor = next(
        s
        for s in results["scenarios"]
        if s["case"] == "one_message"
        and not s["mac_backpressure"]
        and not s["output_backpressure"]
        and s["schedule"] == "overlapping"
    )
    m = anchor["metrics_cycles"]
    assert m["first_beat_to_itch"]["min"] == 30
    assert m["last_beat_to_itch"]["min"] == 18
    assert m["last_beat_to_book"]["min"] == 19

    two_pkt = next(
        s
        for s in results["scenarios"]
        if s["case"] == "two_back_to_back_packets"
        and not s["mac_backpressure"]
        and not s["output_backpressure"]
    )
    assert two_pkt["metrics_cycles"]["last_beat_to_itch"]["min"] > 0, (
        "packet-association fix: pkt0 last_beat_to_itch must not use global last beat"
    )

    RESULTS_JSON.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_JSON.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    write_task_json(recorded_sha, results["scenarios"], sim_ok=True)