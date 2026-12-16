`timescale 1ns/1ps
`default_nettype none

// MoldUDP64 V1.00 downstream parser. One UDP payload datagram in, MoldUDP
// message-data bytes out. Layout matches reference/moldudp64.hpp and
// engineering/PROTOCOL_REFERENCE.md (20-byte big-endian header, then
// 2-byte big-endian lengths). Byte 0 is tdata[7:0] and tkeep[0], same as
// eth_ipv4_udp_rx.
//
// The datagram is stored through s_tlast and checked before any result is
// published. A short header (under 20 bytes), a truncated block, or a
// trailing byte publishes nothing. Heartbeat (count 0) and end of session
// (count 65535) publish metadata only, and only when the payload is exactly
// 20 bytes. Count 65535 is not a block count.
//
// A framing-OK data datagram publishes one beat group per message block,
// including a payload itch::decode_message would reject and including a
// zero-length block. This is the C++ `blocks` vector on ParseStatus::Ok.
// ITCH semantic accept/reject is not applied here. m_tlast is the last beat
// of that block. A zero-length block is one beat with tkeep 0 and tlast 1.
// msg_sequence is first_sequence + block index, wrapping at 2^64.
//
// session[7:0] is header byte 0. first_sequence and message_count are
// numeric. meta_valid qualifies them, including heartbeat and end of session.
// On a data datagram the first message beat is valid in the same cycle as
// meta_valid. m_tready retires one message beat, or retires a heartbeat or
// end-of-session result. While meta_valid is high and m_tready is low, the
// metadata and the current beat hold. s_tready is high only while a datagram
// is being accepted.
//
// Non-final beats require tkeep 8'hFF. The final beat's tkeep is one of
// 8'h01, 03, 07, 0F, 1F, 3F, 7F, FF. Any other tkeep, or a datagram longer
// than MAX_DATAGRAM_BYTES, is consumed through s_tlast and publishes nothing.
// Cross-datagram session and sequence state are out of scope.

module moldudp64_rx #(
  parameter int MAX_DATAGRAM_BYTES = 4096
) (
  input  logic         clk,
  input  logic         rst_n,

  input  logic [63:0]  s_tdata,
  input  logic [7:0]   s_tkeep,
  input  logic         s_tvalid,
  output logic         s_tready,
  input  logic         s_tlast,

  output logic [63:0]  m_tdata,
  output logic [7:0]   m_tkeep,
  output logic         m_tvalid,
  input  logic         m_tready,
  output logic         m_tlast,

  output logic [79:0]  session,
  output logic [63:0]  first_sequence,
  output logic [15:0]  message_count,
  output logic [63:0]  msg_sequence,
  output logic         heartbeat,
  output logic         end_of_session,
  output logic         meta_valid
);

  localparam int HDR_BYTES = 20;
  localparam logic [15:0] HEARTBEAT_COUNT = 16'h0000;
  localparam logic [15:0] EOS_COUNT       = 16'hFFFF;
  localparam logic [1:0]  ST_RX   = 2'd0;
  localparam logic [1:0]  ST_HDR  = 2'd1;
  localparam logic [1:0]  ST_SCAN = 2'd2;
  localparam logic [1:0]  ST_EMIT = 2'd3;

  if ((MAX_DATAGRAM_BYTES < HDR_BYTES) || (MAX_DATAGRAM_BYTES > 65536))
    $error("moldudp64_rx: MAX_DATAGRAM_BYTES must be in 20..65536");

  logic [7:0]  mem [0:MAX_DATAGRAM_BYTES-1];
  logic [1:0]  state;
  logic [31:0] nbytes;
  logic        bad;
  logic [31:0] cursor;
  logic [15:0] seen;
  logic [79:0] session_q;
  logic [63:0] first_sequence_q;
  logic [15:0] message_count_q;
  logic        heartbeat_q;
  logic        eos_q;
  logic [31:0] emit_cursor;
  logic [15:0] emit_pos;
  logic [15:0] emit_index;

  logic [63:0] pack_data;
  logic [7:0]  pack_keep;
  logic        pack_last;

  assign s_tready       = rst_n && (state == ST_RX);
  assign meta_valid     = rst_n && (state == ST_EMIT);
  assign session        = meta_valid ? session_q : 80'd0;
  assign first_sequence = meta_valid ? first_sequence_q : 64'd0;
  assign message_count  = meta_valid ? message_count_q : 16'd0;
  assign heartbeat      = meta_valid && heartbeat_q;
  assign end_of_session = meta_valid && eos_q;
  assign m_tvalid       = meta_valid && !heartbeat_q && !eos_q;
  assign m_tdata        = m_tvalid ? pack_data : 64'd0;
  assign m_tkeep        = m_tvalid ? pack_keep : 8'd0;
  assign m_tlast        = m_tvalid && pack_last;
  assign msg_sequence   = m_tvalid ? (first_sequence_q + {48'd0, emit_index}) : 64'd0;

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

  function automatic logic [15:0] block_len(input logic [31:0] off);
    begin
      if ((off + 32'd1) < 32'(MAX_DATAGRAM_BYTES))
        block_len = {mem[off], mem[off + 32'd1]};
      else
        block_len = 16'd0;
    end
  endfunction

  // Text macros, not tasks: each call site is a nonblocking assignment in
  // the clocked process. An automatic task would also schedule those
  // assignments, and some simulators drop them when the task returns.
  `define LOAD_HEADER \
    session_q        <= {mem[9], mem[8], mem[7], mem[6], mem[5], \
                         mem[4], mem[3], mem[2], mem[1], mem[0]}; \
    first_sequence_q <= {mem[10], mem[11], mem[12], mem[13], \
                         mem[14], mem[15], mem[16], mem[17]}; \
    message_count_q  <= {mem[18], mem[19]};

  `define RETIRE_TO_RX \
    state            <= ST_RX; \
    nbytes           <= 32'd0; \
    bad              <= 1'b0; \
    cursor           <= 32'd0; \
    seen             <= 16'd0; \
    session_q        <= 80'd0; \
    first_sequence_q <= 64'd0; \
    message_count_q  <= 16'd0; \
    heartbeat_q      <= 1'b0; \
    eos_q            <= 1'b0; \
    emit_cursor      <= 32'd0; \
    emit_pos         <= 16'd0; \
    emit_index       <= 16'd0;

  `define ARM_EMIT \
    emit_cursor <= 32'd20; \
    emit_pos    <= 16'd0; \
    emit_index  <= 16'd0; \
    state       <= ST_EMIT;

  always_comb begin
    logic [15:0] elen;
    logic [15:0] remain;
    logic [15:0] nbeat;
    logic [31:0] base;
    pack_data = 64'd0;
    pack_keep = 8'd0;
    pack_last = 1'b0;
    elen      = 16'd0;
    remain    = 16'd0;
    nbeat     = 16'd0;
    base      = 32'd0;
    if ((state == ST_EMIT) && !heartbeat_q && !eos_q) begin
      elen = block_len(emit_cursor);
      if (emit_pos >= elen)
        remain = 16'd0;
      else
        remain = elen - emit_pos;
      pack_last = (remain <= 16'd8);
      if (pack_last)
        nbeat = remain;
      else
        nbeat = 16'd8;
      base = emit_cursor + 32'd2 + {16'd0, emit_pos};
      // Lane writes are explicit so a partial beat cannot repeat one byte.
      if ((nbeat > 16'd0) && ((base + 32'd0) < nbytes) &&
          ((base + 32'd0) < 32'(MAX_DATAGRAM_BYTES))) begin
        pack_data[7:0] = mem[base + 32'd0];
        pack_keep[0]   = 1'b1;
      end
      if ((nbeat > 16'd1) && ((base + 32'd1) < nbytes) &&
          ((base + 32'd1) < 32'(MAX_DATAGRAM_BYTES))) begin
        pack_data[15:8] = mem[base + 32'd1];
        pack_keep[1]    = 1'b1;
      end
      if ((nbeat > 16'd2) && ((base + 32'd2) < nbytes) &&
          ((base + 32'd2) < 32'(MAX_DATAGRAM_BYTES))) begin
        pack_data[23:16] = mem[base + 32'd2];
        pack_keep[2]     = 1'b1;
      end
      if ((nbeat > 16'd3) && ((base + 32'd3) < nbytes) &&
          ((base + 32'd3) < 32'(MAX_DATAGRAM_BYTES))) begin
        pack_data[31:24] = mem[base + 32'd3];
        pack_keep[3]     = 1'b1;
      end
      if ((nbeat > 16'd4) && ((base + 32'd4) < nbytes) &&
          ((base + 32'd4) < 32'(MAX_DATAGRAM_BYTES))) begin
        pack_data[39:32] = mem[base + 32'd4];
        pack_keep[4]     = 1'b1;
      end
      if ((nbeat > 16'd5) && ((base + 32'd5) < nbytes) &&
          ((base + 32'd5) < 32'(MAX_DATAGRAM_BYTES))) begin
        pack_data[47:40] = mem[base + 32'd5];
        pack_keep[5]     = 1'b1;
      end
      if ((nbeat > 16'd6) && ((base + 32'd6) < nbytes) &&
          ((base + 32'd6) < 32'(MAX_DATAGRAM_BYTES))) begin
        pack_data[55:48] = mem[base + 32'd6];
        pack_keep[6]     = 1'b1;
      end
      if ((nbeat > 16'd7) && ((base + 32'd7) < nbytes) &&
          ((base + 32'd7) < 32'(MAX_DATAGRAM_BYTES))) begin
        pack_data[63:56] = mem[base + 32'd7];
        pack_keep[7]     = 1'b1;
      end
    end
  end

  always_ff @(posedge clk) begin
    integer      nadd;
    integer      base_i;
    logic        legal;
    logic [15:0] cnt;
    logic [31:0] left;
    logic [15:0] blen;
    logic [31:0] step;
    logic [15:0] elen;
    logic [15:0] remain;
    if (!rst_n) begin
      `RETIRE_TO_RX
    end else begin
      case (state)
        ST_RX: begin
          if (s_tvalid && s_tready) begin
            legal = keep_legal(s_tkeep, s_tlast);
            if (legal)
              nadd = integer'(keep_nbytes(s_tkeep));
            else
              nadd = 0;
            if (!legal || ((nbytes + 32'(nadd)) > 32'(MAX_DATAGRAM_BYTES))) begin
              bad <= 1'b1;
            end else begin
              // Lane writes are explicit. A loop NBA can sample the final
              // index in some simulators and store every byte in one slot.
              base_i = integer'(nbytes);
              if (s_tkeep[0]) mem[base_i + 0] <= s_tdata[7:0];
              if (s_tkeep[1]) mem[base_i + 1] <= s_tdata[15:8];
              if (s_tkeep[2]) mem[base_i + 2] <= s_tdata[23:16];
              if (s_tkeep[3]) mem[base_i + 3] <= s_tdata[31:24];
              if (s_tkeep[4]) mem[base_i + 4] <= s_tdata[39:32];
              if (s_tkeep[5]) mem[base_i + 5] <= s_tdata[47:40];
              if (s_tkeep[6]) mem[base_i + 6] <= s_tdata[55:48];
              if (s_tkeep[7]) mem[base_i + 7] <= s_tdata[63:56];
              nbytes <= nbytes + 32'(nadd);
            end
            if (s_tlast)
              state <= ST_HDR;
          end
        end

        ST_HDR: begin
          if (bad || (nbytes < 32'(HDR_BYTES))) begin
            `RETIRE_TO_RX
          end else begin
            cnt = {mem[18], mem[19]};
            if (((cnt == EOS_COUNT) || (cnt == HEARTBEAT_COUNT)) &&
                (nbytes != 32'(HDR_BYTES))) begin
              `RETIRE_TO_RX
            end else if (cnt == EOS_COUNT) begin
              `LOAD_HEADER
              heartbeat_q <= 1'b0;
              eos_q       <= 1'b1;
              `ARM_EMIT
            end else if (cnt == HEARTBEAT_COUNT) begin
              `LOAD_HEADER
              heartbeat_q <= 1'b1;
              eos_q       <= 1'b0;
              `ARM_EMIT
            end else begin
              `LOAD_HEADER
              heartbeat_q <= 1'b0;
              eos_q       <= 1'b0;
              cursor      <= 32'(HDR_BYTES);
              seen        <= 16'd0;
              state       <= ST_SCAN;
            end
          end
        end

        ST_SCAN: begin
          if (cursor >= nbytes) begin
            `RETIRE_TO_RX
          end else begin
            left = nbytes - cursor;
            if ((left < 32'd2) || ((cursor + 32'd1) >= 32'(MAX_DATAGRAM_BYTES))) begin
              `RETIRE_TO_RX
            end else begin
              blen = block_len(cursor);
              if ((left - 32'd2) < {16'd0, blen}) begin
                `RETIRE_TO_RX
              end else begin
                step = cursor + 32'd2 + {16'd0, blen};
                if ((seen + 16'd1) == message_count_q) begin
                  if (step == nbytes) begin
                    `ARM_EMIT
                  end else begin
                    `RETIRE_TO_RX
                  end
                end else begin
                  cursor <= step;
                  seen   <= seen + 16'd1;
                end
              end
            end
          end
        end

        ST_EMIT: begin
          if (m_tready) begin
            if (heartbeat_q || eos_q) begin
              `RETIRE_TO_RX
            end else begin
              elen = block_len(emit_cursor);
              if (emit_pos >= elen)
                remain = 16'd0;
              else
                remain = elen - emit_pos;
              if (remain <= 16'd8) begin
                if ((emit_index + 16'd1) == message_count_q) begin
                  `RETIRE_TO_RX
                end else begin
                  emit_cursor <= emit_cursor + 32'd2 + {16'd0, elen};
                  emit_pos    <= 16'd0;
                  emit_index  <= emit_index + 16'd1;
                end
              end else begin
                emit_pos <= emit_pos + 16'd8;
              end
            end
          end
        end

        default: begin
          `RETIRE_TO_RX
        end
      endcase
    end
  end

`undef LOAD_HEADER
`undef RETIRE_TO_RX
`undef ARM_EMIT

endmodule

`default_nettype wire
