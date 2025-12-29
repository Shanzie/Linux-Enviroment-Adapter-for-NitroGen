#pragma once

#include <cstdint>

namespace nitrogen_linux {

// Simple binary protocol (single TCP stream):
// - server -> client: Hello once
// - server -> client: Frame packets
// - client -> server: Action packets

static constexpr uint32_t kProtocolVersion = 1;

enum class PixelFormat : uint32_t {
  RGB24 = 1,
};

#pragma pack(push, 1)
struct ServerHello {
  char magic[8];  // "NGENLNX\0" (7 + null)
  uint32_t version;
  uint32_t obs_w;
  uint32_t obs_h;
  uint32_t pixfmt;  // PixelFormat
};

struct FrameHeader {
  uint64_t timestamp_ns;
  uint32_t frame_id;
  uint32_t bytes;  // payload size in bytes
};

struct ActionMsg {
  uint32_t type;  // 1
  uint32_t seq;
  uint16_t buttons;
  int16_t lx;
  int16_t ly;
  int16_t rx;
  int16_t ry;
};
#pragma pack(pop)

static_assert(sizeof(ServerHello) == 8 + 4 * 4);
static_assert(sizeof(FrameHeader) == 8 + 4 + 4);
static_assert(sizeof(ActionMsg) == 4 + 4 + 2 + 2 * 4);

}  // namespace nitrogen_linux
