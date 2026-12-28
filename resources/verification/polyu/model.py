"""A local OpenAI-compatible stream used to hold a real application run open."""
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Lock

seen = set()
seen_lock = Lock()
release = {kind: Event() for kind in ('slow', 'next')}


class Model(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path not in ("/slow", "/next", "/slow-ended", "/next-ended"):
            self.send_error(404)
            return
        with seen_lock:
            self.send_response(204 if self.path[1:] in seen else 404)
        self.end_headers()

    def do_POST(self):
        if self.path in ("/release-slow", "/release-next"):
            release[self.path.split("-")[1]].set()
            self.send_response(204)
            self.end_headers()
            return
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        user_text = json.dumps(next(
            (message.get("content") for message in reversed(request["messages"])
             if message["role"] == "user"),
            "",
        ))
        marker = next((kind for kind in ("slow", "next") if f"Fixture {kind}" in user_text), None)
        if marker is None or not request.get("stream"):
            self.send_error(422, "unexpected verification request")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.chunk({"role": "assistant", "content": "Fixture partial answer. "})
        with seen_lock:
            seen.add(marker)
        try:
            if "peer-barrier" in user_text:
                if not release[marker].wait(timeout=20):
                    return
            else:
                time.sleep(16 if marker == "slow" else 2)
            self.chunk({"content": f"Fixture {marker} final answer."})
            self.chunk({}, "stop")
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            with seen_lock:
                seen.add(marker + "-ended")

    def chunk(self, delta, finish=None):
        body = {"id": "fixture", "object": "chat.completion.chunk", "created": 1,
                "model": "deepseek-flash", "choices": [
                    {"index": 0, "delta": delta, "finish_reason": finish}]}
        self.wfile.write(f"data: {json.dumps(body)}\n\n".encode())
        self.wfile.flush()


ThreadingHTTPServer(("0.0.0.0", 8100), Model).serve_forever()
