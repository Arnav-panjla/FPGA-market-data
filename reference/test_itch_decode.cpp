// Independent ITCH decoder verification (P01-T005). Hand-built big-endian
// vectors only — not derived from implementer tests.

#include "itch_decode.hpp"

#include <array>
#include <cstdint>
#include <cstring>
#include <iostream>
#include <optional>
#include <span>
#include <string>
#include <vector>

namespace {

struct Stats {
    int scenarios = 0;
    int assertions = 0;
    int failures = 0;
};

void expect(Stats& stats, bool condition, int line, const char* expression) {
    ++stats.assertions;
    if (!condition) {
        ++stats.failures;
        if (stats.failures <= 40) {
            std::cerr << "assertion failed at line " << line << ": " << expression << '\n';
        }
    }
}

#define EXPECT(stats, cond) expect((stats), (cond), __LINE__, #cond)

void put_u16(std::vector<std::uint8_t>& buf, std::size_t offset, std::uint16_t value) {
    buf[offset] = static_cast<std::uint8_t>(value >> 8);
    buf[offset + 1] = static_cast<std::uint8_t>(value);
}

void put_u32(std::vector<std::uint8_t>& buf, std::size_t offset, std::uint32_t value) {
    buf[offset] = static_cast<std::uint8_t>(value >> 24);
    buf[offset + 1] = static_cast<std::uint8_t>(value >> 16);
    buf[offset + 2] = static_cast<std::uint8_t>(value >> 8);
    buf[offset + 3] = static_cast<std::uint8_t>(value);
}

void put_be(std::vector<std::uint8_t>& buf, std::size_t offset, std::uint64_t value, std::size_t width) {
    for (std::size_t i = 0; i < width; ++i) {
        const std::size_t shift = (width - 1 - i) * 8;
        buf[offset + i] = static_cast<std::uint8_t>((value >> shift) & 0xFFu);
    }
}

void put_chars(std::vector<std::uint8_t>& buf, std::size_t offset, const char* text, std::size_t width) {
    for (std::size_t i = 0; i < width; ++i) {
        buf[offset + i] = static_cast<std::uint8_t>(i < std::strlen(text) ? text[i] : ' ');
    }
}

void fill_common(std::vector<std::uint8_t>& buf) {
    put_u16(buf, 1, 0x1234);
    put_u16(buf, 3, 0x5678);
    put_be(buf, 5, 0x000001020304ULL, 6);
}

std::vector<std::uint8_t> make_add_a(char side, std::uint32_t price) {
    std::vector<std::uint8_t> buf(itch::AddOrder::kLength, 0);
    buf[0] = itch::AddOrder::kType;
    fill_common(buf);
    put_be(buf, 11, 0x0A0B0C0D0E0F1011ULL, 8);
    buf[19] = static_cast<std::uint8_t>(side);
    put_u32(buf, 20, 1'500);
    put_chars(buf, 24, "AAPL", 8);
    put_u32(buf, 32, price);
    return buf;
}

std::vector<std::uint8_t> make_add_f(char side) {
    std::vector<std::uint8_t> buf(itch::AddOrderMpid::kLength, 0);
    buf[0] = itch::AddOrderMpid::kType;
    fill_common(buf);
    put_be(buf, 11, 0x1111222233334444ULL, 8);
    buf[19] = static_cast<std::uint8_t>(side);
    put_u32(buf, 20, 200);
    put_chars(buf, 24, "MSFT", 8);
    put_u32(buf, 32, 250'000'000);
    put_chars(buf, 36, "NITE", 4);
    return buf;
}

std::vector<std::uint8_t> make_executed_e() {
    std::vector<std::uint8_t> buf(itch::OrderExecuted::kLength, 0);
    buf[0] = itch::OrderExecuted::kType;
    fill_common(buf);
    put_be(buf, 11, 0xDEADBEEFCAFEBABEULL, 8);
    put_u32(buf, 19, 50);
    put_be(buf, 23, 0xAABBCCDDEEFF0011ULL, 8);
    return buf;
}

std::vector<std::uint8_t> make_executed_c(char printable, std::uint32_t exec_price) {
    std::vector<std::uint8_t> buf(itch::OrderExecutedWithPrice::kLength, 0);
    buf[0] = itch::OrderExecutedWithPrice::kType;
    fill_common(buf);
    put_be(buf, 11, 0x1020304050607080ULL, 8);
    put_u32(buf, 19, 75);
    put_be(buf, 23, 0x9988776655443322ULL, 8);
    buf[31] = static_cast<std::uint8_t>(printable);
    put_u32(buf, 32, exec_price);
    return buf;
}

std::vector<std::uint8_t> make_cancel_x() {
    std::vector<std::uint8_t> buf(itch::OrderCancel::kLength, 0);
    buf[0] = itch::OrderCancel::kType;
    fill_common(buf);
    put_be(buf, 11, 0xCA11C0DE00000001ULL, 8);
    put_u32(buf, 19, 10);
    return buf;
}

std::vector<std::uint8_t> make_delete_d() {
    std::vector<std::uint8_t> buf(itch::OrderDelete::kLength, 0);
    buf[0] = itch::OrderDelete::kType;
    fill_common(buf);
    put_be(buf, 11, 0xFEEDFACE00000002ULL, 8);
    return buf;
}

std::vector<std::uint8_t> make_replace_u(std::uint32_t price) {
    std::vector<std::uint8_t> buf(itch::OrderReplace::kLength, 0);
    buf[0] = itch::OrderReplace::kType;
    fill_common(buf);
    put_be(buf, 11, 0xAAAABBBBCCCCDDDDULL, 8);
    put_be(buf, 19, 0xEEEEFFFF00001111ULL, 8);
    put_u32(buf, 27, 3'000);
    put_u32(buf, 31, price);
    return buf;
}

void expect_common(Stats& stats, const itch::ItchCommon& common) {
    EXPECT(stats, common.stock_locate == 0x1234);
    EXPECT(stats, common.tracking_number == 0x5678);
    EXPECT(stats, common.timestamp_ns == 0x000001020304ULL);
}

void expect_rejected(Stats& stats, const itch::DecodeResult& result, itch::DecodeStatus status) {
    EXPECT(stats, result.status == status);
    EXPECT(stats, !result.accepted());
    EXPECT(stats, !result.message.has_value());
}

void test_message_lengths(Stats& stats) {
    ++stats.scenarios;
    EXPECT(stats, itch::itch_message_length('A') == 36);
    EXPECT(stats, itch::itch_message_length('F') == 40);
    EXPECT(stats, itch::itch_message_length('E') == 31);
    EXPECT(stats, itch::itch_message_length('C') == 36);
    EXPECT(stats, itch::itch_message_length('X') == 23);
    EXPECT(stats, itch::itch_message_length('D') == 19);
    EXPECT(stats, itch::itch_message_length('U') == 35);
    EXPECT(stats, itch::itch_message_length('P') == 0);
    EXPECT(stats, itch::itch_message_length('\0') == 0);
}

void test_add_order_both_sides_and_max_price(Stats& stats) {
    for (const char side : {'B', 'S'}) {
        ++stats.scenarios;
        const auto buf = make_add_a(side, 150'000'000);
        const itch::DecodeResult result = itch::decode_message(buf);
        EXPECT(stats, result.accepted());
        EXPECT(stats, result.message.has_value());
        const auto* add = std::get_if<itch::AddOrder>(&*result.message);
        EXPECT(stats, add != nullptr);
        if (add != nullptr) {
            expect_common(stats, add->common);
            EXPECT(stats, add->order_reference == 0x0A0B0C0D0E0F1011ULL);
            EXPECT(stats, add->side == side);
            EXPECT(stats, add->shares == 1'500);
            const std::array<char, 8> expected_stock = {'A', 'A', 'P', 'L', ' ', ' ', ' ', ' '};
            EXPECT(stats, add->stock == expected_stock);
            EXPECT(stats, add->price == 150'000'000);
            EXPECT(stats, itch::message_type(*result.message) == 'A');
        }
    }

    ++stats.scenarios;
    const auto max_buf = make_add_a('B', itch::kItchMaxPrice);
    const itch::DecodeResult max_result = itch::decode_message(max_buf);
    EXPECT(stats, max_result.accepted());
    const auto* max_add = std::get_if<itch::AddOrder>(&*max_result.message);
    EXPECT(stats, max_add != nullptr && max_add->price == itch::kItchMaxPrice);

    ++stats.scenarios;
    auto over = make_add_a('S', itch::kItchMaxPrice + 1);
    expect_rejected(stats, itch::decode_message(over), itch::DecodeStatus::PriceAboveMaximum);
}

void test_add_mpid(Stats& stats) {
    ++stats.scenarios;
    const auto buf = make_add_f('B');
    const itch::DecodeResult result = itch::decode_message(buf);
    EXPECT(stats, result.accepted());
    const auto* add = std::get_if<itch::AddOrderMpid>(&*result.message);
    EXPECT(stats, add != nullptr);
    if (add != nullptr) {
        expect_common(stats, add->common);
        EXPECT(stats, add->side == 'B');
        EXPECT(stats, add->price == 250'000'000);
        const std::array<char, 4> expected_mpid = {'N', 'I', 'T', 'E'};
        EXPECT(stats, add->attribution == expected_mpid);
        EXPECT(stats, itch::message_type(*result.message) == 'F');
    }

    ++stats.scenarios;
    const auto sell = make_add_f('S');
    const itch::DecodeResult sell_result = itch::decode_message(sell);
    EXPECT(stats, sell_result.accepted());
    const auto* sell_add = std::get_if<itch::AddOrderMpid>(&*sell_result.message);
    EXPECT(stats, sell_add != nullptr && sell_add->side == 'S');
}

void test_executed_plain(Stats& stats) {
    ++stats.scenarios;
    const auto buf = make_executed_e();
    const itch::DecodeResult result = itch::decode_message(buf);
    EXPECT(stats, result.accepted());
    const auto* exec = std::get_if<itch::OrderExecuted>(&*result.message);
    EXPECT(stats, exec != nullptr);
    if (exec != nullptr) {
        expect_common(stats, exec->common);
        EXPECT(stats, exec->order_reference == 0xDEADBEEFCAFEBABEULL);
        EXPECT(stats, exec->executed_shares == 50);
        EXPECT(stats, exec->match_number == 0xAABBCCDDEEFF0011ULL);
    }
}

void test_executed_with_price_printable(Stats& stats) {
    ++stats.scenarios;
    const auto printable = make_executed_c('Y', 99'999'900);
    const itch::DecodeResult y_result = itch::decode_message(printable);
    EXPECT(stats, y_result.accepted());
    const auto* y_msg = std::get_if<itch::OrderExecutedWithPrice>(&*y_result.message);
    EXPECT(stats, y_msg != nullptr && y_msg->printable);
    if (y_msg != nullptr) {
        EXPECT(stats, y_msg->execution_price == 99'999'900);
    }

    ++stats.scenarios;
    const auto hidden = make_executed_c('N', 1);
    const itch::DecodeResult n_result = itch::decode_message(hidden);
    EXPECT(stats, n_result.accepted());
    const auto* n_msg = std::get_if<itch::OrderExecutedWithPrice>(&*n_result.message);
    EXPECT(stats, n_msg != nullptr && !n_msg->printable);

    ++stats.scenarios;
    auto bad_print = make_executed_c('X', 1);
    expect_rejected(stats, itch::decode_message(bad_print), itch::DecodeStatus::InvalidPrintable);

    ++stats.scenarios;
    auto over_price = make_executed_c('Y', itch::kItchMaxPrice + 1);
    expect_rejected(stats, itch::decode_message(over_price), itch::DecodeStatus::PriceAboveMaximum);
}

void test_cancel_delete_replace(Stats& stats) {
    ++stats.scenarios;
    const itch::DecodeResult x = itch::decode_message(make_cancel_x());
    EXPECT(stats, x.accepted());
    const auto* cancel = std::get_if<itch::OrderCancel>(&*x.message);
    EXPECT(stats, cancel != nullptr && cancel->canceled_shares == 10);

    ++stats.scenarios;
    const itch::DecodeResult d = itch::decode_message(make_delete_d());
    EXPECT(stats, d.accepted());
    const auto* del = std::get_if<itch::OrderDelete>(&*d.message);
    EXPECT(stats, del != nullptr && del->order_reference == 0xFEEDFACE00000002ULL);

    ++stats.scenarios;
    const itch::DecodeResult u = itch::decode_message(make_replace_u(itch::kItchMaxPrice));
    EXPECT(stats, u.accepted());
    const auto* rep = std::get_if<itch::OrderReplace>(&*u.message);
    EXPECT(stats, rep != nullptr);
    if (rep != nullptr) {
        expect_common(stats, rep->common);
        EXPECT(stats, rep->original_order_reference == 0xAAAABBBBCCCCDDDDULL);
        EXPECT(stats, rep->new_order_reference == 0xEEEEFFFF00001111ULL);
        EXPECT(stats, rep->shares == 3'000);
        EXPECT(stats, rep->price == itch::kItchMaxPrice);
    }

    ++stats.scenarios;
    expect_rejected(stats, itch::decode_message(make_replace_u(itch::kItchMaxPrice + 1)),
                    itch::DecodeStatus::PriceAboveMaximum);
}

void test_buffer_and_type_errors(Stats& stats) {
    ++stats.scenarios;
    expect_rejected(stats, itch::decode_message(nullptr, 0), itch::DecodeStatus::ShortBuffer);
    expect_rejected(stats, itch::decode_message(nullptr, 36), itch::DecodeStatus::ShortBuffer);

    ++stats.scenarios;
    std::array<std::uint8_t, 1> one_byte{static_cast<std::uint8_t>('A')};
    expect_rejected(stats, itch::decode_message(one_byte), itch::DecodeStatus::ShortBuffer);

    ++stats.scenarios;
    auto truncated = make_add_a('B', 1);
    truncated.resize(itch::AddOrder::kLength - 1);
    expect_rejected(stats, itch::decode_message(truncated), itch::DecodeStatus::ShortBuffer);

    ++stats.scenarios;
    auto too_long = make_add_a('B', 1);
    too_long.push_back(0);
    expect_rejected(stats, itch::decode_message(too_long), itch::DecodeStatus::LengthMismatch);

    ++stats.scenarios;
    std::array<std::uint8_t, 1> unknown{static_cast<std::uint8_t>('P')};
    expect_rejected(stats, itch::decode_message(unknown), itch::DecodeStatus::UnknownType);

    ++stats.scenarios;
    auto bad_side = make_add_a('X', 1);
    expect_rejected(stats, itch::decode_message(bad_side), itch::DecodeStatus::InvalidSide);
}

void test_status_names(Stats& stats) {
    ++stats.scenarios;
    EXPECT(stats, std::string(itch::decode_status_name(itch::DecodeStatus::Ok)) == "ok");
    EXPECT(stats, std::string(itch::decode_status_name(itch::DecodeStatus::ShortBuffer)) == "short_buffer");
    EXPECT(stats, std::string(itch::decode_status_name(itch::DecodeStatus::LengthMismatch)) == "length_mismatch");
    EXPECT(stats, std::string(itch::decode_status_name(itch::DecodeStatus::UnknownType)) == "unknown_type");
    EXPECT(stats, std::string(itch::decode_status_name(itch::DecodeStatus::InvalidSide)) == "invalid_side");
    EXPECT(stats, std::string(itch::decode_status_name(itch::DecodeStatus::InvalidPrintable)) == "invalid_printable");
    EXPECT(stats,
           std::string(itch::decode_status_name(itch::DecodeStatus::PriceAboveMaximum)) == "price_above_maximum");
}

}  // namespace

int main() {
    Stats stats;
    test_message_lengths(stats);
    test_status_names(stats);
    test_add_order_both_sides_and_max_price(stats);
    test_add_mpid(stats);
    test_executed_plain(stats);
    test_executed_with_price_printable(stats);
    test_cancel_delete_replace(stats);
    test_buffer_and_type_errors(stats);

    std::cout << "INDEPENDENT_ITCH scenarios=" << stats.scenarios << " assertions=" << stats.assertions
              << " failures=" << stats.failures << '\n';

    return stats.failures == 0 ? 0 : 1;
}