# P01-S12-LAT — packet-associated latency across PARSER_IMPL × BOOK_IMPL (cycles only).
"""Six integration configs; S12 published SHA gates; does not alter test_md_latency.py."""

from __future__ import annotations

import json
import os
import random
import statistics
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cocotb
from cocotb.triggers import RisingEdge

from test_md_book_configs import load_and_verify_s12_hash
from test_md_latency import (  # noqa: E402 — reuse packet-associated monitor contract
    MAPPED_TYPES,
    PacketPlan,
    attach_message_metadata,
    build_packet_plans,
    mark_non_target_expectations,
    mold_datagram_n_adds,
    pipe,
    popcount_keep,
    resolve_origin,
    setup,
    send_frames,
)
from test_md_book import BookOracle, build_frame

RANDOM_SEED = int(os.environ.get("RANDOM_SEED", "20260421"))
TRIALS_PER_CASE = int(os.environ.get("LATENCY_TRIALS", "31"))
PARSER_IMPL = int(os.environ.get("PARSER_IMPL", "0"))
BOOK_IMPL = int(os.environ.get("BOOK_IMPL", "0"))
PROJ = Path(__file__).resolve().parents[1]
RESULTS_JSON = Path(
    os.environ.get(
        "LATENCY_S12_METRICS_JSON",
        str(PROJ / f"engineering/results/P01-S12-LAT-p{PARSER_IMPL}_b{BOOK_IMPL}-metrics.json"),
    )
)
BUNDLE_JSON = PROJ / "engineering/results/P01-S12-LAT.json"

GATED_SHA256 = {
    "rtl/top/md_book.sv": "94b570bc4a44814c695fcd92b1b6b05fb108cd465f9cecdc9e6783bad18183a4",
    "rtl/top/md_rx_pipe.sv": "47a144195b2ea3974b1e7eaff2897fe566520beb69124db86aa69735c2a7384c",
}


def verify_s12_gated_hashes(recorded: Dict[str, str]) -> None:
    for rel, expected in GATED_SHA256.items():
        actual = recorded.get(rel)
        if actual != expected:
            raise AssertionError(f"{rel} hash {actual} != gated {expected}")


@dataclass
class OriginTimestamps:
    packet_id: int
    message_index: int
    reference: int
    first_accepted_beat: int = -1
    last_accepted_beat: int = -1
    itch_valid_cycle: Optional[int] = None
    itch_handshake_cycle: Optional[int] = None
    book_commit_cycle: Optional[int] = None
    best_quote_cycle: Optional[int] = None
    ambiguous: bool = False

    def latency_row(self) -> Dict[str, Optional[int]]:
        ich_v = self.itch_valid_cycle
        bst = self.best_quote_cycle
        bkc = self.book_commit_cycle
        fb = self.first_accepted_beat
        lb = self.last_accepted_beat
        return {
            "first_beat_to_decoded_event": (ich_v - fb) if ich_v is not None else None,
            "last_beat_to_decoded_event": (ich_v - lb) if ich_v is not None else None,
            "last_beat_to_book_response": (bst - lb) if bst is not None else None,
            "event_to_book_response_latency": (bst - ich_v)
            if (bst is not None and ich_v is not None)
            else None,
            "last_beat_to_book_commit": (bkc - lb) if bkc is not None else None,
            "event_to_book_commit_latency": (bkc - ich_v)
            if (bkc is not None and ich_v is not None)
            else None,
        }


def summarize_latency(rows: List[Dict[str, Optional[int]]]) -> Dict[str, Dict[str, Optional[float]]]:
    keys = (
        "first_beat_to_decoded_event",
        "last_beat_to_decoded_event",
        "last_beat_to_book_response",
        "event_to_book_response_latency",
        "last_beat_to_book_commit",
        "event_to_book_commit_latency",
    )
    out: Dict[str, Dict[str, Optional[float]]] = {}
    for name in keys:
        vals = [r[name] for r in rows if r.get(name) is not None]
        if not vals:
            out[name] = {"min": None, "median": None, "max": None, "n": 0}
        else:
            med = int(statistics.median(vals))
            out[name] = {
                "min": min(vals),
                "median": med,
                "max": max(vals),
                "n": len(vals),
            }
    return out


def summarize_scalar(vals: List[Optional[float]]) -> Dict[str, Optional[float]]:
    clean = [v for v in vals if v is not None]
    if not clean:
        return {"min": None, "median": None, "max": None, "n": 0}
    return {
        "min": min(clean),
        "median": float(statistics.median(clean)),
        "max": max(clean),
        "n": len(clean),
    }


def book_visible_for(dut, mp) -> bool:
    if not mp.expect_best_bid:
        return False
    return (
        int(dut.best_bid_valid.value) == 1
        and int(dut.best_bid_price.value) == mp.expect_best_price
        and int(dut.best_bid_shares.value) == mp.expect_best_shares
    )


def ref_event_queues(plans: List[PacketPlan]) -> Dict[int, List[Tuple[int, int]]]:
    out: Dict[int, List[Tuple[int, int]]] = {}
    for plan in plans:
        for mp in plan.messages:
            out.setdefault(mp.reference, []).append((plan.packet_id, mp.msg_index))
    return out


async def measure_trial_s12(
    dut,
    plans: List[PacketPlan],
    *,
    mac_backpressure: bool,
    out_backpressure: bool,
    rng: random.Random,
) -> Tuple[List[OriginTimestamps], Dict[str, Any]]:
    ref_queues_live = {k: list(v) for k, v in ref_event_queues(plans).items()}
    origins: Dict[Tuple[int, int], OriginTimestamps] = {}
    for plan in plans:
        for mp in plan.messages:
            origins[(plan.packet_id, mp.msg_index)] = OriginTimestamps(
                packet_id=plan.packet_id,
                message_index=mp.msg_index,
                reference=mp.reference,
            )

    src, rng, rx = await setup(dut, out_backpressure=out_backpressure)
    use_book_events = hasattr(dut, "ev_valid")
    cycle = 0
    cur_packet = -1
    byte_in_packet = 0
    pkt_first: Dict[int, int] = {}
    pkt_last: Dict[int, int] = {}
    msg_done_beat: Dict[Tuple[int, int], int] = {}
    done = False
    prev_ev_valid = False
    mac_stall_cycles = 0
    backpressure_stall_cycles = 0
    accepted_bytes = 0
    decoded_events = 0
    first_accept_cycle: Optional[int] = None
    last_activity_cycle: Optional[int] = None
    pkt_accept_intervals: Dict[int, int] = {}

    async def monitor() -> None:
        nonlocal cycle, cur_packet, byte_in_packet, done, prev_ev_valid
        nonlocal mac_stall_cycles, backpressure_stall_cycles, accepted_bytes
        nonlocal decoded_events, first_accept_cycle, last_activity_cycle
        while not done:
            await RisingEdge(dut.clk)
            cycle += 1
            s_v = int(dut.s_tvalid.value)
            s_r = int(dut.s_tready.value)
            if s_v and not s_r:
                mac_stall_cycles += 1
                backpressure_stall_cycles += 1

            if s_v and s_r:
                nbytes = popcount_keep(int(dut.s_tkeep.value))
                if first_accept_cycle is None:
                    first_accept_cycle = cycle
                accepted_bytes += nbytes
                last_activity_cycle = cycle
                if cur_packet < 0:
                    cur_packet = 0
                if cur_packet not in pkt_first:
                    pkt_first[cur_packet] = cycle
                    if cur_packet > 0:
                        prev_last = pkt_last.get(cur_packet - 1)
                        if prev_last is not None:
                            pkt_accept_intervals[cur_packet] = cycle - prev_last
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

            if use_book_events:
                ref_val = int(dut.ev_reference.value)
                ev_type = int(dut.ev_type.value)
                out_v = int(dut.ev_valid.value)
                out_r = int(dut.ev_ready.value)
            else:
                ref_val = int(rx.out_reference.value)
                ev_type = int(rx.out_type.value)
                out_v = int(rx.out_valid.value)
                out_r = int(rx.out_ready.value)
            if out_v and not out_r:
                backpressure_stall_cycles += 1

            mapped = ev_type in MAPPED_TYPES
            ev_rise = out_v and not prev_ev_valid
            prev_ev_valid = bool(out_v)

            ot_evt = resolve_origin(origins, ref_queues_live, ref_val, consume=False)
            pop_ref: Optional[int] = None
            cmd_fire = int(dut.cmd_valid.value) and int(dut.cmd_ready.value)
            track_ok = True
            if use_book_events:
                track_ok = (
                    int(dut.stale.value) == 0
                    and int(dut.gap.value) == 0
                    and int(dut.duplicate.value) == 0
                    and int(dut.session_change.value) == 0
                )
            offered = ev_rise and mapped and track_ok
            if (cmd_fire or offered) and ot_evt is not None:
                if ot_evt.itch_valid_cycle is None:
                    ot_evt.itch_valid_cycle = cycle
                    last_activity_cycle = cycle
            if ev_rise and mapped and track_ok:
                decoded_events += 1
            if ev_rise and ot_evt is None and mapped and track_ok:
                for ot in origins.values():
                    ot.ambiguous = True
            if cmd_fire and ot_evt is not None:
                if ot_evt.book_commit_cycle is None:
                    ot_evt.book_commit_cycle = cycle
                    last_activity_cycle = cycle
            if cmd_fire and ot_evt is not None:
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
                    last_activity_cycle = cycle

    mon = cocotb.start_soon(monitor())
    frames = [p.frame for p in plans]
    await send_frames(
        dut,
        src,
        rng,
        frames,
        mac_backpressure=mac_backpressure,
        separated=False,
        plans=plans,
        oracle=BookOracle(),
    )

    expected_keys = set(origins.keys())
    settle = 80000 if (mac_backpressure or out_backpressure) else 40000 if BOOK_IMPL == 2 else 20000
    for _ in range(settle):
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
            raise AssertionError(f"no decoded event for ref={ot.reference:#x}")
        mp = plans[pid].messages[mid]
        if mp.expect_best_bid and ot.best_quote_cycle is None:
            raise AssertionError(f"no book response for ref={ot.reference:#x}")

    active_span: Optional[int] = None
    if first_accept_cycle is not None and last_activity_cycle is not None:
        active_span = last_activity_cycle - first_accept_cycle + 1
    trial_stats: Dict[str, Any] = {
        "backpressure_stall_cycles": backpressure_stall_cycles,
        "mac_stall_cycles": mac_stall_cycles,
        "accepted_bytes": accepted_bytes,
        "decoded_events": decoded_events,
        "active_span_cycles": active_span,
        "sustained_events_per_cycle": (
            decoded_events / active_span if active_span and active_span > 0 else None
        ),
        "accepted_bytes_per_cycle": (
            accepted_bytes / active_span if active_span and active_span > 0 else None
        ),
        "packet_acceptance_interval_cycles": pkt_accept_intervals,
    }
    return list(origins.values()), trial_stats


async def run_workload(
    dut,
    *,
    workload: str,
    plans: List[PacketPlan],
    mac_backpressure: bool,
    out_backpressure: bool,
    target_packet: int,
    target_message: int,
) -> Dict[str, Any]:
    base_rng = random.Random(RANDOM_SEED)
    latency_rows: List[Dict[str, Optional[int]]] = []
    stall_samples: List[int] = []
    evt_rate_samples: List[Optional[float]] = []
    byte_rate_samples: List[Optional[float]] = []
    pkt_interval_samples: List[Optional[int]] = []

    for _ in range(TRIALS_PER_CASE):
        trial_rng = random.Random(base_rng.randint(0, 2**31 - 1))
        observations, stats = await measure_trial_s12(
            dut,
            plans,
            mac_backpressure=mac_backpressure,
            out_backpressure=out_backpressure,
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
        latency_rows.append(picked.latency_row())
        stall_samples.append(int(stats["backpressure_stall_cycles"]))
        evt_rate_samples.append(stats.get("sustained_events_per_cycle"))
        byte_rate_samples.append(stats.get("accepted_bytes_per_cycle"))
        intervals = stats.get("packet_acceptance_interval_cycles") or {}
        if target_packet in intervals:
            pkt_interval_samples.append(int(intervals[target_packet]))
        elif len(plans) > 1 and target_packet == 1:
            pkt_interval_samples.append(intervals.get(1))
        else:
            pkt_interval_samples.append(None)

    pkt_interval_summary = summarize_scalar(
        [float(x) if x is not None else None for x in pkt_interval_samples]
    )
    if pkt_interval_summary["n"] == 0:
        pkt_interval_summary = {
            "min": None,
            "median": None,
            "max": None,
            "n": 0,
            "note": "single-packet workload — no inter-packet interval",
        }

    return {
        "workload": workload,
        "target_packet_id": target_packet,
        "target_message_index": target_message,
        "mac_backpressure": mac_backpressure,
        "output_backpressure": out_backpressure,
        "trials": TRIALS_PER_CASE,
        "latency_cycles": summarize_latency(latency_rows),
        "packet_acceptance_interval_cycles": pkt_interval_summary,
        "sustained_events_per_cycle": summarize_scalar(evt_rate_samples),
        "accepted_bytes_per_cycle": summarize_scalar(byte_rate_samples),
        "backpressure_stall_cycles": summarize_scalar(
            [float(x) for x in stall_samples]
        ),
    }


def make_plans(frame_specs: List[List[Dict[str, Any]]]) -> List[PacketPlan]:
    frames: List[bytes] = []
    next_seq = 100
    for specs in frame_specs:
        frames.append(build_frame(mold_datagram_n_adds(specs, seq=next_seq)))
        next_seq += len(specs)
    plans = build_packet_plans(frames)
    attach_message_metadata(plans, frame_specs)
    return plans


def simulator_version() -> str:
    try:
        out = subprocess.check_output(["iverilog", "-V"], stderr=subprocess.STDOUT, text=True)
        return out.strip().split("\n", 1)[0]
    except (subprocess.CalledProcessError, FileNotFoundError):
        return "iverilog unknown"


def write_config_metrics(recorded: Dict[str, str], workloads: List[Dict[str, Any]]) -> None:
    payload = {
        "project_id": "P01",
        "task_id": "P01-S12-LAT",
        "parser_impl": PARSER_IMPL,
        "book_impl": BOOK_IMPL,
        "random_seed": RANDOM_SEED,
        "trials_per_workload": TRIALS_PER_CASE,
        "units": "simulation_cycles",
        "published_sha256_gated": dict(GATED_SHA256),
        "source_hashes_at_sim": recorded,
        "packet_association": "per_packet_and_message_last_accepted_beat",
        "workloads": workloads,
        "simulation": {
            "simulator": simulator_version(),
            "harness": f"cocotb {cocotb.__version__}",
            "makefile": "tb/Makefile.latency_s12",
        },
    }
    RESULTS_JSON.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_JSON.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def merge_s12_lat_bundle() -> None:
    configs: List[Dict[str, Any]] = []
    for p in (0, 1):
        for b in (0, 1, 2):
            path = PROJ / f"engineering/results/P01-S12-LAT-p{p}_b{b}-metrics.json"
            if not path.is_file():
                raise FileNotFoundError(f"missing per-config metrics {path}")
            data = json.loads(path.read_text(encoding="utf-8"))
            configs.append(
                {
                    "parser_impl": data["parser_impl"],
                    "book_impl": data["book_impl"],
                    "workloads": data["workloads"],
                    "source_hashes_at_sim": data.get("source_hashes_at_sim"),
                }
            )

    def pick_median(cfg: Dict[str, Any], workload: str, metric: str) -> Optional[float]:
        for w in cfg["workloads"]:
            if w["workload"] == workload:
                block = w["latency_cycles"].get(metric) or {}
                return block.get("median")
        return None

    parser_delta: List[Dict[str, Any]] = []
    for book in (0, 1, 2):
        p0 = next(c for c in configs if c["parser_impl"] == 0 and c["book_impl"] == book)
        p1 = next(c for c in configs if c["parser_impl"] == 1 and c["book_impl"] == book)
        per_workload: Dict[str, Any] = {}
        for wl in (
            "one_single_message_packet",
            "one_multiple_message_packet",
            "two_consecutive_packets",
            "randomized_ready_stalls",
        ):
            deltas: Dict[str, Optional[float]] = {}
            for metric in (
                "first_beat_to_decoded_event",
                "last_beat_to_decoded_event",
                "last_beat_to_book_response",
                "event_to_book_response_latency",
            ):
                v0 = pick_median(p0, wl, metric)
                v1 = pick_median(p1, wl, metric)
                if v0 is None or v1 is None:
                    deltas[metric] = None
                else:
                    deltas[metric] = v1 - v0
            per_workload[wl] = deltas
        all_zero = all(
            (v is None or v == 0)
            for wl in per_workload.values()
            for v in wl.values()
        )
        entry: Dict[str, Any] = {
            "book_impl": book,
            "parser_impl_1_minus_0_median_cycles": per_workload,
        }
        if all_zero:
            entry["note"] = (
                "Incremental checksum (PARSER_IMPL 1) did not change cycle latency "
                "on this workload versus PARSER_IMPL 0; no physical timing advantage claimed."
            )
        parser_delta.append(entry)

    bundle = {
        "project_id": "P01",
        "task_id": "P01-S12-LAT",
        "status": "completed",
        "claim_class": "simulation_cycles",
        "random_seed": RANDOM_SEED,
        "published_sha256_gated": GATED_SHA256,
        "packet_association": "per_packet_and_message_last_accepted_beat",
        "historical_s08_single_message_anchors": {
            "hash": "eebfbe0c (md_book under P01-S08-I1)",
            "anchors_cycles": "30/18/19",
            "note": "Not copied into this table; S12 gated hashes differ.",
        },
        "configs": configs,
        "parser_impl_comparison_median_delta_cycles": parser_delta,
        "commands": [
            {
                "cwd": "01-fpga-market-data/tb",
                "command": 'PATH="../../.venv/bin:$PATH" make -f Makefile.latency_s12 verify-latency-s12 RANDOM_SEED=20260421',
                "purpose": "six PARSER_IMPL×BOOK_IMPL configs, four workloads, seed 20260421",
            }
        ],
        "evidence_paths": [
            "engineering/results/P01-S12-LAT.json",
            "tb/test_md_latency_s12.py",
            "tb/Makefile.latency_s12",
        ],
    }
    BUNDLE_JSON.parent.mkdir(parents=True, exist_ok=True)
    BUNDLE_JSON.write_text(json.dumps(bundle, indent=2) + "\n", encoding="utf-8")


@cocotb.test()
async def test_md_latency_s12_matrix(dut):
    recorded = load_and_verify_s12_hash()
    verify_s12_gated_hashes(recorded)

    one_specs = [[{"reference": 0x1000000000000001, "price": 3, "shares": 100}]]
    multi_specs = [
        [
            {"reference": 0x1000000000000001, "price": 10, "shares": 50},
            {"reference": 0x1000000000000002, "price": 11, "shares": 60},
        ]
    ]
    two_pkt_specs = [
        [{"reference": 0x1000000000000001, "price": 4, "shares": 50}],
        [{"reference": 0x1000000000000002, "price": 5, "shares": 60}],
    ]

    workload_defs = [
        {
            "name": "one_single_message_packet",
            "plans": make_plans(one_specs),
            "mac_bp": False,
            "out_bp": False,
            "target_packet": 0,
            "target_message": 0,
        },
        {
            "name": "one_multiple_message_packet",
            "plans": make_plans(multi_specs),
            "mac_bp": False,
            "out_bp": False,
            "target_packet": 0,
            "target_message": 1,
        },
        {
            "name": "two_consecutive_packets",
            "plans": make_plans(two_pkt_specs),
            "mac_bp": False,
            "out_bp": False,
            "target_packet": 1,
            "target_message": 0,
        },
        {
            "name": "randomized_ready_stalls",
            "plans": make_plans(one_specs),
            "mac_bp": True,
            "out_bp": True,
            "target_packet": 0,
            "target_message": 0,
        },
    ]

    results: List[Dict[str, Any]] = []
    for wdef in workload_defs:
        mark_non_target_expectations(
            wdef["plans"],
            target_packet=wdef["target_packet"],
            target_message=wdef["target_message"],
        )
        block = await run_workload(
            dut,
            workload=wdef["name"],
            plans=wdef["plans"],
            mac_backpressure=wdef["mac_bp"],
            out_backpressure=wdef["out_bp"],
            target_packet=wdef["target_packet"],
            target_message=wdef["target_message"],
        )
        results.append(block)

    two_pkt = next(r for r in results if r["workload"] == "two_consecutive_packets")
    assert (two_pkt["latency_cycles"]["last_beat_to_decoded_event"]["min"] or 0) > 0

    write_config_metrics(recorded, results)


def merge_main() -> int:
    merge_s12_lat_bundle()
    print(f"Wrote {BUNDLE_JSON}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "merge":
        raise SystemExit(merge_main())
    raise SystemExit(0)