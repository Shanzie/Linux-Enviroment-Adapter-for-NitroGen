#include "nitrogen_linux/Net.h"

#include <arpa/inet.h>
#include <netdb.h>
#include <netinet/tcp.h>
#include <sys/socket.h>
#include <sys/types.h>
#include <unistd.h>

#include <cerrno>
#include <cstring>
#include <stdexcept>

namespace nitrogen_linux {

static void throw_sys(const char* what) {
  throw std::runtime_error(std::string(what) + ": " + std::strerror(errno));
}

TcpSocket::TcpSocket(int fd) : fd_(fd) {}

TcpSocket::TcpSocket(TcpSocket&& other) noexcept : fd_(other.fd_) {
  other.fd_ = -1;
}

TcpSocket& TcpSocket::operator=(TcpSocket&& other) noexcept {
  if (this != &other) {
    close();
    fd_ = other.fd_;
    other.fd_ = -1;
  }
  return *this;
}

TcpSocket::~TcpSocket() { close(); }

bool TcpSocket::valid() const { return fd_ >= 0; }
int TcpSocket::fd() const { return fd_; }

void TcpSocket::close() {
  if (fd_ >= 0) {
    ::close(fd_);
    fd_ = -1;
  }
}

void TcpSocket::set_nodelay(bool enabled) {
  int v = enabled ? 1 : 0;
  if (::setsockopt(fd_, IPPROTO_TCP, TCP_NODELAY, &v, sizeof(v)) != 0) {
    throw_sys("setsockopt(TCP_NODELAY)");
  }
}

void TcpSocket::send_all(const void* data, size_t n) {
  const uint8_t* p = static_cast<const uint8_t*>(data);
  size_t off = 0;
  while (off < n) {
    ssize_t w = ::send(fd_, p + off, n - off, MSG_NOSIGNAL);
    if (w < 0) {
      if (errno == EINTR) continue;
      throw_sys("send");
    }
    if (w == 0) {
      throw std::runtime_error("send: connection closed");
    }
    off += static_cast<size_t>(w);
  }
}

void TcpSocket::recv_all(void* data, size_t n) {
  uint8_t* p = static_cast<uint8_t*>(data);
  size_t off = 0;
  while (off < n) {
    ssize_t r = ::recv(fd_, p + off, n - off, 0);
    if (r < 0) {
      if (errno == EINTR) continue;
      throw_sys("recv");
    }
    if (r == 0) {
      throw std::runtime_error("recv: connection closed");
    }
    off += static_cast<size_t>(r);
  }
}

TcpListener::~TcpListener() { close(); }

void TcpListener::close() {
  if (fd_ >= 0) {
    ::close(fd_);
    fd_ = -1;
  }
}

void TcpListener::bind_and_listen(const std::string& host, uint16_t port, int backlog) {
  close();

  addrinfo hints{};
  hints.ai_family = AF_UNSPEC;
  hints.ai_socktype = SOCK_STREAM;
  hints.ai_flags = AI_PASSIVE;

  addrinfo* res = nullptr;
  const std::string port_s = std::to_string(port);
  int rc = ::getaddrinfo(host.c_str(), port_s.c_str(), &hints, &res);
  if (rc != 0) {
    throw std::runtime_error(std::string("getaddrinfo: ") + gai_strerror(rc));
  }

  int last_err = 0;
  for (addrinfo* it = res; it; it = it->ai_next) {
    int fd = ::socket(it->ai_family, it->ai_socktype, it->ai_protocol);
    if (fd < 0) {
      last_err = errno;
      continue;
    }

    int one = 1;
    ::setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));

    if (::bind(fd, it->ai_addr, it->ai_addrlen) != 0) {
      last_err = errno;
      ::close(fd);
      continue;
    }

    if (::listen(fd, backlog) != 0) {
      last_err = errno;
      ::close(fd);
      continue;
    }

    fd_ = fd;
    break;
  }

  ::freeaddrinfo(res);

  if (fd_ < 0) {
    errno = last_err;
    throw_sys("bind/listen");
  }
}

TcpSocket TcpListener::accept_one() {
  if (fd_ < 0) {
    throw std::runtime_error("listener not open");
  }
  int fd = ::accept(fd_, nullptr, nullptr);
  if (fd < 0) {
    throw_sys("accept");
  }
  return TcpSocket(fd);
}

}  // namespace nitrogen_linux
