"""Exercise the shared fixture reader with real HTTP/1.1 requests."""
import http.client
import http.server
import io
import threading
import unittest
from email.message import Message
from types import SimpleNamespace

from mock_http import MAX_BODY_BYTES, read_request_body


class Echo(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *_):
        pass

    def do_POST(self):
        data = read_request_body(self)
        self.send_response(200)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class MockHttpTests(unittest.TestCase):
    def test_persistent_mixed_framing(self):
        with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Echo) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                with_connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
                try:
                    for i in range(25):
                        payload = ('{"model":"fake:latest","prompt":"%d"}' % i).encode()
                        with_connection.request('POST', '/api/show', body=iter([payload[:9], payload[9:]]), encode_chunked=True)
                        response = with_connection.getresponse()
                        self.assertEqual((response.status, response.read()), (200, payload))
                        with_connection.request('POST', '/api/generate', body=payload)
                        response = with_connection.getresponse()
                        self.assertEqual((response.status, response.read()), (200, payload))
                finally:
                    with_connection.close()
            finally:
                server.shutdown()
                worker.join(timeout=3)

    def parse(self, headers, body):
        message = Message()
        for name, value in headers:
            message[name] = value
        stream = io.BytesIO(body)
        result = read_request_body(SimpleNamespace(headers=message, rfile=stream))
        return result, stream.read()

    def test_chunk_extensions_and_trailers(self):
        self.assertEqual(self.parse([('Transfer-Encoding', 'Chunked')],
            b'3;example=yes\r\nabc\r\n2\r\nde\r\n0\r\nX-Test: ok\r\n\r\nNEXT'), (b'abcde', b'NEXT'))

    def test_exact_content_length(self):
        self.assertEqual(self.parse([('Content-Length', '3')], b'abcNEXT'), (b'abc', b'NEXT'))

    def test_bad_framing(self):
        for headers, body in [
            ([('Transfer-Encoding', 'chunked')], b'3\r\nab'),
            ([('Transfer-Encoding', 'chunked')], b'2\r\nabxx0\r\n\r\n'),
            ([('Transfer-Encoding', 'chunked')], b'0\r\n'),
            ([('Transfer-Encoding', 'chunked')], b'-1\r\n'),
            ([('Transfer-Encoding', 'chunked')], f'{MAX_BODY_BYTES + 1:x}\r\n'.encode()),
            ([('Transfer-Encoding', 'chunked'), ('Content-Length', '0')], b'0\r\n\r\n'),
            ([('Content-Length', str(MAX_BODY_BYTES + 1))], b''),
            ([('Content-Length', '4')], b'abc'),
        ]:
            with self.subTest(headers=headers, body=body), self.assertRaises(ValueError):
                self.parse(headers, body)


if __name__ == '__main__':
    unittest.main(verbosity=2)
