"""Minimal RFC 6455 server side: handshake and frames, stdlib only. No extensions, no subprotocols."""
import base64
import hashlib
import struct
import threading

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_PAYLOAD = 1 << 20
TEXT, BINARY, CLOSE, PING, PONG = 1, 2, 8, 9, 10


def accept_key(key):
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def frame(op, data=b""):
    n = len(data)
    if n < 126:
        h = struct.pack("!BB", 0x80 | op, n)
    elif n < 1 << 16:
        h = struct.pack("!BBH", 0x80 | op, 126, n)
    else:
        h = struct.pack("!BBQ", 0x80 | op, 127, n)
    return h + data


class Closed(Exception):
    pass


class WS:
    def __init__(self, rfile, sock):
        self.rfile, self.sock = rfile, sock
        self.lock = threading.Lock()
        self.dead = False

    def send(self, op, data=b""):
        if isinstance(data, str):
            data = data.encode()
        with self.lock:
            if self.dead:
                raise Closed()
            try:
                self.sock.sendall(frame(op, data))
            except OSError as e:
                self.dead = True
                raise Closed() from e

    def close(self, code=1000):
        try:
            self.send(CLOSE, struct.pack("!H", code))
        except Closed:
            pass
        self.dead = True

    def _read(self, n):
        b = self.rfile.read(n)
        if b is None or len(b) < n:
            raise Closed()
        return b

    def recv(self):
        """The next data message as (op, bytes), or None when the peer closed. Answers ping itself."""
        msg, op0 = b"", None
        while True:
            try:
                b0, b1 = self._read(2)
                fin, op = b0 & 0x80, b0 & 0x0F
                n = b1 & 0x7F
                if not b1 & 0x80:
                    self.close(1002)            # clients must mask
                    return None
                if n == 126:
                    n = struct.unpack("!H", self._read(2))[0]
                elif n == 127:
                    n = struct.unpack("!Q", self._read(8))[0]
                if n > MAX_PAYLOAD:
                    self.close(1009)
                    return None
                mask = self._read(4)
                data = bytearray(self._read(n))
                for i in range(len(data)):
                    data[i] ^= mask[i & 3]
            except (Closed, OSError):
                self.dead = True
                return None
            if op == PING:
                try:
                    self.send(PONG, bytes(data))
                except Closed:
                    return None
            elif op == PONG:
                pass
            elif op == CLOSE:
                self.close()
                return None
            else:
                if op in (TEXT, BINARY):
                    op0, msg = op, b""
                elif op0 is None:
                    self.close(1002)
                    return None
                msg += bytes(data)
                if len(msg) > MAX_PAYLOAD:
                    self.close(1009)
                    return None
                if fin:
                    return op0, msg
