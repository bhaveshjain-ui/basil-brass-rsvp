"""One-time Google sign-in that produces the Gmail refresh token for BASIL_BRASS_EMAIL_MODE=gmail.

    set BASIL_BRASS_GMAIL_CLIENT_ID=...   BASIL_BRASS_GMAIL_CLIENT_SECRET=...
    python scripts/gmail_authorize.py <file-to-write-the-refresh-token-to>

It prints a Google sign-in URL, waits for Google to redirect back to a local port, exchanges the code, and writes the
refresh token to the file you named (never to the console). Use a Desktop-app OAuth client.
"""
import json
import os
import secrets
import sys
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

SCOPE = "https://www.googleapis.com/auth/gmail.modify"     # read, send and mark mail as read; cannot delete the account
AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"


def main(out_path: str) -> int:
    cid, secret = os.environ["BASIL_BRASS_GMAIL_CLIENT_ID"], os.environ["BASIL_BRASS_GMAIL_CLIENT_SECRET"]
    state = secrets.token_urlsafe(16)
    result = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [""])[0] == state and "code" in q:
                result["code"] = q["code"][0]
            elif "error" in q:
                result["error"] = q["error"][0]
            self.send_response(200); self.send_header("Content-Type", "text/plain"); self.end_headers()
            self.wfile.write(b"You can close this tab and return to the app.")

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    redirect = f"http://127.0.0.1:{server.server_port}"
    url = AUTH + "?" + urllib.parse.urlencode({
        "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent", "state": state})
    print("OPEN THIS URL:", url, flush=True)
    while not result:
        server.handle_request()
    if "code" not in result:
        print("Authorisation failed:", result.get("error")); return 1
    data = urllib.parse.urlencode({"code": result["code"], "client_id": cid, "client_secret": secret,
                                   "redirect_uri": redirect, "grant_type": "authorization_code"}).encode()
    with urllib.request.urlopen(urllib.request.Request(TOKEN, data=data, method="POST"), timeout=30) as r:
        tokens = json.loads(r.read())
    if "refresh_token" not in tokens:
        print("Google returned no refresh token."); return 1
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(tokens["refresh_token"])
    print("Refresh token saved to", out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
