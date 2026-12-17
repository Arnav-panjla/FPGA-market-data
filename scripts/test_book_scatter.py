#!/usr/bin/env python3
"""Run the unchanged 31-case regression against both book implementations."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT/'engineering/results/P01-book-profile'
SEED = '20260421'


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    baseline = (ROOT/'rtl/top/md_book.sv').read_bytes()
    assert hashlib.sha256(baseline).hexdigest() == '487f5b993022bec8e0f7c063d30214d1dada4ce87fdcb243a33f0b29df256f1b'
    expected = baseline.decode().replace('module md_book #(', 'module md_book_scatter #(').replace('  book_param #(', '  book_param_scatter #(')
    expected = expected.replace('// Ethernet frame to one order-book command, qualified by MoldUDP64 sequence.', '// Experimental integration: identical to md_book except for book_param_scatter.\n// Ethernet frame to one order-book command, qualified by MoldUDP64 sequence.')
    assert (ROOT/'rtl/top/md_book_scatter.sv').read_text() == expected
    records = []

    def run(name, makefile, extra=(), count=None):
        xml = OUT/(name+'.xml')
        xml.unlink(missing_ok=True)
        cmd = ['make', '-f', makefile, 'sim', 'RANDOM_SEED='+SEED,
               'SIM_BUILD=sim_build/profile_'+name, 'COCOTB_RESULTS_FILE='+str(xml), *extra]
        with (OUT/(name+'.log')).open('w') as log:
            proc = subprocess.run(cmd, cwd=ROOT/'tb', stdout=log, stderr=subprocess.STDOUT)
        assert proc.returncode == 0, f'{name}: see {OUT/(name+".log")}'
        cases = ET.parse(xml).findall('.//testcase')
        assert cases and all(t.find('failure') is None and t.find('error') is None and t.find('skipped') is None for t in cases), name
        if count is not None:
            assert len(cases) == count, (name, len(cases), count)
        records.append(dict(name=name, command=cmd, tests=len(cases), passed=len(cases)))
        print(name, len(cases), 'passed', flush=True)

    for suite, makefile, count in [('pipe', 'Makefile.bookpipe', 12), ('integration', 'Makefile.bookseq', 13)]:
        run('base_'+suite, makefile, count=count)
        sources = ' '.join(str(ROOT/p) for p in ['rtl/top/md_book_scatter.sv', 'rtl/top/md_rx_pipe.sv', 'rtl/network/eth_ipv4_udp_rx.sv', 'rtl/itch/moldudp64_rx.sv', 'rtl/itch/itch_rx.sv', 'rtl/itch/seq_track.sv', 'rtl/orderbook/book_param_scatter.sv'])
        run('scatter_'+suite, makefile, ['TOPLEVEL=md_book_scatter', 'VERILOG_SOURCES='+sources], count)
    run('seq', 'Makefile.seq', count=6)
    for cap, window in [(2, 2), (3, 3), (16, 16), (32, 16), (64, 16)]:
        run(f'compare{cap}x{window}', 'Makefile.bookcompare', [f'ORDER_CAP={cap}', f'WINDOW={window}'], 1)
    sources = ['rtl/top/md_book.sv', 'rtl/top/md_book_scatter.sv', 'rtl/orderbook/book_param.sv', 'rtl/orderbook/book_param_scatter.sv', 'rtl/itch/seq_track.sv', 'tb/book_compare.sv', 'tb/test_book_compare.py']
    data = dict(random_seed=int(SEED), baseline_31_passed=True, variant_31_passed=True,
                note='The unchanged standalone seq_track six cases are shared by both 31-case totals. Existing hash gates validate the unchanged published top; this runner also checks the variant top differs only by the declared module substitutions and explanatory comment.',
                sha256={p: hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in sources}, runs=records)
    (OUT/'regression.json').write_text(json.dumps(data, indent=2)+'\n')


if __name__ == '__main__':
    main()
