"""Управляемый fake SMS-провайдера для интеграционных тестов (п. 6.6)."""
import json
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread


@dataclass
class FakeState:
    calls: list = field(default_factory=list)
    mode: str = "success"          # success | error_5xx | timeout | bad_contract
    status: int = 200
    types: list = field(default_factory=lambda: ["application/json"])
    body: bytes = b'{"success":true,"message_id":"sms-12345"}'
    delay: float = 0.0


class FakeSmsProvider:
    """HTTP fake. Режим переключается атрибутом .state.mode."""

    def __init__(self):
        self.state = FakeState()
        self._server = HTTPServer(("127.0.0.1", 0), self._handler())
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        self._thread = Thread(target=self._server.serve_forever, args=(0.02,), daemon=True)

    def _handler(self):
        state = self.state

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                import time
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length) or b"{}")
                state.calls.append({
                    "path": self.path,
                    "idempotency_key": self.headers.get("Idempotency-Key"),
                    "payload": payload,
                })
                if state.mode == "timeout":
                    time.sleep(state.delay or 2.0)
                elif state.mode == "error_5xx":
                    state.status, state.body = 503, b'{"error":"down"}'
                elif state.mode == "bad_contract":
                    state.status, state.body = 200, b'{"success":false,"message_id":""}'

                self.send_response(state.status)
                for v in state.types:
                    self.send_header("Content-Type", v)
                self.send_header("Content-Length", str(len(state.body)))
                self.end_headers()
                try:
                    self.wfile.write(state.body)
                except BrokenPipeError:
                    pass

            def log_message(self, *args):
                pass

        return Handler

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._server.shutdown()
        self._thread.join()
