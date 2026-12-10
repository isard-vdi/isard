# SPDX-License-Identifier: AGPL-3.0-or-later

"""A minimal stdlib RFB client through isard-websockify, as noVNC opens it: VNC auth, keys, pointer."""

from __future__ import annotations

import base64
import os
import socket
import ssl
import struct
import time

# X11 keysyms for the characters the input tests type
KEYSYM_RETURN = 0xFF0D
KEYSYM_SHIFT_L = 0xFFE1

# fmt: off
_PC1 = [57, 49, 41, 33, 25, 17, 9, 1, 58, 50, 42, 34, 26, 18, 10, 2, 59, 51, 43, 35, 27, 19, 11, 3,
        60, 52, 44, 36, 63, 55, 47, 39, 31, 23, 15, 7, 62, 54, 46, 38, 30, 22, 14, 6, 61, 53, 45, 37,
        29, 21, 13, 5, 28, 20, 12, 4]
_PC2 = [14, 17, 11, 24, 1, 5, 3, 28, 15, 6, 21, 10, 23, 19, 12, 4, 26, 8, 16, 7, 27, 20, 13, 2,
        41, 52, 31, 37, 47, 55, 30, 40, 51, 45, 33, 48, 44, 49, 39, 56, 34, 53, 46, 42, 50, 36, 29, 32]
_SHIFTS = [1, 1, 2, 2, 2, 2, 2, 2, 1, 2, 2, 2, 2, 2, 2, 1]
_IP = [58, 50, 42, 34, 26, 18, 10, 2, 60, 52, 44, 36, 28, 20, 12, 4, 62, 54, 46, 38, 30, 22, 14, 6,
       64, 56, 48, 40, 32, 24, 16, 8, 57, 49, 41, 33, 25, 17, 9, 1, 59, 51, 43, 35, 27, 19, 11, 3,
       61, 53, 45, 37, 29, 21, 13, 5, 63, 55, 47, 39, 31, 23, 15, 7]
_FP = [_IP.index(i) + 1 for i in range(1, 65)]
_E = [32, 1, 2, 3, 4, 5, 4, 5, 6, 7, 8, 9, 8, 9, 10, 11, 12, 13, 12, 13, 14, 15, 16, 17,
      16, 17, 18, 19, 20, 21, 20, 21, 22, 23, 24, 25, 24, 25, 26, 27, 28, 29, 28, 29, 30, 31, 32, 1]
_P = [16, 7, 20, 21, 29, 12, 28, 17, 1, 15, 23, 26, 5, 18, 31, 10, 2, 8, 24, 14, 32, 27, 3, 9,
      19, 13, 30, 6, 22, 11, 4, 25]
_S = [
    [14, 4, 13, 1, 2, 15, 11, 8, 3, 10, 6, 12, 5, 9, 0, 7, 0, 15, 7, 4, 14, 2, 13, 1, 10, 6, 12, 11, 9, 5, 3, 8,
     4, 1, 14, 8, 13, 6, 2, 11, 15, 12, 9, 7, 3, 10, 5, 0, 15, 12, 8, 2, 4, 9, 1, 7, 5, 11, 3, 14, 10, 0, 6, 13],
    [15, 1, 8, 14, 6, 11, 3, 4, 9, 7, 2, 13, 12, 0, 5, 10, 3, 13, 4, 7, 15, 2, 8, 14, 12, 0, 1, 10, 6, 9, 11, 5,
     0, 14, 7, 11, 10, 4, 13, 1, 5, 8, 12, 6, 9, 3, 2, 15, 13, 8, 10, 1, 3, 15, 4, 2, 11, 6, 7, 12, 0, 5, 14, 9],
    [10, 0, 9, 14, 6, 3, 15, 5, 1, 13, 12, 7, 11, 4, 2, 8, 13, 7, 0, 9, 3, 4, 6, 10, 2, 8, 5, 14, 12, 11, 15, 1,
     13, 6, 4, 9, 8, 15, 3, 0, 11, 1, 2, 12, 5, 10, 14, 7, 1, 10, 13, 0, 6, 9, 8, 7, 4, 15, 14, 3, 11, 5, 2, 12],
    [7, 13, 14, 3, 0, 6, 9, 10, 1, 2, 8, 5, 11, 12, 4, 15, 13, 8, 11, 5, 6, 15, 0, 3, 4, 7, 2, 12, 1, 10, 14, 9,
     10, 6, 9, 0, 12, 11, 7, 13, 15, 1, 3, 14, 5, 2, 8, 4, 3, 15, 0, 6, 10, 1, 13, 8, 9, 4, 5, 11, 12, 7, 2, 14],
    [2, 12, 4, 1, 7, 10, 11, 6, 8, 5, 3, 15, 13, 0, 14, 9, 14, 11, 2, 12, 4, 7, 13, 1, 5, 0, 15, 10, 3, 9, 8, 6,
     4, 2, 1, 11, 10, 13, 7, 8, 15, 9, 12, 5, 6, 3, 0, 14, 11, 8, 12, 7, 1, 14, 2, 13, 6, 15, 0, 9, 10, 4, 5, 3],
    [12, 1, 10, 15, 9, 2, 6, 8, 0, 13, 3, 4, 14, 7, 5, 11, 10, 15, 4, 2, 7, 12, 9, 5, 6, 1, 13, 14, 0, 11, 3, 8,
     9, 14, 15, 5, 2, 8, 12, 3, 7, 0, 4, 10, 1, 13, 11, 6, 4, 3, 2, 12, 9, 5, 15, 10, 11, 14, 1, 7, 6, 0, 8, 13],
    [4, 11, 2, 14, 15, 0, 8, 13, 3, 12, 9, 7, 5, 10, 6, 1, 13, 0, 11, 7, 4, 9, 1, 10, 14, 3, 5, 12, 2, 15, 8, 6,
     1, 4, 11, 13, 12, 3, 7, 14, 10, 15, 6, 8, 0, 5, 9, 2, 6, 11, 13, 8, 1, 4, 10, 7, 9, 5, 0, 15, 14, 2, 3, 12],
    [13, 2, 8, 4, 6, 15, 11, 1, 10, 9, 3, 14, 5, 0, 12, 7, 1, 15, 13, 8, 10, 3, 7, 4, 12, 5, 6, 11, 0, 14, 9, 2,
     7, 11, 4, 1, 9, 12, 14, 2, 0, 6, 10, 13, 15, 3, 5, 8, 2, 1, 14, 7, 4, 10, 8, 13, 15, 12, 9, 0, 3, 5, 6, 11],
]
# fmt: on


def _permute(value: int, table: list[int], width: int) -> int:
    out = 0
    for pos in table:
        out = (out << 1) | ((value >> (width - pos)) & 1)
    return out


def _des_encrypt_block(key: bytes, block: bytes) -> bytes:
    k = _permute(int.from_bytes(key, "big"), _PC1, 64)
    c, d = k >> 28, k & 0x0FFFFFFF
    subkeys = []
    for s in _SHIFTS:
        c = ((c << s) | (c >> (28 - s))) & 0x0FFFFFFF
        d = ((d << s) | (d >> (28 - s))) & 0x0FFFFFFF
        subkeys.append(_permute((c << 28) | d, _PC2, 56))
    b = _permute(int.from_bytes(block, "big"), _IP, 64)
    left, right = b >> 32, b & 0xFFFFFFFF
    for sk in subkeys:
        x = _permute(right, _E, 32) ^ sk
        f = 0
        for i in range(8):
            six = (x >> (42 - 6 * i)) & 0x3F
            row = ((six & 0x20) >> 4) | (six & 1)
            f = (f << 4) | _S[i][row * 16 + ((six >> 1) & 0xF)]
        left, right = right, left ^ _permute(f, _P, 32)
    return _permute((right << 32) | left, _FP, 64).to_bytes(8, "big")


def vnc_auth_response(password: str, challenge: bytes) -> bytes:
    """The VNC-auth answer: DES-ECB of the challenge, key bits reversed per byte."""
    raw = password.encode("latin-1")[:8].ljust(8, b"\x00")
    key = bytes(int(f"{b:08b}"[::-1], 2) for b in raw)
    return _des_encrypt_block(key, challenge[:8]) + _des_encrypt_block(
        key, challenge[8:16]
    )


class VncError(Exception):
    pass


class WebsockifyVnc:
    """An RFB session over the websockify websocket, as the noVNC viewer opens it."""

    def __init__(
        self,
        host: str,
        port: int,
        hyper: str,
        vnc_port: int,
        session_token: str,
        password: str,
        *,
        tls: bool = False,
        video_host: str | None = None,
        timeout: float = 15.0,
    ):
        """``video_host`` is the Host header: websockify finds the desktop by it."""
        raw = socket.create_connection((host, port), timeout=timeout)
        if tls:
            context = ssl.create_default_context()
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            raw = context.wrap_socket(raw, server_hostname=host)
        self.sock = raw
        self.sock.settimeout(timeout)
        self._buf = b""
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            (
                f"GET /{hyper}/{vnc_port}/{session_token} HTTP/1.1\r\n"
                f"Host: {video_host or host}\r\n"
                "Connection: Upgrade\r\nUpgrade: websocket\r\n"
                "Sec-WebSocket-Protocol: binary\r\n"
                f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {key}\r\n\r\n"
            ).encode()
        )
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(1)
            if not chunk:
                break
            head += chunk
        status = head.split(b"\r\n", 1)[0]
        if b" 101 " not in status:
            raise VncError(f"websocket upgrade refused: {status!r}")
        self._handshake(password)

    def _ws_send(self, payload: bytes) -> None:
        mask = os.urandom(4)
        n = len(payload)
        if n < 126:
            head = bytes([0x82, 0x80 | n])
        else:
            head = bytes([0x82, 0x80 | 126]) + struct.pack(">H", n)
        self.sock.sendall(
            head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        )

    def _sock_recvn(self, n: int) -> bytes:
        data = b""
        while len(data) < n:
            chunk = self.sock.recv(n - len(data))
            if not chunk:
                raise EOFError("websockify closed the connection")
            data += chunk
        return data

    def _recvn(self, n: int) -> bytes:
        while len(self._buf) < n:
            b0, b1 = self._sock_recvn(2)
            size = b1 & 0x7F
            if size == 126:
                size = struct.unpack(">H", self._sock_recvn(2))[0]
            elif size == 127:
                size = struct.unpack(">Q", self._sock_recvn(8))[0]
            frame = self._sock_recvn(size)
            if b0 & 0x0F == 0x8:
                raise EOFError("websocket closed by the server")
            if b0 & 0x0F in (0x1, 0x2, 0x0):
                self._buf += frame
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _handshake(self, password: str) -> None:
        version = self._recvn(12)
        if not version.startswith(b"RFB "):
            raise VncError(f"not an RFB server: {version!r}")
        self._ws_send(b"RFB 003.008\n")
        count = self._recvn(1)[0]
        if count == 0:
            reason = self._recvn(struct.unpack(">I", self._recvn(4))[0])
            raise VncError(f"server refused: {reason!r}")
        types = self._recvn(count)
        if 2 in types:
            self._ws_send(b"\x02")
            self._ws_send(vnc_auth_response(password, self._recvn(16)))
        elif 1 in types:
            self._ws_send(b"\x01")
        else:
            raise VncError(f"no supported security type in {list(types)}")
        (result,) = struct.unpack(">I", self._recvn(4))
        if result != 0:
            raise VncError("VNC authentication failed")
        self._ws_send(b"\x01")  # ClientInit, shared
        self.width, self.height = struct.unpack(">HH", self._recvn(4))
        self._recvn(16)  # pixel format
        self.name = self._recvn(struct.unpack(">I", self._recvn(4))[0])

    def key(self, keysym: int, down: bool) -> None:
        self._ws_send(struct.pack(">BBxxI", 4, 1 if down else 0, keysym))

    def tap(self, keysym: int, shift: bool = False) -> None:
        if shift:
            self.key(KEYSYM_SHIFT_L, True)
        self.key(keysym, True)
        self.key(keysym, False)
        if shift:
            self.key(KEYSYM_SHIFT_L, False)

    def type_text(self, text: str, delay: float = 0.03) -> None:
        """Type printable ASCII and newlines (keysym = code point for ASCII)."""
        for ch in text:
            if ch == "\n":
                self.tap(KEYSYM_RETURN)
            else:
                self.tap(ord(ch))
            time.sleep(delay)

    def pointer(self, x: int, y: int, buttons: int = 0) -> None:
        self._ws_send(struct.pack(">BBHH", 5, buttons, x, y))

    def click(self, x: int, y: int) -> None:
        self.pointer(x, y, 0)
        self.pointer(x, y, 1)
        time.sleep(0.05)
        self.pointer(x, y, 0)

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass
