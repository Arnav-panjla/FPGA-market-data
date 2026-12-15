#pragma once

// TotalView-ITCH 5.0 decoder for the seven book messages in
// engineering/PROTOCOL_REFERENCE.md. One call decodes one ITCH payload.
// MoldUDP64 framing and the order book stay outside this unit.
//
// Integers are big-endian unsigned. Timestamp is the 6-byte nanosecond
// field, zero-extended to 64 bits. Stock is 8 bytes and attribution is
// 4 bytes, copied as stored (space-padded, not C strings).
//
// A rejected buffer publishes no message. Checks run in this order:
//   1. null data or size 0 -> ShortBuffer
//   2. type outside A, F, E, C, X, D, U -> UnknownType
//   3. size below the documented length -> ShortBuffer
//   4. size above the documented length -> LengthMismatch
//   5. A or F side outside B/S -> InvalidSide
//   6. C printable outside Y/N -> InvalidPrintable
//   7. A, F, C, or U price above 2,000,000,000 -> PriceAboveMaximum
//
// Price 2,000,000,000 is valid. Zero shares and a space-only stock are
// decoded here; the book applies its own checks later.

#include <array>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <span>
#include <variant>

namespace itch {

inline constexpr std::uint32_t kItchMaxPrice = 2'000'000'000u;

enum class DecodeStatus : std::uint8_t {
    Ok,
    ShortBuffer,
    LengthMismatch,
    UnknownType,
    InvalidSide,
    InvalidPrintable,
    PriceAboveMaximum
};

struct ItchCommon {
    std::uint16_t stock_locate{};
    std::uint16_t tracking_number{};
    std::uint64_t timestamp_ns{};
    bool operator==(const ItchCommon&) const = default;
};

// Add Order, type A, 36 bytes. Price at offset 32.
struct AddOrder {
    static constexpr char kType = 'A';
    static constexpr std::size_t kLength = 36;

    ItchCommon common{};
    std::uint64_t order_reference{};
    char side{};
    std::uint32_t shares{};
    std::array<char, 8> stock{};
    std::uint32_t price{};
    bool operator==(const AddOrder&) const = default;
};

// Add Order with MPID, type F, 40 bytes. Attribution at offset 36.
struct AddOrderMpid {
    static constexpr char kType = 'F';
    static constexpr std::size_t kLength = 40;

    ItchCommon common{};
    std::uint64_t order_reference{};
    char side{};
    std::uint32_t shares{};
    std::array<char, 8> stock{};
    std::uint32_t price{};
    std::array<char, 4> attribution{};
    bool operator==(const AddOrderMpid&) const = default;
};

// Order Executed, type E, 31 bytes. No price field.
struct OrderExecuted {
    static constexpr char kType = 'E';
    static constexpr std::size_t kLength = 31;

    ItchCommon common{};
    std::uint64_t order_reference{};
    std::uint32_t executed_shares{};
    std::uint64_t match_number{};
    bool operator==(const OrderExecuted&) const = default;
};

// Order Executed With Price, type C, 36 bytes.
// printable is true for Y and false for N. Execution price is at offset 32.
struct OrderExecutedWithPrice {
    static constexpr char kType = 'C';
    static constexpr std::size_t kLength = 36;

    ItchCommon common{};
    std::uint64_t order_reference{};
    std::uint32_t executed_shares{};
    std::uint64_t match_number{};
    bool printable{};
    std::uint32_t execution_price{};
    bool operator==(const OrderExecutedWithPrice&) const = default;
};

// Order Cancel, type X, 23 bytes.
struct OrderCancel {
    static constexpr char kType = 'X';
    static constexpr std::size_t kLength = 23;

    ItchCommon common{};
    std::uint64_t order_reference{};
    std::uint32_t canceled_shares{};
    bool operator==(const OrderCancel&) const = default;
};

// Order Delete, type D, 19 bytes.
struct OrderDelete {
    static constexpr char kType = 'D';
    static constexpr std::size_t kLength = 19;

    ItchCommon common{};
    std::uint64_t order_reference{};
    bool operator==(const OrderDelete&) const = default;
};

// Order Replace, type U, 35 bytes. Price at offset 31.
struct OrderReplace {
    static constexpr char kType = 'U';
    static constexpr std::size_t kLength = 35;

    ItchCommon common{};
    std::uint64_t original_order_reference{};
    std::uint64_t new_order_reference{};
    std::uint32_t shares{};
    std::uint32_t price{};
    bool operator==(const OrderReplace&) const = default;
};

using ItchMessage = std::variant<AddOrder,
                                 AddOrderMpid,
                                 OrderExecuted,
                                 OrderExecutedWithPrice,
                                 OrderCancel,
                                 OrderDelete,
                                 OrderReplace>;

struct DecodeResult {
    DecodeStatus status{DecodeStatus::ShortBuffer};
    std::optional<ItchMessage> message{};

    // True only when a complete message was published.
    [[nodiscard]] bool accepted() const noexcept {
        return status == DecodeStatus::Ok && message.has_value();
    }

    bool operator==(const DecodeResult&) const = default;
};

// Documented payload length for A, F, E, C, X, D, or U. Returns 0 for any
// other type byte.
[[nodiscard]] constexpr std::size_t itch_message_length(char message_type) noexcept {
    switch (message_type) {
    case AddOrder::kType:
        return AddOrder::kLength;
    case AddOrderMpid::kType:
        return AddOrderMpid::kLength;
    case OrderExecuted::kType:
        return OrderExecuted::kLength;
    case OrderExecutedWithPrice::kType:
        return OrderExecutedWithPrice::kLength;
    case OrderCancel::kType:
        return OrderCancel::kLength;
    case OrderDelete::kType:
        return OrderDelete::kLength;
    case OrderReplace::kType:
        return OrderReplace::kLength;
    default:
        return 0;
    }
}

[[nodiscard]] const char* decode_status_name(DecodeStatus status) noexcept;

[[nodiscard]] char message_type(const ItchMessage& message) noexcept;

// `data` may be null. A null pointer or a zero size is ShortBuffer.
[[nodiscard]] DecodeResult decode_message(const std::uint8_t* data, std::size_t size) noexcept;

[[nodiscard]] inline DecodeResult decode_message(std::span<const std::uint8_t> message) noexcept {
    return decode_message(message.data(), message.size());
}

}  // namespace itch
