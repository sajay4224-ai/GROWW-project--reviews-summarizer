"""POST /api/upload: the file as the raw body, its name in the X-Filename header."""

import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # the repository root

from urllib.parse import unquote  # noqa: E402

from pulse.web import MAX_UPLOAD_BYTES, Reply, handle_upload, read_body, send  # noqa: E402


class handler(BaseHTTPRequestHandler):  # noqa: N801 - the name Vercel looks for
    def do_POST(self) -> None:
        data = read_body(self, MAX_UPLOAD_BYTES)
        if data is None:
            send(self, Reply(413, {"error": "the file is over 4 MB"}))
            return
        name = unquote(self.headers.get("X-Filename") or "")
        send(self, handle_upload(name, data, self.headers.get("Authorization")))
