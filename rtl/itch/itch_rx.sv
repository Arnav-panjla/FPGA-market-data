`timescale 1ns/1ps
`default_nettype none

// One TotalView-ITCH 5.0 message decoder.
//
// The input is one ITCH payload, not a MoldUDP64 datagram. Byte 0 is the
// message type. Lengths are the type lengths in engineering/PROTOCOL_REFERENCE.md:
//   A 36, F 40, E 31, C 36, X 23, D 19, U 35.
// Integers are big-endian. A beat is accepted only when in_valid && in_ready.
// Byte 0 of a beat is in_data[7:0] and in_keep[0], the same lane order as
// eth_ipv4_udp_rx. A non-last beat must keep every lane (in_keep == 8'hFF).
// A last beat must use a low-lane prefix: 8'h01, 03, 07, 0F, 1F, 3F, 7F, or FF.
// in_last ends the message.
//
// The packed event is out_valid together with:
//   out_type            ASCII A, F, E, C, X, D, or U
//   out_side            ASCII B or S for A and F; otherwise 0
//   out_shares          add / executed / canceled / new shares; 0 for D
//   out_price           A and F price at byte 32, C execution price at byte 32,
//                       U price at byte 31; otherwise 0
//   out_reference       order reference at byte 11; original reference for U
//   out_new_reference   U new reference at byte 19; otherwise 0
//   out_printable       1 for C printable Y, 0 for C printable N; otherwise 0
// Stock, attribution, match number, locate, tracking, and timestamp are not
// ports. Price 2_000_000_000 is valid. Zero shares are valid. A and F require
// side B or S. C requires printable Y or N. A, F, C, and U reject a price
// above 2_000_000_000.
//
// A short message, an overlong message, an unknown type, a bad side, a bad
// printable flag, a price above the maximum, or an illegal in_keep produces
// no event: out_valid stays low and every event field reads as 0.
//
// in_last is taken on a rising edge while in_ready is high. The next rising
// edge checks the message. A kept event has out_valid high after that check
// edge. out_valid and the event fields stay constant while out_ready is low.
// in_ready is low on the check cycle and while the event is held. The event
// is retired on a later rising edge with out_valid && out_ready. This schedule
// is not a measured latency.
//
// One clock. Synchronous active-low rst_n. While rst_n is low, in_ready and
// out_valid are low and the event fields read as 0.

module itch_rx (
  input  logic        clk,
  input  logic        rst_n,

  input  logic [63:0] in_data,
  input  logic [7:0]  in_keep,
  input  logic        in_valid,
  output logic        in_ready,
  input  logic        in_last,

  output logic        out_valid,
  input  logic        out_ready,
  output logic [7:0]  out_type,
  output logic [7:0]  out_side,
  output logic [31:0] out_shares,
  output logic [31:0] out_price,
  output logic [63:0] out_reference,
  output logic [63:0] out_new_reference,
  output logic        out_printable
);

  localparam int CAP = 40;
  localparam logic [31:0] PRICE_MAX = 32'd2000000000;
  localparam logic [7:0] SIDE_B = 8'h42;
  localparam logic [7:0] SIDE_S = 8'h53;
  localparam logic [7:0] PRINT_Y = 8'h59;
  localparam logic [7:0] PRINT_N = 8'h4E;
  localparam logic [1:0] ST_RX = 2'd0;
  localparam logic [1:0] ST_DECIDE = 2'd1;
  localparam logic [1:0] ST_OUT = 2'd2;

  logic [7:0] mem [0:CAP-1];
  logic [1:0] state;
  logic [6:0] nbytes;
  logic       bad;

  logic [7:0]  ev_type;
  logic [7:0]  ev_side;
  logic [31:0] ev_shares;
  logic [31:0] ev_price;
  logic [63:0] ev_reference;
  logic [63:0] ev_new_reference;
  logic        ev_printable;

  assign in_ready = rst_n && (state == ST_RX);
  assign out_valid = rst_n && (state == ST_OUT);
  assign out_type = out_valid ? ev_type : 8'd0;
  assign out_side = out_valid ? ev_side : 8'd0;
  assign out_shares = out_valid ? ev_shares : 32'd0;
  assign out_price = out_valid ? ev_price : 32'd0;
  assign out_reference = out_valid ? ev_reference : 64'd0;
  assign out_new_reference = out_valid ? ev_new_reference : 64'd0;
  assign out_printable = out_valid && ev_printable;

  function automatic logic keep_legal(input logic [7:0] keep, input logic last);
    begin
      if (!last) begin
        keep_legal = (keep == 8'hFF);
      end else begin
        case (keep)
          8'h01, 8'h03, 8'h07, 8'h0F,
          8'h1F, 8'h3F, 8'h7F, 8'hFF: keep_legal = 1'b1;
          default:                    keep_legal = 1'b0;
        endcase
      end
    end
  endfunction

  function automatic logic [3:0] keep_nbytes(input logic [7:0] keep);
    begin
      case (keep)
        8'h01:   keep_nbytes = 4'd1;
        8'h03:   keep_nbytes = 4'd2;
        8'h07:   keep_nbytes = 4'd3;
        8'h0F:   keep_nbytes = 4'd4;
        8'h1F:   keep_nbytes = 4'd5;
        8'h3F:   keep_nbytes = 4'd6;
        8'h7F:   keep_nbytes = 4'd7;
        8'hFF:   keep_nbytes = 4'd8;
        default: keep_nbytes = 4'd0;
      endcase
    end
  endfunction

  // Documented payload length. Zero means the type is not A/F/E/C/X/D/U.
  function automatic logic [6:0] msg_len(input logic [7:0] kind);
    begin
      case (kind)
        8'h41:   msg_len = 7'd36; // A
        8'h46:   msg_len = 7'd40; // F
        8'h45:   msg_len = 7'd31; // E
        8'h43:   msg_len = 7'd36; // C
        8'h58:   msg_len = 7'd23; // X
        8'h44:   msg_len = 7'd19; // D
        8'h55:   msg_len = 7'd35; // U
        default: msg_len = 7'd0;
      endcase
    end
  endfunction

  always_ff @(posedge clk) begin
    integer      base;
    logic        legal;
    logic [3:0]  nadd;
    logic [7:0]  room;
    logic        take;
    logic [6:0]  need;
    logic [7:0]  t_type;
    logic [7:0]  t_side;
    logic [31:0] t_shares;
    logic [31:0] t_price;
    logic [63:0] t_ref;
    logic [63:0] t_new;
    logic        t_print;
    if (!rst_n) begin
      state            <= ST_RX;
      nbytes           <= 7'd0;
      bad              <= 1'b0;
      ev_type          <= 8'd0;
      ev_side          <= 8'd0;
      ev_shares        <= 32'd0;
      ev_price         <= 32'd0;
      ev_reference     <= 64'd0;
      ev_new_reference <= 64'd0;
      ev_printable     <= 1'b0;
    end else begin
      case (state)
        ST_RX: begin
          if (in_valid && in_ready) begin
            legal = keep_legal(in_keep, in_last);
            if (legal)
              nadd = keep_nbytes(in_keep);
            else
              nadd = 4'd0;
            room = {1'b0, nbytes} + {4'd0, nadd};
            if (!legal || (room > 8'(CAP))) begin
              bad <= 1'b1;
            end else begin
              // Lane writes are explicit. A loop NBA can sample the final
              // index in some simulators and store every byte in one slot.
              base = integer'(nbytes);
              if (in_keep[0]) mem[base + 0] <= in_data[7:0];
              if (in_keep[1]) mem[base + 1] <= in_data[15:8];
              if (in_keep[2]) mem[base + 2] <= in_data[23:16];
              if (in_keep[3]) mem[base + 3] <= in_data[31:24];
              if (in_keep[4]) mem[base + 4] <= in_data[39:32];
              if (in_keep[5]) mem[base + 5] <= in_data[47:40];
              if (in_keep[6]) mem[base + 6] <= in_data[55:48];
              if (in_keep[7]) mem[base + 7] <= in_data[63:56];
              nbytes <= room[6:0];
            end
            if (in_last)
              state <= ST_DECIDE;
          end
        end

        ST_DECIDE: begin
          take     = 1'b0;
          t_type   = 8'd0;
          t_side   = 8'd0;
          t_shares = 32'd0;
          t_price  = 32'd0;
          t_ref    = 64'd0;
          t_new    = 64'd0;
          t_print  = 1'b0;
          need     = msg_len(mem[0]);
          if (!bad && (nbytes != 7'd0) && (need != 7'd0) && (nbytes == need)) begin
            t_type = mem[0];
            t_ref  = {mem[11], mem[12], mem[13], mem[14],
                      mem[15], mem[16], mem[17], mem[18]};
            case (mem[0])
              8'h41, 8'h46: begin
                t_side   = mem[19];
                t_shares = {mem[20], mem[21], mem[22], mem[23]};
                t_price  = {mem[32], mem[33], mem[34], mem[35]};
                if (((t_side == SIDE_B) || (t_side == SIDE_S)) &&
                    (t_price <= PRICE_MAX))
                  take = 1'b1;
              end
              8'h45, 8'h58: begin
                t_shares = {mem[19], mem[20], mem[21], mem[22]};
                take = 1'b1;
              end
              8'h43: begin
                t_shares = {mem[19], mem[20], mem[21], mem[22]};
                t_price  = {mem[32], mem[33], mem[34], mem[35]};
                if (((mem[31] == PRINT_Y) || (mem[31] == PRINT_N)) &&
                    (t_price <= PRICE_MAX)) begin
                  t_print = (mem[31] == PRINT_Y);
                  take = 1'b1;
                end
              end
              8'h44: begin
                take = 1'b1;
              end
              8'h55: begin
                t_new    = {mem[19], mem[20], mem[21], mem[22],
                            mem[23], mem[24], mem[25], mem[26]};
                t_shares = {mem[27], mem[28], mem[29], mem[30]};
                t_price  = {mem[31], mem[32], mem[33], mem[34]};
                if (t_price <= PRICE_MAX)
                  take = 1'b1;
              end
              default: begin
                take = 1'b0;
              end
            endcase
          end
          nbytes <= 7'd0;
          bad    <= 1'b0;
          if (take) begin
            ev_type          <= t_type;
            ev_side          <= t_side;
            ev_shares        <= t_shares;
            ev_price         <= t_price;
            ev_reference     <= t_ref;
            ev_new_reference <= t_new;
            ev_printable     <= t_print;
            state            <= ST_OUT;
          end else begin
            state <= ST_RX;
          end
        end

        ST_OUT: begin
          if (out_ready)
            state <= ST_RX;
        end

        default: begin
          state  <= ST_RX;
          nbytes <= 7'd0;
          bad    <= 1'b0;
        end
      endcase
    end
  end

endmodule

`default_nettype wire
