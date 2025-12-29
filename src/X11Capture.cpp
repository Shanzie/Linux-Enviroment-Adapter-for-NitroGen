#include "nitrogen_linux/X11Capture.h"

#if NITROGEN_LINUX_WITH_X11

#include <X11/Xatom.h>
#include <X11/Xlib.h>
#include <X11/Xutil.h>

#include <algorithm>
#include <cstring>
#include <stdexcept>

namespace nitrogen_linux {

namespace {

struct XErrInfo {
  bool has = false;
  int error_code = 0;
  int request_code = 0;
  int minor_code = 0;
  unsigned long resourceid = 0;
};

// Xlib error handlers are global to the process. We keep state in TLS so we can
// attribute errors to the capture call that triggered them.
thread_local XErrInfo* g_tls_xerr = nullptr;

int x11_error_handler(Display*, XErrorEvent* ev) {
  if (g_tls_xerr && ev) {
    g_tls_xerr->has = true;
    g_tls_xerr->error_code = ev->error_code;
    g_tls_xerr->request_code = ev->request_code;
    g_tls_xerr->minor_code = ev->minor_code;
    g_tls_xerr->resourceid = ev->resourceid;
  }
  // Returning 0 tells Xlib we've handled it; do not abort the process.
  return 0;
}

const char* xerr_name(int code) {
  switch (code) {
    case BadMatch:
      return "BadMatch";
    case BadDrawable:
      return "BadDrawable";
    case BadWindow:
      return "BadWindow";
    default:
      return "XError";
  }
}

}  // namespace

struct X11Capture::Impl {
  Display* dpy = nullptr;
  ::Window window = 0;
  CaptureConfig cfg{};
  WindowInfo info{};
  bool error_handler_installed = false;

  struct BestWin {
    ::Window w = 0;
    int area = -1;
    int width = 0;
    int height = 0;
  };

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

  static void pick_best_viewable_inputoutput(Display* d, ::Window root, BestWin& best) {
    XWindowAttributes attrs;
    if (!XGetWindowAttributes(d, root, &attrs)) {
      return;
    }

    // Prefer real drawable windows.
    // Many toolkits create tiny wrapper or InputOnly windows (e.g. AppImage runners);
    // capturing those will fail with BadMatch on XGetImage.
    const bool ok_class = (attrs.c_class == InputOutput);
    const bool ok_viewable = (attrs.map_state == IsViewable);
    const int w = attrs.width;
    const int h = attrs.height;
    const int area = (w > 0 && h > 0) ? (w * h) : -1;
    if (ok_class && ok_viewable && area > best.area) {
      best.w = root;
      best.area = area;
      best.width = w;
      best.height = h;
    }

    ::Window parent;
    ::Window* children = nullptr;
    unsigned int nchildren = 0;
    ::Window real_root = root;
    if (!XQueryTree(d, root, &real_root, &parent, &children, &nchildren)) {
      return;
    }

    for (unsigned int i = 0; i < nchildren; ++i) {
      pick_best_viewable_inputoutput(d, children[i], best);
    }
    if (children) XFree(children);
  }

  static std::optional<long> get_window_pid(Display* d, ::Window w) {
    Atom pid_atom = XInternAtom(d, "_NET_WM_PID", True);
    if (pid_atom == None) {
      return std::nullopt;
    }

    Atom actual_type = None;
    int actual_format = 0;
    unsigned long nitems = 0;
    unsigned long bytes_after = 0;
    unsigned char* prop = nullptr;
    const int rc = XGetWindowProperty(
        d,
        w,
        pid_atom,
        0,
        1,
        False,
        AnyPropertyType,
        &actual_type,
        &actual_format,
        &nitems,
        &bytes_after,
        &prop);
    if (rc != Success || !prop || nitems < 1) {
      if (prop) XFree(prop);
      return std::nullopt;
    }
    long pid = 0;
    // Typically CARDINAL (32-bit). Be defensive.
    if (actual_format == 32) {
      pid = *reinterpret_cast<long*>(prop);
    } else if (actual_format == 16) {
      pid = *reinterpret_cast<unsigned short*>(prop);
    } else if (actual_format == 8) {
      pid = *reinterpret_cast<unsigned char*>(prop);
    }
    XFree(prop);
    if (pid <= 0) {
      return std::nullopt;
    }
    return pid;
  }

  static void pick_best_viewable_inputoutput_by_pid(Display* d, ::Window root, long pid, BestWin& best) {
    // Traverse full window tree starting at root.
    // Prefer windows with matching _NET_WM_PID.
    XWindowAttributes attrs;
    if (XGetWindowAttributes(d, root, &attrs)) {
      const bool ok_class = (attrs.c_class == InputOutput);
      const bool ok_viewable = (attrs.map_state == IsViewable);
      const int w = attrs.width;
      const int h = attrs.height;
      const int area = (w > 0 && h > 0) ? (w * h) : -1;
      if (ok_class && ok_viewable && area > best.area) {
        auto wp = get_window_pid(d, root);
        if (wp.has_value() && *wp == pid) {
          best.w = root;
          best.area = area;
          best.width = w;
          best.height = h;
        }
      }
    }

    ::Window parent;
    ::Window* children = nullptr;
    unsigned int nchildren = 0;
    ::Window real_root = root;
    if (!XQueryTree(d, root, &real_root, &parent, &children, &nchildren)) {
      return;
    }

    for (unsigned int i = 0; i < nchildren; ++i) {
      pick_best_viewable_inputoutput_by_pid(d, children[i], pid, best);
    }
    if (children) XFree(children);
  }

  void open_window(::Window w, CaptureConfig c) {
    if (!dpy) {
      dpy = XOpenDisplay(nullptr);
      if (!dpy) {
        throw std::runtime_error("XOpenDisplay failed");
      }
    }

    if (!error_handler_installed) {
      XSetErrorHandler(&x11_error_handler);
      error_handler_installed = true;
    }

    // If the provided window is a wrapper (InputOnly/tiny), pick a better capture target.
    // First try within its subtree.
    ::Window chosen = w;
    BestWin best;
    pick_best_viewable_inputoutput(dpy, w, best);
    if (best.w != 0) {
      chosen = best.w;
    } else {
      // If the real drawable isn't a child (common with AppImage runners / wrapper windows),
      // fall back to selecting the largest viewable window belonging to the same PID.
      auto pid = get_window_pid(dpy, w);
      if (pid.has_value()) {
        BestWin best_pid;
        ::Window root = DefaultRootWindow(dpy);
        pick_best_viewable_inputoutput_by_pid(dpy, root, *pid, best_pid);
        if (best_pid.w != 0) {
          chosen = best_pid.w;
        }
      }
    }

    window = chosen;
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

    if (attrs.c_class != InputOutput) {
      throw std::runtime_error("target window is not InputOutput (non-drawable)");
    }
    if (attrs.map_state != IsViewable) {
      throw std::runtime_error("target window is not viewable (unmapped/hidden)");
    }

    const int src_w = attrs.width;
    const int src_h = attrs.height;
    if (src_w <= 0 || src_h <= 0) {
      throw std::runtime_error("window size invalid");
    }

    // XGetImage may trigger an async XError (BadMatch/BadDrawable) which would
    // normally terminate the process. Capture it and turn it into an exception.
    XErrInfo xerr;
    g_tls_xerr = &xerr;
    XSync(dpy, False);
    XImage* img = XGetImage(dpy, window, 0, 0, static_cast<unsigned int>(src_w),
                            static_cast<unsigned int>(src_h), AllPlanes, ZPixmap);
    XSync(dpy, False);
    g_tls_xerr = nullptr;

    if (xerr.has) {
      if (img) XDestroyImage(img);
      throw std::runtime_error(std::string("XGetImage XError: ") + xerr_name(xerr.error_code) +
                               " req=" + std::to_string(xerr.request_code) +
                               " minor=" + std::to_string(xerr.minor_code));
    }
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
