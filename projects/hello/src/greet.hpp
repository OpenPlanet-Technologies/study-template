#pragma once

#include <string>
#include <string_view>

// "Hello, <name>!", or "Hello, world!" for an empty name.
std::string greet(std::string_view name);
