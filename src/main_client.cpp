#include "nitrogen_linux/Args.h"
#include "nitrogen_linux/Net.h"
#include "nitrogen_linux/Protocol.h"

#include <arpa/inet.h>
#include <netdb.h>
#include <sys/socket.h>
#include <unistd.h>

#include <cerrno>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

namespace nl = nitrogen_linux;

static void write_ppm(const std::string& path, uint32_t w, uint32_t h, const std::vector<uint8_t>& rgb) {
  std::ofstream f(path, std::ios::binary);
  f << "P6\n" << w << " " << h << "\n255\n";
  f.write(reinterpret_cast<const char*>(rgb.data()), static_cast<std::streamsize>(rgb.size()));
}

static nl::TcpSocket connect_tcp(const std::string& host, uint16_t port) {
  addrinfo hints{};
  hints.ai_family = AF_UNSPEC;
  hints.ai_socktype = SOCK_STREAM;

  addrinfo* res = nullptr;
  const std::string port_s = std::to_string(port);
  int rc = ::getaddrinfo(host.c_str(), port_s.c_str(), &hints, &res);
  if (rc != 0) {
    throw std::runtime_error(std::string("getaddrinfo: ") + gai_strerror(rc));
  }

  int last_err = 0;
  int fd = -1;
  for (addrinfo* it = res; it; it = it->ai_next) {
    fd = ::socket(it->ai_family, it->ai_socktype, it->ai_protocol);
    if (fd < 0) {
      last_err = errno;
      continue;
    }
    if (::connect(fd, it->ai_addr, it->ai_addrlen) == 0) {
      break;
    }
    last_err = errno;
    ::close(fd);
    fd = -1;
  }

  ::freeaddrinfo(res);

  if (fd < 0) {
    errno = last_err;
    throw std::runtime_error(std::string("connect: ") + std::strerror(errno));
  }

  nl::TcpSocket s(fd);
  s.set_nodelay(true);
  return s;
}

int main(int argc, char** argv) {
  nl::ClientArgs args;
  try {
    args = nl::parse_client_args(argc, argv);
  } catch (const std::exception& e) {
    std::cerr << "arg error: " << e.what() << "\n";
    nl::print_client_usage_and_exit(2);
  }

  nl::TcpSocket sock;
  try {
    sock = connect_tcp(args.host, args.port);
  } catch (const std::exception& e) {
    std::cerr << "connect failed: " << e.what() << "\n";
    return 2;
  }

  nl::ServerHello hello{};
  sock.recv_all(&hello, sizeof(hello));

  if (std::memcmp(hello.magic, "NGENLNX", 6) != 0) {
    std::cerr << "bad magic\n";
    return 2;
  }

  std::cerr << "Connected. protocol=" << hello.version << " obs=" << hello.obs_w << "x" << hello.obs_h
            << " pixfmt=" << hello.pixfmt << "\n";

  const size_t expected = static_cast<size_t>(hello.obs_w) * static_cast<size_t>(hello.obs_h) * 3;
  uint32_t action_seq = 1;

  for (int i = 0; i < args.frames; ++i) {
    // Send a neutral action message each iteration (so the server's action recv loop stays active)
    nl::ActionMsg am{};
    am.type = 1;
    am.seq = action_seq++;
    am.buttons = 0;
    am.lx = am.ly = am.rx = am.ry = 0;
    sock.send_all(&am, sizeof(am));

    nl::FrameHeader fh{};
    sock.recv_all(&fh, sizeof(fh));

    std::vector<uint8_t> rgb(fh.bytes);
    sock.recv_all(rgb.data(), rgb.size());

    if (rgb.size() != expected) {
      std::cerr << "frame " << fh.frame_id << " unexpected bytes=" << rgb.size() << " expected=" << expected << "\n";
      continue;
    }

    if (!args.write_ppm_prefix.empty()) {
      char buf[256];
      std::snprintf(buf, sizeof(buf), "%s_%04d.ppm", args.write_ppm_prefix.c_str(), i);
      write_ppm(buf, hello.obs_w, hello.obs_h, rgb);
    }

    std::cerr << "frame " << fh.frame_id << " ts=" << fh.timestamp_ns << " bytes=" << fh.bytes << "\n";
  }

  return 0;
}
