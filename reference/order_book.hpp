#pragma once

// Decoded-event order book for NASDAQ TotalView-ITCH 5.0 order lifecycle.
// Prices are ITCH Price(4) integers (4 implied decimal places). There is no
// binary parser and no floating-point price in this model.

#include <array>
#include <cstdint>
#include <map>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

namespace itch {

using OrderRef = std::uint64_t;
using Shares = std::uint32_t;
using Price = std::uint32_t;

// 200,000.0000 in Price(4) units. This value is valid. One more is not.
inline constexpr Price kMaxPrice = 2'000'000'000u;

enum class Side : std::uint8_t { Buy, Sell };

enum class Printable : std::uint8_t { No, Yes };

enum class Status : std::uint8_t {
    Ok,
    DuplicateOrderId,
    UnknownOrder,
    ZeroShares,
    ExcessiveShares,
    DuplicateReplacementId,
    InvalidSide,
    EmptyStock,
    PriceAboveMaximum
};

struct Order {
    OrderRef reference{};
    Side side{Side::Buy};
    Shares remaining_shares{};
    Price price{};
    std::string stock;
    std::optional<std::string> mpid;
    bool operator==(const Order&) const = default;
};

struct Level {
    Price price{};
    std::uint64_t displayed_shares{};
    bool operator==(const Level&) const = default;
};

// Successful add, cancel, delete, replace, and plain execute leave
// execution_price and printable disengaged. Execute-with-price engages both
// and does not change the resting display price.
struct Result {
    Status status{Status::Ok};
    std::optional<Price> display_price;
    std::optional<Shares> remaining_shares;
    bool removed{false};
    std::optional<Price> execution_price;
    std::optional<Printable> printable;
    bool operator==(const Result&) const = default;
};

inline const char* status_name(Status status) {
    switch (status) {
    case Status::Ok:
        return "ok";
    case Status::DuplicateOrderId:
        return "duplicate_order_id";
    case Status::UnknownOrder:
        return "unknown_order";
    case Status::ZeroShares:
        return "zero_shares";
    case Status::ExcessiveShares:
        return "excessive_shares";
    case Status::DuplicateReplacementId:
        return "duplicate_replacement_id";
    case Status::InvalidSide:
        return "invalid_side";
    case Status::EmptyStock:
        return "empty_stock";
    case Status::PriceAboveMaximum:
        return "price_above_maximum";
    }
    return "unrecognized_status";
}

inline char side_char(Side side) {
    return side == Side::Buy ? 'B' : 'S';
}

// Rejection checks run before any mutation. The first failing check wins:
//
// add:                InvalidSide, EmptyStock, ZeroShares,
//                     PriceAboveMaximum, DuplicateOrderId
// execute / cancel:   ZeroShares, UnknownOrder, ExcessiveShares
// execute_with_price: ZeroShares, PriceAboveMaximum, UnknownOrder,
//                     ExcessiveShares
// delete_order:       UnknownOrder
// replace:            UnknownOrder, ZeroShares, PriceAboveMaximum,
//                     DuplicateReplacementId
//
// Executed and canceled shares are the shares removed by this event.
// Replace shares are the new display quantity. replacement == original or any
// other live reference is DuplicateReplacementId.
// Side on add is 'B' or 'S'. A stock with no character other than ' ' is empty.
// Stock and MPID comparisons are exact. An order reference may be added again
// after that order has been removed.
class OrderBook {
public:
    [[nodiscard]] Result add(OrderRef reference,
                             char side,
                             Shares shares,
                             Price price,
                             std::string stock,
                             std::optional<std::string> mpid);

    [[nodiscard]] Result execute(OrderRef reference, Shares shares);

    [[nodiscard]] Result execute_with_price(OrderRef reference,
                                            Shares shares,
                                            Price execution_price,
                                            Printable printable);

    [[nodiscard]] Result cancel(OrderRef reference, Shares shares);

    [[nodiscard]] Result delete_order(OrderRef reference);

    [[nodiscard]] Result replace(OrderRef original,
                                 OrderRef replacement,
                                 Shares shares,
                                 Price price);

    [[nodiscard]] std::optional<Order> find(OrderRef reference) const;
    [[nodiscard]] std::uint64_t aggregate(std::string_view stock, Side side, Price price) const;
    [[nodiscard]] std::optional<Level> best_bid(std::string_view stock) const;
    [[nodiscard]] std::optional<Level> best_ask(std::string_view stock) const;

    // Ascending order reference.
    [[nodiscard]] std::vector<Order> orders() const;

private:
    using PriceLevels = std::map<Price, std::uint64_t>;

    void add_displayed(const std::string& stock, Side side, Price price, Shares shares);
    void remove_displayed(const std::string& stock, Side side, Price price, Shares shares);
    Result reduce(OrderRef reference,
                  Shares shares,
                  std::optional<Price> execution_price,
                  std::optional<Printable> printable);
    void check_invariant() const;

    std::map<OrderRef, Order> orders_;
    std::map<std::string, std::array<PriceLevels, 2>> levels_;
};

}  // namespace itch
