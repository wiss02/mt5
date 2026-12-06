"""Acceso local al panel para una dirección móvil autorizada."""
import argparse
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address


class MobilePanel(BaseHTTPRequestHandler):
    timeout = 15

    def forward(self):
        host, port = self.server.server_address
        backend = 8010 if port == 8011 else 8000
        authority = f"{host}:{port}"
        if (self.client_address[0] != self.server.phone
                or self.headers.get("Host") != authority
                or not self.path.startswith("/") or self.path.startswith("//")):
            self.send_error(403)
            return
        headers = {}
        body = None
        if self.command == "POST":
            if backend != 8000 or self.headers.get("Origin") != f"http://{authority}":
                self.send_error(403)
                return
            length = self.headers.get("Content-Length", "")
            if not length.isdecimal() or len(length) > 7 or int(length) > 1048576:
                self.send_error(413)
                return
            body = self.rfile.read(int(length))
            headers = {"Origin": "http://127.0.0.1:8000",
                       "Content-Type": self.headers.get("Content-Type", "application/json")}
        conn = HTTPConnection("127.0.0.1", backend, timeout=120)
        try:
            conn.request(self.command, self.path, body=body, headers=headers)
            response = conn.getresponse()
            data = response.read()
            self.send_response(response.status)
            for key, value in response.getheaders():
                if key.lower() not in {"connection", "transfer-encoding", "server", "date", "content-length"}:
                    self.send_header(key, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            self.close_connection = True
        finally:
            conn.close()

    do_GET = do_POST = forward


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("host", type=IPv4Address)
    parser.add_argument("phone", type=IPv4Address)
    parser.add_argument("--radar", action="store_true")
    args = parser.parse_args()
    with ThreadingHTTPServer((str(args.host), 8011 if args.radar else 8001), MobilePanel) as server:
        server.phone = str(args.phone)
        server.serve_forever()
