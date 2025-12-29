#pragma once

#include <cstdint>
#include <optional>
#include <string>
#include <vector>

namespace nitrogen_linux {

struct CaptureConfig {
  int out_w = 256;
  int out_h = 256;
};

struct WindowInfo {
  uint64_t window_id = 0;
  int src_w = 0;
  int src_h = 0;
  std::string title;
};

// Captures frames from an X11 window and outputs RGB24.
class X11Capture {
 public:
  X11Capture();
  ~X11Capture();

  X11Capture(const X11Capture&) = delete;
  X11Capture& operator=(const X11Capture&) = delete;

  void open_by_id(uint64_t window_id, CaptureConfig cfg);
  void open_by_title_contains(const std::string& title_substr, CaptureConfig cfg);

  [[nodiscard]] WindowInfo info() const;

  // Returns RGB24 frame of size (out_w*out_h*3)
  std::vector<uint8_t> capture_rgb24();

 private:
  struct Impl;
  Impl* impl_ = nullptr;
};

}  // namespace nitrogen_linux
