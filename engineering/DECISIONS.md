# P01 decisions

## D1 — Single instrument, bounded prices

Date: 2026-12-15.

The first book tracks one instrument over a bounded price range. A multi-instrument book waits until that baseline matches the reference.

Rejected: starting with a full-depth multi-instrument book.

## D2 — Analytical line rate

A 64-bit datapath at 156.25 MHz is the initial analysis target for a 10 GbE-class stream. Reports may not call that frequency achieved until a timing report says so.

## D3 — Unsupported traffic is explicit

Messages and market behaviors outside add, execute, cancel, delete, and replace are documented and given a defined hardware response. Dropping them without a written policy is not allowed.
