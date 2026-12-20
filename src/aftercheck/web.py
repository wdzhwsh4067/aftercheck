"""The live page. It listens on this computer only."""
import http.server
import json
import os
import threading

from . import agents
from .session import Session, background, sessions


def page(data, live=False, name="page.html"):
    with open(os.path.join(os.path.dirname(__file__), name), encoding="utf-8") as f:
        text = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
        return f.read().replace("/*LIVE*/false", "true" if live else "false").replace("/*DATA*/[]", text).replace("/*DATA*/null", text)


def serve(port, every):
    watched = {}

    def follow():
        """Sessions begun with `aftercheck start` have no process of their own that watches: do it here."""
        for s in sessions():
            own = any(e["kind"] == "start" for e in s.events())
            if s.meta["finished"] is None and s.id not in watched and not own:
                watched[s.id] = background(s, every)
            elif s.meta["finished"] and s.id in watched:
                watched.pop(s.id)()

    class Handler(http.server.BaseHTTPRequestHandler):
        def allowed(self):
            return self.headers.get("Host", "") in (f"localhost:{port}", f"127.0.0.1:{port}")

        def send(self, body, kind="application/json; charset=utf-8", code=200):
            body = (body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)).encode()
            self.send_response(code)
            for k, v in (("Content-Type", kind), ("Cache-Control", "no-store"), ("X-Frame-Options", "DENY"), ("Content-Length", str(len(body)))):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self.allowed():
                return self.send({"error": "open this page as localhost"}, code=403)
            try:
                if self.path == "/":
                    return self.send(page(None, live=True, name="agents.html"), "text/html; charset=utf-8")
                if self.path == "/crews":
                    return self.send(agents.crews())
                if self.path.startswith("/crew/"):
                    follow()
                    return self.send(agents.crew(self.path[6:]))
                if self.path == "/checks":
                    return self.send(page([], live=True), "text/html; charset=utf-8")
                if self.path == "/sessions":
                    follow()
                    return self.send([{"id": s.id, "task": s.meta["task"], "verdict": s.verdict(), "started": s.meta["started"], "fixed": s.fixed()} for s in sessions()])
                if self.path.startswith("/session/"):
                    return self.send(Session(self.path[9:]).view())
            except ValueError as e:
                return self.send({"error": str(e)}, code=404)
            self.send({"error": "not found"}, code=404)

        def do_POST(self):
            # The header cannot be sent by a form or by another site's page without permission, so it stops forged requests.
            if not self.allowed() or self.headers.get("X-Aftercheck") != "1" or self.path not in ("/review", "/recheck"):
                return self.send({"error": "refused"}, code=403)
            try:
                d = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 10000)))
                s = Session(str(d["id"]))
                if self.path == "/recheck":
                    s.recheck()
                else:
                    s.review(d["change"], d["label"])
                self.send(s.view())
            except (ValueError, KeyError, TypeError) as e:
                self.send({"error": str(e)}, code=400)

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"http://localhost:{port}", flush=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        server.shutdown()
