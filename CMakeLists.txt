cmake_minimum_required(VERSION 3.20)
project(nitrogen_linux_adapter LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

option(NITROGEN_LINUX_WITH_X11 "Enable X11 window capture backend" ON)
option(NITROGEN_LINUX_WITH_UINPUT "Enable Linux uinput virtual gamepad backend" ON)

add_library(nitrogen_linux_core
    src/Action.cpp
    src/Args.cpp
    src/Clock.cpp
    src/Net.cpp
    src/Protocol.cpp
)

target_include_directories(nitrogen_linux_core PUBLIC include)

target_compile_options(nitrogen_linux_core PRIVATE -Wall -Wextra -Wpedantic)

target_link_libraries(nitrogen_linux_core PUBLIC pthread)

if(NITROGEN_LINUX_WITH_X11)
  find_package(X11 REQUIRED)
  add_library(nitrogen_linux_x11
    src/X11Capture.cpp
  )
  target_include_directories(nitrogen_linux_x11 PUBLIC include)
  target_compile_options(nitrogen_linux_x11 PRIVATE -Wall -Wextra -Wpedantic)
  target_link_libraries(nitrogen_linux_x11 PUBLIC ${X11_LIBRARIES})
  target_include_directories(nitrogen_linux_x11 PUBLIC ${X11_INCLUDE_DIR})
  target_compile_definitions(nitrogen_linux_x11 PUBLIC NITROGEN_LINUX_WITH_X11=1)
else()
  add_library(nitrogen_linux_x11 INTERFACE)
  target_compile_definitions(nitrogen_linux_x11 INTERFACE NITROGEN_LINUX_WITH_X11=0)
endif()

if(NITROGEN_LINUX_WITH_UINPUT)
  add_library(nitrogen_linux_uinput
    src/UInputGamepad.cpp
  )
  target_include_directories(nitrogen_linux_uinput PUBLIC include)
  target_compile_options(nitrogen_linux_uinput PRIVATE -Wall -Wextra -Wpedantic)
  target_compile_definitions(nitrogen_linux_uinput PUBLIC NITROGEN_LINUX_WITH_UINPUT=1)
else()
  add_library(nitrogen_linux_uinput INTERFACE)
  target_compile_definitions(nitrogen_linux_uinput INTERFACE NITROGEN_LINUX_WITH_UINPUT=0)
endif()

add_executable(nitrogen_envd src/main_envd.cpp)
add_library(nitrogen_linux_spectacle
  src/SpectacleCapture.cpp
)
target_include_directories(nitrogen_linux_spectacle PUBLIC include)
target_compile_options(nitrogen_linux_spectacle PRIVATE -Wall -Wextra -Wpedantic)

target_link_libraries(nitrogen_envd PRIVATE nitrogen_linux_core nitrogen_linux_x11 nitrogen_linux_spectacle nitrogen_linux_uinput)

add_executable(nitrogen_client src/main_client.cpp)
target_link_libraries(nitrogen_client PRIVATE nitrogen_linux_core)

