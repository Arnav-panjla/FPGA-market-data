// Independent verification harness for P01-T001 (P01-T002).
// Separate binary, own shadow reference — not derived from implementer test helpers.

#include "order_book.hpp"

#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <iostream>
#include <optional>
#include <random>
#include <sstream>
#include <stdexcept>
#include <string>
#include <unordered_map>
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
        if (stats.failures <= 40) {
            std::cerr << "assertion failed at line " << line << ": " << expression << '\n';
        }
    }
}

#define EXPECT(stats, cond) expect((stats), (cond), __LINE__, #cond)

struct View {
    std::vector<itch::Order> orders;
    std::optional<itch::Level> best_bid_aapl;
    std::optional<itch::Level> best_ask_aapl;
    std::optional<itch::Level> best_bid_msft;
    std::optional<itch::Level> best_ask_msft;
};

View snapshot(const itch::OrderBook& book) {
    View v;
    v.orders = book.orders();
    v.best_bid_aapl = book.best_bid("AAPL");
    v.best_ask_aapl = book.best_ask("AAPL");
    v.best_bid_msft = book.best_bid("MSFT");
    v.best_ask_msft = book.best_ask("MSFT");
    return v;
}

void expect_view_unchanged(Stats& stats, const View& before, const View& after, int line) {
    ++stats.assertions;
    if (before.orders == after.orders && before.best_bid_aapl == after.best_bid_aapl &&
        before.best_ask_aapl == after.best_ask_aapl && before.best_bid_msft == after.best_bid_msft &&
        before.best_ask_msft == after.best_ask_msft) {
        return;
    }
    ++stats.failures;
    if (stats.failures <= 40) {
        std::cerr << "line " << line << " book view changed on rejected event\n";
    }
}

itch::Result fail(itch::Status status) {
    itch::Result r;
    r.status = status;
    return r;
}

itch::Result ok_resting(itch::Price price, itch::Shares shares) {
    itch::Result r;
    r.status = itch::Status::Ok;
    r.display_price = price;
    r.remaining_shares = shares;
    r.removed = false;
    return r;
}

itch::Result ok_removed(itch::Price price) {
    itch::Result r;
    r.status = itch::Status::Ok;
    r.display_price = price;
    r.remaining_shares = 0;
    r.removed = true;
    return r;
}

void expect_status(Stats& stats, itch::Status actual, itch::Status expected, int line) {
    ++stats.assertions;
    if (actual == expected) {
        return;
    }
    ++stats.failures;
    if (stats.failures <= 40) {
        std::cerr << "line " << line << " status " << itch::status_name(actual) << " expected "
                  << itch::status_name(expected) << '\n';
    }
}

bool stock_blank(std::string_view s) {
    return std::all_of(s.begin(), s.end(), [](unsigned char c) { return c == ' '; });
}

// ITCH-oriented shadow: Replace always issues a new reference; original == replacement is invalid.
class ItchShadow {
public:
    itch::Result add(itch::OrderRef ref,
                     char side_ch,
                     itch::Shares shares,
                     itch::Price price,
                     std::string stock,
                     std::optional<std::string> mpid) {
        if (side_ch != 'B' && side_ch != 'S') {
            return fail(itch::Status::InvalidSide);
        }
        if (stock_blank(stock)) {
            return fail(itch::Status::EmptyStock);
        }
        if (shares == 0) {
            return fail(itch::Status::ZeroShares);
        }
        if (price > itch::kMaxPrice) {
            return fail(itch::Status::PriceAboveMaximum);
        }
        if (by_ref_.contains(ref)) {
            return fail(itch::Status::DuplicateOrderId);
        }
        itch::Order o;
        o.reference = ref;
        o.side = side_ch == 'B' ? itch::Side::Buy : itch::Side::Sell;
        o.remaining_shares = shares;
        o.price = price;
        o.stock = std::move(stock);
        o.mpid = std::move(mpid);
        by_ref_.emplace(ref, std::move(o));
        return ok_resting(price, shares);
    }

    itch::Result execute(itch::OrderRef ref, itch::Shares shares) {
        return reduce(ref, shares, std::nullopt, std::nullopt);
    }

    itch::Result execute_with_price(itch::OrderRef ref,
                                    itch::Shares shares,
                                    itch::Price exec_price,
                                    itch::Printable printable) {
        return reduce(ref, shares, std::optional<itch::Price>{exec_price}, std::optional<itch::Printable>{printable});
    }

    itch::Result cancel(itch::OrderRef ref, itch::Shares shares) {
        return reduce(ref, shares, std::nullopt, std::nullopt);
    }

    itch::Result delete_order(itch::OrderRef ref) {
        const auto it = by_ref_.find(ref);
        if (it == by_ref_.end()) {
            return fail(itch::Status::UnknownOrder);
        }
        const itch::Price display = it->second.price;
        by_ref_.erase(it);
        return ok_removed(display);
    }

    itch::Result replace(itch::OrderRef original, itch::OrderRef replacement, itch::Shares shares, itch::Price price) {
        const auto it = by_ref_.find(original);
        if (it == by_ref_.end()) {
            return fail(itch::Status::UnknownOrder);
        }
        if (shares == 0) {
            return fail(itch::Status::ZeroShares);
        }
        if (price > itch::kMaxPrice) {
            return fail(itch::Status::PriceAboveMaximum);
        }
        if (replacement == original || by_ref_.contains(replacement)) {
            return fail(itch::Status::DuplicateReplacementId);
        }
        itch::Order neu = it->second;
        by_ref_.erase(it);
        neu.reference = replacement;
        neu.remaining_shares = shares;
        neu.price = price;
        by_ref_.emplace(replacement, std::move(neu));
        return ok_resting(price, shares);
    }

    std::vector<itch::Order> orders_sorted() const {
        std::vector<itch::Order> out;
        out.reserve(by_ref_.size());
        for (const auto& [_, o] : by_ref_) {
            out.push_back(o);
        }
        std::sort(out.begin(), out.end(),
                  [](const itch::Order& a, const itch::Order& b) { return a.reference < b.reference; });
        return out;
    }

    std::optional<itch::Level> best(std::string_view stock, itch::Side side, bool highest) const {
        std::optional<itch::Price> bp;
        std::uint64_t agg = 0;
        for (const auto& [_, o] : by_ref_) {
            if (o.stock != stock || o.side != side) {
                continue;
            }
            if (!bp || (highest ? o.price > *bp : o.price < *bp)) {
                bp = o.price;
                agg = o.remaining_shares;
            } else if (o.price == *bp) {
                agg += o.remaining_shares;
            }
        }
        if (!bp) {
            return std::nullopt;
        }
        return itch::Level{*bp, agg};
    }

    std::uint64_t aggregate(std::string_view stock, itch::Side side, itch::Price price) const {
        std::uint64_t sum = 0;
        for (const auto& [_, o] : by_ref_) {
            if (o.stock == stock && o.side == side && o.price == price) {
                sum += o.remaining_shares;
            }
        }
        return sum;
    }

private:
    std::unordered_map<itch::OrderRef, itch::Order> by_ref_;

    itch::Result reduce(itch::OrderRef ref,
                        itch::Shares shares,
                        std::optional<itch::Price> exec_price,
                        std::optional<itch::Printable> printable) {
        if (shares == 0) {
            return fail(itch::Status::ZeroShares);
        }
        if (exec_price.has_value() && *exec_price > itch::kMaxPrice) {
            return fail(itch::Status::PriceAboveMaximum);
        }
        const auto it = by_ref_.find(ref);
        if (it == by_ref_.end()) {
            return fail(itch::Status::UnknownOrder);
        }
        if (shares > it->second.remaining_shares) {
            return fail(itch::Status::ExcessiveShares);
        }
        const itch::Price display = it->second.price;
        it->second.remaining_shares -= shares;
        itch::Result r = ok_resting(display, it->second.remaining_shares);
        if (it->second.remaining_shares == 0) {
            r.removed = true;
            by_ref_.erase(it);
        }
        if (exec_price.has_value()) {
            r.execution_price = exec_price;
            r.printable = printable;
        }
        return r;
    }
};

void test_lifecycle_both_sides(Stats& stats) {
  for (const char side_ch : {'B', 'S'}) {
    itch::OrderBook book;
    const itch::Side side = side_ch == 'B' ? itch::Side::Buy : itch::Side::Sell;
    expect_status(stats, book.add(1, side_ch, 100, 10'000, "AAPL", std::optional<std::string>{"ABCD"}).status,
                  itch::Status::Ok, __LINE__);
    expect_status(stats, book.add(2, side_ch, 50, 10'000, "AAPL", std::nullopt).status, itch::Status::Ok, __LINE__);
    EXPECT(stats, book.aggregate("AAPL", side, 10'000) == 150);
    expect_status(stats, book.execute(1, 40).status, itch::Status::Ok, __LINE__);
    EXPECT(stats, book.find(1)->remaining_shares == 60);
    EXPECT(stats, book.aggregate("AAPL", side, 10'000) == 110);
    expect_status(stats, book.cancel(2, 20).status, itch::Status::Ok, __LINE__);
    EXPECT(stats, book.find(2)->remaining_shares == 30);
    expect_status(stats, book.execute_with_price(1, 60, 9'500, itch::Printable::Yes).status, itch::Status::Ok,
                  __LINE__);
    EXPECT(stats, !book.find(1).has_value());
    EXPECT(stats, book.aggregate("AAPL", side, 10'000) == 30);
    expect_status(stats, book.delete_order(2).status, itch::Status::Ok, __LINE__);
    EXPECT(stats, book.orders().empty());
  }
}

void test_best_and_aggregation(Stats& stats) {
    itch::OrderBook book;
    EXPECT(stats, book.add(1, 'B', 5, 100, "MSFT", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.add(2, 'B', 7, 120, "MSFT", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.add(3, 'S', 4, 200, "MSFT", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.add(4, 'S', 1, 150, "MSFT", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.best_bid("MSFT")->price == 120);
    EXPECT(stats, book.best_bid("MSFT")->displayed_shares == 7);
    EXPECT(stats, book.best_ask("MSFT")->price == 150);
    EXPECT(stats, book.aggregate("MSFT", itch::Side::Buy, 100) == 5);
}

void test_replace_new_ref_mpid(Stats& stats) {
  for (const char side_ch : {'B', 'S'}) {
    itch::OrderBook book;
    EXPECT(stats, book.add(10, side_ch, 20, 50, "AAPL", std::optional<std::string>{"NSDQ"}).status ==
                            itch::Status::Ok);
    expect_status(stats, book.replace(10, 20, 15, 55).status, itch::Status::Ok, __LINE__);
    EXPECT(stats, !book.find(10).has_value());
    const itch::Order o = book.find(20).value();
    EXPECT(stats, o.mpid == std::optional<std::string>{"NSDQ"});
    EXPECT(stats, o.stock == "AAPL");
    EXPECT(stats, o.remaining_shares == 15);
    EXPECT(stats, o.price == 55);
  }
}

void test_same_id_replace_rejected(Stats& stats) {
  for (const char side_ch : {'B', 'S'}) {
    itch::OrderBook book;
    EXPECT(stats, book.add(5, side_ch, 30, 100, "AAPL", std::nullopt).status == itch::Status::Ok);
    const View before = snapshot(book);
    expect_status(stats, book.replace(5, 5, 10, 105).status, itch::Status::DuplicateReplacementId, __LINE__);
    expect_view_unchanged(stats, before, snapshot(book), __LINE__);
    EXPECT(stats, book.find(5)->remaining_shares == 30);
    EXPECT(stats, book.find(5)->price == 100);
    EXPECT(stats, book.aggregate("AAPL", side_ch == 'B' ? itch::Side::Buy : itch::Side::Sell, 100) == 30);
    EXPECT(stats, book.aggregate("AAPL", side_ch == 'B' ? itch::Side::Buy : itch::Side::Sell, 105) == 0);
  }
}

void test_replace_live_id_atomic_fail(Stats& stats) {
    itch::OrderBook book;
    EXPECT(stats, book.add(1, 'B', 10, 100, "AAPL", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.add(2, 'B', 8, 100, "AAPL", std::nullopt).status == itch::Status::Ok);
    const View before = snapshot(book);
    expect_status(stats, book.replace(1, 2, 5, 110).status, itch::Status::DuplicateReplacementId, __LINE__);
    expect_view_unchanged(stats, before, snapshot(book), __LINE__);
    EXPECT(stats, book.find(1)->remaining_shares == 10);
    EXPECT(stats, book.find(2)->remaining_shares == 8);
}

void test_max_price_boundary(Stats& stats) {
    itch::OrderBook book;
    EXPECT(stats, book.add(1, 'B', 1, itch::kMaxPrice, "AAPL", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.add(2, 'S', 1, itch::kMaxPrice + 1, "AAPL", std::nullopt).status ==
                            itch::Status::PriceAboveMaximum);
    const View before = snapshot(book);
    expect_status(stats, book.replace(1, 3, 2, itch::kMaxPrice + 1).status, itch::Status::PriceAboveMaximum, __LINE__);
    expect_view_unchanged(stats, before, snapshot(book), __LINE__);
    EXPECT(stats, book.find(1)->price == itch::kMaxPrice);
}

void test_execute_with_price_metadata(Stats& stats) {
    itch::OrderBook book;
    EXPECT(stats, book.add(7, 'S', 10, 1'000, "AAPL", std::nullopt).status == itch::Status::Ok);
    const auto r = book.execute_with_price(7, 3, 950, itch::Printable::No);
    EXPECT(stats, r.status == itch::Status::Ok);
    EXPECT(stats, r.display_price == 1'000);
    EXPECT(stats, r.execution_price == 950);
    EXPECT(stats, r.printable == itch::Printable::No);
    EXPECT(stats, book.find(7)->price == 1'000);
}

void test_rejection_preserves_quotes(Stats& stats) {
    itch::OrderBook book;
    EXPECT(stats, book.add(1, 'B', 10, 500, "AAPL", std::nullopt).status == itch::Status::Ok);
    EXPECT(stats, book.add(2, 'S', 5, 600, "AAPL", std::nullopt).status == itch::Status::Ok);
    const View before = snapshot(book);
    expect_status(stats, book.execute(99, 1).status, itch::Status::UnknownOrder, __LINE__);
    expect_view_unchanged(stats, before, snapshot(book), __LINE__);
    expect_status(stats, book.add(1, 'S', 1, 1, "AAPL", std::nullopt).status, itch::Status::DuplicateOrderId, __LINE__);
    expect_view_unchanged(stats, before, snapshot(book), __LINE__);
}

enum class OpKind : std::uint8_t { Add, Execute, ExecutePrice, Cancel, Delete, Replace };

struct RandOp {
    OpKind kind{};
    itch::OrderRef ref{};
    itch::OrderRef new_ref{};
    char side{'B'};
    itch::Shares shares{};
    itch::Price price{};
    itch::Price exec_price{};
    itch::Printable printable{itch::Printable::No};
    std::string stock;
    std::optional<std::string> mpid;
};

std::vector<RandOp> build_script(std::uint32_t seed) {
    std::mt19937 rng(seed);
    const char sides[] = {'B', 'S', 'X', 'b'};
    const char* stocks[] = {"AAPL", "MSFT", "", "   "};
    const std::optional<std::string> mpids[] = {std::nullopt, std::optional<std::string>{"GSCO"},
                                                std::optional<std::string>{"MLCO"}};
    const itch::Price prices[] = {0u, 10'000u, 20'000u, itch::kMaxPrice, itch::kMaxPrice + 1u};

    std::vector<RandOp> ops;
    ops.reserve(static_cast<std::size_t>(kRandomOps));
    for (int i = 0; i < kRandomOps; ++i) {
        RandOp op;
        op.kind = static_cast<OpKind>(rng() % 6u);
        op.ref = 1u + (rng() % 35u);
        op.new_ref = 1u + (rng() % 35u);
        op.side = sides[rng() % 4u];
        op.shares = static_cast<itch::Shares>(rng() % 25u);
        op.price = prices[rng() % 5u];
        op.exec_price = prices[rng() % 5u];
        op.printable = (rng() & 1u) ? itch::Printable::Yes : itch::Printable::No;
        op.stock = stocks[rng() % 4u];
        op.mpid = mpids[rng() % 3u];
        ops.push_back(std::move(op));
    }
    return ops;
}

itch::Result drive(itch::OrderBook& book, const RandOp& op) {
    switch (op.kind) {
    case OpKind::Add:
        return book.add(op.ref, op.side, op.shares, op.price, op.stock, op.mpid);
    case OpKind::Execute:
        return book.execute(op.ref, op.shares);
    case OpKind::ExecutePrice:
        return book.execute_with_price(op.ref, op.shares, op.exec_price, op.printable);
    case OpKind::Cancel:
        return book.cancel(op.ref, op.shares);
    case OpKind::Delete:
        return book.delete_order(op.ref);
    case OpKind::Replace:
        return book.replace(op.ref, op.new_ref, op.shares, op.price);
    }
    throw std::logic_error("bad op");
}

itch::Result drive(ItchShadow& shadow, const RandOp& op) {
    switch (op.kind) {
    case OpKind::Add:
        return shadow.add(op.ref, op.side, op.shares, op.price, op.stock, op.mpid);
    case OpKind::Execute:
        return shadow.execute(op.ref, op.shares);
    case OpKind::ExecutePrice:
        return shadow.execute_with_price(op.ref, op.shares, op.exec_price, op.printable);
    case OpKind::Cancel:
        return shadow.cancel(op.ref, op.shares);
    case OpKind::Delete:
        return shadow.delete_order(op.ref);
    case OpKind::Replace:
        return shadow.replace(op.ref, op.new_ref, op.shares, op.price);
    }
    throw std::logic_error("bad op");
}

void test_random_against_itch_shadow(Stats& stats) {
    const std::vector<RandOp> script = build_script(kFixedSeed);
    itch::OrderBook book;
    ItchShadow shadow;
    const std::array<std::string, 2> watch{"AAPL", "MSFT"};

    for (std::size_t i = 0; i < script.size(); ++i) {
        const RandOp& op = script[i];
        const itch::Result got = drive(book, op);
        const itch::Result ref = drive(shadow, op);
        const int before = stats.failures;
        ++stats.assertions;
        if (got != ref) {
            ++stats.failures;
            if (stats.failures <= 40) {
                std::cerr << "random op " << i << " result mismatch model=" << itch::status_name(got.status)
                          << " shadow=" << itch::status_name(ref.status) << '\n';
            }
        }
        EXPECT(stats, book.orders() == shadow.orders_sorted());
        for (const std::string& sym : watch) {
            EXPECT(stats, book.best_bid(sym) == shadow.best(sym, itch::Side::Buy, true));
            EXPECT(stats, book.best_ask(sym) == shadow.best(sym, itch::Side::Sell, false));
        }
        for (const itch::Order& o : shadow.orders_sorted()) {
            EXPECT(stats, book.aggregate(o.stock, o.side, o.price) == shadow.aggregate(o.stock, o.side, o.price));
        }
        if (stats.failures != before && stats.failures <= 40) {
            std::cerr << "  at op index " << i << '\n';
        }
    }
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
    scenario(stats, "lifecycle_both_sides", [&] { test_lifecycle_both_sides(stats); });
    scenario(stats, "best_and_aggregation", [&] { test_best_and_aggregation(stats); });
    scenario(stats, "replace_new_ref_mpid", [&] { test_replace_new_ref_mpid(stats); });
    scenario(stats, "same_id_replace_rejected", [&] { test_same_id_replace_rejected(stats); });
    scenario(stats, "replace_live_id_atomic", [&] { test_replace_live_id_atomic_fail(stats); });
    scenario(stats, "max_price_boundary", [&] { test_max_price_boundary(stats); });
    scenario(stats, "execute_with_price_metadata", [&] { test_execute_with_price_metadata(stats); });
    scenario(stats, "rejection_preserves_quotes", [&] { test_rejection_preserves_quotes(stats); });
    scenario(stats, "random_itch_shadow", [&] { test_random_against_itch_shadow(stats); });

    if (stats.failures > 40) {
        std::cerr << stats.failures - 40 << " additional failures suppressed\n";
    }
    std::cout << "INDEPENDENT seed=" << kFixedSeed << " scenarios=" << stats.scenarios
              << " assertions=" << stats.assertions << " failures=" << stats.failures << '\n';
    return stats.failures == 0 ? 0 : 1;
}