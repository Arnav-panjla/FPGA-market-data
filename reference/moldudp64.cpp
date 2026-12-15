#include "moldudp64.hpp"

#include <utility>

namespace moldudp64 {
namespace {

std::uint16_t read_u16(const std::uint8_t* data) noexcept {
    const std::uint32_t value = (std::uint32_t{data[0]} << 8) | std::uint32_t{data[1]};
    return static_cast<std::uint16_t>(value);
}

std::uint64_t read_u64(const std::uint8_t* data) noexcept {
    std::uint64_t value = 0;
    for (std::size_t index = 0; index < kSequenceBytes; ++index) {
        value = (value << 8) | std::uint64_t{data[index]};
    }
    return value;
}

std::array<char, kSessionBytes> read_session(const std::uint8_t* data) noexcept {
    std::array<char, kSessionBytes> session{};
    for (std::size_t index = 0; index < kSessionBytes; ++index) {
        session[index] = static_cast<char>(data[index]);
    }
    return session;
}

struct Step {
    bool fit{false};
    std::uint16_t length{0};
    const std::uint8_t* payload{nullptr};
    std::size_t cursor{0};
};

// One block at `cursor`. `fit` is false when the length field or its data
// would read past `size`. A zero-length payload still fits.
Step step_block(const std::uint8_t* data, std::size_t size, std::size_t cursor) noexcept {
    Step step;
    step.cursor = cursor;
    if (size - cursor < kBlockLengthBytes) {
        return step;
    }
    const std::uint16_t length = read_u16(data + cursor);
    const std::size_t data_bytes = std::size_t{length};
    if ((size - cursor) - kBlockLengthBytes < data_bytes) {
        return step;
    }
    step.fit = true;
    step.length = length;
    step.payload = data + cursor + kBlockLengthBytes;
    step.cursor = cursor + kBlockLengthBytes + data_bytes;
    return step;
}

ParseResult reject_body(ParseResult result, ParseStatus status) {
    result.status = status;
    result.heartbeat = false;
    result.end_of_session = false;
    result.accepted_messages = 0;
    result.blocks.clear();
    return result;
}

}  // namespace

const char* parse_status_name(ParseStatus status) noexcept {
    switch (status) {
    case ParseStatus::Ok:
        return "ok";
    case ParseStatus::ShortHeader:
        return "short_header";
    case ParseStatus::TruncatedBlock:
        return "truncated_block";
    case ParseStatus::TrailingBytes:
        return "trailing_bytes";
    }
    return "unrecognized_status";
}

ParseResult parse_datagram(const std::uint8_t* data, std::size_t size) {
    if (data == nullptr || size < kHeaderBytes) {
        ParseResult result;
        result.status = ParseStatus::ShortHeader;
        return result;
    }

    ParseResult result;
    result.session = read_session(data);
    result.first_sequence = read_u64(data + kSessionBytes);
    result.message_count = read_u16(data + kSessionBytes + kSequenceBytes);

    // 65535 is an end-of-session marker, not a block count.
    if (result.message_count == kEndOfSessionCount) {
        if (size != kHeaderBytes) {
            return reject_body(std::move(result), ParseStatus::TrailingBytes);
        }
        result.status = ParseStatus::Ok;
        result.end_of_session = true;
        return result;
    }

    // Count 0 is a heartbeat: there are no blocks, and any byte past the
    // header is trailing. Decode starts only after the layout fits exactly.
    const std::size_t count = std::size_t{result.message_count};
    std::size_t cursor = kHeaderBytes;
    for (std::size_t index = 0; index < count; ++index) {
        const Step step = step_block(data, size, cursor);
        if (!step.fit) {
            return reject_body(std::move(result), ParseStatus::TruncatedBlock);
        }
        cursor = step.cursor;
    }
    if (cursor != size) {
        return reject_body(std::move(result), ParseStatus::TrailingBytes);
    }

    std::vector<MessageBlock> blocks;
    blocks.reserve(count);
    std::size_t accepted = 0;
    cursor = kHeaderBytes;
    for (std::size_t index = 0; index < count; ++index) {
        const Step step = step_block(data, size, cursor);
        if (!step.fit) {
            return reject_body(std::move(result), ParseStatus::TruncatedBlock);
        }
        MessageBlock block;
        block.sequence = result.first_sequence + static_cast<std::uint64_t>(index);
        block.message_length = step.length;
        block.decode = itch::decode_message(step.payload, std::size_t{step.length});
        if (block.decode.accepted()) {
            ++accepted;
        }
        blocks.push_back(std::move(block));
        cursor = step.cursor;
    }

    result.status = ParseStatus::Ok;
    result.heartbeat = result.message_count == kHeartbeatCount;
    result.accepted_messages = accepted;
    result.blocks = std::move(blocks);
    return result;
}

}  // namespace moldudp64
