`timescale 1ns/1ps
`default_nettype none

// Experimental integration: identical to md_book except for book_param_scatter.
// Ethernet frame to one order-book command, qualified by MoldUDP64 sequence.
//
// Instantiates md_rx_pipe, the verified seq_track, and book_param with
// ORDER_CAP=16 and WINDOW=16. seq_track is not modified.
//
// s_* is the MAC stream from md_rx_pipe. Byte 0 is s_tdata[7:0] and
// s_tkeep[0]. Preamble, SFD, and FCS are not present. s_tuser is the
// frame-error bit. One clock. Synchronous active-low rst_n.
//
// Sequence state updates once, on the rising clock where the pipe's
// meta_valid is high and was low. moldudp64_rx raises meta_valid only
// after the UDP payload is structurally valid, holds it for that one
// datagram (including a stalled beat), and drops it before the next.
// A malformed frame or datagram publishes no meta_valid and no ITCH
// event, so it does not move the tracker and does not pulse the book.
// Heartbeat and end of session are metadata only. A data count advances
// the expected sequence by that count. A data gap does not. This module
// does not request or reconstruct missing messages.
//
// Book commands follow the tracker result for that datagram. An event is
// applied only when stale, gap, duplicate, and session_change are all
// low, which is the first accepted datagram and any later same-session
// datagram whose first sequence equals the expected sequence. A gap, a
// duplicate or out-of-order datagram, and the session-change datagram
// itself are consumed and do not pulse the book. Stale clears on reset
// and when seq_track accepts that exact expected sequence. It does not
// clear on a later larger sequence. book_current is !stale. A session
// change does not wipe stored orders.
//
// The apply decision is taken on the first cycle the pipe presents the
// event and is held while that event is held. itch_rx raises out_valid
// after seq_track has accepted the datagram, and the next datagram
// cannot be validated before that rise. A later datagram therefore
// cannot change the decision for an event already on offer.
//
// One ITCH event is offered per cycle. A mapped type is one book command
// on that same cycle when the datagram is applied:
//   A, F  add                  cmd_op 0
//   E     execute              cmd_op 1
//   C     execute-with-price   cmd_op 2
//   X     cancel               cmd_op 3
//   D     delete               cmd_op 4
//   U     replace              cmd_op 5
// Any other type, and any mapped type from a suppressed datagram, is
// consumed and does not pulse the book. An applied event is held while
// book_param cmd_ready is low.
//
// best_bid_* and best_ask_* are the book outputs. rsp_valid, rsp_status,
// and overflow_sticky are the book command result. stale, gap, duplicate,
// and session_change are the seq_track outputs. This schedule is not a
// measured latency.

module md_book_scatter #(
  parameter int MAX_FRAME_BYTES = 4096
) (
  input  logic        clk,
  input  logic        rst_n,

  input  logic [63:0] s_tdata,
  input  logic [7:0]  s_tkeep,
  input  logic        s_tvalid,
  output logic        s_tready,
  input  logic        s_tlast,
  input  logic        s_tuser,

  output logic        best_bid_valid,
  output logic [31:0] best_bid_price,
  output logic [63:0] best_bid_shares,
  output logic        best_ask_valid,
  output logic [31:0] best_ask_price,
  output logic [63:0] best_ask_shares,

  output logic        rsp_valid,
  output logic [3:0]  rsp_status,
  output logic        overflow_sticky,

  output logic        book_current,
  output logic        stale,
  output logic        gap,
  output logic        duplicate,
  output logic        session_change
);

  localparam logic [7:0] TYPE_A = 8'h41;
  localparam logic [7:0] TYPE_F = 8'h46;
  localparam logic [7:0] TYPE_E = 8'h45;
  localparam logic [7:0] TYPE_C = 8'h43;
  localparam logic [7:0] TYPE_X = 8'h58;
  localparam logic [7:0] TYPE_D = 8'h44;
  localparam logic [7:0] TYPE_U = 8'h55;

  logic        ev_valid;
  logic        ev_ready;
  logic [7:0]  ev_type;
  logic [7:0]  ev_side;
  logic [31:0] ev_shares;
  logic [31:0] ev_price;
  logic [63:0] ev_reference;
  logic [63:0] ev_new_reference;
  logic        ev_printable;

  logic        mapped;
  logic [2:0]  cmd_op;
  logic        cmd_valid;
  logic        cmd_ready;

  logic [79:0] meta_session;
  logic [63:0] meta_first_sequence;
  logic [15:0] meta_message_count;
  logic        meta_valid;

  logic        event_seen;
  logic        event_apply;
  logic        track_apply;
  logic        apply_event;

  always_comb begin
    case (ev_type)
      TYPE_A, TYPE_F: begin
        mapped = 1'b1;
        cmd_op = 3'd0;
      end
      TYPE_E: begin
        mapped = 1'b1;
        cmd_op = 3'd1;
      end
      TYPE_C: begin
        mapped = 1'b1;
        cmd_op = 3'd2;
      end
      TYPE_X: begin
        mapped = 1'b1;
        cmd_op = 3'd3;
      end
      TYPE_D: begin
        mapped = 1'b1;
        cmd_op = 3'd4;
      end
      TYPE_U: begin
        mapped = 1'b1;
        cmd_op = 3'd5;
      end
      default: begin
        mapped = 1'b0;
        cmd_op = 3'd0;
      end
    endcase
  end

  // Current tracker result. Low during reset because stale is high.
  assign track_apply = ~stale & ~gap & ~duplicate & ~session_change;
  // First cycle of the event uses the tracker. Later cycles use the
  // value captured then, including while the book holds the event.
  assign apply_event = event_seen ? event_apply : track_apply;
  assign book_current = ~stale;

  // An applied mapped event pulses the book. Anything else is consumed.
  // Hold an applied event while the book cannot take a command.
  assign cmd_valid = ev_valid && mapped && apply_event;
  assign ev_ready  = !cmd_valid || cmd_ready;

  always_ff @(posedge clk) begin
    if (!rst_n || !ev_valid) begin
      event_seen  <= 1'b0;
      event_apply <= 1'b0;
    end else if (!event_seen) begin
      event_seen  <= 1'b1;
      event_apply <= track_apply;
    end
  end

  md_rx_pipe #(
    .MAX_FRAME_BYTES(MAX_FRAME_BYTES)
  ) u_pipe (
    .clk              (clk),
    .rst_n            (rst_n),
    .s_tdata          (s_tdata),
    .s_tkeep          (s_tkeep),
    .s_tvalid         (s_tvalid),
    .s_tready         (s_tready),
    .s_tlast          (s_tlast),
    .s_tuser          (s_tuser),
    .out_valid        (ev_valid),
    .out_ready        (ev_ready),
    .out_type         (ev_type),
    .out_side         (ev_side),
    .out_shares       (ev_shares),
    .out_price        (ev_price),
    .out_reference    (ev_reference),
    .out_new_reference(ev_new_reference),
    .out_printable    (ev_printable),
    .session          (meta_session),
    .first_sequence   (meta_first_sequence),
    .message_count    (meta_message_count),
    .meta_valid       (meta_valid)
  );

  seq_track u_seq (
    .clk           (clk),
    .rst_n         (rst_n),
    .meta_valid    (meta_valid),
    .session       (meta_session),
    .first_sequence(meta_first_sequence),
    .message_count (meta_message_count),
    .stale         (stale),
    .gap           (gap),
    .duplicate     (duplicate),
    .session_change(session_change)
  );

  book_param_scatter #(
    .ORDER_CAP(16),
    .WINDOW   (16)
  ) u_book (
    .clk              (clk),
    .rst_n            (rst_n),
    .cmd_valid        (cmd_valid),
    .cmd_ready        (cmd_ready),
    .cmd_op           (cmd_op),
    .cmd_ref          (ev_reference),
    .cmd_new_ref      (ev_new_reference),
    .cmd_side         (ev_side),
    .cmd_shares       (ev_shares),
    .cmd_price        (ev_price),
    .cmd_printable    (ev_printable),
    .rsp_valid        (rsp_valid),
    .rsp_status       (rsp_status),
    .overflow_sticky  (overflow_sticky),
    .best_bid_valid   (best_bid_valid),
    .best_bid_price   (best_bid_price),
    .best_bid_shares  (best_bid_shares),
    .best_ask_valid   (best_ask_valid),
    .best_ask_price   (best_ask_price),
    .best_ask_shares  (best_ask_shares)
  );

endmodule

`default_nettype wire
