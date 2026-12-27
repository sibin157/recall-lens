import os
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID

import requests
from flask import abort, request


@dataclass(frozen=True)
class SupabaseAuth:
    url: str
    key: str

    @classmethod
    def configured(cls):
        url = os.environ["SUPABASE_URL"].rstrip("/")
        key = os.environ["SUPABASE_PUBLISHABLE_KEY"]
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.path:
            raise ValueError("Set SUPABASE_URL to the HTTPS project origin")
        if not key.startswith("sb_publishable_"):
            raise ValueError("Use a Supabase publishable key for browser sign-in")
        return cls(url, key)

    def owner(self):
        token = request.authorization
        if not token or token.type != "bearer" or not token.token:
            abort(401, "Sign in to access your investigations.")
        try:
            response = requests.get(
                self.url + "/auth/v1/user",
                headers={"apikey": self.key, "Authorization": "Bearer " + token.token},
                timeout=8, allow_redirects=False,
            )
            if response.status_code in (401, 403):
                abort(401, "Your session has expired. Sign in again.")
            if response.status_code != 200:
                abort(503, "Supabase authentication is unavailable.")
            return str(UUID(response.json()["id"]))
        except (requests.RequestException, ValueError, KeyError, TypeError):
            abort(503, "Could not verify the Supabase session.")
