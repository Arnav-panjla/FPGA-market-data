`timescale 1ns/1ps
`default_nettype none

// Proof-size order book: 2 order slots and 2 price bins. PRICE_MIN is 0,
// so the bins are prices 0 and 1. One command is accepted per cycle.
//
// cmd_ready is 1 while rst_n is 1. On posedge clk, cmd_valid && cmd_ready
// samples one command. The slot arrays, level arrays, overflow_sticky, and
// rsp_* all update on that edge, so the result is not visible before the
// write. rsp_* then holds until the next accepted command or reset. That
// schedule is not a measured latency.
//
// Each live slot stores reference, side, remaining shares, and price.
// There is no stock and no MPID. Add uses the lowest free slot. Replace
// keeps the original side, then uses the lowest free slot. Execute-with-price
// reports the execution price and does not change the resting price.
//
// Events whose resting price stays in {0,1} follow reference/order_book.hpp.
// The first failing check wins and does not modify the arrays:
//   add:                invalid side, zero shares, price above maximum,
//                       resting price outside {0,1}, duplicate reference,
//                       no free slot, uint64 level wrap
//   execute / cancel:   zero shares, unknown order, excessive shares
//   execute-with-price: zero shares, execution price above maximum,
//                       unknown order, excessive shares
//   delete:             unknown order
//   replace:            unknown order, zero shares, price above maximum,
//                       resting price outside {0,1}, duplicate replacement,
//                       uint64 level wrap
//
// Price above maximum is price > 2_000_000_000 (itch::kMaxPrice). A resting
// price outside {0,1}, a third live order, a level sum past 2^64-1, and a
// resting price above maximum set overflow_sticky until reset. The book
// still accepts later commands. An execution price is not a bin index:
// only the maximum check applies, and it does not set overflow_sticky.
// Empty-stock is not a port. Status code 7 is reserved and unused.
//
// Synchronous active-low rst_n clears slots, levels, sticky, and rsp_* on
// posedge clk. It does not clear them combinationally.
//
// cmd_op: 0 add, 1 execute, 2 execute-with-price, 3 cancel, 4 delete,
//         5 replace. Any other opcode leaves the book unchanged, returns
//         status 15, and does not set sticky.
// rsp_status: 0 ok, 1 duplicate_order_id, 2 unknown_order, 3 zero_shares,
//             4 excessive_shares, 5 duplicate_replacement_id, 6 invalid_side,
//             8 price_above_maximum, 9 price_window, 10 no_slot,
//             11 level_wrap, 15 bad_opcode.
// cmd_side is ASCII B or S. cmd_printable is 0 (No) or 1 (Yes) and matters
// only for execute-with-price. rsp_display_valid means display price and
// remaining shares are engaged. rsp_exec_valid means execution price and
// printable are engaged. Levels are uint64 displayed-share totals. Best bid
// is the highest nonzero bid bin. Best ask is the lowest nonzero ask bin.
// A bin total of 0 is empty. Sample the arrays and rsp_* after the accepting
// posedge has settled; they hold while cmd_valid is low.

module book_core (
  input  logic        clk,
  input  logic        rst_n,

  input  logic        cmd_valid,
  output logic        cmd_ready,
  input  logic [2:0]  cmd_op,
  input  logic [63:0] cmd_ref,
  input  logic [63:0] cmd_new_ref,
  input  logic [7:0]  cmd_side,
  input  logic [31:0] cmd_shares,
  input  logic [31:0] cmd_price,
  input  logic        cmd_printable,

  output logic        rsp_valid,
  output logic [3:0]  rsp_status,
  output logic        rsp_display_valid,
  output logic [31:0] rsp_display_price,
  output logic [31:0] rsp_remaining,
  output logic        rsp_removed,
  output logic        rsp_exec_valid,
  output logic [31:0] rsp_exec_price,
  output logic        rsp_printable,

  output logic        overflow_sticky,

  output logic        slot0_valid,
  output logic [63:0] slot0_ref,
  output logic [7:0]  slot0_side,
  output logic [31:0] slot0_shares,
  output logic [31:0] slot0_price,
  output logic        slot1_valid,
  output logic [63:0] slot1_ref,
  output logic [7:0]  slot1_side,
  output logic [31:0] slot1_shares,
  output logic [31:0] slot1_price,

  output logic [63:0] bid0_shares,
  output logic [63:0] bid1_shares,
  output logic [63:0] ask0_shares,
  output logic [63:0] ask1_shares,

  output logic        best_bid_valid,
  output logic [31:0] best_bid_price,
  output logic [63:0] best_bid_shares,
  output logic        best_ask_valid,
  output logic [31:0] best_ask_price,
  output logic [63:0] best_ask_shares
);

  localparam logic [31:0] PRICE_MIN    = 32'd0;
  localparam logic [31:0] K_MAX_PRICE  = 32'd2000000000;
  localparam logic [7:0]  SIDE_BUY     = 8'h42;
  localparam logic [7:0]  SIDE_SELL    = 8'h53;

  localparam logic [2:0] OP_ADD      = 3'd0;
  localparam logic [2:0] OP_EXECUTE  = 3'd1;
  localparam logic [2:0] OP_EXEC_PX  = 3'd2;
  localparam logic [2:0] OP_CANCEL   = 3'd3;
  localparam logic [2:0] OP_DELETE   = 3'd4;
  localparam logic [2:0] OP_REPLACE  = 3'd5;

  localparam logic [3:0] ST_OK         = 4'd0;
  localparam logic [3:0] ST_DUP_ID     = 4'd1;
  localparam logic [3:0] ST_UNKNOWN    = 4'd2;
  localparam logic [3:0] ST_ZERO       = 4'd3;
  localparam logic [3:0] ST_EXCESS     = 4'd4;
  localparam logic [3:0] ST_DUP_REPL   = 4'd5;
  localparam logic [3:0] ST_BAD_SIDE   = 4'd6;
  localparam logic [3:0] ST_PRICE_MAX  = 4'd8;
  localparam logic [3:0] ST_PRICE_WIN  = 4'd9;
  localparam logic [3:0] ST_NO_SLOT    = 4'd10;
  localparam logic [3:0] ST_LEVEL_WRAP = 4'd11;
  localparam logic [3:0] ST_BAD_OP     = 4'd15;

  logic        n_slot0_valid, n_slot1_valid;
  logic [63:0] n_slot0_ref, n_slot1_ref;
  logic [7:0]  n_slot0_side, n_slot1_side;
  logic [31:0] n_slot0_shares, n_slot1_shares;
  logic [31:0] n_slot0_price, n_slot1_price;
  logic [63:0] n_bid0, n_bid1, n_ask0, n_ask1;
  logic        n_sticky;
  logic        n_rsp_valid;
  logic [3:0]  n_rsp_status;
  logic        n_rsp_display_valid;
  logic [31:0] n_rsp_display_price;
  logic [31:0] n_rsp_remaining;
  logic        n_rsp_removed;
  logic        n_rsp_exec_valid;
  logic [31:0] n_rsp_exec_price;
  logic        n_rsp_printable;

  assign cmd_ready = rst_n;

  function automatic logic side_ok(input logic [7:0] side);
    side_ok = (side == SIDE_BUY) || (side == SIDE_SELL);
  endfunction

  function automatic logic price_in_bins(input logic [31:0] price);
    price_in_bins = (price == PRICE_MIN) || (price == (PRICE_MIN + 32'd1));
  endfunction

  // True when level + shares does not fit in 64 bits. Callers pass nonzero shares.
  function automatic logic level_wraps(
    input logic [63:0] level,
    input logic [31:0] shares
  );
    level_wraps = level > ({64{1'b1}} - {32'd0, shares});
  endfunction

  function automatic logic [63:0] level_sum(
    input logic [63:0] level,
    input logic [31:0] shares
  );
    level_sum = level + {32'd0, shares};
  endfunction

  function automatic logic [63:0] sub_u64_u32(
    input logic [63:0] level,
    input logic [31:0] shares
  );
    sub_u64_u32 = level - {32'd0, shares};
  endfunction

  function automatic logic [63:0] level_of(
    input logic        sell,
    input logic        px1,
    input logic [63:0] b0,
    input logic [63:0] b1,
    input logic [63:0] a0,
    input logic [63:0] a1
  );
    if (sell)
      level_of = px1 ? a1 : a0;
    else
      level_of = px1 ? b1 : b0;
  endfunction

  function automatic logic ref_is_live(
    input logic [63:0] reference,
    input logic        v0,
    input logic [63:0] r0,
    input logic        v1,
    input logic [63:0] r1
  );
    ref_is_live = (v0 && (r0 == reference)) || (v1 && (r1 == reference));
  endfunction

  function automatic logic [1:0] lowest_free(input logic v0, input logic v1);
    if (!v0)
      lowest_free = 2'd0;
    else if (!v1)
      lowest_free = 2'd1;
    else
      lowest_free = 2'd2;
  endfunction

  always_comb begin
    logic        hit0;
    logic        hit1;
    logic        sell;
    logic        px1;
    logic        old_sell;
    logic        old_px1;
    logic        new_px1;
    logic [7:0]  old_side;
    logic [31:0] old_shares;
    logic [31:0] old_price;
    logic [63:0] lvl;
    logic [63:0] tb0, tb1, ta0, ta1;
    logic [1:0]  dest;

    n_slot0_valid  = slot0_valid;
    n_slot0_ref    = slot0_ref;
    n_slot0_side   = slot0_side;
    n_slot0_shares = slot0_shares;
    n_slot0_price  = slot0_price;
    n_slot1_valid  = slot1_valid;
    n_slot1_ref    = slot1_ref;
    n_slot1_side   = slot1_side;
    n_slot1_shares = slot1_shares;
    n_slot1_price  = slot1_price;
    n_bid0         = bid0_shares;
    n_bid1         = bid1_shares;
    n_ask0         = ask0_shares;
    n_ask1         = ask1_shares;
    n_sticky       = overflow_sticky;
    n_rsp_valid    = rsp_valid;
    n_rsp_status   = rsp_status;
    n_rsp_display_valid = rsp_display_valid;
    n_rsp_display_price = rsp_display_price;
    n_rsp_remaining     = rsp_remaining;
    n_rsp_removed       = rsp_removed;
    n_rsp_exec_valid    = rsp_exec_valid;
    n_rsp_exec_price    = rsp_exec_price;
    n_rsp_printable     = rsp_printable;

    hit0       = 1'b0;
    hit1       = 1'b0;
    sell       = 1'b0;
    px1        = 1'b0;
    old_sell   = 1'b0;
    old_px1    = 1'b0;
    new_px1    = 1'b0;
    old_side   = 8'd0;
    old_shares = 32'd0;
    old_price  = 32'd0;
    lvl        = 64'd0;
    tb0        = 64'd0;
    tb1        = 64'd0;
    ta0        = 64'd0;
    ta1        = 64'd0;
    dest       = 2'd0;

    if (cmd_valid && cmd_ready) begin
      n_rsp_valid         = 1'b1;
      n_rsp_status        = ST_BAD_OP;
      n_rsp_display_valid = 1'b0;
      n_rsp_display_price = 32'd0;
      n_rsp_remaining     = 32'd0;
      n_rsp_removed       = 1'b0;
      n_rsp_exec_valid    = 1'b0;
      n_rsp_exec_price    = 32'd0;
      n_rsp_printable     = 1'b0;

      hit0 = slot0_valid && (slot0_ref == cmd_ref);
      hit1 = slot1_valid && (slot1_ref == cmd_ref);

      case (cmd_op)
        OP_ADD: begin
          sell = (cmd_side == SIDE_SELL);
          px1  = (cmd_price == (PRICE_MIN + 32'd1));
          if (!side_ok(cmd_side)) begin
            n_rsp_status = ST_BAD_SIDE;
          end else if (cmd_shares == 32'd0) begin
            n_rsp_status = ST_ZERO;
          end else if (cmd_price > K_MAX_PRICE) begin
            n_rsp_status = ST_PRICE_MAX;
            n_sticky     = 1'b1;
          end else if (!price_in_bins(cmd_price)) begin
            n_rsp_status = ST_PRICE_WIN;
            n_sticky     = 1'b1;
          end else if (ref_is_live(cmd_ref, slot0_valid, slot0_ref, slot1_valid, slot1_ref)) begin
            n_rsp_status = ST_DUP_ID;
          end else if (lowest_free(slot0_valid, slot1_valid) == 2'd2) begin
            n_rsp_status = ST_NO_SLOT;
            n_sticky     = 1'b1;
          end else begin
            lvl = level_of(sell, px1, bid0_shares, bid1_shares, ask0_shares, ask1_shares);
            if (level_wraps(lvl, cmd_shares)) begin
              n_rsp_status = ST_LEVEL_WRAP;
              n_sticky     = 1'b1;
            end else begin
              lvl = level_sum(lvl, cmd_shares);
              if (!sell && !px1)
                n_bid0 = lvl;
              else if (!sell && px1)
                n_bid1 = lvl;
              else if (sell && !px1)
                n_ask0 = lvl;
              else
                n_ask1 = lvl;

              if (lowest_free(slot0_valid, slot1_valid) == 2'd0) begin
                n_slot0_valid  = 1'b1;
                n_slot0_ref    = cmd_ref;
                n_slot0_side   = cmd_side;
                n_slot0_shares = cmd_shares;
                n_slot0_price  = cmd_price;
              end else begin
                n_slot1_valid  = 1'b1;
                n_slot1_ref    = cmd_ref;
                n_slot1_side   = cmd_side;
                n_slot1_shares = cmd_shares;
                n_slot1_price  = cmd_price;
              end

              n_rsp_status        = ST_OK;
              n_rsp_display_valid = 1'b1;
              n_rsp_display_price = cmd_price;
              n_rsp_remaining     = cmd_shares;
            end
          end
        end

        OP_EXECUTE, OP_CANCEL, OP_EXEC_PX: begin
          if (cmd_shares == 32'd0) begin
            n_rsp_status = ST_ZERO;
          end else if ((cmd_op == OP_EXEC_PX) && (cmd_price > K_MAX_PRICE)) begin
            n_rsp_status = ST_PRICE_MAX;
          end else if (!hit0 && !hit1) begin
            n_rsp_status = ST_UNKNOWN;
          end else if (hit0 && (cmd_shares > slot0_shares)) begin
            n_rsp_status = ST_EXCESS;
          end else if (!hit0 && (cmd_shares > slot1_shares)) begin
            n_rsp_status = ST_EXCESS;
          end else begin
            if (hit0) begin
              old_side   = slot0_side;
              old_shares = slot0_shares;
              old_price  = slot0_price;
            end else begin
              old_side   = slot1_side;
              old_shares = slot1_shares;
              old_price  = slot1_price;
            end
            old_sell = (old_side == SIDE_SELL);
            old_px1  = (old_price == (PRICE_MIN + 32'd1));
            lvl = level_of(old_sell, old_px1, bid0_shares, bid1_shares,
                           ask0_shares, ask1_shares);
            lvl = sub_u64_u32(lvl, cmd_shares);
            if (!old_sell && !old_px1)
              n_bid0 = lvl;
            else if (!old_sell && old_px1)
              n_bid1 = lvl;
            else if (old_sell && !old_px1)
              n_ask0 = lvl;
            else
              n_ask1 = lvl;

            if (hit0) begin
              if (cmd_shares == old_shares) begin
                n_slot0_valid  = 1'b0;
                n_slot0_ref    = 64'd0;
                n_slot0_side   = 8'd0;
                n_slot0_shares = 32'd0;
                n_slot0_price  = 32'd0;
              end else begin
                n_slot0_shares = old_shares - cmd_shares;
              end
            end else begin
              if (cmd_shares == old_shares) begin
                n_slot1_valid  = 1'b0;
                n_slot1_ref    = 64'd0;
                n_slot1_side   = 8'd0;
                n_slot1_shares = 32'd0;
                n_slot1_price  = 32'd0;
              end else begin
                n_slot1_shares = old_shares - cmd_shares;
              end
            end

            n_rsp_status        = ST_OK;
            n_rsp_display_valid = 1'b1;
            n_rsp_display_price = old_price;
            n_rsp_remaining     = old_shares - cmd_shares;
            n_rsp_removed       = (cmd_shares == old_shares);
            if (cmd_op == OP_EXEC_PX) begin
              n_rsp_exec_valid = 1'b1;
              n_rsp_exec_price = cmd_price;
              n_rsp_printable  = cmd_printable;
            end
          end
        end

        OP_DELETE: begin
          if (!hit0 && !hit1) begin
            n_rsp_status = ST_UNKNOWN;
          end else begin
            if (hit0) begin
              old_side   = slot0_side;
              old_shares = slot0_shares;
              old_price  = slot0_price;
            end else begin
              old_side   = slot1_side;
              old_shares = slot1_shares;
              old_price  = slot1_price;
            end
            old_sell = (old_side == SIDE_SELL);
            old_px1  = (old_price == (PRICE_MIN + 32'd1));
            lvl = level_of(old_sell, old_px1, bid0_shares, bid1_shares,
                           ask0_shares, ask1_shares);
            lvl = sub_u64_u32(lvl, old_shares);
            if (!old_sell && !old_px1)
              n_bid0 = lvl;
            else if (!old_sell && old_px1)
              n_bid1 = lvl;
            else if (old_sell && !old_px1)
              n_ask0 = lvl;
            else
              n_ask1 = lvl;

            if (hit0) begin
              n_slot0_valid  = 1'b0;
              n_slot0_ref    = 64'd0;
              n_slot0_side   = 8'd0;
              n_slot0_shares = 32'd0;
              n_slot0_price  = 32'd0;
            end else begin
              n_slot1_valid  = 1'b0;
              n_slot1_ref    = 64'd0;
              n_slot1_side   = 8'd0;
              n_slot1_shares = 32'd0;
              n_slot1_price  = 32'd0;
            end

            n_rsp_status        = ST_OK;
            n_rsp_display_valid = 1'b1;
            n_rsp_display_price = old_price;
            n_rsp_remaining     = 32'd0;
            n_rsp_removed       = 1'b1;
          end
        end

        OP_REPLACE: begin
          if (!hit0 && !hit1) begin
            n_rsp_status = ST_UNKNOWN;
          end else if (cmd_shares == 32'd0) begin
            n_rsp_status = ST_ZERO;
          end else if (cmd_price > K_MAX_PRICE) begin
            n_rsp_status = ST_PRICE_MAX;
            n_sticky     = 1'b1;
          end else if (!price_in_bins(cmd_price)) begin
            n_rsp_status = ST_PRICE_WIN;
            n_sticky     = 1'b1;
          end else if (ref_is_live(cmd_new_ref, slot0_valid, slot0_ref,
                                    slot1_valid, slot1_ref)) begin
            // Original is live, so replacement == original is included.
            n_rsp_status = ST_DUP_REPL;
          end else begin
            if (hit0) begin
              old_side   = slot0_side;
              old_shares = slot0_shares;
              old_price  = slot0_price;
            end else begin
              old_side   = slot1_side;
              old_shares = slot1_shares;
              old_price  = slot1_price;
            end
            old_sell = (old_side == SIDE_SELL);
            old_px1  = (old_price == (PRICE_MIN + 32'd1));
            new_px1  = (cmd_price == (PRICE_MIN + 32'd1));

            tb0 = bid0_shares;
            tb1 = bid1_shares;
            ta0 = ask0_shares;
            ta1 = ask1_shares;
            lvl = sub_u64_u32(level_of(old_sell, old_px1, tb0, tb1, ta0, ta1), old_shares);
            if (!old_sell && !old_px1)
              tb0 = lvl;
            else if (!old_sell && old_px1)
              tb1 = lvl;
            else if (old_sell && !old_px1)
              ta0 = lvl;
            else
              ta1 = lvl;

            lvl = level_of(old_sell, new_px1, tb0, tb1, ta0, ta1);
            if (level_wraps(lvl, cmd_shares)) begin
              n_rsp_status = ST_LEVEL_WRAP;
              n_sticky     = 1'b1;
            end else begin
              lvl = level_sum(lvl, cmd_shares);
              if (!old_sell && !new_px1)
                tb0 = lvl;
              else if (!old_sell && new_px1)
                tb1 = lvl;
              else if (old_sell && !new_px1)
                ta0 = lvl;
              else
                ta1 = lvl;

              n_bid0 = tb0;
              n_bid1 = tb1;
              n_ask0 = ta0;
              n_ask1 = ta1;

              if (hit0) begin
                n_slot0_valid  = 1'b0;
                n_slot0_ref    = 64'd0;
                n_slot0_side   = 8'd0;
                n_slot0_shares = 32'd0;
                n_slot0_price  = 32'd0;
                dest = 2'd0;
              end else if (!slot0_valid) begin
                n_slot1_valid  = 1'b0;
                n_slot1_ref    = 64'd0;
                n_slot1_side   = 8'd0;
                n_slot1_shares = 32'd0;
                n_slot1_price  = 32'd0;
                dest = 2'd0;
              end else begin
                n_slot1_valid  = 1'b0;
                n_slot1_ref    = 64'd0;
                n_slot1_side   = 8'd0;
                n_slot1_shares = 32'd0;
                n_slot1_price  = 32'd0;
                dest = 2'd1;
              end

              if (dest == 2'd0) begin
                n_slot0_valid  = 1'b1;
                n_slot0_ref    = cmd_new_ref;
                n_slot0_side   = old_side;
                n_slot0_shares = cmd_shares;
                n_slot0_price  = cmd_price;
              end else begin
                n_slot1_valid  = 1'b1;
                n_slot1_ref    = cmd_new_ref;
                n_slot1_side   = old_side;
                n_slot1_shares = cmd_shares;
                n_slot1_price  = cmd_price;
              end

              n_rsp_status        = ST_OK;
              n_rsp_display_valid = 1'b1;
              n_rsp_display_price = cmd_price;
              n_rsp_remaining     = cmd_shares;
            end
          end
        end

        default: begin
          n_rsp_status = ST_BAD_OP;
        end
      endcase
    end
  end

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      slot0_valid  <= 1'b0;
      slot0_ref    <= 64'd0;
      slot0_side   <= 8'd0;
      slot0_shares <= 32'd0;
      slot0_price  <= 32'd0;
      slot1_valid  <= 1'b0;
      slot1_ref    <= 64'd0;
      slot1_side   <= 8'd0;
      slot1_shares <= 32'd0;
      slot1_price  <= 32'd0;
      bid0_shares  <= 64'd0;
      bid1_shares  <= 64'd0;
      ask0_shares  <= 64'd0;
      ask1_shares  <= 64'd0;
      overflow_sticky   <= 1'b0;
      rsp_valid         <= 1'b0;
      rsp_status        <= 4'd0;
      rsp_display_valid <= 1'b0;
      rsp_display_price <= 32'd0;
      rsp_remaining     <= 32'd0;
      rsp_removed       <= 1'b0;
      rsp_exec_valid    <= 1'b0;
      rsp_exec_price    <= 32'd0;
      rsp_printable     <= 1'b0;
    end else begin
      slot0_valid  <= n_slot0_valid;
      slot0_ref    <= n_slot0_ref;
      slot0_side   <= n_slot0_side;
      slot0_shares <= n_slot0_shares;
      slot0_price  <= n_slot0_price;
      slot1_valid  <= n_slot1_valid;
      slot1_ref    <= n_slot1_ref;
      slot1_side   <= n_slot1_side;
      slot1_shares <= n_slot1_shares;
      slot1_price  <= n_slot1_price;
      bid0_shares  <= n_bid0;
      bid1_shares  <= n_bid1;
      ask0_shares  <= n_ask0;
      ask1_shares  <= n_ask1;
      overflow_sticky   <= n_sticky;
      rsp_valid         <= n_rsp_valid;
      rsp_status        <= n_rsp_status;
      rsp_display_valid <= n_rsp_display_valid;
      rsp_display_price <= n_rsp_display_price;
      rsp_remaining     <= n_rsp_remaining;
      rsp_removed       <= n_rsp_removed;
      rsp_exec_valid    <= n_rsp_exec_valid;
      rsp_exec_price    <= n_rsp_exec_price;
      rsp_printable     <= n_rsp_printable;
    end
  end

  always_comb begin
    best_bid_valid  = 1'b0;
    best_bid_price  = 32'd0;
    best_bid_shares = 64'd0;
    if (bid1_shares != 64'd0) begin
      best_bid_valid  = 1'b1;
      best_bid_price  = PRICE_MIN + 32'd1;
      best_bid_shares = bid1_shares;
    end else if (bid0_shares != 64'd0) begin
      best_bid_valid  = 1'b1;
      best_bid_price  = PRICE_MIN;
      best_bid_shares = bid0_shares;
    end

    best_ask_valid  = 1'b0;
    best_ask_price  = 32'd0;
    best_ask_shares = 64'd0;
    if (ask0_shares != 64'd0) begin
      best_ask_valid  = 1'b1;
      best_ask_price  = PRICE_MIN;
      best_ask_shares = ask0_shares;
    end else if (ask1_shares != 64'd0) begin
      best_ask_valid  = 1'b1;
      best_ask_price  = PRICE_MIN + 32'd1;
      best_ask_shares = ask1_shares;
    end
  end

endmodule

`default_nettype wire
