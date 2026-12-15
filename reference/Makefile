CXX ?= c++
BASE_FLAGS := -std=c++20 -Wall -Wextra -Wpedantic -Werror -g -O1
SAN_FLAGS := -fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-omit-frame-pointer

.PHONY: test clean
.DELETE_ON_ERROR:

test: test_order_book
	$(CXX) --version
	./test_order_book

test_order_book: order_book.cpp order_book.hpp test_order_book.cpp
	@set -eu; \
	san=""; \
	if echo 'int main(){return 0;}' | $(CXX) $(BASE_FLAGS) $(SAN_FLAGS) -x c++ -o .san_probe - >.san_probe.log 2>&1; then \
		san="$(SAN_FLAGS)"; \
	fi; \
	rm -f .san_probe .san_probe.log; \
	if [ -n "$$san" ]; then echo "sanitizers=address,undefined"; else echo "sanitizers=none"; fi; \
	echo "compile: $(CXX) $(BASE_FLAGS) $$san -o test_order_book order_book.cpp test_order_book.cpp"; \
	$(CXX) $(BASE_FLAGS) $$san -o test_order_book order_book.cpp test_order_book.cpp

clean:
	rm -f test_order_book .san_probe .san_probe.log
