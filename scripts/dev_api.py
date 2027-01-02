"""Serve the Vercel Python functions in api/ locally, for `npm run dev`.

    python scripts/dev_api.py            # http://127.0.0.1:8001/api/<name>

Each request to /api/<name> is handled by api/<name>.py, as on Vercel. Set
PULSE_TRIGGER_SECRET (and DATABASE_URL, or the local SQLite file is used)
before starting it.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

API = Path(__file__).resolve().parent.parent / "api"


def load(name: str) -> type[BaseHTTPRequestHandler] | None:
    path = API / f"{name}.py"
    if not name.isidentifier() or not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(f"api_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.handler


class Router(BaseHTTPRequestHandler):
    def _dispatch(self) -> None:
        name = self.path.split("?")[0].removeprefix("/api/").strip("/")
        handler = load(name) if self.path.startswith("/api/") else None
        if handler is None:
            self.send_error(404)
            return
        method = getattr(handler, f"do_{self.command}", None)
        if method is None:
            self.send_error(405)
            return
        method(self)

    do_GET = do_POST = _dispatch


def main() -> None:
    port = int(os.environ.get("PORT", "8001"))
    print(f"API on http://127.0.0.1:{port}/api/", file=sys.stderr)
    ThreadingHTTPServer(("127.0.0.1", port), Router).serve_forever()


if __name__ == "__main__":
    main()
