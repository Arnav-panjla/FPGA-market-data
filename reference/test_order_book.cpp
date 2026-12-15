#include "order_book.hpp"

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <iostream>
#include <optional>
#include <random>
#include <sstream>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace {

constexpr std::uint32_t kFixedSeed = 20251215u;
constexpr int kRandomOps = 2000;

struct Stats {
    int scenarios = 0;
    int assertions = 0;
    int failures = 0;
};

void expect(Stats& stats, bool condition, int line, const char* expression) {
    ++stats.assertions;
    if (!condition) {
        ++stats.failures;
        if (stats.failures <= 30) {
            std::cerr << "assertion failed at line " << line << ": " << expression << '\n';
        }
    }
}

#define EXPECT(stats, cond) expect((stats), (cond), __LINE__, #cond)

std::string dump_result(const itch::Result& result) {
    std::ostringstream out;
    out << itch::status_name(result.status);
    out << " display=" << (result.display_price ? std::to_string(*result.display_price) : "-");
    out << " remaining=" << (result.remaining_shares ? std::to_string(*result.remaining_shares) : "-");
    out << " removed=" << (result.removed ? "true" : "false");
    out << " exec=" << (result.execution_price ? std::to_string(*result.execution_price) : "-");
    if (result.printable) {
        out << " printable=" << (*result.printable == itch::Printable::Yes ? "Y" : "N");
    } else {
        out << " printable=-";
    }
    return out.str();
}

void expect_result(Stats& stats, const itch::Result& actual, const itch::Result& expected, int line) {
    ++stats.assertions;
    if (actual == expected) {
        return;
    }
    ++stats.failures;
    if (stats.failures <= 30) {
        std::cerr << "line " << line << " result mismatch\n  actual   " << dump_result(actual)
                  << "\n  expected " << dump_result(expected) << '\n';
    }
}

std::string dump_level(const std::optional<itch::Level>& level) {
    if (!level) {
        return "empty";
    }
    return std::to_string(level->price) + " x " + std::to_string(level->displayed_shares);
}

void expect_level(Stats& stats,
                  const std::optional<itch::Level>& actual,
                  const std::optional<itch::Level>& expected,
                  int line,
                  const char* what) {
    ++stats.assertions;
    if (actual == expected) {
        return;
    }
    ++stats.failures;
    if (stats.failures <= 30) {
        std::cerr << "line " << line << ' ' << what << " mismatch actual=" << dump_level(actual)
                  << " expected=" << dump_level(expected) << '\n';
    }
}

itch::Result failure(itch::Status status) {
    itch::Result result;
    result.status = status;
    return result;
}

itch::Result resting(itch::Price price, itch::Shares shares) {
    itch::Result result;
    result.status = itch::Status::Ok;
    result.display_price = price;
    result.remaining_shares = shares;
    result.removed = false;
    return result;
}

itch::Result removed(itch::Price price) {
    itch::Result result;
    result.status = itch::Status::Ok;
    result.display_price = price;
    result.remaining_shares = 0;
    result.removed = true;
    return result;
}

itch::Result executed(itch::Price display,
                      itch::Shares remaining,
                      bool gone,
                      itch::Price execution_price,
                      itch::Printable printable) {
    itch::Result result = gone ? removed(display) : resting(display, remaining);
    result.execution_price = execution_price;
    result.printable = printable;
    return result;
}

bool blank_stock(std::string_view stock) {
    return std::all_of(stock.begin(), stock.end(), [](unsigned char c) { return c == ' '; });
}

std::optional<itch::Level> scan_best(const std::vector<itch::Order>& orders,
                                     const std::string& stock,
                                     itch::Side side,
                                     bool highest) {
    std::optional<itch::Price> best;
    std::uint64_t shares = 0;
    for (const itch::Order& order : orders) {
        if (order.stock != stock || order.side != side) {
            continue;
        }
        if (!best.has_value() || (highest ? order.price > *best : order.price < *best)) {
            best = order.price;
            shares = order.remaining_shares;
        } else if (order.price == *best) {
            shares += order.remaining_shares;
        }
    }
    if (!best.has_value()) {
        return std::nullopt;
    }
    return itch::Level{*best, shares};
}

void expect_public_consistent(Stats& stats, const itch::OrderBook& book, int line) {
    const std::vector<itch::Order> all = book.orders();
    for (std::size_t i = 1; i < all.size(); ++i) {
        EXPECT(stats, all[i - 1].reference < all[i].reference);
    }
    std::vector<std::string> stocks{"AAPL", "MSFT"};
    for (const itch::Order& order : all) {
        EXPECT(stats, order.remaining_shares != 0);
        EXPECT(stats, order.price <= itch::kMaxPrice);
        EXPECT(stats, !blank_stock(order.stock));
        if (std::find(stocks.begin(), stocks.end(), order.stock) == stocks.end()) {
            stocks.push_back(order.stock);
        }
    }
    for (const std::string& stock : stocks) {
        expect_level(stats, book.best_bid(stock), scan_best(all, stock, itch::Side::Buy, true), line, "scan bid");
        expect_level(stats, book.best_ask(stock), scan_best(all, stock, itch::Side::Sell, false), line, "scan ask");
    }
    for (const itch::Order& order : all) {
        std::uint64_t sum = 0;
        for (const itch::Order& other : all) {
            if (other.stock == order.stock && other.side == order.side && other.price == order.price) {
                sum += other.remaining_shares;
            }
        }
        EXPECT(stats, book.aggregate(order.stock, order.side, order.price) == sum);
    }
}

itch::Order must_find(Stats& stats, const itch::OrderBook& book, itch::OrderRef reference, int line) {
    const std::optional<itch::Order> found = book.find(reference);
    expect(stats, found.has_value(), line, "order exists");
    if (!found) {
        return {};
    }
    return *found;
}

void expect_unchanged(Stats& stats, const itch::OrderBook& book, const std::vector<itch::Order>& before, int line) {
    ++stats.assertions;
    const std::vector<itch::Order> after = book.orders();
    if (after == before) {
        return;
    }
    ++stats.failures;
    if (stats.failures <= 30) {
        std::cerr << "line " << line << " book changed on rejected event, orders " << before.size() << " -> "
                  << after.size() << '\n';
    }
}

void test_empty_book(Stats& stats) {
    itch::OrderBook book;
    EXPECT(stats, !book.find(1).has_value());
    EXPECT(stats, book.orders().empty());
    EXPECT(stats, book.aggregate("AAPL", itch::Side::Buy, 0) == 0);
    expect_level(stats, book.best_bid("AAPL"), std::nullopt, __LINE__, "bid");
    expect_level(stats, book.best_ask("AAPL"), std::nullopt, __LINE__, "ask");
    expect_public_consistent(stats, book, __LINE__);
}

void test_add_both_sides_and_mpid(Stats& stats) {
    itch::OrderBook book;
    expect_result(stats, book.add(10, 'B', 25, 50'000, "AAPL", std::nullopt), resting(50'000, 25), __LINE__);
    expect_result(stats,
                  book.add(11, 'S', 7, 51'000, "AAPL", std::optional<std::string>{"GSCO"}),
                  resting(51'000, 7),
                  __LINE__);

    const itch::Order bid = must_find(stats, book, 10, __LINE__);
    EXPECT(stats, bid.side == itch::Side::Buy);
    EXPECT(stats, bid.remaining_shares == 25);
    EXPECT(stats, bid.price == 50'000);
    EXPECT(stats, bid.stock == "AAPL");
    EXPECT(stats, !bid.mpid.has_value());

    const itch::Order ask = must_find(stats, book, 11, __LINE__);
    EXPECT(stats, ask.side == itch::Side::Sell);
    EXPECT(stats, ask.remaining_shares == 7);
    EXPECT(stats, ask.price == 51'000);
    EXPECT(stats, ask.mpid == std::optional<std::string>{"GSCO"});

    expect_level(stats, book.best_bid("AAPL"), itch::Level{50'000, 25}, __LINE__, "bid");
    expect_level(stats, book.best_ask("AAPL"), itch::Level{51'000, 7}, __LINE__, "ask");
    EXPECT(stats, book.aggregate("AAPL", itch::Side::Buy, 50'000) == 25);
    EXPECT(stats, book.aggregate("AAPL", itch::Side::Sell, 51'000) == 7);
    EXPECT(stats, !book.find(12).has_value());
    expect_public_consistent(stats, book, __LINE__);
}

void test_same_price_aggregation_and_order(Stats& stats) {
    itch::OrderBook book;
    EXPECT(stats, book.add(30, 'B', 10, 100, "AAPL", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.add(2, 'B', 15, 100, "AAPL", std::optional<std::string>{"MLCO"}).status == itch::Status::Ok);
    EXPECT(stats, book.add(10, 'S', 4, 100, "AAPL", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.add(11, 'S', 6, 100, "AAPL", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.aggregate("AAPL", itch::Side::Buy, 100) == 25);
    EXPECT(stats, book.aggregate("AAPL", itch::Side::Sell, 100) == 10);
    expect_level(stats, book.best_bid("AAPL"), itch::Level{100, 25}, __LINE__, "bid");
    expect_level(stats, book.best_ask("AAPL"), itch::Level{100, 10}, __LINE__, "ask");

    const std::vector<itch::Order> listed = book.orders();
    EXPECT(stats, listed.size() == 4);
    EXPECT(stats, listed[0].reference == 2);
    EXPECT(stats, listed[1].reference == 10);
    EXPECT(stats, listed[2].reference == 11);
    EXPECT(stats, listed[3].reference == 30);

    EXPECT(stats, book.add(40, 'B', 9, 100, "AAPL    ", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.aggregate("AAPL", itch::Side::Buy, 100) == 25);
    EXPECT(stats, book.aggregate("AAPL    ", itch::Side::Buy, 100) == 9);
    expect_public_consistent(stats, book, __LINE__);
}

void test_best_price_changes(Stats& stats) {
    itch::OrderBook book;
    EXPECT(stats, book.add(1, 'B', 5, 100, "AAPL", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.add(2, 'B', 8, 90, "AAPL", std::nullopt).status == itch::Status::Ok);
    expect_level(stats, book.best_bid("AAPL"), itch::Level{100, 5}, __LINE__, "bid");
    EXPECT(stats, book.add(3, 'B', 2, 110, "AAPL", std::nullopt).status == itch::Status::Ok);
    expect_level(stats, book.best_bid("AAPL"), itch::Level{110, 2}, __LINE__, "bid");
    expect_result(stats, book.delete_order(3), removed(110), __LINE__);
    expect_level(stats, book.best_bid("AAPL"), itch::Level{100, 5}, __LINE__, "bid");
    expect_result(stats, book.execute(1, 5), removed(100), __LINE__);
    expect_level(stats, book.best_bid("AAPL"), itch::Level{90, 8}, __LINE__, "bid");

    EXPECT(stats, book.add(4, 'S', 3, 200, "AAPL", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.add(5, 'S', 4, 250, "AAPL", std::nullopt).status == itch::Status::Ok);
    expect_level(stats, book.best_ask("AAPL"), itch::Level{200, 3}, __LINE__, "ask");
    EXPECT(stats, book.add(6, 'S', 1, 150, "AAPL", std::nullopt).status == itch::Status::Ok);
    expect_level(stats, book.best_ask("AAPL"), itch::Level{150, 1}, __LINE__, "ask");
    expect_result(stats, book.cancel(6, 1), removed(150), __LINE__);
    expect_level(stats, book.best_ask("AAPL"), itch::Level{200, 3}, __LINE__, "ask");
    expect_level(stats, book.best_bid("AAPL"), itch::Level{90, 8}, __LINE__, "bid");
    expect_public_consistent(stats, book, __LINE__);
}

void test_crossed_quotes_stay_unmatched(Stats& stats) {
    itch::OrderBook book;
    EXPECT(stats, book.add(1, 'B', 10, 500, "AAPL", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.add(2, 'S', 10, 400, "AAPL", std::nullopt).status == itch::Status::Ok);
    expect_level(stats, book.best_bid("AAPL"), itch::Level{500, 10}, __LINE__, "bid");
    expect_level(stats, book.best_ask("AAPL"), itch::Level{400, 10}, __LINE__, "ask");
    EXPECT(stats, book.orders().size() == 2);
    expect_public_consistent(stats, book, __LINE__);
}

void test_partial_and_full_execute_and_cancel(Stats& stats) {
    for (const char side_ch : {'B', 'S'}) {
        const itch::Side side = side_ch == 'B' ? itch::Side::Buy : itch::Side::Sell;
        itch::OrderBook book;
        EXPECT(stats, book.add(1, side_ch, 10, 4'000, "AAPL", std::optional<std::string>{"GSCO"}).status == itch::Status::Ok);
        EXPECT(stats, book.add(2, side_ch, 15, 4'000, "AAPL", std::nullopt).status == itch::Status::Ok);

        const itch::Result partial_exec = book.execute(1, 4);
        expect_result(stats, partial_exec, resting(4'000, 6), __LINE__);
        EXPECT(stats, !partial_exec.execution_price.has_value());
        EXPECT(stats, !partial_exec.printable.has_value());
        itch::Order first = must_find(stats, book, 1, __LINE__);
        EXPECT(stats, first.remaining_shares == 6);
        EXPECT(stats, first.price == 4'000);
        EXPECT(stats, first.side == side);
        EXPECT(stats, first.mpid == std::optional<std::string>{"GSCO"});
        EXPECT(stats, must_find(stats, book, 2, __LINE__).remaining_shares == 15);
        EXPECT(stats, book.aggregate("AAPL", side, 4'000) == 21);

        const std::vector<itch::Order> before_excessive = book.orders();
        expect_result(stats, book.execute(1, 7), failure(itch::Status::ExcessiveShares), __LINE__);
        expect_unchanged(stats, book, before_excessive, __LINE__);

        const itch::Result partial_cancel = book.cancel(2, 5);
        expect_result(stats, partial_cancel, resting(4'000, 10), __LINE__);
        EXPECT(stats, !partial_cancel.execution_price.has_value());
        EXPECT(stats, !partial_cancel.printable.has_value());
        EXPECT(stats, must_find(stats, book, 2, __LINE__).remaining_shares == 10);
        EXPECT(stats, must_find(stats, book, 2, __LINE__).price == 4'000);

        expect_result(stats, book.cancel(2, 10), removed(4'000), __LINE__);
        EXPECT(stats, !book.find(2).has_value());
        expect_result(stats, book.execute(1, 6), removed(4'000), __LINE__);
        EXPECT(stats, !book.find(1).has_value());
        EXPECT(stats, book.aggregate("AAPL", side, 4'000) == 0);
        if (side == itch::Side::Buy) {
            expect_level(stats, book.best_bid("AAPL"), std::nullopt, __LINE__, "bid");
        } else {
            expect_level(stats, book.best_ask("AAPL"), std::nullopt, __LINE__, "ask");
        }

        EXPECT(stats, book.add(1, side_ch, 3, 4'100, "AAPL", std::nullopt).status == itch::Status::Ok);
        expect_public_consistent(stats, book, __LINE__);
    }
}

void test_execute_with_price_keeps_display_price(Stats& stats) {
    for (const char side_ch : {'B', 'S'}) {
        itch::OrderBook book;
        EXPECT(stats, book.add(7, side_ch, 9, 1'000, "MSFT", std::optional<std::string>{"XNAS"}).status == itch::Status::Ok);

        expect_result(stats,
                      book.execute_with_price(7, 2, 1'000, itch::Printable::Yes),
                      executed(1'000, 7, false, 1'000, itch::Printable::Yes),
                      __LINE__);
        itch::Order resting_order = must_find(stats, book, 7, __LINE__);
        EXPECT(stats, resting_order.price == 1'000);
        EXPECT(stats, resting_order.remaining_shares == 7);
        EXPECT(stats, resting_order.mpid == std::optional<std::string>{"XNAS"});
        EXPECT(stats, book.aggregate("MSFT", resting_order.side, 1'000) == 7);

        expect_result(stats,
                      book.execute_with_price(7, 3, 2'500, itch::Printable::No),
                      executed(1'000, 4, false, 2'500, itch::Printable::No),
                      __LINE__);
        resting_order = must_find(stats, book, 7, __LINE__);
        EXPECT(stats, resting_order.price == 1'000);
        EXPECT(stats, resting_order.remaining_shares == 4);

        expect_result(stats,
                      book.execute_with_price(7, 4, itch::kMaxPrice, itch::Printable::Yes),
                      executed(1'000, 0, true, itch::kMaxPrice, itch::Printable::Yes),
                      __LINE__);
        EXPECT(stats, !book.find(7).has_value());
        EXPECT(stats, book.aggregate("MSFT", side_ch == 'B' ? itch::Side::Buy : itch::Side::Sell, 1'000) == 0);
        EXPECT(stats, book.add(7, side_ch, 1, 1'000, "MSFT", std::nullopt).status == itch::Status::Ok);
        expect_public_consistent(stats, book, __LINE__);
    }
}

void test_delete_partial_order(Stats& stats) {
    for (const char side_ch : {'B', 'S'}) {
        itch::OrderBook book;
        EXPECT(stats, book.add(1, side_ch, 12, 80, "AAPL", std::optional<std::string>{"GSCO"}).status == itch::Status::Ok);
        EXPECT(stats, book.add(2, side_ch, 5, 80, "AAPL", std::nullopt).status == itch::Status::Ok);
        expect_result(stats, book.execute(1, 2), resting(80, 10), __LINE__);
        const itch::Order before = must_find(stats, book, 1, __LINE__);
        EXPECT(stats, before.mpid == std::optional<std::string>{"GSCO"});
        expect_result(stats, book.delete_order(1), removed(80), __LINE__);
        EXPECT(stats, !book.find(1).has_value());
        EXPECT(stats, must_find(stats, book, 2, __LINE__).remaining_shares == 5);
        EXPECT(stats, book.aggregate("AAPL", before.side, 80) == 5);
        EXPECT(stats, book.add(1, side_ch, 4, 70, "AAPL", std::nullopt).status == itch::Status::Ok);
        expect_public_consistent(stats, book, __LINE__);
    }
}

void test_replace_preserves_attributes(Stats& stats) {
    for (const char side_ch : {'B', 'S'}) {
        const itch::Side side = side_ch == 'B' ? itch::Side::Buy : itch::Side::Sell;
        itch::OrderBook book;
        EXPECT(stats, book.add(1, side_ch, 100, 50'000, "AAPL", std::optional<std::string>{"GSCO"}).status == itch::Status::Ok);
        EXPECT(stats, book.add(2, side_ch, 40, 50'000, "AAPL", std::nullopt).status == itch::Status::Ok);
        EXPECT(stats, book.add(3, side_ch == 'B' ? 'S' : 'B', 10, 60'000, "AAPL", std::nullopt).status == itch::Status::Ok);

        expect_result(stats, book.replace(1, 9, 80, 52'000), resting(52'000, 80), __LINE__);
        EXPECT(stats, !book.find(1).has_value());
        const itch::Order replaced = must_find(stats, book, 9, __LINE__);
        EXPECT(stats, replaced.side == side);
        EXPECT(stats, replaced.stock == "AAPL");
        EXPECT(stats, replaced.mpid == std::optional<std::string>{"GSCO"});
        EXPECT(stats, replaced.remaining_shares == 80);
        EXPECT(stats, replaced.price == 52'000);
        EXPECT(stats, must_find(stats, book, 2, __LINE__).remaining_shares == 40);
        EXPECT(stats, !must_find(stats, book, 2, __LINE__).mpid.has_value());
        EXPECT(stats, book.aggregate("AAPL", side, 50'000) == 40);
        EXPECT(stats, book.aggregate("AAPL", side, 52'000) == 80);

        const std::vector<itch::Order> before_same_id = book.orders();
        expect_result(stats, book.replace(2, 2, 10, 50'000), failure(itch::Status::DuplicateReplacementId), __LINE__);
        expect_unchanged(stats, book, before_same_id, __LINE__);
        const itch::Order unchanged = must_find(stats, book, 2, __LINE__);
        EXPECT(stats, unchanged.side == side);
        EXPECT(stats, unchanged.stock == "AAPL");
        EXPECT(stats, !unchanged.mpid.has_value());
        EXPECT(stats, unchanged.remaining_shares == 40);
        EXPECT(stats, book.orders().size() == 3);

        EXPECT(stats, book.add(1, side_ch, 6, 40'000, "AAPL", std::nullopt).status == itch::Status::Ok);
        const std::vector<itch::Order> before_dup = book.orders();
        expect_result(stats, book.replace(9, 2, 10, 100), failure(itch::Status::DuplicateReplacementId), __LINE__);
        expect_unchanged(stats, book, before_dup, __LINE__);
        EXPECT(stats, book.add(9, side_ch, 1, 100, "AAPL", std::nullopt).status == itch::Status::DuplicateOrderId);

        if (side == itch::Side::Buy) {
            expect_level(stats, book.best_bid("AAPL"), itch::Level{52'000, 80}, __LINE__, "bid");
        } else {
            expect_level(stats, book.best_ask("AAPL"), itch::Level{40'000, 6}, __LINE__, "ask");
        }
        expect_public_consistent(stats, book, __LINE__);
    }
}

void test_multi_stock(Stats& stats) {
    itch::OrderBook book;
    EXPECT(stats, book.add(1, 'B', 4, 10, "AAPL", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.add(2, 'S', 6, 12, "AAPL", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.add(3, 'B', 8, 30, "MSFT", std::optional<std::string>{"GSCO"}).status == itch::Status::Ok);
    EXPECT(stats, book.add(4, 'S', 1, 5, "MSFT", std::nullopt).status == itch::Status::Ok);
    expect_level(stats, book.best_bid("AAPL"), itch::Level{10, 4}, __LINE__, "aapl bid");
    expect_level(stats, book.best_ask("AAPL"), itch::Level{12, 6}, __LINE__, "aapl ask");
    expect_level(stats, book.best_bid("MSFT"), itch::Level{30, 8}, __LINE__, "msft bid");
    expect_level(stats, book.best_ask("MSFT"), itch::Level{5, 1}, __LINE__, "msft ask");
    EXPECT(stats, book.aggregate("AAPL", itch::Side::Buy, 30) == 0);
    EXPECT(stats, book.aggregate("MSFT", itch::Side::Buy, 10) == 0);
    expect_result(stats, book.execute(3, 3), resting(30, 5), __LINE__);
    expect_level(stats, book.best_bid("AAPL"), itch::Level{10, 4}, __LINE__, "aapl bid");
    expect_level(stats, book.best_bid("MSFT"), itch::Level{30, 5}, __LINE__, "msft bid");
    expect_public_consistent(stats, book, __LINE__);
}

void test_price_zero_maximum_and_large_shares(Stats& stats) {
    itch::OrderBook book;
    EXPECT(stats, book.add(1, 'B', 5, 0, "AAPL", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.add(2, 'B', 1, 10, "AAPL", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.add(3, 'S', 5, 0, "AAPL", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.add(4, 'S', 2, 10, "AAPL", std::nullopt).status == itch::Status::Ok);
    expect_level(stats, book.best_bid("AAPL"), itch::Level{10, 1}, __LINE__, "bid");
    expect_level(stats, book.best_ask("AAPL"), itch::Level{0, 5}, __LINE__, "ask");

    EXPECT(stats, book.add(5, 'B', 3, itch::kMaxPrice, "AAPL", std::nullopt).status == itch::Status::Ok);
    expect_level(stats, book.best_bid("AAPL"), itch::Level{itch::kMaxPrice, 3}, __LINE__, "bid");
    expect_result(stats, book.replace(4, 6, 9, itch::kMaxPrice), resting(itch::kMaxPrice, 9), __LINE__);
    EXPECT(stats, must_find(stats, book, 6, __LINE__).price == itch::kMaxPrice);
    expect_result(stats,
                  book.execute_with_price(5, 1, itch::kMaxPrice, itch::Printable::No),
                  executed(itch::kMaxPrice, 2, false, itch::kMaxPrice, itch::Printable::No),
                  __LINE__);
    EXPECT(stats, must_find(stats, book, 5, __LINE__).price == itch::kMaxPrice);

    const itch::Shares big = 4'000'000'000u;
    EXPECT(stats, book.add(7, 'S', big, 42, "IBM", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.add(8, 'S', big, 42, "IBM", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.aggregate("IBM", itch::Side::Sell, 42) == 8'000'000'000ull);
    expect_level(stats, book.best_ask("IBM"), itch::Level{42, 8'000'000'000ull}, __LINE__, "ibm ask");
    expect_public_consistent(stats, book, __LINE__);
}

void test_invalid_add_and_priorities(Stats& stats) {
    itch::OrderBook book;
    EXPECT(stats, book.add(1, 'B', 10, 100, "AAPL", std::optional<std::string>{"GSCO"}).status == itch::Status::Ok);
    const std::vector<itch::Order> before = book.orders();

    expect_result(stats, book.add(1, 'X', 0, itch::kMaxPrice + 1, "", std::nullopt), failure(itch::Status::InvalidSide), __LINE__);
    expect_unchanged(stats, book, before, __LINE__);
    expect_result(stats, book.add(2, 'b', 5, 100, "AAPL", std::nullopt), failure(itch::Status::InvalidSide), __LINE__);
    expect_result(stats, book.add(2, 'S', 5, 100, "", std::nullopt), failure(itch::Status::EmptyStock), __LINE__);
    expect_result(stats, book.add(2, 'S', 0, 100, "   ", std::nullopt), failure(itch::Status::EmptyStock), __LINE__);
    expect_result(stats, book.add(2, 'S', 0, 100, "        ", std::nullopt), failure(itch::Status::EmptyStock), __LINE__);
    expect_result(stats, book.add(2, 'S', 0, itch::kMaxPrice + 1, "AAPL", std::nullopt), failure(itch::Status::ZeroShares), __LINE__);
    expect_result(stats, book.add(2, 'B', 4, 4'000'000'000u, "AAPL", std::nullopt), failure(itch::Status::PriceAboveMaximum), __LINE__);
    expect_result(stats, book.add(2, 'B', 4, itch::kMaxPrice + 1, "AAPL", std::nullopt), failure(itch::Status::PriceAboveMaximum), __LINE__);
    expect_result(stats, book.add(1, 'S', 4, 100, "MSFT", std::optional<std::string>{"MLCO"}), failure(itch::Status::DuplicateOrderId), __LINE__);
    expect_unchanged(stats, book, before, __LINE__);
    EXPECT(stats, must_find(stats, book, 1, __LINE__).remaining_shares == 10);
    EXPECT(stats, must_find(stats, book, 1, __LINE__).mpid == std::optional<std::string>{"GSCO"});
    expect_public_consistent(stats, book, __LINE__);
}

void test_invalid_unknown_reference(Stats& stats) {
    itch::OrderBook book;
    EXPECT(stats, book.add(1, 'B', 6, 100, "AAPL", std::nullopt).status == itch::Status::Ok);
    const std::vector<itch::Order> before = book.orders();

    expect_result(stats, book.execute(99, 1), failure(itch::Status::UnknownOrder), __LINE__);
    expect_result(stats, book.execute_with_price(99, 1, 50, itch::Printable::Yes), failure(itch::Status::UnknownOrder), __LINE__);
    expect_result(stats,
                  book.execute_with_price(99, 1, itch::kMaxPrice + 1, itch::Printable::No),
                  failure(itch::Status::PriceAboveMaximum),
                  __LINE__);
    expect_result(stats, book.execute(99, 0), failure(itch::Status::ZeroShares), __LINE__);
    expect_result(stats, book.cancel(99, 1), failure(itch::Status::UnknownOrder), __LINE__);
    expect_result(stats, book.cancel(99, 0), failure(itch::Status::ZeroShares), __LINE__);
    expect_result(stats, book.delete_order(99), failure(itch::Status::UnknownOrder), __LINE__);
    expect_result(stats, book.replace(99, 100, 5, 10), failure(itch::Status::UnknownOrder), __LINE__);
    expect_result(stats, book.replace(99, 100, 0, 10), failure(itch::Status::UnknownOrder), __LINE__);
    expect_unchanged(stats, book, before, __LINE__);
    EXPECT(stats, !book.find(100).has_value());
    expect_public_consistent(stats, book, __LINE__);
}

void test_invalid_zero_excessive_and_replace(Stats& stats) {
    itch::OrderBook book;
    EXPECT(stats, book.add(1, 'S', 5, 80, "AAPL", std::optional<std::string>{"GSCO"}).status == itch::Status::Ok);
    EXPECT(stats, book.add(2, 'B', 9, 70, "AAPL", std::nullopt).status == itch::Status::Ok);
    const std::vector<itch::Order> before = book.orders();

    expect_result(stats, book.execute(1, 0), failure(itch::Status::ZeroShares), __LINE__);
    expect_result(stats, book.execute_with_price(1, 0, 10, itch::Printable::Yes), failure(itch::Status::ZeroShares), __LINE__);
    expect_result(stats, book.cancel(1, 0), failure(itch::Status::ZeroShares), __LINE__);
    expect_result(stats, book.execute(1, 6), failure(itch::Status::ExcessiveShares), __LINE__);
    expect_result(stats, book.execute_with_price(1, 6, 15, itch::Printable::No), failure(itch::Status::ExcessiveShares), __LINE__);
    expect_result(stats, book.cancel(1, 6), failure(itch::Status::ExcessiveShares), __LINE__);
    expect_result(stats, book.cancel(2, 10), failure(itch::Status::ExcessiveShares), __LINE__);
    expect_result(stats, book.replace(1, 3, 0, 10), failure(itch::Status::ZeroShares), __LINE__);
    expect_result(stats, book.replace(1, 2, 0, itch::kMaxPrice + 1), failure(itch::Status::ZeroShares), __LINE__);
    expect_result(stats, book.replace(1, 2, 4, itch::kMaxPrice + 1), failure(itch::Status::PriceAboveMaximum), __LINE__);
    expect_result(stats, book.replace(1, 2, 4, 90), failure(itch::Status::DuplicateReplacementId), __LINE__);
    expect_unchanged(stats, book, before, __LINE__);

    expect_result(stats, book.execute(1, 5), removed(80), __LINE__);
    expect_result(stats, book.delete_order(1), failure(itch::Status::UnknownOrder), __LINE__);
    EXPECT(stats, must_find(stats, book, 2, __LINE__).remaining_shares == 9);
    expect_public_consistent(stats, book, __LINE__);
}

void test_exact_remaining_removes_and_sibling_remains(Stats& stats) {
    itch::OrderBook book;
    EXPECT(stats, book.add(1, 'B', 10, 100, "AAPL", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.add(2, 'B', 15, 100, "AAPL", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.add(3, 'B', 7, 90, "AAPL", std::nullopt).status == itch::Status::Ok);
    expect_result(stats, book.execute(1, 10), removed(100), __LINE__);
    EXPECT(stats, book.aggregate("AAPL", itch::Side::Buy, 100) == 15);
    expect_level(stats, book.best_bid("AAPL"), itch::Level{100, 15}, __LINE__, "bid");
    expect_result(stats, book.cancel(2, 15), removed(100), __LINE__);
    expect_level(stats, book.best_bid("AAPL"), itch::Level{90, 7}, __LINE__, "bid");
    EXPECT(stats, must_find(stats, book, 3, __LINE__).remaining_shares == 7);
    expect_public_consistent(stats, book, __LINE__);
}

void test_leading_space_stock_is_distinct(Stats& stats) {
    itch::OrderBook book;
    EXPECT(stats, book.add(1, 'B', 2, 5, " A", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.add(2, 'B', 3, 5, "A", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.aggregate(" A", itch::Side::Buy, 5) == 2);
    EXPECT(stats, book.aggregate("A", itch::Side::Buy, 5) == 3);
    expect_public_consistent(stats, book, __LINE__);
}

enum class Kind : std::uint32_t {
    Add = 0,
    Execute = 1,
    ExecuteWithPrice = 2,
    Cancel = 3,
    Delete = 4,
    Replace = 5
};

struct Op {
    Kind kind{Kind::Add};
    itch::OrderRef reference{};
    itch::OrderRef replacement{};
    char side{'B'};
    itch::Shares shares{};
    itch::Price price{};
    itch::Price execution_price{};
    itch::Printable printable{itch::Printable::No};
    std::string stock;
    std::optional<std::string> mpid;
};

const char* kind_name(Kind kind) {
    switch (kind) {
    case Kind::Add:
        return "add";
    case Kind::Execute:
        return "execute";
    case Kind::ExecuteWithPrice:
        return "execute_with_price";
    case Kind::Cancel:
        return "cancel";
    case Kind::Delete:
        return "delete";
    case Kind::Replace:
        return "replace";
    }
    return "unrecognized";
}

std::uint32_t draw(std::mt19937& rng) {
    return rng();
}

std::vector<Op> make_script(std::uint32_t seed) {
    std::mt19937 rng(seed);
    const char sides[] = {'B', 'S', 'X', 'b', ' '};
    const char* stocks[] = {"AAPL", "MSFT", "", "   ", "AAPL    "};
    const std::optional<std::string> mpids[] = {
        std::nullopt,
        std::optional<std::string>{"GSCO"},
        std::optional<std::string>{"MLCO"},
        std::optional<std::string>{""},
    };
    const itch::Price prices[] = {0u, 10'000u, 15'000u, 20'000u, itch::kMaxPrice, itch::kMaxPrice + 1u, 4'000'000'000u};

    std::vector<Op> ops;
    ops.reserve(static_cast<std::size_t>(kRandomOps));
    for (int i = 0; i < kRandomOps; ++i) {
        Op op;
        op.kind = static_cast<Kind>(draw(rng) % 6u);
        op.reference = 1 + (draw(rng) % 40u);
        op.replacement = 1 + (draw(rng) % 40u);
        op.side = sides[draw(rng) % 5u];
        op.shares = static_cast<itch::Shares>(draw(rng) % 21u);
        op.price = prices[draw(rng) % 7u];
        op.execution_price = prices[draw(rng) % 7u];
        op.printable = (draw(rng) & 1u) != 0u ? itch::Printable::Yes : itch::Printable::No;
        op.stock = stocks[draw(rng) % 5u];
        op.mpid = mpids[draw(rng) % 4u];
        ops.push_back(std::move(op));
    }
    return ops;
}

class Shadow {
public:
    itch::Result apply(const Op& op) {
        switch (op.kind) {
        case Kind::Add:
            return add(op);
        case Kind::Execute:
            return reduce(op.reference, op.shares, std::nullopt, std::nullopt);
        case Kind::ExecuteWithPrice:
            return reduce(op.reference,
                          op.shares,
                          std::optional<itch::Price>{op.execution_price},
                          std::optional<itch::Printable>{op.printable});
        case Kind::Cancel:
            return reduce(op.reference, op.shares, std::nullopt, std::nullopt);
        case Kind::Delete:
            return delete_order(op.reference);
        case Kind::Replace:
            return replace(op);
        }
        throw std::logic_error("bad shadow op");
    }

    std::vector<itch::Order> orders() const {
        std::vector<itch::Order> out = orders_;
        std::sort(out.begin(), out.end(), [](const itch::Order& lhs, const itch::Order& rhs) {
            return lhs.reference < rhs.reference;
        });
        return out;
    }

    std::optional<itch::Level> best_bid(const std::string& stock) const {
        return best(stock, itch::Side::Buy, true);
    }

    std::optional<itch::Level> best_ask(const std::string& stock) const {
        return best(stock, itch::Side::Sell, false);
    }

    std::uint64_t aggregate(const std::string& stock, itch::Side side, itch::Price price) const {
        std::uint64_t sum = 0;
        for (const itch::Order& order : orders_) {
            if (order.stock == stock && order.side == side && order.price == price) {
                sum += order.remaining_shares;
            }
        }
        return sum;
    }

private:
    std::vector<itch::Order> orders_;

    std::optional<std::size_t> index_of(itch::OrderRef reference) const {
        for (std::size_t i = 0; i < orders_.size(); ++i) {
            if (orders_[i].reference == reference) {
                return i;
            }
        }
        return std::nullopt;
    }

    std::optional<itch::Level> best(const std::string& stock, itch::Side side, bool highest) const {
        std::optional<itch::Price> chosen;
        std::uint64_t shares = 0;
        for (const itch::Order& order : orders_) {
            if (order.stock != stock || order.side != side) {
                continue;
            }
            if (!chosen.has_value() || (highest ? order.price > *chosen : order.price < *chosen)) {
                chosen = order.price;
                shares = order.remaining_shares;
            } else if (order.price == *chosen) {
                shares += order.remaining_shares;
            }
        }
        if (!chosen.has_value()) {
            return std::nullopt;
        }
        return itch::Level{*chosen, shares};
    }

    itch::Result add(const Op& op) {
        if (op.side != 'B' && op.side != 'S') {
            return failure(itch::Status::InvalidSide);
        }
        if (blank_stock(op.stock)) {
            return failure(itch::Status::EmptyStock);
        }
        if (op.shares == 0) {
            return failure(itch::Status::ZeroShares);
        }
        if (op.price > itch::kMaxPrice) {
            return failure(itch::Status::PriceAboveMaximum);
        }
        if (index_of(op.reference).has_value()) {
            return failure(itch::Status::DuplicateOrderId);
        }
        itch::Order order;
        order.reference = op.reference;
        order.side = op.side == 'B' ? itch::Side::Buy : itch::Side::Sell;
        order.remaining_shares = op.shares;
        order.price = op.price;
        order.stock = op.stock;
        order.mpid = op.mpid;
        orders_.push_back(std::move(order));
        return resting(op.price, op.shares);
    }

    itch::Result reduce(itch::OrderRef reference,
                        itch::Shares shares,
                        std::optional<itch::Price> execution_price,
                        std::optional<itch::Printable> printable) {
        if (shares == 0) {
            return failure(itch::Status::ZeroShares);
        }
        if (execution_price.has_value() && *execution_price > itch::kMaxPrice) {
            return failure(itch::Status::PriceAboveMaximum);
        }
        const std::optional<std::size_t> index = index_of(reference);
        if (!index.has_value()) {
            return failure(itch::Status::UnknownOrder);
        }
        itch::Order& order = orders_[*index];
        if (shares > order.remaining_shares) {
            return failure(itch::Status::ExcessiveShares);
        }
        order.remaining_shares -= shares;
        itch::Result result = resting(order.price, order.remaining_shares);
        if (order.remaining_shares == 0) {
            result.removed = true;
            orders_.erase(orders_.begin() + static_cast<std::ptrdiff_t>(*index));
        }
        if (execution_price.has_value()) {
            result.execution_price = execution_price;
            result.printable = printable;
        }
        return result;
    }

    itch::Result delete_order(itch::OrderRef reference) {
        const std::optional<std::size_t> index = index_of(reference);
        if (!index.has_value()) {
            return failure(itch::Status::UnknownOrder);
        }
        const itch::Price display_price = orders_[*index].price;
        orders_.erase(orders_.begin() + static_cast<std::ptrdiff_t>(*index));
        return removed(display_price);
    }

    itch::Result replace(const Op& op) {
        const std::optional<std::size_t> index = index_of(op.reference);
        if (!index.has_value()) {
            return failure(itch::Status::UnknownOrder);
        }
        if (op.shares == 0) {
            return failure(itch::Status::ZeroShares);
        }
        if (op.price > itch::kMaxPrice) {
            return failure(itch::Status::PriceAboveMaximum);
        }
        if (op.replacement == op.reference || index_of(op.replacement).has_value()) {
            return failure(itch::Status::DuplicateReplacementId);
        }
        itch::Order updated = orders_[*index];
        updated.reference = op.replacement;
        updated.remaining_shares = op.shares;
        updated.price = op.price;
        orders_.erase(orders_.begin() + static_cast<std::ptrdiff_t>(*index));
        orders_.push_back(std::move(updated));
        return resting(op.price, op.shares);
    }
};

itch::Result apply_book(itch::OrderBook& book, const Op& op) {
    switch (op.kind) {
    case Kind::Add:
        return book.add(op.reference, op.side, op.shares, op.price, op.stock, op.mpid);
    case Kind::Execute:
        return book.execute(op.reference, op.shares);
    case Kind::ExecuteWithPrice:
        return book.execute_with_price(op.reference, op.shares, op.execution_price, op.printable);
    case Kind::Cancel:
        return book.cancel(op.reference, op.shares);
    case Kind::Delete:
        return book.delete_order(op.reference);
    case Kind::Replace:
        return book.replace(op.reference, op.replacement, op.shares, op.price);
    }
    throw std::logic_error("bad book op");
}

void test_random_sequence_matches_shadow(Stats& stats) {
    const std::vector<Op> script = make_script(kFixedSeed);
    EXPECT(stats, script.size() == static_cast<std::size_t>(kRandomOps));

    itch::OrderBook book;
    itch::OrderBook mirror;
    Shadow shadow;
    const std::vector<std::string> stocks = {"AAPL", "MSFT", "", "   ", "AAPL    ", "IBM"};

    for (int i = 0; i < kRandomOps; ++i) {
        const Op& op = script[static_cast<std::size_t>(i)];
        const itch::Result model = apply_book(book, op);
        const itch::Result mirrored = apply_book(mirror, op);
        const itch::Result scanned = shadow.apply(op);
        const int before = stats.failures;
        expect_result(stats, model, mirrored, __LINE__);
        expect_result(stats, model, scanned, __LINE__);
        EXPECT(stats, book.orders() == mirror.orders());
        EXPECT(stats, book.orders() == shadow.orders());
        for (const std::string& stock : stocks) {
            expect_level(stats, book.best_bid(stock), shadow.best_bid(stock), __LINE__, "random bid");
            expect_level(stats, book.best_ask(stock), shadow.best_ask(stock), __LINE__, "random ask");
        }
        for (const itch::Order& order : shadow.orders()) {
            EXPECT(stats, book.aggregate(order.stock, order.side, order.price) == shadow.aggregate(order.stock, order.side, order.price));
        }
        if (stats.failures != before && stats.failures <= 30) {
            std::cerr << "random mismatch at op " << i << " kind=" << kind_name(op.kind)
                      << " ref=" << op.reference << " new=" << op.replacement << " side=" << op.side
                      << " shares=" << op.shares << " price=" << op.price << " exec=" << op.execution_price
                      << " stock='" << op.stock << "'\n";
        }
    }
    expect_public_consistent(stats, book, __LINE__);
    EXPECT(stats, book.orders() == mirror.orders());
}

template <typename Fn>
void scenario(Stats& stats, const char* name, Fn&& fn) {
    ++stats.scenarios;
    const int before = stats.failures;
    try {
        fn();
    } catch (const std::exception& ex) {
        ++stats.failures;
        std::cerr << "scenario " << name << " threw: " << ex.what() << '\n';
    }
    if (stats.failures != before) {
        std::cerr << "scenario failed: " << name << '\n';
    }
}

}  // namespace

int main() {
    Stats stats;
    scenario(stats, "empty_book", [&] { test_empty_book(stats); });
    scenario(stats, "add_both_sides_and_mpid", [&] { test_add_both_sides_and_mpid(stats); });
    scenario(stats, "same_price_aggregation", [&] { test_same_price_aggregation_and_order(stats); });
    scenario(stats, "best_price_changes", [&] { test_best_price_changes(stats); });
    scenario(stats, "crossed_quotes_stay_unmatched", [&] { test_crossed_quotes_stay_unmatched(stats); });
    scenario(stats, "partial_and_full_execute_and_cancel", [&] { test_partial_and_full_execute_and_cancel(stats); });
    scenario(stats, "execute_with_price", [&] { test_execute_with_price_keeps_display_price(stats); });
    scenario(stats, "delete_partial_order", [&] { test_delete_partial_order(stats); });
    scenario(stats, "replace_preserves_attributes", [&] { test_replace_preserves_attributes(stats); });
    scenario(stats, "multi_stock", [&] { test_multi_stock(stats); });
    scenario(stats, "price_bounds_and_large_shares", [&] { test_price_zero_maximum_and_large_shares(stats); });
    scenario(stats, "invalid_add", [&] { test_invalid_add_and_priorities(stats); });
    scenario(stats, "invalid_unknown_reference", [&] { test_invalid_unknown_reference(stats); });
    scenario(stats, "invalid_zero_excessive_replace", [&] { test_invalid_zero_excessive_and_replace(stats); });
    scenario(stats, "exact_remaining_and_sibling", [&] { test_exact_remaining_removes_and_sibling_remains(stats); });
    scenario(stats, "exact_stock_match", [&] { test_leading_space_stock_is_distinct(stats); });
    scenario(stats, "random_shadow", [&] { test_random_sequence_matches_shadow(stats); });

    if (stats.failures > 30) {
        std::cerr << stats.failures - 30 << " additional failures suppressed\n";
    }
    std::cout << "RESULT seed=" << kFixedSeed << " scenarios=" << stats.scenarios
              << " assertions=" << stats.assertions << " failures=" << stats.failures << '\n';
    return stats.failures == 0 ? 0 : 1;
}
