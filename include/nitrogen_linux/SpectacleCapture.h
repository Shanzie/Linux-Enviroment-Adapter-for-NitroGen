#pragma once

#include <cstdint>
#include <string>
#include <vector>
#include "nitrogen_linux/Args.h"

namespace nitrogen_linux {

struct CaptureConfig;


// Wayland-friendly capture backend that shells out to KDE Spectacle.
// This works on KDE Plasma Wayland without needing PipeWire dev headers.
class SpectacleCapture {
 public:
  SpectacleCapture() = default;

  void open(CaptureConfig cfg, SpectacleMode mode);

  // Returns RGB24 frame of size (out_w*out_h*3)
  std::vector<uint8_t> capture_rgb24();

 private:
  CaptureConfig* cfg_ = nullptr;
  SpectacleMode mode_ = SpectacleMode::ActiveWindow;
  std::string path_;

  static void run_spectacle(SpectacleMode mode, const std::string& out_path);
  static std::vector<uint8_t> read_ppm_rgb24(const std::string& path, int& w, int& h);
  static std::vector<uint8_t> resize_nearest_rgb24(const std::vector<uint8_t>& in, int in_w, int in_h, int out_w,
                                                   int out_h);
};

}  // namespace nitrogen_linux
