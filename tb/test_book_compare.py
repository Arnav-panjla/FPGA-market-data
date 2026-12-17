"""Cycle-by-cycle full-state comparison, including deliberately injected level wrap."""
import os
import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer

CAP = int(os.environ.get('ORDER_CAP', '16'))
WINDOW = int(os.environ.get('WINDOW', '16'))
FIELDS = '''cmd_ready rsp_valid rsp_status rsp_display_valid rsp_display_price
rsp_remaining rsp_removed rsp_exec_valid rsp_exec_price rsp_printable overflow_sticky
slot_valid slot_ref slot_side slot_shares slot_price bid_shares ask_shares
best_bid_valid best_bid_price best_bid_shares best_ask_valid best_ask_price
best_ask_shares'''.split()


@cocotb.test()
async def compare_every_cycle(dut):
    rng = random.Random(int(os.environ.get('RANDOM_SEED', '20260421')))
    cocotb.start_soon(Clock(dut.clk, 10, unit='ns').start())
    statuses = set()
    cycles = 0

    async def step(op=0, ref=0, new_ref=0, side=66, shares=1, price=0,
                   printable=0, valid=1, reset=False, level=None, ask_level=None):
        nonlocal cycles
        await FallingEdge(dut.clk)
        dut.rst_n.value = not reset
        for name, value in dict(cmd_valid=valid, cmd_op=op, cmd_ref=ref,
                                cmd_new_ref=new_ref, cmd_side=side,
                                cmd_shares=shares, cmd_price=price,
                                cmd_printable=printable).items():
            getattr(dut, name).value = value
        if level is not None:
            # Reach uint64 wrap without billions of legal 32-bit-share adds.
            for book in (dut.baseline, dut.variant):
                book.bid_shares.value = level
        if ask_level is not None:
            for book in (dut.baseline, dut.variant):
                book.ask_shares.value = ask_level
        await RisingEdge(dut.clk)
        await Timer(1, unit='ns')
        cycles += 1
        for name in FIELDS:
            a = int(getattr(dut.baseline, name).value)
            b = int(getattr(dut.variant, name).value)
            assert a == b, (cycles, name, hex(a), hex(b))
        status = int(dut.baseline.rsp_status.value)
        if valid and not reset:
            statuses.add(status)
        return status

    await step(reset=True)
    # Full capacity, rejection, lowest-hole reuse, replacement in a full book.
    for i in range(CAP):
        assert await step(ref=i+1, price=i % WINDOW, side=66 if i % 2 == 0 else 83) == 0
    assert await step(ref=CAP+1) == 10
    assert await step(op=5, ref=CAP, new_ref=CAP+2, shares=7) == 0
    assert await step(op=4, ref=1) == 0
    assert await step(ref=CAP+3, shares=0) == 3
    assert await step(ref=CAP+3, side=0) == 6
    assert await step(ref=CAP+3, price=2_000_000_001) == 8
    assert await step(ref=CAP+3, price=WINDOW) == 9
    assert await step(ref=CAP+2) == 1
    assert await step(op=5, ref=CAP+2, new_ref=CAP+2) == 5
    assert await step(op=1, ref=CAP+2, shares=8) == 4
    assert await step(op=4, ref=0) == 2
    assert await step(op=7) == 15
    assert await step(ref=CAP+3) == 0
    assert await step(op=4, ref=CAP+3) == 0
    assert await step(op=5, ref=CAP+2, new_ref=CAP+4) == 0
    assert int(dut.variant.slot_ref.value) & ((1 << 64)-1) == CAP+4
    for i in range(4000):
        live = int(dut.baseline.slot_valid.value)
        refs = int(dut.baseline.slot_ref.value)
        ids = [(refs >> (64*j)) & ((1 << 64)-1) for j in range(CAP) if live >> j & 1]
        ref = rng.choice(ids) if ids and rng.random() < .8 else rng.getrandbits(64)
        new_ref = rng.choice(ids) if ids and rng.random() < .2 else rng.getrandbits(64)
        await step(op=rng.randrange(8), ref=ref, new_ref=new_ref,
                   side=rng.choice([66, 83, 0]), shares=rng.choice([0, 1, 2, 7, 0xffffffff]),
                   price=rng.choice([0, WINDOW-1, WINDOW, 2_000_000_000, 2_000_000_001]),
                   printable=rng.randrange(2), valid=rng.random() < .9,
                   reset=i in (999, 1999, 2999))
    await step(reset=True)
    assert await step(ref=1, shares=3) == 0
    # Overflow rejection is transactional, including the replacement's removal.
    assert await step(ref=2, shares=1, level=(1 << 64)-1) == 11
    assert await step(op=5, ref=1, new_ref=3, shares=4) == 11
    assert await step(op=5, ref=1, new_ref=3, shares=3) == 0
    assert int(dut.variant.bid_shares.value) == (1 << 64)-1
    await step(valid=0)
    await step(reset=True)
    assert await step(op=2, ref=1, price=2_000_000_001) == 8
    assert int(dut.variant.overflow_sticky.value) == 0
    assert await step(ref=1, shares=3, side=83) == 0
    assert await step(ref=2, shares=1, side=83, ask_level=(1 << 64)-1) == 11
    assert await step(op=5, ref=1, new_ref=3, shares=4) == 11
    assert await step(op=5, ref=1, new_ref=3, shares=3) == 0
    if WINDOW > 1:
        # A failed move must not remove the old level or order.
        levels = ((1 << 64)-1) | (((1 << 64)-1) << (64*(WINDOW-1)))
        assert await step(op=5, ref=3, new_ref=4, shares=1,
                          price=WINDOW-1, ask_level=levels) == 11
        assert int(dut.variant.slot_ref.value) & ((1 << 64)-1) == 3
        assert int(dut.variant.ask_shares.value) == levels
    await step(reset=True)
    assert int(dut.variant.overflow_sticky.value) == 0
    assert statuses == {0, 1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 15}, statuses
    dut._log.info('Compared %d cycles at %d slots / %d bins; all statuses covered', cycles, CAP, WINDOW)
