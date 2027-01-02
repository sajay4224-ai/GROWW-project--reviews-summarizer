"""GET /api/pulse_latest: the latest weekly pulse and its themes."""

import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # the repository root

from pulse.web import latest_pulse, send  # noqa: E402


class handler(BaseHTTPRequestHandler):  # noqa: N801 - the name Vercel looks for
    def do_GET(self) -> None:
        send(self, latest_pulse())
