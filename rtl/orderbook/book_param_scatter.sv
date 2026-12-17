`timescale 1ns/1ps
`default_nettype none

// Experimental write-intent variant of book_param.
// Shared update values feed constant-index slot and level writes.
// Command checks, lookup, best selection, and cycle schedule match the baseline.
// Parameterizable order book. ORDER_CAP slots and WINDOW price bins,
// both defaulting to 16. PRICE_MIN is 0. The level index is
// price - PRICE_MIN, so the bins are prices 0 .. WINDOW-1.
//
// ORDER_CAP=2 and WINDOW=2 match book_core: one command is accepted per
// cycle while rst_n is 1, and the slot arrays, level arrays,
// overflow_sticky, and rsp_* update on that posedge. rsp_* then holds
// until the next accepted command or reset. That schedule is not a
// measured latency. Lookup is a linear scan of the slots. There is no
// hash table.
//
// Packed array element 0 is in the least significant bits. At 2-by-2,
// slot_valid[i] / slot_ref[i] / slot_side[i] / slot_shares[i] /
// slot_price[i] correspond to book_core slot{i}_*, and bid_shares[i] /
// ask_shares[i] correspond to bid{i}_shares / ask{i}_shares.
//
// Each live slot stores reference, side, remaining shares, and price.
// There is no stock and no MPID. Add uses the lowest free slot. Replace
// keeps the original side, then uses the lowest free slot after the
// original slot is treated as free.
//
// The first failing check wins and does not modify the arrays:
//   add:                invalid side, zero shares, price above maximum,
//                       resting price outside the window, duplicate
//                       reference, no free slot, uint64 level wrap
//   execute / cancel:   zero shares, unknown order, excessive shares
//   execute-with-price: zero shares, execution price above maximum,
//                       unknown order, excessive shares
//   delete:             unknown order
//   replace:            unknown order, zero shares, price above maximum,
//                       resting price outside the window, duplicate
//                       replacement, uint64 level wrap
//
// Price above maximum is price > 2_000_000_000. A resting price outside
// the window, a resting price above maximum, no free slot (the third
// live order when ORDER_CAP is 2), or a level sum past 2^64-1 sets
// overflow_sticky until reset and leaves storage unchanged. The book
// still accepts later commands. An execution price is not a bin index:
// only the maximum check applies, and it does not set overflow_sticky.
// Empty-stock is not a port. Status code 7 is reserved and unused.
//
// Synchronous active-low rst_n clears slots, levels, sticky, and rsp_*
// on posedge clk. It does not clear them combinationally.
//
// cmd_op: 0 add, 1 execute, 2 execute-with-price, 3 cancel, 4 delete,
//         5 replace. Any other opcode leaves the book unchanged, returns
//         status 15, and does not set sticky.
// rsp_status: 0 ok, 1 duplicate_order_id, 2 unknown_order, 3 zero_shares,
//             4 excessive_shares, 5 duplicate_replacement_id,
//             6 invalid_side, 8 price_above_maximum, 9 price_window,
//             10 no_slot, 11 level_wrap, 15 bad_opcode.
// cmd_side is ASCII B or S. cmd_printable is 0 (No) or 1 (Yes) and matters
// only for execute-with-price. rsp_display_valid means display price and
// remaining shares are engaged. rsp_exec_valid means execution price and
// printable are engaged. Levels are uint64 displayed-share totals. Best
// bid is the highest nonzero bid bin. Best ask is the lowest nonzero ask
// bin. A bin total of 0 is empty.

module book_param_scatter #(
  parameter ORDER_CAP = 16,
  parameter WINDOW    = 16
) (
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

  output logic [ORDER_CAP-1:0]       slot_valid,
  output logic [ORDER_CAP-1:0][63:0] slot_ref,
  output logic [ORDER_CAP-1:0][7:0]  slot_side,
  output logic [ORDER_CAP-1:0][31:0] slot_shares,
  output logic [ORDER_CAP-1:0][31:0] slot_price,

  output logic [WINDOW-1:0][63:0]    bid_shares,
  output logic [WINDOW-1:0][63:0]    ask_shares,

  output logic        best_bid_valid,
  output logic [31:0] best_bid_price,
  output logic [63:0] best_bid_shares,
  output logic        best_ask_valid,
  output logic [31:0] best_ask_price,
  output logic [63:0] best_ask_shares
);

  localparam logic [31:0] PRICE_MIN    = 32'd0;
  localparam logic [31:0] WINDOW_U     = WINDOW;
  localparam logic [31:0] K_MAX_PRICE  = 32'd2000000000;
  localparam int          IDX_W        = (ORDER_CAP <= 1) ? 1 : $clog2(ORDER_CAP);
  localparam int          PX_W         = (WINDOW <= 1) ? 1 : $clog2(WINDOW);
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

  logic [ORDER_CAP-1:0]       n_slot_valid;
  logic [ORDER_CAP-1:0][63:0] n_slot_ref;
  logic [ORDER_CAP-1:0][7:0]  n_slot_side;
  logic [ORDER_CAP-1:0][31:0] n_slot_shares;
  logic [ORDER_CAP-1:0][31:0] n_slot_price;
  logic [WINDOW-1:0][63:0]    n_bid;
  logic [WINDOW-1:0][63:0]    n_ask;
  logic                       n_sticky;
  logic                       n_rsp_valid;
  logic [3:0]                 n_rsp_status;
  logic                       n_rsp_display_valid;
  logic [31:0]                n_rsp_display_price;
  logic [31:0]                n_rsp_remaining;
  logic                       n_rsp_removed;
  logic                       n_rsp_exec_valid;
  logic [31:0]                n_rsp_exec_price;
  logic                       n_rsp_printable;

  assign cmd_ready = rst_n;

  function automatic logic side_ok(input logic [7:0] side);
    side_ok = (side == SIDE_BUY) || (side == SIDE_SELL);
  endfunction

  function automatic logic price_in_window(input logic [31:0] price);
    logic [31:0] index;
    index = price - PRICE_MIN;
    price_in_window = (price >= PRICE_MIN) && (index < WINDOW_U);
  endfunction

  function automatic logic [PX_W-1:0] price_index(input logic [31:0] price);
    price_index = PX_W'(price - PRICE_MIN);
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

  function automatic logic [IDX_W-1:0] slot_ix(input integer n);
    slot_ix = IDX_W'(n);
  endfunction

  always_comb begin
    integer          si;
    logic            hit;
    logic            ref_live;
    logic            new_live;
    logic            have_free;
    logic            dest_found;
    logic            sell;
    logic            old_sell;
    logic [IDX_W-1:0] hit_idx;
    logic [IDX_W-1:0] free_idx;
    logic [IDX_W-1:0] dest_idx;
    logic [PX_W-1:0] px_i;
    logic [PX_W-1:0] old_i;
    logic [PX_W-1:0] new_i;
    logic [7:0]      old_side;
    logic [31:0]     old_shares;
    logic [31:0]     old_price;
    logic [63:0]     lvl;
    logic [63:0]     old_level;
    logic            write_old_level;
    logic            write_new_level;
    logic            clear_slot;
    logic            reduce_slot;
    logic            insert_slot;
    logic [IDX_W-1:0] insert_idx;
    logic [63:0]     insert_ref;
    logic [7:0]      insert_side;

    n_slot_valid  = slot_valid;
    n_slot_ref    = slot_ref;
    n_slot_side   = slot_side;
    n_slot_shares = slot_shares;
    n_slot_price  = slot_price;
    n_bid         = bid_shares;
    n_ask         = ask_shares;
    n_sticky      = overflow_sticky;
    n_rsp_valid         = rsp_valid;
    n_rsp_status        = rsp_status;
    n_rsp_display_valid = rsp_display_valid;
    n_rsp_display_price = rsp_display_price;
    n_rsp_remaining     = rsp_remaining;
    n_rsp_removed       = rsp_removed;
    n_rsp_exec_valid    = rsp_exec_valid;
    n_rsp_exec_price    = rsp_exec_price;
    n_rsp_printable     = rsp_printable;

    hit       = 1'b0;
    ref_live  = 1'b0;
    new_live  = 1'b0;
    have_free = 1'b0;
    dest_found = 1'b0;
    sell      = 1'b0;
    old_sell  = 1'b0;
    hit_idx   = '0;
    free_idx  = '0;
    dest_idx  = '0;
    px_i      = '0;
    old_i     = '0;
    new_i     = '0;
    old_side   = 8'd0;
    old_shares = 32'd0;
    old_price  = 32'd0;
    lvl        = 64'd0;
    old_level       = 64'd0;
    write_old_level = 1'b0;
    write_new_level = 1'b0;
    clear_slot      = 1'b0;
    reduce_slot     = 1'b0;
    insert_slot     = 1'b0;
    insert_idx      = '0;
    insert_ref      = 64'd0;
    insert_side     = 8'd0;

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

      for (si = 0; si < ORDER_CAP; si = si + 1) begin
        if (slot_valid[si] && (slot_ref[si] == cmd_ref)) begin
          if (!hit) begin
            hit     = 1'b1;
            hit_idx = slot_ix(si);
          end
          ref_live = 1'b1;
        end
        if (slot_valid[si] && (slot_ref[si] == cmd_new_ref))
          new_live = 1'b1;
        if (!have_free && !slot_valid[si]) begin
          have_free = 1'b1;
          free_idx  = slot_ix(si);
        end
      end

      case (cmd_op)
        OP_ADD: begin
          sell = (cmd_side == SIDE_SELL);
          px_i = price_index(cmd_price);
          if (!side_ok(cmd_side)) begin
            n_rsp_status = ST_BAD_SIDE;
          end else if (cmd_shares == 32'd0) begin
            n_rsp_status = ST_ZERO;
          end else if (cmd_price > K_MAX_PRICE) begin
            n_rsp_status = ST_PRICE_MAX;
            n_sticky     = 1'b1;
          end else if (!price_in_window(cmd_price)) begin
            n_rsp_status = ST_PRICE_WIN;
            n_sticky     = 1'b1;
          end else if (ref_live) begin
            n_rsp_status = ST_DUP_ID;
          end else if (!have_free) begin
            n_rsp_status = ST_NO_SLOT;
            n_sticky     = 1'b1;
          end else begin
            lvl = sell ? ask_shares[px_i] : bid_shares[px_i];
            if (level_wraps(lvl, cmd_shares)) begin
              n_rsp_status = ST_LEVEL_WRAP;
              n_sticky     = 1'b1;
            end else begin
              lvl = level_sum(lvl, cmd_shares);
              write_new_level = 1'b1;
              insert_slot = 1'b1;
              insert_idx = free_idx;
              insert_ref = cmd_ref;
              insert_side = cmd_side;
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
          end else if (!hit) begin
            n_rsp_status = ST_UNKNOWN;
          end else if (cmd_shares > slot_shares[hit_idx]) begin
            n_rsp_status = ST_EXCESS;
          end else begin
            old_side   = slot_side[hit_idx];
            old_shares = slot_shares[hit_idx];
            old_price  = slot_price[hit_idx];
            old_sell   = (old_side == SIDE_SELL);
            old_i      = price_index(old_price);
            lvl        = old_sell ? ask_shares[old_i] : bid_shares[old_i];
            lvl        = sub_u64_u32(lvl, cmd_shares);
            old_level = lvl;
            write_old_level = 1'b1;

            if (cmd_shares == old_shares) begin
              clear_slot = 1'b1;
            end else begin
              reduce_slot = 1'b1;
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
          if (!hit) begin
            n_rsp_status = ST_UNKNOWN;
          end else begin
            old_side   = slot_side[hit_idx];
            old_shares = slot_shares[hit_idx];
            old_price  = slot_price[hit_idx];
            old_sell   = (old_side == SIDE_SELL);
            old_i      = price_index(old_price);
            lvl        = old_sell ? ask_shares[old_i] : bid_shares[old_i];
            lvl        = sub_u64_u32(lvl, old_shares);
            old_level = lvl;
            write_old_level = 1'b1;

            clear_slot = 1'b1;

            n_rsp_status        = ST_OK;
            n_rsp_display_valid = 1'b1;
            n_rsp_display_price = old_price;
            n_rsp_remaining     = 32'd0;
            n_rsp_removed       = 1'b1;
          end
        end

        OP_REPLACE: begin
          if (!hit) begin
            n_rsp_status = ST_UNKNOWN;
          end else if (cmd_shares == 32'd0) begin
            n_rsp_status = ST_ZERO;
          end else if (cmd_price > K_MAX_PRICE) begin
            n_rsp_status = ST_PRICE_MAX;
            n_sticky     = 1'b1;
          end else if (!price_in_window(cmd_price)) begin
            n_rsp_status = ST_PRICE_WIN;
            n_sticky     = 1'b1;
          end else if (new_live) begin
            // Original is live, so replacement == original is included.
            n_rsp_status = ST_DUP_REPL;
          end else begin
            old_side   = slot_side[hit_idx];
            old_shares = slot_shares[hit_idx];
            old_price  = slot_price[hit_idx];
            old_sell   = (old_side == SIDE_SELL);
            old_i      = price_index(old_price);
            new_i      = price_index(cmd_price);

            old_level = sub_u64_u32(old_sell ? ask_shares[old_i] : bid_shares[old_i], old_shares);
            // Same-bin replacement checks overflow after removing the original.
            lvl = (old_i == new_i) ? old_level :
                  (old_sell ? ask_shares[new_i] : bid_shares[new_i]);
            if (level_wraps(lvl, cmd_shares)) begin
              n_rsp_status = ST_LEVEL_WRAP;
              n_sticky     = 1'b1;
            end else begin
              lvl = level_sum(lvl, cmd_shares);
              write_old_level = 1'b1;
              write_new_level = 1'b1;
              sell = old_sell;
              px_i = new_i;

              // Lowest free slot once the original slot is treated as free.
              dest_found = 1'b0;
              dest_idx   = hit_idx;
              for (si = 0; si < ORDER_CAP; si = si + 1) begin
                if (!dest_found &&
                    ((slot_ix(si) == hit_idx) || !slot_valid[si])) begin
                  dest_found = 1'b1;
                  dest_idx   = slot_ix(si);
                end
              end

              if (dest_idx != hit_idx) begin
                clear_slot = 1'b1;
              end
              insert_slot = 1'b1;
              insert_idx = dest_idx;
              insert_ref = cmd_new_ref;
              insert_side = old_side;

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

    // Decode each write once per element; avoid packed-array variable writes.
    for (si = 0; si < ORDER_CAP; si = si + 1) begin
      if (clear_slot && (slot_ix(si) == hit_idx)) begin
        n_slot_valid[si]  = 1'b0;
        n_slot_ref[si]    = 64'd0;
        n_slot_side[si]   = 8'd0;
        n_slot_shares[si] = 32'd0;
        n_slot_price[si]  = 32'd0;
      end
      if (reduce_slot && (slot_ix(si) == hit_idx))
        n_slot_shares[si] = old_shares - cmd_shares;
      if (insert_slot && (slot_ix(si) == insert_idx)) begin
        n_slot_valid[si]  = 1'b1;
        n_slot_ref[si]    = insert_ref;
        n_slot_side[si]   = insert_side;
        n_slot_shares[si] = cmd_shares;
        n_slot_price[si]  = cmd_price;
      end
    end
    for (integer pi = 0; pi < WINDOW; pi = pi + 1) begin
      if (write_old_level && (PX_W'(pi) == old_i)) begin
        if (old_sell)
          n_ask[pi] = old_level;
        else
          n_bid[pi] = old_level;
      end
      // New value wins for a replacement at the same price.
      if (write_new_level && (PX_W'(pi) == px_i)) begin
        if (sell)
          n_ask[pi] = lvl;
        else
          n_bid[pi] = lvl;
      end
    end
  end

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      slot_valid  <= '0;
      slot_ref    <= '0;
      slot_side   <= '0;
      slot_shares <= '0;
      slot_price  <= '0;
      bid_shares  <= '0;
      ask_shares  <= '0;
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
      slot_valid  <= n_slot_valid;
      slot_ref    <= n_slot_ref;
      slot_side   <= n_slot_side;
      slot_shares <= n_slot_shares;
      slot_price  <= n_slot_price;
      bid_shares  <= n_bid;
      ask_shares  <= n_ask;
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
    integer bi;
    best_bid_valid  = 1'b0;
    best_bid_price  = 32'd0;
    best_bid_shares = 64'd0;
    for (bi = 0; bi < WINDOW; bi = bi + 1) begin
      if (bid_shares[bi] != 64'd0) begin
        best_bid_valid  = 1'b1;
        best_bid_price  = PRICE_MIN + 32'(bi);
        best_bid_shares = bid_shares[bi];
      end
    end

    best_ask_valid  = 1'b0;
    best_ask_price  = 32'd0;
    best_ask_shares = 64'd0;
    for (bi = 0; bi < WINDOW; bi = bi + 1) begin
      if (!best_ask_valid && (ask_shares[bi] != 64'd0)) begin
        best_ask_valid  = 1'b1;
        best_ask_price  = PRICE_MIN + 32'(bi);
        best_ask_shares = ask_shares[bi];
      end
    end
  end

endmodule

`default_nettype wire
