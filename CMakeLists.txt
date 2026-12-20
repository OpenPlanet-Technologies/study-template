# Your study repository: every folder in projects/ with a CMakeLists.txt of its own is part of the build.
# The OP Technologies check builds all of it on every push, runs every test registered with add_test, and runs them
# again under the sanitizers. Give each project's targets names of their own (hello_lib, not lib): they share one build.
cmake_minimum_required(VERSION 3.20)
project(study LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

enable_testing()

file(GLOB _projects LIST_DIRECTORIES true "${CMAKE_CURRENT_SOURCE_DIR}/projects/*")
list(SORT _projects)
foreach(_p IN LISTS _projects)
  if(IS_DIRECTORY "${_p}" AND EXISTS "${_p}/CMakeLists.txt")
    add_subdirectory("${_p}")
  endif()
endforeach()
