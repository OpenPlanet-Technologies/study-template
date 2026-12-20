// A test is a program that returns 0 when everything holds. CTest runs it (add_test in CMakeLists.txt).
#include "greet.hpp"

#include <cstdlib>
#include <iostream>
#include <string>

namespace {
int failures = 0;

void expect_eq(const std::string& got, const std::string& want) {
    if (got != want) {
        std::cerr << "expected \"" << want << "\", got \"" << got << "\"\n";
        ++failures;
    }
}
}  // namespace

int main() {
    expect_eq(greet("Ada"), "Hello, Ada!");
    expect_eq(greet(""), "Hello, world!");
    return failures == 0 ? EXIT_SUCCESS : EXIT_FAILURE;
}
