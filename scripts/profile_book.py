#!/usr/bin/env python3
"""Synthesize one book at WINDOW=16 and record word-level dependency cones.

Use YOSYS to select a Yosys binary with the slang frontend. Mapping counts are
primitive groups, not placed utilization or timing. Cone counts overlap.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]


def sequential(cell):
    kind = cell['type']
    return kind.startswith(('FD', 'LD')) or any(x in kind.lower() for x in ('dff', 'latch'))


def cone_report(module):
    cells = module['cells']
    drivers = {}
    for name, cell in cells.items():
        for port, bits in cell['connections'].items():
            if cell['port_directions'][port] == 'output':
                for bit in bits:
                    if isinstance(bit, int):
                        drivers[bit] = name

    def cone(bits):
        found, pending = set(), list(bits)
        while pending:
            name = drivers.get(pending.pop())
            if name is None or name in found:
                continue
            cell = cells[name]
            if sequential(cell):
                continue
            found.add(name)
            for port, wires in cell['connections'].items():
                if cell['port_directions'][port] == 'input':
                    pending.extend(wires)
        return found

    def nets(pattern):
        return [b for n, v in module['netnames'].items() if re.search(pattern, n)
                for b in v['bits']]

    def register_inputs(pattern):
        state = set(nets(pattern))
        result = []
        for c in cells.values():
            if not sequential(c):
                continue
            if state.intersection(c['connections'].get('Q', [])):
                for port, bits in c['connections'].items():
                    if c['port_directions'][port] == 'input' and port not in ('CLK', 'C'):
                        result.extend(bits)
        return result

    # Lookup cut is the scan and its payload muxes. Replacement destination
    # selection is downstream of overflow validation and belongs to slot writes.
    lookup_bits = nets(r'\.(?:hit|hit_idx|ref_live|new_live|have_free|free_idx)(?:\[|\$|$)')
    state_bits = set(nets(r'^slot_'))
    for c in cells.values():
        if c['type'] == '$bmux' and state_bits.intersection(c['connections']['A']):
            lookup_bits.extend(c['connections']['Y'])
    lookup = cone(lookup_bits)
    aggregation = cone(register_inputs(r'^(?:bid|ask)_shares$'))
    slot_write = cone(register_inputs(r'^slot_'))
    best = cone(nets(r'^best_'))
    selected = dict(lookup_and_payload=lookup, aggregation_inclusive=aggregation,
                    aggregation_after_lookup=aggregation-lookup,
                    slot_write_inclusive=slot_write, best_selection=best)
    result = {}
    for group, names in selected.items():
        types, widths = Counter(), Counter()
        for n in names:
            c = cells[n]
            types[c['type']] += 1
            widths[c['type']] += sum(len(bits) for p, bits in c['connections'].items()
                                     if c['port_directions'][p] == 'output')
        result[group] = dict(cells=len(names), types=dict(types), output_bits=dict(widths))
    return result


def primitive_groups(module):
    types = Counter(c['type'] for c in module['cells'].values())
    return dict(lut=sum(v for k, v in types.items() if re.fullmatch(r'LUT[1-6]', k)),
                flip_flop=sum(v for k, v in types.items() if k.startswith(('FD', 'LD'))),
                carry=sum(v for k, v in types.items() if k.startswith('CARRY')),
                muxf=sum(v for k, v in types.items() if k.startswith('MUXF')),
                distributed_memory=sum(v for k, v in types.items() if k.startswith(('RAM32', 'RAM64', 'RAM128', 'RAM256', 'RAM512', 'SRL'))),
                block_ram=sum(v for k, v in types.items() if k.startswith('RAMB')),
                dsp=sum(v for k, v in types.items() if k.startswith('DSP')),
                primitive_types=dict(types))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--variant', choices=('baseline', 'scatter'), required=True)
    parser.add_argument('--capacity', type=int, required=True)
    parser.add_argument('--timeout', type=int, default=900)
    parser.add_argument('--coarse-only', action='store_true')
    parser.add_argument('--fast-map', action='store_true', help='Use ABC9 built-in fast mapping, reported as a separate flow')
    parser.add_argument('--output', type=Path, default=ROOT/'engineering/results/P01-book-profile')
    args = parser.parse_args()
    assert args.capacity > 0 and args.timeout > 0
    module = 'book_param' + ('_scatter' if args.variant == 'scatter' else '')
    source = ROOT / 'rtl/orderbook' / (module+'.sv')
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    stem = out / (f'{args.variant}{args.capacity}' + ('_fast' if args.fast_map else ''))
    coarse, mapped = Path(str(stem)+'.coarse.json'), Path(str(stem)+'.netlist.json')
    coarse.unlink(missing_ok=True)
    mapped.unlink(missing_ok=True)
    script = Path(str(stem)+'.ys')
    commands = [f'read_slang --top {module} -G ORDER_CAP={args.capacity} -G WINDOW=16 {source}',
                'proc', 'opt', f'write_json "{coarse}"']
    if args.fast_map:
        commands += ['scratchpad -copy abc9.script.default.fast abc9.script']
    if not args.coarse_only:
        commands += ['synth_xilinx -family xc7', f'write_json "{mapped}"']
    script.write_text('\n'.join(commands)+'\n')
    yosys = os.environ.get('YOSYS', str(ROOT.parent/'.tools/oss-cad-suite/bin/yosys'))
    version = subprocess.check_output([yosys, '-V'], text=True).strip()
    record = dict(variant=args.variant, capacity=args.capacity, window=16,
                  source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                  yosys_version=version, command=[yosys, '-Q', '-T', '-s', str(script)],
                  timeout_seconds=args.timeout, timing_claim=False,
                  mapping='abc9_builtin_fast' if args.fast_map else 'abc9_default')
    start = time.monotonic()
    with Path(str(stem)+'.log').open('w') as log:
        # Give ABC its own process group so a timeout stops child processes too.
        proc = subprocess.Popen(record['command'], stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True)
        try:
            record['exit_code'] = proc.wait(timeout=args.timeout)
            record['status'] = 'completed' if proc.returncode == 0 else 'failed'
        except subprocess.TimeoutExpired:
            import signal
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait()
            record['status'] = 'timeout'
    record['runtime_seconds'] = round(time.monotonic()-start, 3)
    if coarse.exists():
        record['word_level_cones'] = cone_report(json.loads(coarse.read_text())['modules'][module])
    if record['status'] == 'completed' and not args.coarse_only:
        mapped_module = json.loads(mapped.read_text())['modules'][module]
        record['groups'] = primitive_groups(mapped_module)
        record['mapped_best_selection'] = cone_report(mapped_module)['best_selection']
    Path(str(stem)+'.json').write_text(json.dumps(record, indent=2)+'\n')
    print(json.dumps({k:v for k,v in record.items() if k != 'word_level_cones'}, indent=2))
    if record['status'] != 'completed':
        raise SystemExit(1)


if __name__ == '__main__':
    main()
