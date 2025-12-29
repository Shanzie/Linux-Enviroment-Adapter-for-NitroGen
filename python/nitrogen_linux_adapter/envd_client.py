from __future__ import annotations

import dataclasses
import threading
import time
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

        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._latest_frame_id: Optional[int] = None
        self._latest_ts_ns: Optional[int] = None
        self._latest_rgb: Optional[bytes] = None
        self._stop = False
        self._rx_error: Optional[str] = None
        self._rx_thread = threading.Thread(target=self._rx_loop, name="envd-rx", daemon=True)
        self._rx_thread.start()

    def close(self) -> None:
        try:
            with self._lock:
                self._stop = True
                self._cv.notify_all()
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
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
        # sendall is thread-safe enough for our use (single writer in user thread)
        try:
            self._sock.sendall(msg)
        except (BrokenPipeError, ConnectionResetError, OSError) as e:
            # Mark as stopped so waiters wake up, then raise a clearer error.
            with self._lock:
                if self._rx_error is None:
                    self._rx_error = f"send_failed: {type(e).__name__}: {e}".strip(": ")
                self._stop = True
                self._cv.notify_all()
            raise RuntimeError(
                "envd disconnected while sending action; check nitrogen_envd logs (capture errors, window lost)"
            ) from e

    def _rx_loop(self) -> None:
        try:
            while True:
                with self._lock:
                    if self._stop:
                        return

                ts_ns, frame_id, nbytes = _FRAME_HEADER.unpack(self._recv_exact(_FRAME_HEADER.size))
                payload = self._recv_exact(nbytes)
                if len(payload) != self._expected_bytes:
                    continue

                with self._lock:
                    self._latest_ts_ns = int(ts_ns)
                    self._latest_frame_id = int(frame_id)
                    self._latest_rgb = payload
                    self._cv.notify_all()
        except Exception as e:
            with self._lock:
                if self._rx_error is None:
                    # Store a compact reason for surfacing to callers.
                    # Avoid dumping huge traces into logs by default, but keep enough detail.
                    self._rx_error = f"{type(e).__name__}: {e}".strip(": ")
                self._stop = True
                self._cv.notify_all()

    def latest_frame_id(self) -> Optional[int]:
        with self._lock:
            return self._latest_frame_id

    def get_latest_frame_pil(self) -> Optional[Image.Image]:
        with self._lock:
            if self._latest_rgb is None:
                return None
            rgb = self._latest_rgb
        return Image.frombytes("RGB", (self.hello.obs_w, self.hello.obs_h), rgb)

    def wait_for_new_frame_pil(self, last_frame_id: Optional[int], timeout_s: float = 5.0) -> Tuple[Image.Image, int]:
        deadline = time.time() + max(0.0, float(timeout_s))
        with self._lock:
            while True:
                if self._stop:
                    extra = f" ({self._rx_error})" if self._rx_error else ""
                    raise RuntimeError(
                        "envd connection closed" + extra + "; check nitrogen_envd logs and that --listen/--envd ports match"
                    )
                if self._latest_rgb is not None and self._latest_frame_id is not None:
                    if last_frame_id is None or self._latest_frame_id != last_frame_id:
                        rgb = self._latest_rgb
                        fid = self._latest_frame_id
                        break
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise TimeoutError("timed out waiting for a new frame")
                self._cv.wait(timeout=remaining)

        img = Image.frombytes("RGB", (self.hello.obs_w, self.hello.obs_h), rgb)
        return img, int(fid)
