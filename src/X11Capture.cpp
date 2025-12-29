#include "nitrogen_linux/X11Capture.h"

#if NITROGEN_LINUX_WITH_X11

#include <X11/Xatom.h>
#include <X11/Xlib.h>
#include <X11/Xutil.h>

#include <algorithm>
#include <cstring>
#include <stdexcept>

namespace nitrogen_linux {

struct X11Capture::Impl {
  Display* dpy = nullptr;
  ::Window window = 0;
  CaptureConfig cfg{};
  WindowInfo info{};

  static std::string get_window_title(Display* d, ::Window w) {
    Atom net_wm_name = XInternAtom(d, "_NET_WM_NAME", False);
    Atom utf8 = XInternAtom(d, "UTF8_STRING", False);

    XTextProperty prop;
    if (XGetTextProperty(d, w, &prop, net_wm_name) && prop.value) {
      if (prop.encoding == utf8) {
        std::string s(reinterpret_cast<char*>(prop.value), prop.nitems);
        XFree(prop.value);
        return s;
      }
      XFree(prop.value);
    }

    char* name = nullptr;
    if (XFetchName(d, w, &name) > 0 && name) {
      std::string s(name);
      XFree(name);
      return s;
    }
    return {};
  }

  static bool window_matches(Display* d, ::Window w, const std::string& substr) {
    auto title = get_window_title(d, w);
    if (title.empty()) return false;
    return title.find(substr) != std::string::npos;
  }

  static bool find_window_recursive(Display* d, ::Window root, const std::string& substr, ::Window& out) {
    ::Window parent;
    ::Window* children = nullptr;
    unsigned int nchildren = 0;

    if (!XQueryTree(d, root, &root, &parent, &children, &nchildren)) {
      return false;
    }

    bool found = false;
    for (unsigned int i = 0; i < nchildren; ++i) {
      if (window_matches(d, children[i], substr)) {
        out = children[i];
        found = true;
        break;
      }
    }

    if (!found) {
      for (unsigned int i = 0; i < nchildren; ++i) {
        if (find_window_recursive(d, children[i], substr, out)) {
          found = true;
          break;
        }
      }
    }

    if (children) XFree(children);
    return found;
  }

  void open_window(::Window w, CaptureConfig c) {
    if (!dpy) {
      dpy = XOpenDisplay(nullptr);
      if (!dpy) {
        throw std::runtime_error("XOpenDisplay failed");
      }
    }

    window = w;
    cfg = c;

    XWindowAttributes attrs;
    if (!XGetWindowAttributes(dpy, window, &attrs)) {
      throw std::runtime_error("XGetWindowAttributes failed (bad window id?)");
    }

    info.window_id = static_cast<uint64_t>(window);
    info.src_w = attrs.width;
    info.src_h = attrs.height;
    info.title = get_window_title(dpy, window);

    if (info.src_w <= 0 || info.src_h <= 0) {
      throw std::runtime_error("window has invalid geometry");
    }
  }

  static inline uint8_t clamp_u8(int v) {
    return static_cast<uint8_t>(std::max(0, std::min(255, v)));
  }

  static inline int ctz_ul(unsigned long v) {
    if (v == 0) return 0;
    return __builtin_ctzl(v);
  }

  static inline uint8_t unpack_to_u8(unsigned long pixel, unsigned long mask) {
    if (mask == 0) return 0;
    const int shift = ctz_ul(mask);
    const unsigned long maxv = (mask >> shift);
    const unsigned long v = (pixel & mask) >> shift;
    // Scale to 0..255 regardless of mask bit width.
    const unsigned long scaled = (maxv == 0) ? 0 : (v * 255UL) / maxv;
    return static_cast<uint8_t>(scaled & 0xFFU);
  }

  std::vector<uint8_t> capture_rgb24() {
    if (!dpy || !window) {
      throw std::runtime_error("X11Capture not opened");
    }

    XWindowAttributes attrs;
    if (!XGetWindowAttributes(dpy, window, &attrs)) {
      throw std::runtime_error("XGetWindowAttributes failed");
    }

    const int src_w = attrs.width;
    const int src_h = attrs.height;
    if (src_w <= 0 || src_h <= 0) {
      throw std::runtime_error("window size invalid");
    }

    XImage* img = XGetImage(dpy, window, 0, 0, static_cast<unsigned int>(src_w),
                            static_cast<unsigned int>(src_h), AllPlanes, ZPixmap);
    if (!img || !img->data) {
      if (img) XDestroyImage(img);
      throw std::runtime_error("XGetImage failed");
    }

    const int out_w = cfg.out_w;
    const int out_h = cfg.out_h;
    std::vector<uint8_t> out(static_cast<size_t>(out_w) * static_cast<size_t>(out_h) * 3);

    // Nearest-neighbor down/upscale.
    for (int y = 0; y < out_h; ++y) {
      int sy = (static_cast<int64_t>(y) * src_h) / out_h;
      sy = std::max(0, std::min(src_h - 1, sy));
      for (int x = 0; x < out_w; ++x) {
        int sx = (static_cast<int64_t>(x) * src_w) / out_w;
        sx = std::max(0, std::min(src_w - 1, sx));

        const unsigned long pixel = XGetPixel(img, sx, sy);
        const uint8_t r = unpack_to_u8(pixel, img->red_mask);
        const uint8_t g = unpack_to_u8(pixel, img->green_mask);
        const uint8_t b = unpack_to_u8(pixel, img->blue_mask);
        const size_t o = (static_cast<size_t>(y) * out_w + x) * 3;
        out[o + 0] = r;
        out[o + 1] = g;
        out[o + 2] = b;
      }
    }

    XDestroyImage(img);
    return out;
  }
};

X11Capture::X11Capture() : impl_(new Impl) {}
X11Capture::~X11Capture() {
  if (impl_) {
    if (impl_->dpy) {
      XCloseDisplay(impl_->dpy);
      impl_->dpy = nullptr;
    }
    delete impl_;
    impl_ = nullptr;
  }
}

void X11Capture::open_by_id(uint64_t window_id, CaptureConfig cfg) {
  impl_->open_window(static_cast<::Window>(window_id), cfg);
}

void X11Capture::open_by_title_contains(const std::string& title_substr, CaptureConfig cfg) {
  if (!impl_->dpy) {
    impl_->dpy = XOpenDisplay(nullptr);
    if (!impl_->dpy) {
      throw std::runtime_error("XOpenDisplay failed");
    }
  }

  ::Window root = DefaultRootWindow(impl_->dpy);
  ::Window found = 0;
  if (!Impl::find_window_recursive(impl_->dpy, root, title_substr, found)) {
    throw std::runtime_error("no X11 window matched title substring");
  }
  impl_->open_window(found, cfg);
}

WindowInfo X11Capture::info() const { return impl_->info; }

std::vector<uint8_t> X11Capture::capture_rgb24() { return impl_->capture_rgb24(); }

}  // namespace nitrogen_linux

#else

namespace nitrogen_linux {
X11Capture::X11Capture() : impl_(nullptr) {}
X11Capture::~X11Capture() = default;
void X11Capture::open_by_id(uint64_t, CaptureConfig) { throw std::runtime_error("built without X11"); }
void X11Capture::open_by_title_contains(const std::string&, CaptureConfig) { throw std::runtime_error("built without X11"); }
WindowInfo X11Capture::info() const { return {}; }
std::vector<uint8_t> X11Capture::capture_rgb24() { return {}; }
}

#endif
