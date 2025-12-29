from __future__ import annotations

import pickle
from typing import Any, Dict, Optional

import zmq


class NitroGenZmqClient:
    """ZMQ REQ client matching NitroGen serve.py / inference_client.py."""

    def __init__(self, host: str = "127.0.0.1", port: int = 5555, timeout_ms: int = 30000):
        self._ctx = zmq.Context.instance()
        self._sock = self._ctx.socket(zmq.REQ)
        self._sock.connect(f"tcp://{host}:{port}")
        self._sock.rcvtimeo = timeout_ms
        self._sock.sndtimeo = timeout_ms

    def close(self) -> None:
        try:
            self._sock.close(0)
        except Exception:
            pass

    def _call(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        self._sock.send(pickle.dumps(payload, protocol=pickle.HIGHEST_PROTOCOL))
        resp = pickle.loads(self._sock.recv())
        if not isinstance(resp, dict):
            raise RuntimeError(f"bad response type: {type(resp)}")
        if resp.get("status") != "ok":
            raise RuntimeError(f"server error: {resp}")
        return resp

    def reset(self) -> None:
        self._call({"type": "reset"})

    def info(self) -> Dict[str, Any]:
        return self._call({"type": "info"}).get("info", {})

    def predict(self, image_obj: Any) -> Dict[str, Any]:
        return self._call({"type": "predict", "image": image_obj}).get("pred", {})
