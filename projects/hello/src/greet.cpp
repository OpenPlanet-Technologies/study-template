#include "greet.hpp"

std::string greet(std::string_view name) {
    std::string out = "Hello, ";
    out += name.empty() ? std::string_view{"world"} : name;
    out += '!';
    return out;
}
