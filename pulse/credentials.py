"""Check that the Gemini credential is available, without ever exposing it.

Secrets come only from environment variables (EC-SEC-04). A missing one fails
at start-up with the variable's name, never its value (EC-OPS-07).

The MCP server's Google OAuth token is not handled here: the pipeline never
reads it. Phase 9 only checks that its file exists.

Whether the credential actually works is checked later, with a cheap API call
at start-up (Phase 4, EC-LLM-09).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

# google-genai reads either name; GEMINI_API_KEY is preferred.
DEVELOPER_KEY_VARS = ("GEMINI_API_KEY", "GOOGLE_API_KEY")
VERTEX_REQUIRED_VARS = ("GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION")


class MissingSecretError(Exception):
    """A required secret or credential setting is not available."""


@dataclass(frozen=True)
class GeminiCredentials:
    """Where the Gemini credential comes from. The secret value is never stored in ``repr``."""

    backend: Literal["vertex", "developer"]
    source: str
    project: str | None = None
    location: str | None = None
    _api_key: str | None = field(default=None, repr=False, compare=False)

    def api_key(self) -> str | None:
        """The API key for the developer backend; only pass it straight to the client."""
        return self._api_key

    def __str__(self) -> str:
        if self.backend == "developer":
            return f"Gemini Developer API (key from {self.source})"
        return f"Vertex AI (project {self.project}, location {self.location}, {self.source})"


def _value(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name, "").strip()
    return value or None


def load_gemini_credentials(
    backend: Literal["vertex", "developer"],
    env: Mapping[str, str] | None = None,
) -> GeminiCredentials:
    """Return the Gemini credential settings for ``backend`` or raise ``MissingSecretError``."""
    env = os.environ if env is None else env

    if backend == "developer":
        for name in DEVELOPER_KEY_VARS:
            if key := _value(env, name):
                return GeminiCredentials(backend="developer", source=name, _api_key=key)
        raise MissingSecretError(
            "Gemini Developer API key not found: set GEMINI_API_KEY "
            "(a key from a paid, billing-enabled project, never a free-tier key)."
        )

    missing = [name for name in VERTEX_REQUIRED_VARS if not _value(env, name)]
    if missing:
        raise MissingSecretError(
            f"Vertex AI settings missing: set {', '.join(missing)} "
            "(and sign in with Application Default Credentials)."
        )

    key_file = _value(env, "GOOGLE_APPLICATION_CREDENTIALS")
    if key_file is not None:
        if not Path(key_file).expanduser().is_file():
            raise MissingSecretError(
                "GOOGLE_APPLICATION_CREDENTIALS points to a file that does not exist."
            )
        source = "service account file from GOOGLE_APPLICATION_CREDENTIALS"
    else:
        source = "Application Default Credentials"

    return GeminiCredentials(
        backend="vertex",
        source=source,
        project=_value(env, "GOOGLE_CLOUD_PROJECT"),
        location=_value(env, "GOOGLE_CLOUD_LOCATION"),
    )
