cmake_minimum_required(VERSION 3.16)
project(srt_parser VERSION 1.0.0 LANGUAGES CXX)

# ── Chuẩn C++ ──────────────────────────────────────────────────────────────────
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# ── Source files ───────────────────────────────────────────────────────────────
add_library(srt_parser SHARED
    srt_parser.cpp
    srt_parser.h
)

# ── Compiler options ──────────────────────────────────────────────────────────
target_include_directories(srt_parser PRIVATE ${CMAKE_CURRENT_SOURCE_DIR})

if(MSVC)
    # /utf-8 : Source và output encoding đều là UTF-8 — BẮT BUỘC cho tiếng Việt
    # /W3    : Warning level 3
    # /O2    : Optimize for speed
    target_compile_options(srt_parser PRIVATE
        /utf-8
        /W3
        /O2
        /EHsc
    )
    # Xuất tất cả symbol __declspec(dllexport) trong header
    set_target_properties(srt_parser PROPERTIES
        WINDOWS_EXPORT_ALL_SYMBOLS ON
    )
elseif(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(srt_parser PRIVATE
        -O2
        -Wall
        -Wextra
        -fvisibility=hidden    # Chỉ export các symbol được đánh dấu SRT_API
        -finput-charset=UTF-8
        -fexec-charset=UTF-8
    )
    # Tương đương WINDOWS_EXPORT_ALL_SYMBOLS trên Linux/Mac
    target_link_options(srt_parser PRIVATE)
endif()

# ── Output directory ──────────────────────────────────────────────────────────
# .dll (Windows runtime) và .lib (import lib) đều vào thư mục build/
set_target_properties(srt_parser PROPERTIES
    RUNTIME_OUTPUT_DIRECTORY         "${CMAKE_SOURCE_DIR}/build"
    RUNTIME_OUTPUT_DIRECTORY_DEBUG   "${CMAKE_SOURCE_DIR}/build"
    RUNTIME_OUTPUT_DIRECTORY_RELEASE "${CMAKE_SOURCE_DIR}/build"
    LIBRARY_OUTPUT_DIRECTORY         "${CMAKE_SOURCE_DIR}/build"
    LIBRARY_OUTPUT_DIRECTORY_DEBUG   "${CMAKE_SOURCE_DIR}/build"
    LIBRARY_OUTPUT_DIRECTORY_RELEASE "${CMAKE_SOURCE_DIR}/build"
    ARCHIVE_OUTPUT_DIRECTORY         "${CMAKE_SOURCE_DIR}/build"
    ARCHIVE_OUTPUT_DIRECTORY_DEBUG   "${CMAKE_SOURCE_DIR}/build"
    ARCHIVE_OUTPUT_DIRECTORY_RELEASE "${CMAKE_SOURCE_DIR}/build"
)

# Tên file output gọn: srt_parser.dll (không có "lib" prefix trên Linux)
set_target_properties(srt_parser PROPERTIES PREFIX "")

# ── Install (tuỳ chọn) ────────────────────────────────────────────────────────
install(TARGETS srt_parser
    RUNTIME DESTINATION bin
    LIBRARY DESTINATION lib
    ARCHIVE DESTINATION lib
)
install(FILES srt_parser.h DESTINATION include)

# ── Thông tin build ───────────────────────────────────────────────────────────
message(STATUS "Vi-TTS SRT Parser v${PROJECT_VERSION}")
message(STATUS "  Compiler  : ${CMAKE_CXX_COMPILER_ID} ${CMAKE_CXX_COMPILER_VERSION}")
message(STATUS "  Build type: ${CMAKE_BUILD_TYPE}")
message(STATUS "  Output dir: ${CMAKE_SOURCE_DIR}/build")
