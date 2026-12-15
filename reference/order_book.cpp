#include "order_book.hpp"

#include <algorithm>
#include <cstddef>
#include <stdexcept>
#include <utility>

namespace itch {
namespace {

bool blank_stock(std::string_view stock) {
    return std::all_of(stock.begin(), stock.end(), [](unsigned char c) { return c == ' '; });
}

Result reject(Status status) {
    Result result;
    result.status = status;
    return result;
}

std::size_t side_index(Side side) {
    if (side == Side::Buy) {
        return 0;
    }
    if (side == Side::Sell) {
        return 1;
    }
    throw std::logic_error("invalid side in book");
}

std::optional<Side> parse_side(char side) {
    if (side == 'B') {
        return Side::Buy;
    }
    if (side == 'S') {
        return Side::Sell;
    }
    return std::nullopt;
}

Result accepted_resting(Price display_price, Shares remaining_shares) {
    Result result;
    result.status = Status::Ok;
    result.display_price = display_price;
    result.remaining_shares = remaining_shares;
    result.removed = false;
    return result;
}

}  // namespace

Result OrderBook::add(OrderRef reference,
                       char side,
                       Shares shares,
                       Price price,
                       std::string stock,
                       std::optional<std::string> mpid) {
    const std::optional<Side> parsed = parse_side(side);
    if (!parsed.has_value()) {
        return reject(Status::InvalidSide);
    }
    if (blank_stock(stock)) {
        return reject(Status::EmptyStock);
    }
    if (shares == 0) {
        return reject(Status::ZeroShares);
    }
    if (price > kMaxPrice) {
        return reject(Status::PriceAboveMaximum);
    }
    if (orders_.find(reference) != orders_.end()) {
        return reject(Status::DuplicateOrderId);
    }

    Order order;
    order.reference = reference;
    order.side = *parsed;
    order.remaining_shares = shares;
    order.price = price;
    order.stock = std::move(stock);
    order.mpid = std::move(mpid);

    add_displayed(order.stock, order.side, order.price, order.remaining_shares);
    orders_.emplace(reference, order);
    check_invariant();
    return accepted_resting(price, shares);
}

Result OrderBook::execute(OrderRef reference, Shares shares) {
    return reduce(reference, shares, std::nullopt, std::nullopt);
}

Result OrderBook::execute_with_price(OrderRef reference,
                                     Shares shares,
                                     Price execution_price,
                                     Printable printable) {
    return reduce(reference, shares, std::optional<Price>{execution_price}, std::optional<Printable>{printable});
}

Result OrderBook::cancel(OrderRef reference, Shares shares) {
    return reduce(reference, shares, std::nullopt, std::nullopt);
}

Result OrderBook::delete_order(OrderRef reference) {
    const auto it = orders_.find(reference);
    if (it == orders_.end()) {
        return reject(Status::UnknownOrder);
    }

    const Price display_price = it->second.price;
    remove_displayed(it->second.stock, it->second.side, it->second.price, it->second.remaining_shares);
    orders_.erase(it);

    Result result;
    result.status = Status::Ok;
    result.display_price = display_price;
    result.remaining_shares = 0;
    result.removed = true;
    check_invariant();
    return result;
}

Result OrderBook::replace(OrderRef original, OrderRef replacement, Shares shares, Price price) {
    const auto it = orders_.find(original);
    if (it == orders_.end()) {
        return reject(Status::UnknownOrder);
    }
    if (shares == 0) {
        return reject(Status::ZeroShares);
    }
    if (price > kMaxPrice) {
        return reject(Status::PriceAboveMaximum);
    }
    if (replacement == original || orders_.find(replacement) != orders_.end()) {
        return reject(Status::DuplicateReplacementId);
    }

    Order updated = it->second;
    remove_displayed(updated.stock, updated.side, updated.price, updated.remaining_shares);
    updated.reference = replacement;
    updated.remaining_shares = shares;
    updated.price = price;
    add_displayed(updated.stock, updated.side, updated.price, updated.remaining_shares);

    orders_.erase(it);
    orders_.emplace(replacement, std::move(updated));

    check_invariant();
    return accepted_resting(price, shares);
}

std::optional<Order> OrderBook::find(OrderRef reference) const {
    const auto it = orders_.find(reference);
    if (it == orders_.end()) {
        return std::nullopt;
    }
    return it->second;
}

std::uint64_t OrderBook::aggregate(std::string_view stock, Side side, Price price) const {
    const auto stock_it = levels_.find(std::string(stock));
    if (stock_it == levels_.end()) {
        return 0;
    }
    const PriceLevels& prices = stock_it->second[side_index(side)];
    const auto price_it = prices.find(price);
    if (price_it == prices.end()) {
        return 0;
    }
    return price_it->second;
}

std::optional<Level> OrderBook::best_bid(std::string_view stock) const {
    const auto stock_it = levels_.find(std::string(stock));
    if (stock_it == levels_.end()) {
        return std::nullopt;
    }
    const PriceLevels& prices = stock_it->second[side_index(Side::Buy)];
    if (prices.empty()) {
        return std::nullopt;
    }
    const auto it = prices.rbegin();
    return Level{it->first, it->second};
}

std::optional<Level> OrderBook::best_ask(std::string_view stock) const {
    const auto stock_it = levels_.find(std::string(stock));
    if (stock_it == levels_.end()) {
        return std::nullopt;
    }
    const PriceLevels& prices = stock_it->second[side_index(Side::Sell)];
    if (prices.empty()) {
        return std::nullopt;
    }
    const auto it = prices.begin();
    return Level{it->first, it->second};
}

std::vector<Order> OrderBook::orders() const {
    std::vector<Order> out;
    out.reserve(orders_.size());
    for (const auto& entry : orders_) {
        out.push_back(entry.second);
    }
    return out;
}

void OrderBook::add_displayed(const std::string& stock, Side side, Price price, Shares shares) {
    if (shares == 0) {
        throw std::logic_error("adding zero displayed shares");
    }
    levels_[stock][side_index(side)][price] += shares;
}

void OrderBook::remove_displayed(const std::string& stock, Side side, Price price, Shares shares) {
    const auto stock_it = levels_.find(stock);
    if (stock_it == levels_.end()) {
        throw std::logic_error("displayed level missing stock");
    }
    PriceLevels& prices = stock_it->second[side_index(side)];
    const auto price_it = prices.find(price);
    if (price_it == prices.end() || price_it->second < shares) {
        throw std::logic_error("displayed level smaller than reduction");
    }
    price_it->second -= shares;
    if (price_it->second == 0) {
        prices.erase(price_it);
    }
    if (stock_it->second[0].empty() && stock_it->second[1].empty()) {
        levels_.erase(stock_it);
    }
}

Result OrderBook::reduce(OrderRef reference,
                         Shares shares,
                         std::optional<Price> execution_price,
                         std::optional<Printable> printable) {
    if (shares == 0) {
        return reject(Status::ZeroShares);
    }
    if (execution_price.has_value() && *execution_price > kMaxPrice) {
        return reject(Status::PriceAboveMaximum);
    }
    const auto it = orders_.find(reference);
    if (it == orders_.end()) {
        return reject(Status::UnknownOrder);
    }
    if (shares > it->second.remaining_shares) {
        return reject(Status::ExcessiveShares);
    }

    const Price display_price = it->second.price;
    remove_displayed(it->second.stock, it->second.side, it->second.price, shares);
    it->second.remaining_shares -= shares;

    Result result = accepted_resting(display_price, it->second.remaining_shares);
    if (it->second.remaining_shares == 0) {
        result.removed = true;
        orders_.erase(it);
    }
    if (execution_price.has_value()) {
        result.execution_price = execution_price;
        result.printable = printable;
    }
    check_invariant();
    return result;
}

void OrderBook::check_invariant() const {
    std::map<std::string, std::array<PriceLevels, 2>> rebuilt;
    for (const auto& entry : orders_) {
        const Order& order = entry.second;
        if (order.reference != entry.first) {
            throw std::logic_error("order reference key mismatch");
        }
        if (order.remaining_shares == 0) {
            throw std::logic_error("zero-share order retained");
        }
        if (order.price > kMaxPrice) {
            throw std::logic_error("stored price above Price(4) maximum");
        }
        if (order.side != Side::Buy && order.side != Side::Sell) {
            throw std::logic_error("stored side is invalid");
        }
        if (blank_stock(order.stock)) {
            throw std::logic_error("stored stock is empty");
        }
        rebuilt[order.stock][side_index(order.side)][order.price] += order.remaining_shares;
    }
    if (rebuilt != levels_) {
        throw std::logic_error("displayed aggregates do not match resting orders");
    }
}

}  // namespace itch
