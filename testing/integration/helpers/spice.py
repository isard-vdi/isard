# SPDX-License-Identifier: AGPL-3.0-or-later

"""A minimal stdlib SPICE client: link, ticket auth, first image, input and audio.

The ticket is RSA-OAEP(SHA1) with the server's key, done on hashlib + ``pow`` so
the suite needs no crypto dependency.
"""

from __future__ import annotations

import hashlib
import os
import socket
import struct
import time

SPICE_MAGIC = b"REDQ"
VERSION_MAJOR, VERSION_MINOR = 2, 2
PUBKEY_BYTES = 162

CHANNEL_MAIN = 1
CHANNEL_DISPLAY = 2
CHANNEL_INPUTS = 3
CHANNEL_PLAYBACK = 5

CAP_AUTH_SELECTION = 0
CAP_AUTH_SPICE = 1

LINK_OK = 0  # anything else from the ticket step is a rejection

MSG_SET_ACK = 3  # common
MSGC_ACK_SYNC = 1  # common
MSG_MAIN_INIT = 103
MSG_MAIN_MOUSE_MODE = 105
MSGC_MAIN_MOUSE_MODE_REQUEST = 105
MSGC_DISPLAY_INIT = 101

MSG_PLAYBACK_DATA = 101
MSG_PLAYBACK_MODE = 102
MSG_PLAYBACK_START = 103
AUDIO_DATA_MODE_RAW = 1  # what the server sends a client that offers no codec

MOUSE_MODE_CLIENT = 2  # absolute positions; needs the guest's USB tablet
MSG_INPUTS_INIT = 101
MSGC_INPUTS_KEY_DOWN = 101
MSGC_INPUTS_KEY_UP = 102
MSGC_INPUTS_MOUSE_POSITION = 112
MSGC_INPUTS_MOUSE_PRESS = 113
MSGC_INPUTS_MOUSE_RELEASE = 114
BUTTON_LEFT = 1
BUTTON_MASK_LEFT = 1

# PC/AT set-1 scancodes for the characters the input tests type
SCANCODES = {
    **{c: 0x02 + i for i, c in enumerate("123456789")},
    "0": 0x0B, "-": 0x0C, "\n": 0x1C, " ": 0x39, "/": 0x35, ".": 0x34,
    **dict(zip("qwertyuiop", range(0x10, 0x1A))),
    **dict(zip("asdfghjkl", range(0x1E, 0x27))),
    **dict(zip("zxcvbnm", range(0x2C, 0x33))),
}  # fmt: skip

# display messages that mean the server is painting a surface: marks, draws,
# surface/monitor setup and streams. Receiving any one is the "first image".
DISPLAY_IMAGE_MSGS = frozenset({102, 122} | set(range(302, 318)))


def _mgf1(seed: bytes, length: int) -> bytes:
    out = b""
    counter = 0
    while len(out) < length:
        out += hashlib.sha1(seed + struct.pack(">I", counter)).digest()
        counter += 1
    return out[:length]


def _der_rsa_pubkey(der: bytes) -> tuple[int, int]:
    """(modulus, exponent) from a DER SubjectPublicKeyInfo for an RSA key."""

    def tlv(buf: bytes, i: int):
        length = buf[i + 1]
        i += 2
        if length & 0x80:
            k = length & 0x7F
            length = int.from_bytes(buf[i : i + k], "big")
            i += k
        return buf[i : i + length], i + length

    spki, _ = tlv(der, 0)
    _, after_alg = tlv(spki, 0)  # skip AlgorithmIdentifier
    bitstring, _ = tlv(spki, after_alg)
    rsa_key, _ = tlv(bitstring[1:], 0)  # drop the unused-bits byte
    modulus, after_n = tlv(rsa_key, 0)
    exponent, _ = tlv(rsa_key, after_n)
    return int.from_bytes(modulus, "big"), int.from_bytes(exponent, "big")


def _rsa_oaep(pubkey_der: bytes, message: bytes) -> bytes:
    n, e = _der_rsa_pubkey(pubkey_der)
    k = (n.bit_length() + 7) // 8
    h = 20  # SHA-1
    if len(message) > k - 2 * h - 2:
        raise ValueError("ticket too long for OAEP")
    l_hash = hashlib.sha1(b"").digest()
    db = l_hash + b"\x00" * (k - len(message) - 2 * h - 2) + b"\x01" + message
    seed = os.urandom(h)
    db_mask = _mgf1(seed, k - h - 1)
    masked_db = bytes(a ^ b for a, b in zip(db, db_mask))
    masked_seed = bytes(a ^ b for a, b in zip(seed, _mgf1(masked_db, h)))
    em = b"\x00" + masked_seed + masked_db
    return pow(int.from_bytes(em, "big"), e, n).to_bytes(k, "big")


class SpiceError(Exception):
    pass


class _Channel:
    def __init__(self, host, port, channel_type, connection_id, ticket, timeout):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        self._link(connection_id, channel_type)
        self._auth(ticket)

    def _recvn(self, n: int) -> bytes:
        data = b""
        while len(data) < n:
            chunk = self.sock.recv(n - len(data))
            if not chunk:
                raise EOFError("spice server closed the connection")
            data += chunk
        return data

    def _link(self, connection_id, channel_type):
        caps = (1 << CAP_AUTH_SELECTION) | (1 << CAP_AUTH_SPICE)
        mess = struct.pack(
            "<IBBIII", connection_id, channel_type, 0, 1, 0, 18
        ) + struct.pack("<I", caps)
        header = SPICE_MAGIC + struct.pack(
            "<III", VERSION_MAJOR, VERSION_MINOR, len(mess)
        )
        self.sock.sendall(header + mess)

        reply_header = self._recvn(16)
        if reply_header[:4] != SPICE_MAGIC:
            raise SpiceError(f"bad magic in link reply: {reply_header[:4]!r}")
        reply = self._recvn(struct.unpack("<I", reply_header[12:16])[0])
        (error,) = struct.unpack("<I", reply[:4])
        if error != LINK_OK:
            raise SpiceError(f"link error {error}")
        self.pubkey = reply[4 : 4 + PUBKEY_BYTES]

    def _auth(self, ticket):
        self.sock.sendall(struct.pack("<I", CAP_AUTH_SPICE))
        self.sock.sendall(_rsa_oaep(self.pubkey, ticket.encode() + b"\x00"))
        (result,) = struct.unpack("<I", self._recvn(4))
        if result != LINK_OK:
            raise SpiceError(f"ticket rejected: link result {result}")

    def recv_msg(self) -> tuple[int, bytes]:
        _serial, mtype, size, _sub = struct.unpack("<QHII", self._recvn(18))
        return mtype, self._recvn(size)

    def send_msg(self, mtype: int, body: bytes = b"") -> None:
        self.sock.sendall(struct.pack("<QHII", 1, mtype, len(body), 0) + body)

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def first_display_image(host, port, ticket, timeout=20.0, budget=200) -> int:
    """Link MAIN + DISPLAY and return the type of the first display image.

    Raises ``SpiceError`` if the ticket is rejected (the negative control)."""
    main = _Channel(host, port, CHANNEL_MAIN, 0, ticket, timeout)
    session_id = None
    for _ in range(budget):
        mtype, body = main.recv_msg()
        if mtype == MSG_SET_ACK:
            main.send_msg(MSGC_ACK_SYNC, body[:4])
        elif mtype == MSG_MAIN_INIT:
            (session_id,) = struct.unpack("<I", body[:4])
            break
    if session_id is None:
        main.close()
        raise SpiceError("no MAIN_INIT received")

    display = _Channel(host, port, CHANNEL_DISPLAY, session_id, ticket, timeout)
    # pixmap cache + GLZ dictionary hints; the values only size caches we never
    # fill, but the server waits for INIT before pushing the screen.
    display.send_msg(MSGC_DISPLAY_INIT, struct.pack("<BqBi", 1, 10 << 20, 1, 1 << 20))
    try:
        for _ in range(budget):
            mtype, body = display.recv_msg()
            if mtype == MSG_SET_ACK:
                display.send_msg(MSGC_ACK_SYNC, body[:4])
            elif mtype in DISPLAY_IMAGE_MSGS:
                return mtype
        raise SpiceError("no display image within the message budget")
    finally:
        display.close()
        main.close()


class SpiceInputs:
    """A SPICE session with the INPUTS channel linked: keys and absolute pointer."""

    def __init__(self, host, port, ticket, timeout=20.0, budget=200):
        self.main = _Channel(host, port, CHANNEL_MAIN, 0, ticket, timeout)
        session_id = mouse_modes = None
        for _ in range(budget):
            mtype, body = self.main.recv_msg()
            if mtype == MSG_SET_ACK:
                self.main.send_msg(MSGC_ACK_SYNC, body[:4])
            elif mtype == MSG_MAIN_INIT:
                session_id, _hint, mouse_modes = struct.unpack("<III", body[:12])
                break
        if session_id is None:
            self.main.close()
            raise SpiceError("no MAIN_INIT received")
        self.client_mouse = bool(mouse_modes & MOUSE_MODE_CLIENT)
        if self.client_mouse:
            self.main.send_msg(
                MSGC_MAIN_MOUSE_MODE_REQUEST, struct.pack("<H", MOUSE_MODE_CLIENT)
            )
        self.inputs = _Channel(host, port, CHANNEL_INPUTS, session_id, ticket, timeout)
        for _ in range(budget):
            mtype, body = self.inputs.recv_msg()
            if mtype == MSG_SET_ACK:
                self.inputs.send_msg(MSGC_ACK_SYNC, body[:4])
            elif mtype == MSG_INPUTS_INIT:
                break

    def scancode(self, code: int) -> None:
        self.inputs.send_msg(MSGC_INPUTS_KEY_DOWN, struct.pack("<I", code))
        self.inputs.send_msg(MSGC_INPUTS_KEY_UP, struct.pack("<I", code | 0x80))

    def type_text(self, text: str, delay: float = 0.03) -> None:
        """Type lower-case ASCII from ``SCANCODES`` (no shift)."""
        for ch in text:
            self.scancode(SCANCODES[ch])
            time.sleep(delay)

    def click(self, x: int, y: int, display_id: int = 0) -> None:
        """Move the absolute pointer to (x, y) and click the left button."""
        self.inputs.send_msg(
            MSGC_INPUTS_MOUSE_POSITION, struct.pack("<IIHB", x, y, 0, display_id)
        )
        self.inputs.send_msg(
            MSGC_INPUTS_MOUSE_PRESS, struct.pack("<BH", BUTTON_LEFT, BUTTON_MASK_LEFT)
        )
        time.sleep(0.05)
        self.inputs.send_msg(
            MSGC_INPUTS_MOUSE_RELEASE, struct.pack("<BH", BUTTON_LEFT, 0)
        )

    def close(self) -> None:
        self.inputs.close()
        self.main.close()


def playback_peak(host, port, ticket, seconds, timeout=20.0, budget=200):
    """Listen on PLAYBACK for ``seconds``; return (raw PCM bytes, peak |S16 sample|)."""
    main = _Channel(host, port, CHANNEL_MAIN, 0, ticket, timeout)
    session_id = None
    for _ in range(budget):
        mtype, body = main.recv_msg()
        if mtype == MSG_SET_ACK:
            main.send_msg(MSGC_ACK_SYNC, body[:4])
        elif mtype == MSG_MAIN_INIT:
            (session_id,) = struct.unpack("<I", body[:4])
            break
    if session_id is None:
        main.close()
        raise SpiceError("no MAIN_INIT received")
    playback = _Channel(host, port, CHANNEL_PLAYBACK, session_id, ticket, timeout)
    total = peak = 0
    deadline = time.monotonic() + seconds
    try:
        while (left := deadline - time.monotonic()) > 0:
            playback.sock.settimeout(left)
            try:
                mtype, body = playback.recv_msg()
            except (TimeoutError, OSError):
                break
            if mtype == MSG_SET_ACK:
                playback.send_msg(MSGC_ACK_SYNC, body[:4])
            elif mtype == MSG_PLAYBACK_MODE:
                (mode,) = struct.unpack("<H", body[4:6])
                if mode != AUDIO_DATA_MODE_RAW:
                    raise SpiceError(f"playback mode {mode} is not raw PCM")
            elif mtype == MSG_PLAYBACK_DATA:
                pcm = body[4:]
                pcm = pcm[: len(pcm) // 2 * 2]
                total += len(pcm)
                if pcm:
                    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm)
                    peak = max(peak, max(abs(x) for x in samples))
    finally:
        playback.close()
        main.close()
    return total, peak
