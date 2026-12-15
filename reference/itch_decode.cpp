#include "itch_decode.hpp"

#include <type_traits>
#include <utility>

namespace itch {
namespace {

static_assert(kItchMaxPrice == 2'000'000'000u);
static_assert(itch_message_length('A') == 36);
static_assert(itch_message_length('F') == 40);
static_assert(itch_message_length('E') == 31);
static_assert(itch_message_length('C') == 36);
static_assert(itch_message_length('X') == 23);
static_assert(itch_message_length('D') == 19);
static_assert(itch_message_length('U') == 35);
static_assert(itch_message_length('P') == 0);
static_assert(std::is_nothrow_move_constructible_v<ItchMessage>);
static_assert(std::is_same_v<decltype(std::declval<DecodeResult>() == std::declval<const DecodeResult&>()), bool>);

DecodeResult reject(DecodeStatus status) noexcept {
    DecodeResult result;
    result.status = status;
    return result;
}

template <typename Message>
DecodeResult accept(Message message) noexcept {
    DecodeResult result;
    result.status = DecodeStatus::Ok;
    result.message = ItchMessage{std::move(message)};
    return result;
}

std::uint16_t read_u16(const std::uint8_t* data) noexcept {
    const std::uint32_t value = (std::uint32_t{data[0]} << 8) | std::uint32_t{data[1]};
    return static_cast<std::uint16_t>(value);
}

std::uint32_t read_u32(const std::uint8_t* data) noexcept {
    return (std::uint32_t{data[0]} << 24) | (std::uint32_t{data[1]} << 16) |
           (std::uint32_t{data[2]} << 8) | std::uint32_t{data[3]};
}

std::uint64_t read_be(const std::uint8_t* data, std::size_t width) noexcept {
    std::uint64_t value = 0;
    for (std::size_t index = 0; index < width; ++index) {
        value = (value << 8) | std::uint64_t{data[index]};
    }
    return value;
}

ItchCommon read_common(const std::uint8_t* data) noexcept {
    ItchCommon common;
    common.stock_locate = read_u16(data + 1);
    common.tracking_number = read_u16(data + 3);
    common.timestamp_ns = read_be(data + 5, 6);
    return common;
}

template <std::size_t Width>
std::array<char, Width> read_chars(const std::uint8_t* data) noexcept {
    std::array<char, Width> text{};
    for (std::size_t index = 0; index < Width; ++index) {
        text[index] = static_cast<char>(data[index]);
    }
    return text;
}

bool valid_side(char side) noexcept {
    return side == 'B' || side == 'S';
}

bool price_above_maximum(std::uint32_t price) noexcept {
    return price > kItchMaxPrice;
}

DecodeResult decode_add(const std::uint8_t* data) noexcept {
    const char side = static_cast<char>(data[19]);
    if (!valid_side(side)) {
        return reject(DecodeStatus::InvalidSide);
    }
    const std::uint32_t price = read_u32(data + 32);
    if (price_above_maximum(price)) {
        return reject(DecodeStatus::PriceAboveMaximum);
    }

    AddOrder message;
    message.common = read_common(data);
    message.order_reference = read_be(data + 11, 8);
    message.side = side;
    message.shares = read_u32(data + 20);
    message.stock = read_chars<8>(data + 24);
    message.price = price;
    return accept(std::move(message));
}

DecodeResult decode_add_mpid(const std::uint8_t* data) noexcept {
    const char side = static_cast<char>(data[19]);
    if (!valid_side(side)) {
        return reject(DecodeStatus::InvalidSide);
    }
    const std::uint32_t price = read_u32(data + 32);
    if (price_above_maximum(price)) {
        return reject(DecodeStatus::PriceAboveMaximum);
    }

    AddOrderMpid message;
    message.common = read_common(data);
    message.order_reference = read_be(data + 11, 8);
    message.side = side;
    message.shares = read_u32(data + 20);
    message.stock = read_chars<8>(data + 24);
    message.price = price;
    message.attribution = read_chars<4>(data + 36);
    return accept(std::move(message));
}

DecodeResult decode_executed(const std::uint8_t* data) noexcept {
    OrderExecuted message;
    message.common = read_common(data);
    message.order_reference = read_be(data + 11, 8);
    message.executed_shares = read_u32(data + 19);
    message.match_number = read_be(data + 23, 8);
    return accept(std::move(message));
}

DecodeResult decode_executed_price(const std::uint8_t* data) noexcept {
    const char printable = static_cast<char>(data[31]);
    if (printable != 'Y' && printable != 'N') {
        return reject(DecodeStatus::InvalidPrintable);
    }
    const std::uint32_t price = read_u32(data + 32);
    if (price_above_maximum(price)) {
        return reject(DecodeStatus::PriceAboveMaximum);
    }

    OrderExecutedWithPrice message;
    message.common = read_common(data);
    message.order_reference = read_be(data + 11, 8);
    message.executed_shares = read_u32(data + 19);
    message.match_number = read_be(data + 23, 8);
    message.printable = printable == 'Y';
    message.execution_price = price;
    return accept(std::move(message));
}

DecodeResult decode_cancel(const std::uint8_t* data) noexcept {
    OrderCancel message;
    message.common = read_common(data);
    message.order_reference = read_be(data + 11, 8);
    message.canceled_shares = read_u32(data + 19);
    return accept(std::move(message));
}

DecodeResult decode_delete(const std::uint8_t* data) noexcept {
    OrderDelete message;
    message.common = read_common(data);
    message.order_reference = read_be(data + 11, 8);
    return accept(std::move(message));
}

DecodeResult decode_replace(const std::uint8_t* data) noexcept {
    const std::uint32_t price = read_u32(data + 31);
    if (price_above_maximum(price)) {
        return reject(DecodeStatus::PriceAboveMaximum);
    }

    OrderReplace message;
    message.common = read_common(data);
    message.original_order_reference = read_be(data + 11, 8);
    message.new_order_reference = read_be(data + 19, 8);
    message.shares = read_u32(data + 27);
    message.price = price;
    return accept(std::move(message));
}

}  // namespace

const char* decode_status_name(DecodeStatus status) noexcept {
    switch (status) {
    case DecodeStatus::Ok:
        return "ok";
    case DecodeStatus::ShortBuffer:
        return "short_buffer";
    case DecodeStatus::LengthMismatch:
        return "length_mismatch";
    case DecodeStatus::UnknownType:
        return "unknown_type";
    case DecodeStatus::InvalidSide:
        return "invalid_side";
    case DecodeStatus::InvalidPrintable:
        return "invalid_printable";
    case DecodeStatus::PriceAboveMaximum:
        return "price_above_maximum";
    }
    return "unrecognized_status";
}

char message_type(const ItchMessage& message) noexcept {
    return std::visit(
        [](const auto& decoded) noexcept {
            return std::remove_cvref_t<decltype(decoded)>::kType;
        },
        message);
}

DecodeResult decode_message(const std::uint8_t* data, std::size_t size) noexcept {
    if (data == nullptr || size == 0) {
        return reject(DecodeStatus::ShortBuffer);
    }

    const char type = static_cast<char>(data[0]);
    const std::size_t needed = itch_message_length(type);
    if (needed == 0) {
        return reject(DecodeStatus::UnknownType);
    }
    if (size < needed) {
        return reject(DecodeStatus::ShortBuffer);
    }
    if (size > needed) {
        return reject(DecodeStatus::LengthMismatch);
    }

    switch (type) {
    case AddOrder::kType:
        return decode_add(data);
    case AddOrderMpid::kType:
        return decode_add_mpid(data);
    case OrderExecuted::kType:
        return decode_executed(data);
    case OrderExecutedWithPrice::kType:
        return decode_executed_price(data);
    case OrderCancel::kType:
        return decode_cancel(data);
    case OrderDelete::kType:
        return decode_delete(data);
    case OrderReplace::kType:
        return decode_replace(data);
    default:
        return reject(DecodeStatus::UnknownType);
    }
}

}  // namespace itch
