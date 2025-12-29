#include "nitrogen_linux/SpectacleCapture.h"

#include "nitrogen_linux/Args.h"
#include "nitrogen_linux/X11Capture.h"  // for CaptureConfig

#include <sys/wait.h>
#include <unistd.h>

#include <cerrno>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <stdexcept>

namespace nitrogen_linux {

static void throw_sys(const char* what) {
  throw std::runtime_error(std::string(what) + ": " + std::strerror(errno));
}

void SpectacleCapture::open(CaptureConfig cfg, SpectacleMode mode) {
  // Store config in a stable location (avoid adding another header for now).
  cfg_ = new CaptureConfig(cfg);
  mode_ = mode;
  // Single fixed file path is fine for a single envd.
  path_ = "/tmp/nitrogen_spectacle_frame.ppm";
}

void SpectacleCapture::run_spectacle(SpectacleMode mode, const std::string& out_path) {
  // Exec: spectacle -b -n <modeflag> -o <path>
  const char* mode_flag = "-a";
  switch (mode) {
    case SpectacleMode::ActiveWindow:
      mode_flag = "-a";
      break;
    case SpectacleMode::WindowUnderCursor:
      mode_flag = "-u";
      break;
    case SpectacleMode::Fullscreen:
      mode_flag = "-f";
      break;
    case SpectacleMode::CurrentMonitor:
      mode_flag = "-m";
      break;
  }

  pid_t pid = ::fork();
  if (pid < 0) {
    throw_sys("fork");
  }
  if (pid == 0) {
    // child
    const char* argv[] = {"spectacle", "-b", "-n", mode_flag, "-o", out_path.c_str(), nullptr};
    ::execvp("spectacle", const_cast<char* const*>(argv));
    _exit(127);
  }

  int status = 0;
  if (::waitpid(pid, &status, 0) < 0) {
    throw_sys("waitpid");
  }
  if (!WIFEXITED(status) || WEXITSTATUS(status) != 0) {
    throw std::runtime_error("spectacle failed (non-zero exit)");
  }
}

static void skip_ws_and_comments(std::istream& in) {
  while (true) {
    int c = in.peek();
    while (c == ' ' || c == '\n' || c == '\r' || c == '\t') {
      in.get();
      c = in.peek();
    }
    if (c == '#') {
      std::string line;
      std::getline(in, line);
      continue;
    }
    break;
  }
}

std::vector<uint8_t> SpectacleCapture::read_ppm_rgb24(const std::string& path, int& w, int& h) {
  std::ifstream f(path, std::ios::binary);
  if (!f) {
    throw std::runtime_error("failed to open PPM: " + path);
  }

  std::string magic;
  f >> magic;
  if (magic != "P6") {
    throw std::runtime_error("PPM must be P6");
  }

  skip_ws_and_comments(f);
  f >> w;
  skip_ws_and_comments(f);
  f >> h;
  skip_ws_and_comments(f);
  int maxv = 0;
  f >> maxv;
  if (maxv != 255) {
    throw std::runtime_error("PPM maxval must be 255");
  }
  // Consume single whitespace after header.
  f.get();

  if (w <= 0 || h <= 0) {
    throw std::runtime_error("PPM invalid dims");
  }

  const size_t bytes = static_cast<size_t>(w) * static_cast<size_t>(h) * 3;
  std::vector<uint8_t> rgb(bytes);
  f.read(reinterpret_cast<char*>(rgb.data()), static_cast<std::streamsize>(bytes));
  if (static_cast<size_t>(f.gcount()) != bytes) {
    throw std::runtime_error("PPM truncated");
  }
  return rgb;
}

std::vector<uint8_t> SpectacleCapture::resize_nearest_rgb24(const std::vector<uint8_t>& in, int in_w, int in_h,
                                                            int out_w, int out_h) {
  std::vector<uint8_t> out(static_cast<size_t>(out_w) * static_cast<size_t>(out_h) * 3);
  for (int y = 0; y < out_h; ++y) {
    int sy = (static_cast<int64_t>(y) * in_h) / out_h;
    if (sy < 0) sy = 0;
    if (sy >= in_h) sy = in_h - 1;
    for (int x = 0; x < out_w; ++x) {
      int sx = (static_cast<int64_t>(x) * in_w) / out_w;
      if (sx < 0) sx = 0;
      if (sx >= in_w) sx = in_w - 1;
      const size_t si = (static_cast<size_t>(sy) * static_cast<size_t>(in_w) + static_cast<size_t>(sx)) * 3;
      const size_t di = (static_cast<size_t>(y) * static_cast<size_t>(out_w) + static_cast<size_t>(x)) * 3;
      out[di + 0] = in[si + 0];
      out[di + 1] = in[si + 1];
      out[di + 2] = in[si + 2];
    }
  }
  return out;
}

std::vector<uint8_t> SpectacleCapture::capture_rgb24() {
  if (!cfg_) {
    throw std::runtime_error("SpectacleCapture not opened");
  }

  run_spectacle(mode_, path_);

  int w = 0;
  int h = 0;
  auto rgb = read_ppm_rgb24(path_, w, h);
  return resize_nearest_rgb24(rgb, w, h, cfg_->out_w, cfg_->out_h);
}

}  // namespace nitrogen_linux
