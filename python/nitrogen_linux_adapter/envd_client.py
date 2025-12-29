from __future__ import annotations

import dataclasses
import socket
import struct
from typing import Optional, Tuple

from PIL import Image


# Must match include/nitrogen_linux/Protocol.h
_SERVER_HELLO = struct.Struct("<8sIIII")
_FRAME_HEADER = struct.Struct("<QII")
_ACTION_MSG = struct.Struct("<IIHhhhh")


@dataclasses.dataclass
class Hello:
    version: int
    obs_w: int
    obs_h: int
    pixfmt: int


class EnvDClient:
    def __init__(self, host: str, port: int):
        self._sock = socket.create_connection((host, port))
        self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        magic, version, w, h, pixfmt = _SERVER_HELLO.unpack(self._recv_exact(_SERVER_HELLO.size))
        if not magic.startswith(b"NGENLNX"):
            raise RuntimeError(f"bad magic: {magic!r}")
        self.hello = Hello(version=version, obs_w=w, obs_h=h, pixfmt=pixfmt)

        self._expected_bytes = self.hello.obs_w * self.hello.obs_h * 3
        self._seq = 1

    def close(self) -> None:
        try:
            self._sock.close()
        except Exception:
            pass

    def _recv_exact(self, n: int) -> bytes:
        buf = bytearray(n)
        view = memoryview(buf)
        off = 0
        while off < n:
            r = self._sock.recv_into(view[off:])
            if r == 0:
                raise RuntimeError("connection closed")
            off += r
        return bytes(buf)

    def send_action_raw(self, buttons_mask: int, lx: int, ly: int, rx: int, ry: int) -> None:
        msg = _ACTION_MSG.pack(1, self._seq, buttons_mask & 0xFFFF, lx, ly, rx, ry)
        self._seq += 1
        self._sock.sendall(msg)

    def recv_frame_rgb(self) -> Tuple[int, int, int, bytes]:
        ts_ns, frame_id, nbytes = _FRAME_HEADER.unpack(self._recv_exact(_FRAME_HEADER.size))
        payload = self._recv_exact(nbytes)
        if len(payload) != self._expected_bytes:
            raise RuntimeError(f"unexpected frame bytes: got={len(payload)} expected={self._expected_bytes}")
        return ts_ns, frame_id, nbytes, payload

    def recv_frame_pil(self) -> Image.Image:
        _, _, _, rgb = self.recv_frame_rgb()
        return Image.frombytes("RGB", (self.hello.obs_w, self.hello.obs_h), rgb)
