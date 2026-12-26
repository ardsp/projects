cmake_minimum_required(VERSION 4.5)

project(TPSA VERSION 0.1.0 LANGUAGES CXX)

if(NOT EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/extern/CommonLibF4/CMakeLists.txt")
    message(FATAL_ERROR
        "CommonLibF4 is missing. Clone it with: "
        "git clone --recurse-submodules https://github.com/LucaDotGit/CommonLibF4 extern/CommonLibF4")
endif()

add_subdirectory(extern/CommonLibF4 CommonLibF4)

add_library(TPSA SHARED
    src/plugin.cpp
)

target_compile_features(TPSA PRIVATE cxx_std_23)
target_compile_definitions(TPSA PRIVATE
    WIN32_LEAN_AND_MEAN
    NOMINMAX
    UNICODE
    _UNICODE
)

target_link_libraries(TPSA PRIVATE CommonLibF4::CommonLibF4)

set_target_properties(TPSA PROPERTIES
    OUTPUT_NAME "TPSA"
    PREFIX ""
    RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/package/F4SE/Plugins"
    LIBRARY_OUTPUT_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/package/F4SE/Plugins"
)
