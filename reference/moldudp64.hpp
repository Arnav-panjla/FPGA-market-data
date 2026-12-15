#pragma once

// MoldUDP64 V 1.00 downstream datagram parser.
// Field layout: engineering/PROTOCOL_REFERENCE.md, MoldUDP64 section.
// One call parses one complete UDP payload. Ethernet, IPv4, UDP headers,
// cross-datagram sequence state, and retransmission sockets are out of scope.
//
// Header, 20 bytes, big-endian numeric fields:
//   Session          0  10  ASCII bytes, copied as stored, not a C string
//   Sequence Number 10   8  sequence of the first message block
//   Message Count   18   2  number of blocks, or a special count below
//
// Each block is a 2-byte big-endian Message Length plus that many Message
// Data bytes. The length does not include its own two bytes. The first
// block starts at offset 20. Block i carries sequence first_sequence + i
// using unsigned 64-bit addition, which wraps if that sum overflows.
// Message Data is one ITCH payload and is passed to itch::decode_message.
//
// Special counts carry the next expected sequence and no ITCH events:
//   0       heartbeat, accepted only when the datagram is exactly 20 bytes
//   65535   end of session, accepted only when the datagram is exactly 20
//           bytes. This count is not 65535 message blocks.
//
// The datagram is rejected and no ITCH event is published when:
//   data is null or the size is under 20 bytes     ShortHeader
//   a block's length field or data runs past the end  TruncatedBlock
//   any byte remains after the counted blocks         TrailingBytes
// Heartbeat and end-of-session packets with bytes past the header are
// TrailingBytes. Header fields are filled only when 20 bytes were present.
// ITCH decode runs only after the counted blocks account for every byte.
//
// A block itch::decode_message rejects remains in `blocks` with that
// status and is not included in `accepted_messages`. Unknown ITCH types
// stay visible that way. This unit does not update an order book.

#include "itch_decode.hpp"

#include <array>
#include <cstddef>
#include <cstdint>
#include <span>
#include <vector>

namespace moldudp64 {

inline constexpr std::size_t kSessionBytes = 10;
inline constexpr std::size_t kSequenceBytes = 8;
inline constexpr std::size_t kCountBytes = 2;
inline constexpr std::size_t kHeaderBytes = kSessionBytes + kSequenceBytes + kCountBytes;
inline constexpr std::size_t kBlockLengthBytes = 2;
inline constexpr std::uint16_t kHeartbeatCount = 0;
inline constexpr std::uint16_t kEndOfSessionCount = 65535;

static_assert(kHeaderBytes == 20);

enum class ParseStatus : std::uint8_t {
    Ok,
    ShortHeader,
    TruncatedBlock,
    TrailingBytes
};

struct MessageBlock {
    // Sequence of this block: first_sequence + block index.
    std::uint64_t sequence{};
    // Message Data length. Excludes the 2-byte length field.
    std::uint16_t message_length{};
    itch::DecodeResult decode{};
    bool operator==(const MessageBlock&) const = default;
};

struct ParseResult {
    ParseStatus status{ParseStatus::ShortHeader};
    std::array<char, kSessionBytes> session{};
    std::uint64_t first_sequence{0};
    // Raw header count. 65535 means end of session, not 65535 blocks.
    std::uint16_t message_count{0};
    // ITCH events delivered. Zero for a heartbeat, end of session,
    // framing failure, and any block the ITCH decoder rejected.
    std::size_t accepted_messages{0};
    bool heartbeat{false};
    bool end_of_session{false};
    // On Ok, size equals message_count for a heartbeat or a data packet.
    // End of session is the exception: message_count is 65535 and this is empty.
    std::vector<MessageBlock> blocks{};

    [[nodiscard]] bool framing_ok() const noexcept {
        return status == ParseStatus::Ok;
    }

    bool operator==(const ParseResult&) const = default;
};

[[nodiscard]] const char* parse_status_name(ParseStatus status) noexcept;

// `data` may be null. A null pointer or a size below 20 is ShortHeader.
[[nodiscard]] ParseResult parse_datagram(const std::uint8_t* data, std::size_t size);

[[nodiscard]] inline ParseResult parse_datagram(std::span<const std::uint8_t> datagram) {
    return parse_datagram(datagram.data(), datagram.size());
}

}  // namespace moldudp64
