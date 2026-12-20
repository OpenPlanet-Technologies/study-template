# A first project, so that the first push has something to check. Copy this folder for a new project and rename the
# targets; delete it once you have one of your own.
add_library(hello_lib src/greet.cpp)
target_include_directories(hello_lib PUBLIC src)

add_executable(hello_tests tests/test_greet.cpp)
target_link_libraries(hello_tests PRIVATE hello_lib)
add_test(NAME hello_tests COMMAND hello_tests)
