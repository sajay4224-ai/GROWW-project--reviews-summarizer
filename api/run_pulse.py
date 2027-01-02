"""POST /api/run_pulse: start the weekly run (needs the trigger secret)."""

import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # the repository root

from pulse.web import send, trigger_run  # noqa: E402


class handler(BaseHTTPRequestHandler):  # noqa: N801 - the name Vercel looks for
    def do_POST(self) -> None:
        send(self, trigger_run(self.headers.get("Authorization")))
