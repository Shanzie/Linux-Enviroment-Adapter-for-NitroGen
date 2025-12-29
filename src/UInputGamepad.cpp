#include "nitrogen_linux/UInputGamepad.h"

#if NITROGEN_LINUX_WITH_UINPUT

#include <fcntl.h>
#include <linux/input-event-codes.h>
#include <linux/uinput.h>
#include <sys/ioctl.h>
#include <unistd.h>

#include <cerrno>
#include <cstring>
#include <stdexcept>

namespace nitrogen_linux {

static void throw_sys(const char* what) {
  throw std::runtime_error(std::string(what) + ": " + std::strerror(errno));
}

UInputGamepad::UInputGamepad() = default;

UInputGamepad::~UInputGamepad() {
  if (opened_ && fd_ >= 0) {
    ::ioctl(fd_, UI_DEV_DESTROY);
  }
  if (fd_ >= 0) {
    ::close(fd_);
    fd_ = -1;
  }
}

void UInputGamepad::open() {
  if (opened_) return;

  fd_ = ::open("/dev/uinput", O_WRONLY | O_NONBLOCK);
  if (fd_ < 0) {
    throw_sys("open(/dev/uinput)");
  }

  if (ioctl(fd_, UI_SET_EVBIT, EV_KEY) < 0) throw_sys("ioctl(UI_SET_EVBIT EV_KEY)");
  if (ioctl(fd_, UI_SET_EVBIT, EV_ABS) < 0) throw_sys("ioctl(UI_SET_EVBIT EV_ABS)");

  // Buttons
  auto enable_key = [&](int code) {
    if (ioctl(fd_, UI_SET_KEYBIT, code) < 0) throw_sys("ioctl(UI_SET_KEYBIT)");
  };

  enable_key(BTN_DPAD_UP);
  enable_key(BTN_DPAD_DOWN);
  enable_key(BTN_DPAD_LEFT);
  enable_key(BTN_DPAD_RIGHT);

  enable_key(BTN_SOUTH);
  enable_key(BTN_EAST);
  enable_key(BTN_WEST);
  enable_key(BTN_NORTH);

  enable_key(BTN_TL);
  enable_key(BTN_TR);

  // Treat triggers as buttons for now.
  enable_key(BTN_TL2);
  enable_key(BTN_TR2);

  enable_key(BTN_THUMBL);
  enable_key(BTN_THUMBR);

  enable_key(BTN_START);
  enable_key(BTN_SELECT);

  // Axes
  auto enable_abs = [&](int code) {
    if (ioctl(fd_, UI_SET_ABSBIT, code) < 0) throw_sys("ioctl(UI_SET_ABSBIT)");
  };

  enable_abs(ABS_X);
  enable_abs(ABS_Y);
  enable_abs(ABS_RX);
  enable_abs(ABS_RY);

  uinput_user_dev uidev{};
  std::snprintf(uidev.name, sizeof(uidev.name), "nitrogen-virtual-gamepad");
  uidev.id.bustype = BUS_USB;
  uidev.id.vendor = 0x1234;
  uidev.id.product = 0x5678;
  uidev.id.version = 1;

  auto set_abs = [&](int code) {
    uidev.absmin[code] = -32767;
    uidev.absmax[code] = 32767;
    uidev.absflat[code] = 1024;
    uidev.absfuzz[code] = 0;
  };

  set_abs(ABS_X);
  set_abs(ABS_Y);
  set_abs(ABS_RX);
  set_abs(ABS_RY);

  if (::write(fd_, &uidev, sizeof(uidev)) < 0) {
    throw_sys("write(uinput_user_dev)");
  }

  if (ioctl(fd_, UI_DEV_CREATE) < 0) {
    throw_sys("ioctl(UI_DEV_CREATE)");
  }

  opened_ = true;
}

void UInputGamepad::emit(int type, int code, int value) {
  input_event ev{};
  ev.type = static_cast<__u16>(type);
  ev.code = static_cast<__u16>(code);
  ev.value = value;
  if (::write(fd_, &ev, sizeof(ev)) < 0) {
    throw_sys("write(input_event)");
  }
}

void UInputGamepad::sync() { emit(EV_SYN, SYN_REPORT, 0); }

void UInputGamepad::apply(const Action& a) {
  if (!opened_) {
    open();
  }

  auto apply_btn = [&](int bit, int keycode) {
    const bool now = a.button(bit);
    const bool prev = last_.button(bit);
    if (now != prev) {
      emit(EV_KEY, keycode, now ? 1 : 0);
    }
  };

  apply_btn(0, BTN_DPAD_UP);
  apply_btn(1, BTN_DPAD_DOWN);
  apply_btn(2, BTN_DPAD_LEFT);
  apply_btn(3, BTN_DPAD_RIGHT);

  apply_btn(4, BTN_SOUTH);
  apply_btn(5, BTN_EAST);
  apply_btn(6, BTN_WEST);
  apply_btn(7, BTN_NORTH);

  apply_btn(8, BTN_TL);
  apply_btn(9, BTN_TR);
  apply_btn(10, BTN_TL2);
  apply_btn(11, BTN_TR2);

  apply_btn(12, BTN_THUMBL);
  apply_btn(13, BTN_THUMBR);

  apply_btn(14, BTN_START);
  apply_btn(15, BTN_SELECT);

  auto apply_axis = [&](int code, int16_t now, int16_t prev) {
    if (now != prev) {
      emit(EV_ABS, code, static_cast<int>(now));
    }
  };

  apply_axis(ABS_X, a.lx, last_.lx);
  apply_axis(ABS_Y, a.ly, last_.ly);
  apply_axis(ABS_RX, a.rx, last_.rx);
  apply_axis(ABS_RY, a.ry, last_.ry);

  sync();
  last_ = a;
}

}  // namespace nitrogen_linux

#else

namespace nitrogen_linux {
UInputGamepad::UInputGamepad() = default;
UInputGamepad::~UInputGamepad() = default;
void UInputGamepad::open() { throw std::runtime_error("built without uinput"); }
void UInputGamepad::apply(const Action&) { throw std::runtime_error("built without uinput"); }
void UInputGamepad::emit(int, int, int) {}
void UInputGamepad::sync() {}
}

#endif
