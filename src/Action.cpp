#include "nitrogen_linux/Action.h"

namespace nitrogen_linux {

void Action::set_button(int bit, bool down) {
  if (bit < 0 || bit >= 16) {
    return;
  }
  const uint16_t mask = static_cast<uint16_t>(1U << bit);
  if (down) {
    buttons = static_cast<uint16_t>(buttons | mask);
  } else {
    buttons = static_cast<uint16_t>(buttons & ~mask);
  }
}

}  // namespace nitrogen_linux
