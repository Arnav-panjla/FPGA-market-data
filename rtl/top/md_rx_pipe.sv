`timescale 1ns/1ps
`default_nettype none

// Ethernet frame to one TotalView-ITCH event.
//
// Instantiates one Ethernet/IPv4/UDP parser, moldudp64_rx, and itch_rx.
// PARSER_IMPL 0 selects eth_ipv4_udp_rx. PARSER_IMPL 1 selects
// eth_ipv4_udp_rx_csum_inc. The default is 0. Any other value fails
// elaboration. No order book. No session compare and no gap recovery:
// a sequence jump does not drop a structurally valid MoldUDP64 block.
//
// s_* is the MAC stream. Byte 0 is the destination MAC, in s_tdata[7:0] and
// s_tkeep[0]. Preamble, SFD, and FCS are not present. s_tuser is the
// frame-error bit. One clock. Synchronous active-low rst_n.
//
// An ITCH event is out_valid together with the itch_rx fields. out_valid is
// not qualified by meta_valid. meta_valid, heartbeat, and end_of_session are
// the MoldUDP64 result. They are not ITCH events.
//
// Both parser choices emit no payload beat for a rejected frame, so the
// modules downstream stay idle and out_valid does not rise for that frame.
// A malformed packet therefore does not present metadata or an ITCH event.
// moldudp64_rx publishes no beat and no meta_valid for a rejected datagram,
// so out_valid does not rise for that datagram. Heartbeat and end of session
// drive m_tvalid low; the pipe retires them without waiting on itch_rx.
// A block itch_rx rejects is consumed and leaves out_valid low.
//
// moldudp64_rx leaves its emit state when itch_rx accepts the last beat of
// the last block. That is before itch_rx raises out_valid, so meta_valid is
// low while that event is held. If another block remains, meta_valid stays
// high and that next beat is held until out_ready retires the current event.
// msg_sequence describes the beat moldudp64_rx is offering, not an event
// itch_rx has already accepted.
//
// MAX_DATAGRAM_BYTES is the UDP payload that fits in MAX_FRAME_BYTES after
// the 42-byte Ethernet/IPv4/UDP header, and at least 20. This is not a
// measured latency.

module md_rx_pipe #(
  parameter int MAX_FRAME_BYTES = 4096,
  parameter int PARSER_IMPL = 0
) (
  input  logic        clk,
  input  logic        rst_n,

  input  logic [63:0] s_tdata,
  input  logic [7:0]  s_tkeep,
  input  logic        s_tvalid,
  output logic        s_tready,
  input  logic        s_tlast,
  input  logic        s_tuser,

  output logic        out_valid,
  input  logic        out_ready,
  output logic [7:0]  out_type,
  output logic [7:0]  out_side,
  output logic [31:0] out_shares,
  output logic [31:0] out_price,
  output logic [63:0] out_reference,
  output logic [63:0] out_new_reference,
  output logic        out_printable,

  output logic [79:0] session,
  output logic [63:0] first_sequence,
  output logic [15:0] message_count,
  output logic [63:0] msg_sequence,
  output logic        heartbeat,
  output logic        end_of_session,
  output logic        meta_valid
);

  localparam int ETH_UDP_OVERHEAD = 42;
  localparam int PAYLOAD_ROOM = MAX_FRAME_BYTES - ETH_UDP_OVERHEAD;
  localparam int MAX_DATAGRAM_BYTES = (PAYLOAD_ROOM < 20) ? 20 : PAYLOAD_ROOM;

  logic [63:0] udp_tdata;
  logic [7:0]  udp_tkeep;
  logic        udp_tvalid;
  logic        udp_tready;
  logic        udp_tlast;
  // Payload m_tuser stays inside the selected parser. Both tie it to 0,
  // and a frame error never becomes a UDP beat.
  logic        udp_tuser;

  logic [63:0] msg_tdata;
  logic [7:0]  msg_tkeep;
  logic        msg_tvalid;
  logic        msg_tready;
  logic        msg_tlast;
  logic        itch_in_ready;

  assign msg_tready = itch_in_ready || !msg_tvalid;

  // Same ports either way. PARSER_IMPL only chooses the module.
  generate
    if (PARSER_IMPL == 0) begin : g_base
      eth_ipv4_udp_rx #(
        .MAX_FRAME_BYTES(MAX_FRAME_BYTES)
      ) u_eth (
        .clk     (clk),
        .rst_n   (rst_n),
        .s_tdata (s_tdata),
        .s_tkeep (s_tkeep),
        .s_tvalid(s_tvalid),
        .s_tready(s_tready),
        .s_tlast (s_tlast),
        .s_tuser (s_tuser),
        .m_tdata (udp_tdata),
        .m_tkeep (udp_tkeep),
        .m_tvalid(udp_tvalid),
        .m_tready(udp_tready),
        .m_tlast (udp_tlast),
        .m_tuser (udp_tuser)
      );
    end else if (PARSER_IMPL == 1) begin : g_inc
      eth_ipv4_udp_rx_csum_inc #(
        .MAX_FRAME_BYTES(MAX_FRAME_BYTES)
      ) u_eth (
        .clk     (clk),
        .rst_n   (rst_n),
        .s_tdata (s_tdata),
        .s_tkeep (s_tkeep),
        .s_tvalid(s_tvalid),
        .s_tready(s_tready),
        .s_tlast (s_tlast),
        .s_tuser (s_tuser),
        .m_tdata (udp_tdata),
        .m_tkeep (udp_tkeep),
        .m_tvalid(udp_tvalid),
        .m_tready(udp_tready),
        .m_tlast (udp_tlast),
        .m_tuser (udp_tuser)
      );
    end else begin : g_bad
      $error("PARSER_IMPL must be 0 (eth_ipv4_udp_rx) or 1 (eth_ipv4_udp_rx_csum_inc)");
    end
  endgenerate

  moldudp64_rx #(
    .MAX_DATAGRAM_BYTES(MAX_DATAGRAM_BYTES)
  ) u_mold (
    .clk           (clk),
    .rst_n         (rst_n),
    .s_tdata       (udp_tdata),
    .s_tkeep       (udp_tkeep),
    .s_tvalid      (udp_tvalid),
    .s_tready      (udp_tready),
    .s_tlast       (udp_tlast),
    .m_tdata       (msg_tdata),
    .m_tkeep       (msg_tkeep),
    .m_tvalid      (msg_tvalid),
    .m_tready      (msg_tready),
    .m_tlast       (msg_tlast),
    .session       (session),
    .first_sequence(first_sequence),
    .message_count (message_count),
    .msg_sequence  (msg_sequence),
    .heartbeat     (heartbeat),
    .end_of_session(end_of_session),
    .meta_valid    (meta_valid)
  );

  itch_rx u_itch (
    .clk             (clk),
    .rst_n           (rst_n),
    .in_data         (msg_tdata),
    .in_keep         (msg_tkeep),
    .in_valid        (msg_tvalid),
    .in_ready        (itch_in_ready),
    .in_last         (msg_tlast),
    .out_valid       (out_valid),
    .out_ready       (out_ready),
    .out_type        (out_type),
    .out_side        (out_side),
    .out_shares      (out_shares),
    .out_price       (out_price),
    .out_reference   (out_reference),
    .out_new_reference(out_new_reference),
    .out_printable   (out_printable)
  );

endmodule

`default_nettype wire
