`timescale 1ns/1ps
`default_nettype none

// Streaming Ethernet II / IPv4 / UDP receiver.
//
// Accept a frame only when every one of these holds:
//   - Ethernet II ethertype is 0x0800.
//   - IPv4 version is 4 and IHL is 5.
//   - Protocol is 17 (UDP).
//   - MF is clear and the fragment offset is 0.
//   - Lengths match the received bytes: the frame byte count equals
//     14 + IPv4 total length, and that total length equals 20 + UDP length.
//   - The IPv4 header checksum is correct.
// UDP checksum 0 means the checksum is not present and is not checked.
// A nonzero UDP checksum is checked, and a bad value rejects the packet.
//
// Reject VLAN ethertype 0x8100, IPv4 options (IHL other than 5), fragments
// (MF set or fragment offset nonzero), truncation, and tuser frame errors.
// A rejected packet is consumed through tlast and produces no payload byte.
// This module does not parse MoldUDP64 or ITCH. The output stream is the
// raw UDP payload.
//
// Byte 0 of beat 0 is the first octet and is tdata[7:0] (tkeep[0]).
// The stream starts at the destination MAC. Preamble, SFD, and FCS are not
// in the data. Extra trailing bytes, including Ethernet padding, do not
// match the length fields and are rejected. tuser is the frame-error bit;
// it rejects the frame if it is set on any accepted beat.
//
// One clock, synchronous active-low rst_n. tready may stall. While a payload
// beat is stalled (tvalid high and tready low), tvalid, tdata, tkeep, and
// tlast stay stable. Frames longer than MAX_FRAME_BYTES are rejected.

module eth_ipv4_udp_rx #(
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

  output logic [63:0] m_tdata,
  output logic [7:0]  m_tkeep,
  output logic        m_tvalid,
  input  logic        m_tready,
  output logic        m_tlast,
  output logic        m_tuser
);

  localparam int ETH_HLEN  = 14;
  localparam int IPV4_HLEN = 20;
  localparam int UDP_HLEN  = 8;
  localparam int HDR_LEN   = ETH_HLEN + IPV4_HLEN + UDP_HLEN;
  localparam logic [15:0] ET_IPV4   = 16'h0800;
  localparam logic [7:0]  PROTO_UDP = 8'd17;
  localparam logic [1:0]  ST_RX     = 2'd0;
  localparam logic [1:0]  ST_DECIDE = 2'd1;
  localparam logic [1:0]  ST_TX     = 2'd2;

  if ((MAX_FRAME_BYTES < HDR_LEN) || (MAX_FRAME_BYTES > 65535))
    $error("eth_ipv4_udp_rx: MAX_FRAME_BYTES must be in 42..65535");

  logic [7:0]  mem [0:MAX_FRAME_BYTES-1];
  logic [1:0]  state;
  logic [31:0] nbytes;
  logic        bad;
  logic        tuser_seen;
  logic [31:0] tx_off;
  logic [31:0] payload_len_q;

  logic [63:0] pack_data;
  logic [7:0]  pack_keep;
  logic        pack_last;
  logic [3:0]  tx_n;

  assign s_tready = rst_n && (state == ST_RX);
  assign m_tvalid = rst_n && (state == ST_TX);
  assign m_tdata  = m_tvalid ? pack_data : 64'd0;
  assign m_tkeep  = m_tvalid ? pack_keep : 8'd0;
  assign m_tlast  = m_tvalid && pack_last;
  assign m_tuser  = 1'b0;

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

  function automatic logic [15:0] fold_csum(input logic [31:0] sum_in);
    logic [31:0] s;
    begin
      s = sum_in;
      s = {16'd0, s[15:0]} + {16'd0, s[31:16]};
      s = {16'd0, s[15:0]} + {16'd0, s[31:16]};
      s = {16'd0, s[15:0]} + {16'd0, s[31:16]};
      fold_csum = s[15:0];
    end
  endfunction

  // 20-byte IPv4 header at frame offset 14. Valid when the one's-complement
  // sum of its ten big-endian words, including the checksum field, is 0xFFFF.
  function automatic logic ipv4_csum_good;
    integer    i;
    logic [31:0] sum;
    begin
      sum = 32'd0;
      for (i = 0; i < 10; i = i + 1)
        sum = sum + {16'd0, mem[ETH_HLEN + (2 * i)], mem[ETH_HLEN + (2 * i) + 1]};
      ipv4_csum_good = (fold_csum(sum) == 16'hFFFF);
    end
  endfunction

  // Nonzero UDP checksum over the IPv4 pseudo-header plus udp_len bytes
  // starting at the UDP header. An odd last byte is padded with 0x00 in
  // the low octet of the final word. Caller guarantees the bytes are in mem.
  function automatic logic udp_csum_good(input logic [15:0] udp_len);
    integer      i;
    integer      ulen;
    logic [31:0] sum;
    begin
      ulen = integer'(udp_len);
      if ((ulen < UDP_HLEN) || ((34 + ulen) > MAX_FRAME_BYTES)) begin
        udp_csum_good = 1'b0;
      end else begin
        sum = 32'd0;
        sum = sum + {16'd0, mem[26], mem[27]};
        sum = sum + {16'd0, mem[28], mem[29]};
        sum = sum + {16'd0, mem[30], mem[31]};
        sum = sum + {16'd0, mem[32], mem[33]};
        sum = sum + {16'd0, 8'h00, mem[23]};
        sum = sum + {16'd0, mem[38], mem[39]};
        i = 0;
        while (((i + 1) < ulen) && (i < MAX_FRAME_BYTES)) begin
          sum = sum + {16'd0, mem[34 + i], mem[34 + i + 1]};
          i = i + 2;
        end
        if ((ulen & 1) != 0)
          sum = sum + {16'd0, mem[34 + ulen - 1], 8'h00};
        udp_csum_good = (fold_csum(sum) == 16'hFFFF);
      end
    end
  endfunction

  always_comb begin
    integer      lane;
    logic [31:0] left;
    logic [31:0] remain;
    pack_data = 64'd0;
    pack_keep = 8'd0;
    pack_last = 1'b0;
    tx_n      = 4'd0;
    if ((state == ST_TX) && (payload_len_q > tx_off)) begin
      left = payload_len_q - tx_off;
      if (left > 32'd8)
        remain = 32'd8;
      else
        remain = left;
      case (remain)
        32'd1:   tx_n = 4'd1;
        32'd2:   tx_n = 4'd2;
        32'd3:   tx_n = 4'd3;
        32'd4:   tx_n = 4'd4;
        32'd5:   tx_n = 4'd5;
        32'd6:   tx_n = 4'd6;
        32'd7:   tx_n = 4'd7;
        default: tx_n = 4'd8;
      endcase
      for (lane = 0; lane < 8; lane = lane + 1) begin
        if (32'(lane) < remain) begin
          pack_data[(8 * lane) +: 8] = mem[HDR_LEN + tx_off + 32'(lane)];
          pack_keep[lane]            = 1'b1;
        end
      end
      pack_last = (remain == left);
    end
  end

  always_ff @(posedge clk) begin
    integer      nadd;
    integer      base;
    logic        legal;
    logic        dec_ok;
    logic [31:0] dec_len;
    logic [15:0] et;
    logic [15:0] ipl;
    logic [15:0] udpl;
    logic [15:0] udpc;
    logic        mf;
    logic [12:0] foff;
    logic        udp_ok;
    if (!rst_n) begin
      state         <= ST_RX;
      nbytes        <= 32'd0;
      bad           <= 1'b0;
      tuser_seen    <= 1'b0;
      tx_off        <= 32'd0;
      payload_len_q <= 32'd0;
    end else begin
      case (state)
        ST_RX: begin
          if (s_tvalid && s_tready) begin
            tuser_seen <= tuser_seen | s_tuser;
            legal = keep_legal(s_tkeep, s_tlast);
            if (legal)
              nadd = integer'(keep_nbytes(s_tkeep));
            else
              nadd = 0;
            if (!legal || ((nbytes + 32'(nadd)) > 32'(MAX_FRAME_BYTES))) begin
              bad <= 1'b1;
            end else begin
              // Lane writes are explicit. A loop NBA can sample the final
              // index in some simulators and store every byte in one slot.
              base = integer'(nbytes);
              if (s_tkeep[0]) mem[base + 0] <= s_tdata[7:0];
              if (s_tkeep[1]) mem[base + 1] <= s_tdata[15:8];
              if (s_tkeep[2]) mem[base + 2] <= s_tdata[23:16];
              if (s_tkeep[3]) mem[base + 3] <= s_tdata[31:24];
              if (s_tkeep[4]) mem[base + 4] <= s_tdata[39:32];
              if (s_tkeep[5]) mem[base + 5] <= s_tdata[47:40];
              if (s_tkeep[6]) mem[base + 6] <= s_tdata[55:48];
              if (s_tkeep[7]) mem[base + 7] <= s_tdata[63:56];
              nbytes <= nbytes + 32'(nadd);
            end
            if (s_tlast)
              state <= ST_DECIDE;
          end
        end

        ST_DECIDE: begin
          // Nested checks so a failing length or a short frame does not
          // read a checksum past the bytes that were actually stored.
          dec_ok  = 1'b0;
          dec_len = 32'd0;
          if (!bad && !tuser_seen && (nbytes >= 32'(HDR_LEN)) &&
              (nbytes <= 32'(MAX_FRAME_BYTES))) begin
            et   = {mem[12], mem[13]};
            ipl  = {mem[16], mem[17]};
            mf   = mem[20][5];
            foff = {mem[20][4:0], mem[21]};
            udpl = {mem[38], mem[39]};
            udpc = {mem[40], mem[41]};
            if ((et == ET_IPV4) && (mem[14] == 8'h45) && (mem[23] == PROTO_UDP) &&
                (mf == 1'b0) && (foff == 13'd0) &&
                (ipl >= 16'd28) && (udpl >= 16'd8) &&
                ({16'd0, ipl} == ({16'd0, udpl} + 32'd20)) &&
                (nbytes == (32'(ETH_HLEN) + {16'd0, ipl})) &&
                ipv4_csum_good()) begin
              if (udpc == 16'd0)
                udp_ok = 1'b1;
              else
                udp_ok = udp_csum_good(udpl);
              if (udp_ok) begin
                dec_ok  = 1'b1;
                dec_len = {16'd0, udpl} - 32'(UDP_HLEN);
              end
            end
          end
          if (dec_ok && (dec_len != 32'd0)) begin
            payload_len_q <= dec_len;
            tx_off        <= 32'd0;
            state         <= ST_TX;
          end else begin
            nbytes        <= 32'd0;
            bad           <= 1'b0;
            tuser_seen    <= 1'b0;
            tx_off        <= 32'd0;
            payload_len_q <= 32'd0;
            state         <= ST_RX;
          end
        end

        ST_TX: begin
          if (m_tready) begin
            if (pack_last) begin
              nbytes        <= 32'd0;
              bad           <= 1'b0;
              tuser_seen    <= 1'b0;
              tx_off        <= 32'd0;
              payload_len_q <= 32'd0;
              state         <= ST_RX;
            end else begin
              tx_off <= tx_off + {28'd0, tx_n};
            end
          end
        end

        default: begin
          nbytes        <= 32'd0;
          bad           <= 1'b0;
          tuser_seen    <= 1'b0;
          tx_off        <= 32'd0;
          payload_len_q <= 32'd0;
          state         <= ST_RX;
        end
      endcase
    end
  end

endmodule

`default_nettype wire
