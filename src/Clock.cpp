#include "nitrogen_linux/Clock.h"

#include <chrono>

namespace nitrogen_linux {

uint64_t now_ns() {
  using namespace std::chrono;
  return duration_cast<nanoseconds>(steady_clock::now().time_since_epoch()).count();
}

}  // namespace nitrogen_linux
