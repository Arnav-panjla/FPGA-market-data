`timescale 1ns/1ps
`default_nettype none

// MoldUDP64 sequence tracker. One metadata beat in, book-validity flags out.
// Counts 0 and 65535 follow engineering/PROTOCOL_REFERENCE.md: they carry the
// next expected sequence and are not message counts. Any other count is the
// number of messages in the datagram. This module does not request, replay,
// or reconstruct missing messages.
//
// One clock. Synchronous active-low rst_n. After reset, stale is 1 and gap,
// duplicate, and session_change are 0: the book is not current. meta_valid is
// accepted on the rising clock where it is 1 and was 0 on the previous rising
// clock. Hold it high for one datagram; drop it for at least one rising clock
// before the next. Session, first_sequence, and message_count are sampled on
// that accepting edge.
//
// The first accepted metadata arms the session and the expected sequence and
// is not a gap, a duplicate, or a session change. It clears stale. A data
// datagram arms expected to first_sequence + message_count, wrapping at 2^64.
// A heartbeat or end-of-session arms expected to first_sequence.
//
// On a later beat with the same session:
//   first_sequence == expected:
//     in order. A data count advances expected by that count. A heartbeat or
//     end-of-session stores first_sequence and does not add a message count.
//     gap, stale, duplicate, and session_change clear on this edge, which is
//     after that expected-sequence update.
//   first_sequence > expected:
//     set gap and stale. A data datagram leaves expected where it is. A
//     heartbeat or end-of-session stores first_sequence and still leaves the
//     gap flagged. duplicate clears. session_change is unchanged.
//   first_sequence < expected:
//     set duplicate and leave expected, gap, stale, and session_change
//     unchanged.
// Comparison is unsigned and exact. There is no reorder window.
//
// A different session adopts the new session and arms expected with the same
// first-metadata rule. That beat is not a gap or a duplicate against the old
// session. It sets session_change and stale. Those two stay set until a later
// same-session datagram has first_sequence equal to the armed expected.
// stale means the book must not be advertised as current.

module seq_track (
  input  logic        clk,
  input  logic        rst_n,

  input  logic        meta_valid,
  input  logic [79:0] session,
  input  logic [63:0] first_sequence,
  input  logic [15:0] message_count,

  output logic        stale,
  output logic        gap,
  output logic        duplicate,
  output logic        session_change
);

  localparam logic [15:0] HEARTBEAT_COUNT = 16'h0000;
  localparam logic [15:0] EOS_COUNT       = 16'hFFFF;

  logic        armed;
  logic        meta_q;
  logic [79:0] session_q;
  logic [63:0] expected;

  function automatic logic cursor_count(input logic [15:0] count);
    cursor_count = (count == HEARTBEAT_COUNT) || (count == EOS_COUNT);
  endfunction

  function automatic logic [63:0] next_expected(
    input logic [63:0] first,
    input logic [15:0] count
  );
    if ((count == HEARTBEAT_COUNT) || (count == EOS_COUNT))
      next_expected = first;
    else
      next_expected = first + {48'd0, count};
  endfunction

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      armed          <= 1'b0;
      meta_q         <= 1'b0;
      session_q      <= 80'd0;
      expected       <= 64'd0;
      stale          <= 1'b1;
      gap            <= 1'b0;
      duplicate      <= 1'b0;
      session_change <= 1'b0;
    end else begin
      meta_q <= meta_valid;
      if (meta_valid && !meta_q) begin
        if (!armed) begin
          armed          <= 1'b1;
          session_q      <= session;
          expected       <= next_expected(first_sequence, message_count);
          stale          <= 1'b0;
          gap            <= 1'b0;
          duplicate      <= 1'b0;
          session_change <= 1'b0;
        end else if (session != session_q) begin
          session_q      <= session;
          expected       <= next_expected(first_sequence, message_count);
          session_change <= 1'b1;
          stale          <= 1'b1;
          gap            <= 1'b0;
          duplicate      <= 1'b0;
        end else if (first_sequence == expected) begin
          expected       <= next_expected(first_sequence, message_count);
          stale          <= 1'b0;
          gap            <= 1'b0;
          duplicate      <= 1'b0;
          session_change <= 1'b0;
        end else if (first_sequence > expected) begin
          gap       <= 1'b1;
          stale     <= 1'b1;
          duplicate <= 1'b0;
          if (cursor_count(message_count))
            expected <= first_sequence;
        end else begin
          duplicate <= 1'b1;
        end
      end
    end
  end

endmodule

`default_nettype wire
