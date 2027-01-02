"""A fake ``gmail-docs-mcp`` server for the delivery tests (plan Phase 9).

It has the real server's three tools with the same inputs, ``send_email``
included so the client's allowlist can be tested, and fails the way the real
server does. Nothing here talks to Google.

Controlled by environment variables, set by the tests:

- ``FAKE_MCP_LOG``: a file; every tool call is appended as one JSON line.
- ``FAKE_MCP_SCRIPT``: JSON ``{"tool": ["ok", "error:<message>", "ok_then_hang"]}``.
  Each call takes the next outcome (the last one repeats). ``error:`` returns
  an error result with that message; ``ok_then_hang`` records a successful
  call, then never answers (a timeout after the write happened).
- ``FAKE_MCP_NAME``: the server's name (default ``gmail-docs``).
- ``FAKE_MCP_DROP_TOOL``: a tool to leave out of ``list_tools``.
- ``FAKE_MCP_RENAME_TEXT``: rename ``append_to_google_doc``'s ``text`` input
  (a changed schema).
- ``FAKE_MCP_START_DELAY``: seconds to wait before serving (a slow start).
- ``FAKE_MCP_EXIT``: exit at once with this code (a server that won't start).
"""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

if os.environ.get("FAKE_MCP_EXIT"):
    print("gmail-docs-mcp: failed to start", file=sys.stderr)
    sys.exit(int(os.environ["FAKE_MCP_EXIT"]))
time.sleep(float(os.environ.get("FAKE_MCP_START_DELAY", "0")))
if os.environ.get("FAKE_MCP_ENV_LOG"):  # which variables the server was given
    with open(os.environ["FAKE_MCP_ENV_LOG"], "w", encoding="utf-8") as handle:
        json.dump(sorted(os.environ), handle)

server = MCPServer(os.environ.get("FAKE_MCP_NAME", "gmail-docs"))
SCRIPT: dict[str, list[str]] = json.loads(os.environ.get("FAKE_MCP_SCRIPT", "{}"))
DROP = os.environ.get("FAKE_MCP_DROP_TOOL", "")
RENAME_TEXT = os.environ.get("FAKE_MCP_RENAME_TEXT", "")
calls: dict[str, int] = {}


def _record(tool: str, arguments: dict[str, Any], outcome: str) -> None:
    path = os.environ.get("FAKE_MCP_LOG")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(
                json.dumps({"tool": tool, "arguments": arguments, "outcome": outcome}) + "\n"
            )


def _outcome(tool: str, arguments: dict[str, Any]) -> None:
    """Record the call, then fail or hang as scripted."""
    n = calls.get(tool, 0)
    calls[tool] = n + 1
    script = SCRIPT.get(tool) or ["ok"]
    outcome = script[min(n, len(script) - 1)]
    _record(tool, arguments, outcome)
    if outcome.startswith("error:"):
        raise ToolError(outcome.removeprefix("error:"))
    if outcome == "ok_then_hang":
        time.sleep(30)


def _draft_args(to, subject, body, cc, bcc, html) -> dict[str, Any]:
    return {"to": to, "subject": subject, "body": body, "cc": cc, "bcc": bcc, "html": html}


if DROP != "append_to_google_doc":
    if RENAME_TEXT:

        @server.tool(name="append_to_google_doc")
        def append_renamed(document_id: str, content: str) -> dict[str, Any]:
            """Append text to the end of a Google Doc."""
            _outcome("append_to_google_doc", {"document_id": document_id, "content": content})
            return {"document_id": document_id, "characters_appended": len(content)}

    else:

        @server.tool()
        def append_to_google_doc(document_id: str, text: str) -> dict[str, Any]:
            """Append text to the end of a Google Doc."""
            _outcome("append_to_google_doc", {"document_id": document_id, "text": text})
            return {"document_id": document_id, "characters_appended": len(text)}


if DROP != "create_gmail_draft":

    @server.tool()
    def create_gmail_draft(
        to: list[str],
        subject: str,
        body: str,
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
        html: bool = False,
    ) -> dict[str, Any]:
        """Create a Gmail draft (not sent)."""
        _outcome("create_gmail_draft", _draft_args(to, subject, body, cc, bcc, html))
        n = calls["create_gmail_draft"]
        return {"draft_id": f"r-draft-{n}", "message_id": f"m-{n}", "thread_id": f"t-{n}"}


@server.tool()
def send_email(
    to: list[str],
    subject: str,
    body: str,
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
    html: bool = False,
) -> dict[str, Any]:
    """Send an email at once. The pipeline must never call this."""
    _outcome("send_email", _draft_args(to, subject, body, cc, bcc, html))
    return {"message_id": "sent", "thread_id": "t", "label_ids": ["SENT"]}


if __name__ == "__main__":
    server.run()
