#include "nitrogen_linux/Args.h"
#include "nitrogen_linux/Clock.h"
#include "nitrogen_linux/Net.h"
#include "nitrogen_linux/Protocol.h"
#include "nitrogen_linux/UInputGamepad.h"
#include "nitrogen_linux/X11Capture.h"
#include "nitrogen_linux/SpectacleCapture.h"

#include <atomic>
#include <chrono>
#include <cstring>
#include <iostream>
#include <thread>

namespace nl = nitrogen_linux;

static nl::ServerHello make_hello(uint32_t w, uint32_t h) {
  nl::ServerHello hello{};
  std::memset(&hello, 0, sizeof(hello));
  std::memcpy(hello.magic, "NGENLNX", 7);
  hello.magic[7] = '\0';
  hello.version = nl::kProtocolVersion;
  hello.obs_w = w;
  hello.obs_h = h;
  hello.pixfmt = static_cast<uint32_t>(nl::PixelFormat::RGB24);
  return hello;
}

int main(int argc, char** argv) {
  nl::EnvDArgs args;
  try {
    args = nl::parse_envd_args(argc, argv);
  } catch (const std::exception& e) {
    std::cerr << "arg error: " << e.what() << "\n";
    nl::print_envd_usage_and_exit(2);
  }

  nl::CaptureConfig cfg;
  cfg.out_w = args.obs_width;
  cfg.out_h = args.obs_height;

  const char* session = std::getenv("XDG_SESSION_TYPE");
  const bool is_wayland = session && std::string(session) == "wayland";

  bool use_x11 = (args.backend == nl::CaptureBackend::X11);
  bool use_spectacle = (args.backend == nl::CaptureBackend::Spectacle);
  if (args.backend == nl::CaptureBackend::Auto) {
    // Prefer X11 when explicit window id is given (XWayland windows) or when under X11 session.
    if (args.window_id.has_value() || !is_wayland) {
      use_x11 = true;
    } else {
      use_spectacle = true;
    }
  }

  nl::X11Capture x11;
  nl::SpectacleCapture spec;
  nl::WindowInfo win{};

  if (use_x11) {
#if !NITROGEN_LINUX_WITH_X11
    std::cerr << "This build does not include X11 support (NITROGEN_LINUX_WITH_X11=OFF).\n";
    return 2;
#else
    try {
      if (args.window_id.has_value()) {
        x11.open_by_id(*args.window_id, cfg);
      } else {
        x11.open_by_title_contains(args.window_title_contains, cfg);
      }
      win = x11.info();
      std::cerr << "Capturing X11 window 0x" << std::hex << win.window_id << std::dec
                << " (" << win.src_w << "x" << win.src_h << ") title='" << win.title << "'\n";
    } catch (const std::exception& e) {
      if (args.backend == nl::CaptureBackend::Auto && is_wayland) {
        std::cerr << "X11 capture init failed under Wayland; falling back to Spectacle: " << e.what() << "\n";
        use_x11 = false;
        use_spectacle = true;
      } else {
        std::cerr << "capture init failed: " << e.what() << "\n";
        return 2;
      }
    }
#endif
  }

  if (use_spectacle) {
    spec.open(cfg, args.spectacle_mode);
    std::cerr << "Capturing via Spectacle (Wayland-friendly).\n";
    if (!args.window_title_contains.empty() || args.window_id.has_value()) {
      std::cerr << "Note: Spectacle backend cannot target a title/id; it captures the active window (or configured mode).\n";
    }
  }

  nl::UInputGamepad gamepad;
  if (!args.enable_uinput) {
    std::cerr << "uinput disabled\n";
  } else {
    try {
      gamepad.open();
      std::cerr << "Created virtual uinput controller (nitrogen-virtual-gamepad)\n";
    } catch (const std::exception& e) {
      std::cerr << "Failed to create virtual uinput controller: " << e.what() << "\n";
      std::cerr << "Tips:\n"
                << "- Ensure /dev/uinput exists (sudo modprobe uinput)\n"
                << "- Ensure your user can open /dev/uinput (udev rule) or try sudo\n";
      return 2;
    }
  }

  nl::TcpListener listener;
  try {
    listener.bind_and_listen(args.listen_host, args.listen_port);
  } catch (const std::exception& e) {
    std::cerr << "listen failed: " << e.what() << "\n";
    return 2;
  }

  std::cerr << "Listening on " << args.listen_host << ":" << args.listen_port << " ...\n";
  nl::TcpSocket client;

  try {
    client = listener.accept_one();
    client.set_nodelay(true);
  } catch (const std::exception& e) {
    std::cerr << "accept failed: " << e.what() << "\n";
    return 2;
  }

  std::cerr << "Client connected\n";

  const auto hello = make_hello(static_cast<uint32_t>(args.obs_width), static_cast<uint32_t>(args.obs_height));
  try {
    client.send_all(&hello, sizeof(hello));
  } catch (const std::exception& e) {
    std::cerr << "send hello failed: " << e.what() << "\n";
    return 2;
  }

  std::atomic<bool> stop{false};
  std::atomic<uint32_t> action_seq{0};
  nl::Action latest_action{};

  std::thread action_thread([&] {
    try {
      while (!stop.load()) {
        nl::ActionMsg msg{};
        client.recv_all(&msg, sizeof(msg));
        if (msg.type != 1) {
          continue;
        }
        nl::Action a;
        a.buttons = msg.buttons;
        a.lx = msg.lx;
        a.ly = msg.ly;
        a.rx = msg.rx;
        a.ry = msg.ry;
        latest_action = a;
        action_seq.store(msg.seq);

#if NITROGEN_LINUX_WITH_UINPUT
        if (args.enable_uinput) {
          gamepad.apply(a);
        }
#endif
      }
    } catch (const std::exception& e) {
      if (!stop.load()) {
        std::cerr << "action thread exiting: " << e.what() << "\n";
      }
      stop.store(true);
    }
  });

  uint32_t frame_id = 0;
  uint64_t next_tick = nl::now_ns();
  const uint64_t frame_period_ns = (args.fps > 0) ? (1000000000ULL / static_cast<uint64_t>(args.fps)) : 0ULL;

  try {
    while (!stop.load()) {
      if (args.fps > 0) {
        const uint64_t now = nl::now_ns();
        if (now < next_tick) {
          std::this_thread::sleep_for(std::chrono::nanoseconds(next_tick - now));
        }
        next_tick += frame_period_ns;
      }

      std::vector<uint8_t> rgb;
      if (use_x11) {
        rgb = x11.capture_rgb24();
      } else {
        rgb = spec.capture_rgb24();
      }

      nl::FrameHeader fh{};
      fh.timestamp_ns = nl::now_ns();
      fh.frame_id = frame_id++;
      fh.bytes = static_cast<uint32_t>(rgb.size());

      client.send_all(&fh, sizeof(fh));
      client.send_all(rgb.data(), rgb.size());
    }
  } catch (const std::exception& e) {
    std::cerr << "main loop exiting: " << e.what() << "\n";
    stop.store(true);
  }

  try {
    client.close();
    listener.close();
  } catch (...) {
  }

  if (action_thread.joinable()) {
    action_thread.join();
  }

  return 0;
}
