# P01 decoded-event order book

C++20 reference for the displayed order book after ITCH order messages have already been decoded. It is the behavioral reference for later RTL comparison. It is not a latency model, a matching engine, or a binary parser.

Build and run from this directory:

```sh
make test
```

The build uses `-std=c++20 -Wall -Wextra -Wpedantic -Werror`. AddressSanitizer and UndefinedBehaviorSanitizer are added when this compiler accepts them. `make test` prints the compiler, the sanitizer choice, the seed, and the test counts.

## Events

| Call | Book effect |
| --- | --- |
| `add` | Insert one order. Pass an MPID or `std::nullopt`. |
| `execute` | Remove shares at the resting display price. |
| `execute_with_price` | Remove shares at the resting display price. The execution price and printable flag are returned on `Result` only. |
| `cancel` | Remove shares at the resting display price. |
| `delete_order` | Remove the order and all of its displayed shares. |
| `replace` | Retire the original reference and rest the new reference with the new share count and price. Side, stock, and MPID stay as they were. |

Executed shares and canceled shares are the shares removed by that event. Replace shares are the new display quantity. A reduction that leaves zero shares deletes the order. Best bid is the highest non-empty buy price. Best ask is the lowest non-empty sell price. Displayed size at a price is the sum of resting shares for that stock, side, and price.

Prices are `Price(4)` integers. `2'000'000'000` means `200000.0000` and is the maximum accepted price. Zero is a valid price. Stock identity is the exact string. A stock whose characters are all spaces, including the empty string, is rejected. Side is `'B'` or `'S'`.

A failed call returns a `Status` other than `Ok` and leaves every order and aggregate unchanged. Checks are applied in the order documented on `OrderBook` in `order_book.hpp`. A replacement reference must be new: the original reference or any other live reference is rejected. An order reference can be added again after the order has been removed.

The model keeps every stock that was accepted. It does not enforce a hardware capacity, a single-instrument limit, or a FIFO queue inside a price level.
