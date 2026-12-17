`timescale 1ns/1ps
`default_nettype none

// Slot-RAM order book. ORDER_CAP slots and WINDOW price bins, both
// defaulting to 16. PRICE_MIN is 0. The level index is price - PRICE_MIN,
// so the bins are prices 0 .. WINDOW-1.
//
// Initiation interval: ORDER_CAP+2 cycles, plus 1 when replace writes two
// addresses. The interval is from the posedge that accepts a command
// (cmd_valid and cmd_ready both 1) to the next posedge that can accept a
// command. Every accepted opcode, including a failing check and a bad
// opcode, walks the whole slot memory. A successful replace whose
// destination is not the hit slot writes a second address and therefore
// takes one extra cycle.
//
// Slot storage is one synchronous memory, addressed by slot index. There
// is no hash table and there are no parallel slot-array ports; those
// ports would force every word to be read at once and would block memory
// inference. Price levels, the valid bitmap, and the best bid/ask are
// registers. The valid bitmap selects the lowest free slot. A 0 valid bit
// hides a stale memory word, so reset does not scrub the memory.
//
// While cmd_ready is high the read address is held at 0. The accepting
// edge captures slot 0 into the scan register and drops cmd_ready. Each of
// the next ORDER_CAP cycles compares that one captured slot (address 0,
// then 1, and so on through ORDER_CAP-1) with the captured command
// reference and the captured replacement reference. The hit word is copied
// into cap_word on the edge that sees it. Commit uses cap_word. It does
// not read the memory, and a write cycle does not read the address being
// written.
//
// The edge after the walk is commit. rsp_* updates then. A success also
// updates the level registers once and writes one memory address. cmd_ready
// rises on that same edge unless a moving replace still has to write its
// destination. That second write is the next edge: the hit slot was
// cleared on commit, and the destination word is written here. cmd_ready
// rises with the second write. Holding cmd_valid high cannot start another
// command until cmd_ready has already been high for a full cycle, because
// the edge that raises cmd_ready still sees it low.
//
// On a moving replace, levels and rsp_* change on the clear edge, one
// cycle before the destination word is valid. Sample the response, the
// levels, and the slot memory together only after cmd_ready is high again.
//
// Each live slot stores reference, side, remaining shares, and price.
// There is no stock and no MPID. The packed memory word is
// {reference[63:0], side[7:0], shares[31:0], price[31:0]}. Add uses the
// lowest free slot. Replace keeps the original side, then uses the lowest
// free slot after the hit slot is treated as free. If that destination is
// the hit slot, one write overwrites it. If it is a lower free slot, the
// first write clears the hit and the second write installs the new order.
//
// The first failing check wins and does not write memory or levels:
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
// the window, a resting price above maximum, no free slot, or a level sum
// past 2^64-1 sets overflow_sticky until reset and leaves storage
// unchanged. The book still accepts later commands. An execution price is
// not a bin index: only the maximum check applies, and it does not set
// overflow_sticky. Empty-stock is not a port. Status code 7 is reserved
// and unused.
//
// Synchronous active-low rst_n clears the valid bitmap, both level arrays,
// overflow_sticky, rsp_*, and the walker on posedge clk, then returns to
// idle. It does not write slot_mem and it does not clear anything
// combinationally. cmd_ready is low while rst_n is low.
//
// cmd_op: 0 add, 1 execute, 2 execute-with-price, 3 cancel, 4 delete,
//         5 replace. Any other opcode leaves storage unchanged, returns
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
// bin. A bin total of 0 is empty. rsp_* holds until the next commit or
// reset. During the walk it still shows the previous command.

module book_slot_ram #(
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

  output logic [WINDOW-1:0][63:0] bid_shares,
  output logic [WINDOW-1:0][63:0] ask_shares,

  output logic        best_bid_valid,
  output logic [31:0] best_bid_price,
  output logic [63:0] best_bid_shares,
  output logic        best_ask_valid,
  output logic [31:0] best_ask_price,
  output logic [63:0] best_ask_shares
);

  localparam logic [31:0] PRICE_MIN   = 32'd0;
  localparam logic [31:0] WINDOW_U    = WINDOW;
  localparam logic [31:0] K_MAX_PRICE = 32'd2000000000;
  localparam int          IDX_W       = (ORDER_CAP <= 1) ? 1 : $clog2(ORDER_CAP);
  localparam int          PX_W        = (WINDOW <= 1) ? 1 : $clog2(WINDOW);
  localparam int          WORD_W      = 136;
  localparam int          REF_LSB     = 72;
  localparam int          SIDE_LSB    = 64;
  localparam int          SHR_LSB     = 32;
  localparam int          PX_LSB      = 0;
  localparam logic [7:0]  SIDE_BUY    = 8'h42;
  localparam logic [7:0]  SIDE_SELL   = 8'h53;

  localparam logic [2:0] OP_ADD     = 3'd0;
  localparam logic [2:0] OP_EXECUTE = 3'd1;
  localparam logic [2:0] OP_EXEC_PX = 3'd2;
  localparam logic [2:0] OP_CANCEL  = 3'd3;
  localparam logic [2:0] OP_DELETE  = 3'd4;
  localparam logic [2:0] OP_REPLACE = 3'd5;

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

  localparam logic [1:0] S_IDLE   = 2'd0;
  localparam logic [1:0] S_WALK   = 2'd1;
  localparam logic [1:0] S_COMMIT = 2'd2;
  localparam logic [1:0] S_WRITE2 = 2'd3;

  // Valid bitmap. Bit i is slot i. Memory is not cleared on reset.
  logic [ORDER_CAP-1:0] slot_valid;
  logic [WORD_W-1:0]    slot_mem [0:ORDER_CAP-1];

  logic [1:0]       state;
  logic [IDX_W-1:0] idx;
  logic             hit;
  logic             new_live;
  logic [IDX_W-1:0] hit_idx;
  logic [WORD_W-1:0] cap_word;

  logic [2:0]  op_q;
  logic [63:0] ref_q;
  logic [63:0] new_ref_q;
  logic [7:0]  side_q;
  logic [31:0] shares_q;
  logic [31:0] price_q;
  logic        printable_q;

  logic [IDX_W-1:0]  addr2_q;
  logic [WORD_W-1:0] data2_q;

  logic              ram_we;
  logic [IDX_W-1:0]  ram_addr;
  logic [WORD_W-1:0] ram_wdata;
  logic [WORD_W-1:0] scan_word;

  logic                       c_level_we;
  logic                       c_bitmap_we;
  logic                       c_write2;
  logic [ORDER_CAP-1:0]      c_valid;
  logic [WINDOW-1:0][63:0]   c_bid;
  logic [WINDOW-1:0][63:0]   c_ask;
  logic                      c_sticky;
  logic [IDX_W-1:0]          c_addr2;
  logic [WORD_W-1:0]         c_data2;
  logic                      c_rsp_valid;
  logic [3:0]                c_rsp_status;
  logic                      c_rsp_display_valid;
  logic [31:0]               c_rsp_display_price;
  logic [31:0]               c_rsp_remaining;
  logic                      c_rsp_removed;
  logic                      c_rsp_exec_valid;
  logic [31:0]               c_rsp_exec_price;
  logic                      c_rsp_printable;

  assign cmd_ready = rst_n && (state == S_IDLE);

  // Shifts, not part-selects: the word is {ref, side, shares, price}.
  function automatic logic [63:0] word_ref(input logic [WORD_W-1:0] word);
    word_ref = word >> REF_LSB;
  endfunction

  function automatic logic [7:0] word_side(input logic [WORD_W-1:0] word);
    word_side = word >> SIDE_LSB;
  endfunction

  function automatic logic [31:0] word_shares(input logic [WORD_W-1:0] word);
    word_shares = word >> SHR_LSB;
  endfunction

  function automatic logic [31:0] word_price(input logic [WORD_W-1:0] word);
    word_price = word >> PX_LSB;
  endfunction

  function automatic logic [WORD_W-1:0] word_pack(
    input logic [63:0] id,
    input logic [7:0]  side,
    input logic [31:0] shares,
    input logic [31:0] price
  );
    word_pack = {id, side, shares, price};
  endfunction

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

  // Write and read are mutually exclusive. A write cycle does not read
  // the address being written. Commit uses cap_word, not scan_word.
  always_ff @(posedge clk) begin
    if (ram_we)
      slot_mem[ram_addr] <= ram_wdata;
    else
      scan_word <= slot_mem[ram_addr];
  end

  always_comb begin
    integer          si;
    logic            have_free;
    logic            dest_found;
    logic            sell;
    logic            old_sell;
    logic [IDX_W-1:0] free_idx;
    logic [IDX_W-1:0] dest_idx;
    logic [PX_W-1:0] px_i;
    logic [PX_W-1:0] old_i;
    logic [PX_W-1:0] new_i;
    logic [7:0]      old_side;
    logic [31:0]     old_shares;
    logic [31:0]     old_price;
    logic [63:0]     lvl;
    logic [WINDOW-1:0][63:0] t_bid;
    logic [WINDOW-1:0][63:0] t_ask;

    ram_we    = 1'b0;
    ram_addr  = '0;
    ram_wdata = '0;

    c_level_we          = 1'b0;
    c_bitmap_we         = 1'b0;
    c_write2            = 1'b0;
    c_valid             = slot_valid;
    c_bid               = bid_shares;
    c_ask               = ask_shares;
    c_sticky            = overflow_sticky;
    c_addr2             = '0;
    c_data2             = '0;
    c_rsp_valid         = rsp_valid;
    c_rsp_status        = rsp_status;
    c_rsp_display_valid = rsp_display_valid;
    c_rsp_display_price = rsp_display_price;
    c_rsp_remaining     = rsp_remaining;
    c_rsp_removed       = rsp_removed;
    c_rsp_exec_valid    = rsp_exec_valid;
    c_rsp_exec_price    = rsp_exec_price;
    c_rsp_printable     = rsp_printable;

    have_free  = 1'b0;
    dest_found = 1'b0;
    sell       = 1'b0;
    old_sell   = 1'b0;
    free_idx   = '0;
    dest_idx   = hit_idx;
    px_i       = '0;
    old_i      = '0;
    new_i      = '0;
    old_side   = 8'd0;
    old_shares = 32'd0;
    old_price  = 32'd0;
    lvl        = 64'd0;
    t_bid      = bid_shares;
    t_ask      = ask_shares;

    for (si = 0; si < ORDER_CAP; si = si + 1) begin
      if (!have_free && !slot_valid[si]) begin
        have_free = 1'b1;
        free_idx  = IDX_W'(si);
      end
      // Hit slot counts as free, then the lowest such index wins.
      if (!dest_found &&
          ((hit && (IDX_W'(si) == hit_idx)) || !slot_valid[si])) begin
        dest_found = 1'b1;
        dest_idx   = IDX_W'(si);
      end
    end

    case (state)
      S_WALK: begin
        ram_we = 1'b0;
        if (idx != IDX_W'(ORDER_CAP - 1))
          ram_addr = idx + IDX_W'(1);
        else
          ram_addr = '0;
      end

      S_COMMIT: begin
        c_rsp_valid         = 1'b1;
        c_rsp_status        = ST_BAD_OP;
        c_rsp_display_valid = 1'b0;
        c_rsp_display_price = 32'd0;
        c_rsp_remaining     = 32'd0;
        c_rsp_removed       = 1'b0;
        c_rsp_exec_valid    = 1'b0;
        c_rsp_exec_price    = 32'd0;
        c_rsp_printable     = 1'b0;

        case (op_q)
          OP_ADD: begin
            sell = (side_q == SIDE_SELL);
            if (!side_ok(side_q)) begin
              c_rsp_status = ST_BAD_SIDE;
            end else if (shares_q == 32'd0) begin
              c_rsp_status = ST_ZERO;
            end else if (price_q > K_MAX_PRICE) begin
              c_rsp_status = ST_PRICE_MAX;
              c_sticky     = 1'b1;
            end else if (!price_in_window(price_q)) begin
              c_rsp_status = ST_PRICE_WIN;
              c_sticky     = 1'b1;
            end else if (hit) begin
              c_rsp_status = ST_DUP_ID;
            end else if (!have_free) begin
              c_rsp_status = ST_NO_SLOT;
              c_sticky     = 1'b1;
            end else begin
              px_i = price_index(price_q);
              lvl  = sell ? ask_shares[px_i] : bid_shares[px_i];
              if (level_wraps(lvl, shares_q)) begin
                c_rsp_status = ST_LEVEL_WRAP;
                c_sticky     = 1'b1;
              end else begin
                lvl = level_sum(lvl, shares_q);
                if (sell)
                  c_ask[px_i] = lvl;
                else
                  c_bid[px_i] = lvl;
                c_level_we  = 1'b1;
                c_valid     = slot_valid;
                c_valid[free_idx] = 1'b1;
                c_bitmap_we = 1'b1;
                ram_we      = 1'b1;
                ram_addr    = free_idx;
                ram_wdata   = word_pack(ref_q, side_q, shares_q, price_q);
                c_rsp_status        = ST_OK;
                c_rsp_display_valid = 1'b1;
                c_rsp_display_price = price_q;
                c_rsp_remaining     = shares_q;
              end
            end
          end

          OP_EXECUTE, OP_CANCEL, OP_EXEC_PX: begin
            if (shares_q == 32'd0) begin
              c_rsp_status = ST_ZERO;
            end else if ((op_q == OP_EXEC_PX) && (price_q > K_MAX_PRICE)) begin
              c_rsp_status = ST_PRICE_MAX;
            end else if (!hit) begin
              c_rsp_status = ST_UNKNOWN;
            end else if (shares_q > word_shares(cap_word)) begin
              c_rsp_status = ST_EXCESS;
            end else begin
              old_side   = word_side(cap_word);
              old_shares = word_shares(cap_word);
              old_price  = word_price(cap_word);
              old_sell   = (old_side == SIDE_SELL);
              old_i      = price_index(old_price);
              lvl        = old_sell ? ask_shares[old_i] : bid_shares[old_i];
              lvl        = sub_u64_u32(lvl, shares_q);
              if (old_sell)
                c_ask[old_i] = lvl;
              else
                c_bid[old_i] = lvl;
              c_level_we = 1'b1;

              if (shares_q == old_shares) begin
                c_valid     = slot_valid;
                c_valid[hit_idx] = 1'b0;
                c_bitmap_we = 1'b1;
                ram_wdata   = '0;
              end else begin
                ram_wdata = word_pack(
                  word_ref(cap_word),
                  old_side,
                  old_shares - shares_q,
                  old_price
                );
              end
              ram_we   = 1'b1;
              ram_addr = hit_idx;

              c_rsp_status        = ST_OK;
              c_rsp_display_valid = 1'b1;
              c_rsp_display_price = old_price;
              c_rsp_remaining     = old_shares - shares_q;
              c_rsp_removed       = (shares_q == old_shares);
              if (op_q == OP_EXEC_PX) begin
                c_rsp_exec_valid = 1'b1;
                c_rsp_exec_price = price_q;
                c_rsp_printable  = printable_q;
              end
            end
          end

          OP_DELETE: begin
            if (!hit) begin
              c_rsp_status = ST_UNKNOWN;
            end else begin
              old_side   = word_side(cap_word);
              old_shares = word_shares(cap_word);
              old_price  = word_price(cap_word);
              old_sell   = (old_side == SIDE_SELL);
              old_i      = price_index(old_price);
              lvl        = old_sell ? ask_shares[old_i] : bid_shares[old_i];
              lvl        = sub_u64_u32(lvl, old_shares);
              if (old_sell)
                c_ask[old_i] = lvl;
              else
                c_bid[old_i] = lvl;
              c_level_we = 1'b1;

              c_valid     = slot_valid;
              c_valid[hit_idx] = 1'b0;
              c_bitmap_we = 1'b1;
              ram_we      = 1'b1;
              ram_addr    = hit_idx;
              ram_wdata   = '0;

              c_rsp_status        = ST_OK;
              c_rsp_display_valid = 1'b1;
              c_rsp_display_price = old_price;
              c_rsp_remaining     = 32'd0;
              c_rsp_removed       = 1'b1;
            end
          end

          OP_REPLACE: begin
            if (!hit) begin
              c_rsp_status = ST_UNKNOWN;
            end else if (shares_q == 32'd0) begin
              c_rsp_status = ST_ZERO;
            end else if (price_q > K_MAX_PRICE) begin
              c_rsp_status = ST_PRICE_MAX;
              c_sticky     = 1'b1;
            end else if (!price_in_window(price_q)) begin
              c_rsp_status = ST_PRICE_WIN;
              c_sticky     = 1'b1;
            end else if (new_live) begin
              // The original slot is live, so a replacement equal to it fails.
              c_rsp_status = ST_DUP_REPL;
            end else begin
              old_side   = word_side(cap_word);
              old_shares = word_shares(cap_word);
              old_price  = word_price(cap_word);
              old_sell   = (old_side == SIDE_SELL);
              old_i      = price_index(old_price);
              new_i      = price_index(price_q);

              if (old_sell)
                t_ask[old_i] = sub_u64_u32(t_ask[old_i], old_shares);
              else
                t_bid[old_i] = sub_u64_u32(t_bid[old_i], old_shares);

              lvl = old_sell ? t_ask[new_i] : t_bid[new_i];
              if (level_wraps(lvl, shares_q)) begin
                c_rsp_status = ST_LEVEL_WRAP;
                c_sticky     = 1'b1;
              end else begin
                lvl = level_sum(lvl, shares_q);
                if (old_sell)
                  t_ask[new_i] = lvl;
                else
                  t_bid[new_i] = lvl;
                c_bid      = t_bid;
                c_ask      = t_ask;
                c_level_we = 1'b1;

                c_data2 = word_pack(new_ref_q, old_side, shares_q, price_q);
                if (dest_idx != hit_idx) begin
                  c_valid     = slot_valid;
                  c_valid[hit_idx] = 1'b0;
                  c_bitmap_we = 1'b1;
                  ram_we      = 1'b1;
                  ram_addr    = hit_idx;
                  ram_wdata   = '0;
                  c_write2    = 1'b1;
                  c_addr2     = dest_idx;
                end else begin
                  ram_we    = 1'b1;
                  ram_addr  = hit_idx;
                  ram_wdata = c_data2;
                end

                c_rsp_status        = ST_OK;
                c_rsp_display_valid = 1'b1;
                c_rsp_display_price = price_q;
                c_rsp_remaining     = shares_q;
              end
            end
          end

          default: begin
            c_rsp_status = ST_BAD_OP;
          end
        endcase
      end

      S_WRITE2: begin
        ram_we      = 1'b1;
        ram_addr    = addr2_q;
        ram_wdata   = data2_q;
        c_valid     = slot_valid;
        c_valid[addr2_q] = 1'b1;
        c_bitmap_we = 1'b1;
      end

      default: begin
        ram_we   = 1'b0;
        ram_addr = '0;
      end
    endcase

    // Reset must not complete a commit write that was already armed.
    if (!rst_n) begin
      ram_we   = 1'b0;
      ram_addr = '0;
    end
  end

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      state       <= S_IDLE;
      idx         <= '0;
      hit         <= 1'b0;
      new_live    <= 1'b0;
      hit_idx     <= '0;
      cap_word    <= '0;
      op_q        <= '0;
      ref_q       <= '0;
      new_ref_q   <= '0;
      side_q      <= '0;
      shares_q    <= '0;
      price_q     <= '0;
      printable_q <= 1'b0;
      addr2_q     <= '0;
      data2_q     <= '0;
      slot_valid  <= '0;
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
      case (state)
        S_IDLE: begin
          if (cmd_valid && cmd_ready) begin
            state       <= S_WALK;
            idx         <= '0;
            hit         <= 1'b0;
            new_live    <= 1'b0;
            hit_idx     <= '0;
            cap_word    <= '0;
            op_q        <= cmd_op;
            ref_q       <= cmd_ref;
            new_ref_q   <= cmd_new_ref;
            side_q      <= cmd_side;
            shares_q    <= cmd_shares;
            price_q     <= cmd_price;
            printable_q <= cmd_printable;
          end
        end

        S_WALK: begin
          // One slot: both compares use the word captured on the previous edge.
          if (slot_valid[idx] && (word_ref(scan_word) == ref_q)) begin
            if (!hit) begin
              hit      <= 1'b1;
              hit_idx  <= idx;
              cap_word <= scan_word;
            end
          end
          if (slot_valid[idx] && (word_ref(scan_word) == new_ref_q))
            new_live <= 1'b1;
          if (idx == IDX_W'(ORDER_CAP - 1))
            state <= S_COMMIT;
          else
            idx <= idx + IDX_W'(1);
        end

        S_COMMIT: begin
          rsp_valid         <= c_rsp_valid;
          rsp_status        <= c_rsp_status;
          rsp_display_valid <= c_rsp_display_valid;
          rsp_display_price <= c_rsp_display_price;
          rsp_remaining     <= c_rsp_remaining;
          rsp_removed       <= c_rsp_removed;
          rsp_exec_valid    <= c_rsp_exec_valid;
          rsp_exec_price    <= c_rsp_exec_price;
          rsp_printable     <= c_rsp_printable;
          overflow_sticky   <= c_sticky;
          if (c_level_we) begin
            bid_shares <= c_bid;
            ask_shares <= c_ask;
          end
          if (c_bitmap_we)
            slot_valid <= c_valid;
          addr2_q <= c_addr2;
          data2_q <= c_data2;
          if (c_write2)
            state <= S_WRITE2;
          else
            state <= S_IDLE;
        end

        S_WRITE2: begin
          if (c_bitmap_we)
            slot_valid <= c_valid;
          state <= S_IDLE;
        end

        default: begin
          state <= S_IDLE;
        end
      endcase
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
