"""Request framing for loopback HTTP regression fixtures (no production use)."""

MAX_BODY_BYTES = 16 * 1024 * 1024
MAX_LINE_BYTES = 8192
MAX_TRAILER_BYTES = 64 * 1024


def read_request_body(handler):
    """Consume exactly one HTTP request body, including chunked trailers."""
    stream = handler.rfile

    def read_exact(count):
        data = stream.read(count)
        if len(data) != count:
            raise ValueError('incomplete mock request body')
        return data

    def read_line():
        line = stream.readline(MAX_LINE_BYTES + 1)
        if len(line) > MAX_LINE_BYTES or not line.endswith(b'\r\n'):
            raise ValueError('invalid mock chunk framing')
        return line

    transfer = handler.headers.get_all('Transfer-Encoding', [])
    lengths = handler.headers.get_all('Content-Length', [])
    if transfer:
        if lengths or ','.join(transfer).strip().lower() != 'chunked':
            raise ValueError('unsupported or ambiguous mock request framing')
        data = bytearray()
        while True:
            field = read_line()[:-2].split(b';', 1)[0].strip()
            if not field or any(c not in b'0123456789abcdefABCDEF' for c in field):
                raise ValueError('invalid mock chunk size')
            count = int(field, 16)
            if count == 0:
                trailer_bytes = 0
                while True:
                    trailer = read_line()
                    trailer_bytes += len(trailer)
                    if trailer_bytes > MAX_TRAILER_BYTES:
                        raise ValueError('mock trailers too large')
                    if trailer == b'\r\n':
                        return bytes(data)
            if count > MAX_BODY_BYTES - len(data):
                raise ValueError('mock request body too large')
            data.extend(read_exact(count))
            if read_exact(2) != b'\r\n':
                raise ValueError('invalid mock chunk terminator')
    if not lengths:
        return b''
    if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal():
        raise ValueError('invalid mock Content-Length')
    count = int(lengths[0])
    if count > MAX_BODY_BYTES:
        raise ValueError('mock request body too large')
    return read_exact(count)
