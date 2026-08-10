"""OAuth2 authentication for QuickBooks Online."""

import json
import webbrowser
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from requests_oauthlib import OAuth2Session

AUTHORIZATION_BASE_URL = "https://appcenter.intuit.com/connect/oauth2"
TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
SCOPES = ["com.intuit.quickbooks.accounting"]

TOKEN_FILE = Path("tokens.json")


class CallbackHandler(BaseHTTPRequestHandler):
    """Handle OAuth callback."""

    def do_GET(self):
        query = parse_qs(urlparse(self.path).query)
        self.server.auth_code = query.get("code", [None])[0]
        self.server.realm_id = query.get("realmId", [None])[0]

        self.send_response(200)
        self.send_header("Content-type", "text/html")
        self.end_headers()
        self.wfile.write(b"<html><body><h1>Authorization successful!</h1><p>You can close this window.</p></body></html>")

    def log_message(self, format, *args):
        pass


def authorize(client_id: str, client_secret: str, redirect_uri: str = "http://localhost:8080/callback") -> dict:
    """Run OAuth2 authorization flow and return tokens + realm_id."""
    oauth = OAuth2Session(client_id, redirect_uri=redirect_uri, scope=SCOPES)

    authorization_url, state = oauth.authorization_url(AUTHORIZATION_BASE_URL)

    print(f"\nOpening browser for authorization...")
    print(f"If browser doesn't open, visit:\n{authorization_url}\n")
    webbrowser.open(authorization_url)

    port = int(redirect_uri.split(":")[-1].split("/")[0])
    server = HTTPServer(("localhost", port), CallbackHandler)
    server.auth_code = None
    server.realm_id = None

    print("Waiting for authorization...")
    while server.auth_code is None:
        server.handle_request()

    token = oauth.fetch_token(
        TOKEN_URL,
        code=server.auth_code,
        client_secret=client_secret,
    )

    token_data = {
        "token": token,
        "realm_id": server.realm_id,
    }

    save_tokens(token_data)
    print(f"Authorization successful! Company ID: {server.realm_id}")

    return token_data


def save_tokens(token_data: dict):
    """Save tokens to file."""
    TOKEN_FILE.write_text(json.dumps(token_data, indent=2))


def load_tokens() -> dict | None:
    """Load tokens from file."""
    if TOKEN_FILE.exists():
        return json.loads(TOKEN_FILE.read_text())
    return None
