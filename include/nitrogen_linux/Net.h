#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace nitrogen_linux {

class TcpSocket {
 public:
  TcpSocket() = default;
  explicit TcpSocket(int fd);
  TcpSocket(const TcpSocket&) = delete;
  TcpSocket& operator=(const TcpSocket&) = delete;
  TcpSocket(TcpSocket&& other) noexcept;
  TcpSocket& operator=(TcpSocket&& other) noexcept;
  ~TcpSocket();

  [[nodiscard]] bool valid() const;
  [[nodiscard]] int fd() const;

  void close();
  void set_nodelay(bool enabled);

  void send_all(const void* data, size_t n);
  void recv_all(void* data, size_t n);

 private:
  int fd_ = -1;
};

class TcpListener {
 public:
  TcpListener() = default;
  TcpListener(const TcpListener&) = delete;
  TcpListener& operator=(const TcpListener&) = delete;
  TcpListener(TcpListener&&) = delete;
  TcpListener& operator=(TcpListener&&) = delete;
  ~TcpListener();

  void bind_and_listen(const std::string& host, uint16_t port, int backlog = 16);
  TcpSocket accept_one();
  void close();

 private:
  int fd_ = -1;
};

}  // namespace nitrogen_linux
