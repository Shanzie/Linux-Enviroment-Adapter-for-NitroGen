#pragma once

#include <array>
#include <cstdint>

namespace nitrogen_linux {

// NitroGen unified action space:
// - 16 binary buttons
// - 4 continuous axes (LX,LY,RX,RY)
struct Action {
  // Bit order (LSB->MSB):
  // 0 dpad_up
  // 1 dpad_down
  // 2 dpad_left
  // 3 dpad_right
  // 4 face_south
  // 5 face_east
  // 6 face_west
  // 7 face_north
  // 8 lb
  // 9 rb
  // 10 lt
  // 11 rt
  // 12 l3
  // 13 r3
  // 14 start
  // 15 back
  uint16_t buttons = 0;

  // [-32767, 32767]
  int16_t lx = 0;
  int16_t ly = 0;
  int16_t rx = 0;
  int16_t ry = 0;

  [[nodiscard]] bool button(int bit) const { return (buttons >> bit) & 1U; }
  void set_button(int bit, bool down);
};

}  // namespace nitrogen_linux
