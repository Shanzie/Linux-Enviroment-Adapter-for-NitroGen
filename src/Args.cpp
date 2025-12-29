#include "nitrogen_linux/Args.h"

#include <cstdlib>
#include <iostream>
#include <stdexcept>

namespace nitrogen_linux {

static bool starts_with(const std::string& s, const std::string& prefix) {
  return s.rfind(prefix, 0) == 0;
}

static uint64_t parse_u64(const std::string& s) {
  char* end = nullptr;
  const int base = (starts_with(s, "0x") || starts_with(s, "0X")) ? 16 : 10;
  uint64_t v = std::strtoull(s.c_str(), &end, base);
  if (!end || *end != '\0') {
    throw std::runtime_error("invalid integer: " + s);
  }
  return v;
}

static uint16_t parse_u16(const std::string& s) {
  auto v = parse_u64(s);
  if (v > 65535ULL) {
    throw std::runtime_error("integer out of range: " + s);
  }
  return static_cast<uint16_t>(v);
}

static int parse_i32(const std::string& s) {
  char* end = nullptr;
  long v = std::strtol(s.c_str(), &end, 10);
  if (!end || *end != '\0') {
    throw std::runtime_error("invalid integer: " + s);
  }
  return static_cast<int>(v);
}

[[noreturn]] void print_envd_usage_and_exit(int code) {
  std::cerr
      << "nitrogen_envd (Linux env adapter)\n\n"
      << "Usage:\n"
      << "  nitrogen_envd --listen HOST:PORT [--window-id ID | --title SUBSTR] [options]\n\n"
      << "Required:\n"
      << "  --listen HOST:PORT\n"
      << "  If using X11 backend:\n"
      << "    --window-id ID           X11 window id (decimal or 0x...)\n"
      << "      or\n"
      << "    --title SUBSTR           match first X11 window containing SUBSTR\n\n"
      << "Options:\n"
      << "  --obs-width N            default 256\n"
      << "  --obs-height N           default 256\n"
      << "  --fps N                  capture rate (default 30); 0 = unthrottled\n"
      << "  --backend auto|x11|spectacle   default auto\n"
      << "  --spectacle-mode activewindow|windowundercursor|fullscreen|currentmonitor\n"
      << "  --no-uinput              disable virtual gamepad output\n";
  std::exit(code);
}

[[noreturn]] void print_client_usage_and_exit(int code) {
  std::cerr
      << "nitrogen_client (smoke test client)\n\n"
      << "Usage:\n"
      << "  nitrogen_client --connect HOST:PORT [--frames N] [--write-ppm PREFIX]\n";
  std::exit(code);
}

EnvDArgs parse_envd_args(int argc, char** argv) {
  EnvDArgs out;
  if (argc <= 1) {
    print_envd_usage_and_exit(2);
  }

  for (int i = 1; i < argc; ++i) {
    std::string arg = argv[i];
    auto require_value = [&](const char* flag) -> std::string {
      if (i + 1 >= argc) {
        throw std::runtime_error(std::string("missing value for ") + flag);
      }
      return argv[++i];
    };

    if (arg == "--listen") {
      auto hp = require_value("--listen");
      auto colon = hp.find(':');
      if (colon == std::string::npos) {
        throw std::runtime_error("--listen must be HOST:PORT");
      }
      out.listen_host = hp.substr(0, colon);
      out.listen_port = parse_u16(hp.substr(colon + 1));
    } else if (arg == "--window-id") {
      out.window_id = parse_u64(require_value("--window-id"));
    } else if (arg == "--title") {
      out.window_title_contains = require_value("--title");
    } else if (arg == "--obs-width") {
      out.obs_width = parse_i32(require_value("--obs-width"));
    } else if (arg == "--obs-height") {
      out.obs_height = parse_i32(require_value("--obs-height"));
    } else if (arg == "--fps") {
      out.fps = parse_i32(require_value("--fps"));
    } else if (arg == "--no-uinput") {
      out.enable_uinput = false;
    } else if (arg == "--backend") {
      auto v = require_value("--backend");
      if (v == "auto") {
        out.backend = CaptureBackend::Auto;
      } else if (v == "x11") {
        out.backend = CaptureBackend::X11;
      } else if (v == "spectacle") {
        out.backend = CaptureBackend::Spectacle;
      } else {
        throw std::runtime_error("invalid --backend: " + v);
      }
    } else if (arg == "--spectacle-mode") {
      auto v = require_value("--spectacle-mode");
      if (v == "activewindow") {
        out.spectacle_mode = SpectacleMode::ActiveWindow;
      } else if (v == "windowundercursor") {
        out.spectacle_mode = SpectacleMode::WindowUnderCursor;
      } else if (v == "fullscreen") {
        out.spectacle_mode = SpectacleMode::Fullscreen;
      } else if (v == "currentmonitor") {
        out.spectacle_mode = SpectacleMode::CurrentMonitor;
      } else {
        throw std::runtime_error("invalid --spectacle-mode: " + v);
      }
    } else if (arg == "-h" || arg == "--help") {
      print_envd_usage_and_exit(0);
    } else {
      throw std::runtime_error("unknown arg: " + arg);
    }
  }

  if (out.listen_host.empty() || out.listen_port == 0) {
    throw std::runtime_error("--listen is required");
  }
  if (out.backend != CaptureBackend::Spectacle) {
    if (!out.window_id.has_value() && out.window_title_contains.empty()) {
      throw std::runtime_error("must provide --window-id or --title (or use --backend spectacle)");
    }
  }
  if (out.obs_width <= 0 || out.obs_height <= 0) {
    throw std::runtime_error("obs size must be positive");
  }
  if (out.fps < 0) {
    throw std::runtime_error("fps must be >= 0");
  }
  return out;
}

ClientArgs parse_client_args(int argc, char** argv) {
  ClientArgs out;
  if (argc <= 1) {
    print_client_usage_and_exit(2);
  }

  for (int i = 1; i < argc; ++i) {
    std::string arg = argv[i];
    auto require_value = [&](const char* flag) -> std::string {
      if (i + 1 >= argc) {
        throw std::runtime_error(std::string("missing value for ") + flag);
      }
      return argv[++i];
    };

    if (arg == "--connect") {
      auto hp = require_value("--connect");
      auto colon = hp.find(':');
      if (colon == std::string::npos) {
        throw std::runtime_error("--connect must be HOST:PORT");
      }
      out.host = hp.substr(0, colon);
      out.port = parse_u16(hp.substr(colon + 1));
    } else if (arg == "--frames") {
      out.frames = parse_i32(require_value("--frames"));
    } else if (arg == "--write-ppm") {
      out.write_ppm_prefix = require_value("--write-ppm");
    } else if (arg == "-h" || arg == "--help") {
      print_client_usage_and_exit(0);
    } else {
      throw std::runtime_error("unknown arg: " + arg);
    }
  }

  if (out.frames <= 0) {
    throw std::runtime_error("--frames must be > 0");
  }
  return out;
}

}  // namespace nitrogen_linux
