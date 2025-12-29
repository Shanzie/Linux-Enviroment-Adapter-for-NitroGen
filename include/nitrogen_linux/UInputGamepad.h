#pragma once

#include <cstdint>

#include "nitrogen_linux/Action.h"

namespace nitrogen_linux {

class UInputGamepad {
 public:
  UInputGamepad();
  ~UInputGamepad();

  UInputGamepad(const UInputGamepad&) = delete;
  UInputGamepad& operator=(const UInputGamepad&) = delete;

  void open();
  void apply(const Action& action);

 private:
  int fd_ = -1;
  bool opened_ = false;
  Action last_{};

  void emit(int type, int code, int value);
  void sync();
};

}  // namespace nitrogen_linux
