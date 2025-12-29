#pragma once

#include <cstdint>
#include <optional>
#include <string>

namespace nitrogen_linux {

enum class CaptureBackend {
  Auto,
  X11,
  Spectacle,
};

enum class SpectacleMode {
  ActiveWindow,
  WindowUnderCursor,
  Fullscreen,
  CurrentMonitor,
};

struct EnvDArgs {
  std::string listen_host = "127.0.0.1";
  uint16_t listen_port = 5555;

  // X11 window selection
  // Supports: decimal or hex (0x...)
  std::optional<uint64_t> window_id;
  std::string window_title_contains;

  int obs_width = 256;
  int obs_height = 256;
  int fps = 30;

  bool enable_uinput = true;

  CaptureBackend backend = CaptureBackend::Auto;
  // Only used when backend is Spectacle or Auto falls back to Spectacle.
  // Default chosen to minimize friction on KDE Wayland.
  SpectacleMode spectacle_mode = SpectacleMode::ActiveWindow;
};

struct ClientArgs {
  std::string host = "127.0.0.1";
  uint16_t port = 5555;
  int frames = 30;
  std::string write_ppm_prefix;
};

EnvDArgs parse_envd_args(int argc, char** argv);
ClientArgs parse_client_args(int argc, char** argv);

[[noreturn]] void print_envd_usage_and_exit(int code);
[[noreturn]] void print_client_usage_and_exit(int code);

}  // namespace nitrogen_linux
