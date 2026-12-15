// Independent MoldUDP64 verification (P01-T007). Hand-built datagrams only.

#include "moldudp64.hpp"

#include <array>
#include <cstdint>
#include <cstring>
#include <iostream>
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

std::vector<std::uint8_t> make_add_a_payload() {
    std::vector<std::uint8_t> buf(itch::AddOrder::kLength, 0);
    buf[0] = itch::AddOrder::kType;
    put_u16(buf, 1, 0x0102);
    put_u16(buf, 3, 0x0304);
    put_be(buf, 5, 0x0000000000AAULL, 6);
    put_be(buf, 11, 0x1000000000000001ULL, 8);
    buf[19] = static_cast<std::uint8_t>('B');
    put_be(buf, 20, 100, 4);
    put_chars(buf, 24, "ZZZZ", 8);
    put_be(buf, 32, 42'000'000ULL, 4);
    return buf;
}

std::vector<std::uint8_t> make_delete_d_payload() {
    std::vector<std::uint8_t> buf(itch::OrderDelete::kLength, 0);
    buf[0] = itch::OrderDelete::kType;
    put_u16(buf, 1, 0x1111);
    put_u16(buf, 3, 0x2222);
    put_be(buf, 5, 0x0000000000BBULL, 6);
    put_be(buf, 11, 0x2000000000000002ULL, 8);
    return buf;
}

std::vector<std::uint8_t> mold_header(const char* session10, std::uint64_t seq, std::uint16_t count) {
    std::vector<std::uint8_t> buf(moldudp64::kHeaderBytes, 0);
    put_chars(buf, 0, session10, moldudp64::kSessionBytes);
    put_be(buf, moldudp64::kSessionBytes, seq, moldudp64::kSequenceBytes);
    put_u16(buf, moldudp64::kSessionBytes + moldudp64::kSequenceBytes, count);
    return buf;
}

void append_block(std::vector<std::uint8_t>& datagram, const std::vector<std::uint8_t>& payload) {
    const std::uint16_t len = static_cast<std::uint16_t>(payload.size());
    const std::size_t base = datagram.size();
    datagram.resize(base + moldudp64::kBlockLengthBytes + payload.size());
    put_u16(datagram, base, len);
    std::memcpy(datagram.data() + base + moldudp64::kBlockLengthBytes, payload.data(), payload.size());
}

bool sessions_equal(const std::array<char, moldudp64::kSessionBytes>& session, const char* expected) {
    for (std::size_t i = 0; i < moldudp64::kSessionBytes; ++i) {
        const char want = i < std::strlen(expected) ? expected[i] : ' ';
        if (session[i] != want) {
            return false;
        }
    }
    return true;
}

void test_heartbeat(Stats& stats) {
    ++stats.scenarios;
    const auto dg = mold_header("NASDAQ0001", 9'876'543'210ULL, moldudp64::kHeartbeatCount);
    EXPECT(stats, dg.size() == moldudp64::kHeaderBytes);
    const auto result = moldudp64::parse_datagram(dg);
    EXPECT(stats, result.framing_ok());
    EXPECT(stats, result.status == moldudp64::ParseStatus::Ok);
    EXPECT(stats, result.heartbeat);
    EXPECT(stats, !result.end_of_session);
    EXPECT(stats, result.message_count == 0);
    EXPECT(stats, result.first_sequence == 9'876'543'210ULL);
    EXPECT(stats, result.accepted_messages == 0);
    EXPECT(stats, result.blocks.empty());
    EXPECT(stats, sessions_equal(result.session, "NASDAQ0001"));
}

void test_end_of_session(Stats& stats) {
    ++stats.scenarios;
    const auto dg = mold_header("NASDAQ0001", 1'000'000'007ULL, moldudp64::kEndOfSessionCount);
    const auto result = moldudp64::parse_datagram(dg);
    EXPECT(stats, result.framing_ok());
    EXPECT(stats, result.end_of_session);
    EXPECT(stats, !result.heartbeat);
    EXPECT(stats, result.message_count == moldudp64::kEndOfSessionCount);
    EXPECT(stats, result.first_sequence == 1'000'000'007ULL);
    EXPECT(stats, result.accepted_messages == 0);
    EXPECT(stats, result.blocks.empty());
}

void test_one_valid_block(Stats& stats) {
    ++stats.scenarios;
    auto dg = mold_header("SESSONE01 ", 500ULL, 1);
    append_block(dg, make_add_a_payload());
    const auto result = moldudp64::parse_datagram(dg);
    EXPECT(stats, result.framing_ok());
    EXPECT(stats, !result.heartbeat);
    EXPECT(stats, !result.end_of_session);
    EXPECT(stats, result.blocks.size() == 1);
    EXPECT(stats, result.blocks[0].sequence == 500ULL);
    EXPECT(stats, result.blocks[0].message_length == itch::AddOrder::kLength);
    EXPECT(stats, result.blocks[0].decode.accepted());
    EXPECT(stats, result.accepted_messages == 1);
    EXPECT(stats, itch::message_type(*result.blocks[0].decode.message) == itch::AddOrder::kType);
}

void test_two_valid_blocks(Stats& stats) {
    ++stats.scenarios;
    auto dg = mold_header("SESSONE01 ", 100ULL, 2);
    append_block(dg, make_add_a_payload());
    append_block(dg, make_delete_d_payload());
    const auto result = moldudp64::parse_datagram(dg);
    EXPECT(stats, result.framing_ok());
    EXPECT(stats, result.blocks.size() == 2);
    EXPECT(stats, result.blocks[0].sequence == 100ULL);
    EXPECT(stats, result.blocks[1].sequence == 101ULL);
    EXPECT(stats, result.blocks[0].decode.accepted());
    EXPECT(stats, result.blocks[1].decode.accepted());
    EXPECT(stats, result.accepted_messages == 2);
}

void test_short_header(Stats& stats) {
    ++stats.scenarios;
    std::vector<std::uint8_t> dg(19, 0xAB);
    auto result = moldudp64::parse_datagram(dg);
    EXPECT(stats, !result.framing_ok());
    EXPECT(stats, result.status == moldudp64::ParseStatus::ShortHeader);
    EXPECT(stats, result.accepted_messages == 0);
    EXPECT(stats, result.blocks.empty());
    result = moldudp64::parse_datagram(nullptr, 100);
    EXPECT(stats, result.status == moldudp64::ParseStatus::ShortHeader);
}

void test_truncated_block(Stats& stats) {
    ++stats.scenarios;
    auto dg = mold_header("SESSONE01 ", 1ULL, 1);
    const std::size_t base = dg.size();
    dg.push_back(0x00);
    dg.push_back(0x24);  // claims 36-byte payload
    dg.push_back(0xFF);  // only one data byte present
    EXPECT(stats, dg.size() == base + 3);
    const auto result = moldudp64::parse_datagram(dg);
    EXPECT(stats, !result.framing_ok());
    EXPECT(stats, result.status == moldudp64::ParseStatus::TruncatedBlock);
    EXPECT(stats, result.accepted_messages == 0);
    EXPECT(stats, result.blocks.empty());
}

void test_trailing_bytes(Stats& stats) {
    ++stats.scenarios;
    auto dg = mold_header("SESSONE01 ", 2ULL, 1);
    append_block(dg, make_delete_d_payload());
    dg.push_back(0x00);
    const auto result = moldudp64::parse_datagram(dg);
    EXPECT(stats, !result.framing_ok());
    EXPECT(stats, result.status == moldudp64::ParseStatus::TrailingBytes);
    EXPECT(stats, result.accepted_messages == 0);
    EXPECT(stats, result.blocks.empty());

    auto hb = mold_header("SESSONE01 ", 3ULL, moldudp64::kHeartbeatCount);
    hb.push_back(0x00);
    const auto hb_result = moldudp64::parse_datagram(hb);
    EXPECT(stats, hb_result.status == moldudp64::ParseStatus::TrailingBytes);
}

}  // namespace

int main() {
    Stats stats{};
    test_heartbeat(stats);
    test_end_of_session(stats);
    test_one_valid_block(stats);
    test_two_valid_blocks(stats);
    test_short_header(stats);
    test_truncated_block(stats);
    test_trailing_bytes(stats);

    std::cout << "INDEPENDENT_MOLDUDP64 scenarios=" << stats.scenarios << " assertions=" << stats.assertions
              << " failures=" << stats.failures << '\n';
    return stats.failures == 0 ? 0 : 1;
}