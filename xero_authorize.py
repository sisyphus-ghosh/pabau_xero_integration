"""
Run this ONCE to connect your Xero app to all 3 Ghosh organisations.

What it does:
1. Opens your browser to Xero's login/consent screen
2. You log in and tick all 3 organisations (Ghosh Medical, Ghosh Medical
   Aesthetics, GMG Pharmacy Limited) to connect them
3. Catches the redirect locally, exchanges the code for tokens
4. Looks up which tenant_id belongs to which organisation name
5. Saves everything to xero_tokens.json (gitignored, never commit this)

Requires XERO_CLIENT_ID in your .env file (get this from
developer.xero.com/myapps after creating a "Mobile or desktop app" -
that app type uses PKCE, no client secret to protect, since this
script runs locally on your own machine).

Run with: python3 xero_authorize.py
"""

import os
import json
import base64
import hashlib
import secrets
import webbrowser
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlencode, urlparse, parse_qs

import requests
from dotenv import load_dotenv

load_dotenv()

CLIENT_ID = os.environ.get("XERO_CLIENT_ID")
REDIRECT_URI = "http://localhost:8080/callback"
SCOPES = "openid profile email offline_access accounting.transactions accounting.contacts"
TOKENS_FILE = "xero_tokens.json"

if not CLIENT_ID:
    raise SystemExit(
        "No XERO_CLIENT_ID found. Add it to your .env file first, "
        "get it from developer.xero.com/myapps."
    )


def make_pkce_pair():
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(40)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()
    ).rstrip(b"=").decode()
    return verifier, challenge


class CallbackHandler(BaseHTTPRequestHandler):
    auth_code = None

    def do_GET(self):
        params = parse_qs(urlparse(self.path).query)
        if "code" in params:
            CallbackHandler.auth_code = params["code"][0]
            self.send_response(200)
            self.send_header("Content-type", "text/html")
            self.end_headers()
            self.wfile.write(
                b"<html><body><h2>Connected. You can close this tab and "
                b"go back to the terminal.</h2></body></html>"
            )
        else:
            self.send_response(400)
            self.end_headers()

    def log_message(self, format, *args):
        pass  # silence default request logging


def main():
    verifier, challenge = make_pkce_pair()
    state = secrets.token_hex(8)

    auth_url = "https://login.xero.com/identity/connect/authorize?" + urlencode({
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPES,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })

    print("Opening your browser to Xero's login page...")
    print("Log in and tick ALL THREE organisations to connect them.\n")
    webbrowser.open(auth_url)

    server = HTTPServer(("localhost", 8080), CallbackHandler)
    print("Waiting for you to complete the authorization in your browser...")
    while CallbackHandler.auth_code is None:
        server.handle_request()
    print("Got the authorization code.\n")

    token_resp = requests.post(
        "https://identity.xero.com/connect/token",
        data={
            "grant_type": "authorization_code",
            "client_id": CLIENT_ID,
            "code": CallbackHandler.auth_code,
            "redirect_uri": REDIRECT_URI,
            "code_verifier": verifier,
        },
    )
    if token_resp.status_code != 200:
        raise SystemExit(f"Token exchange failed: {token_resp.status_code} {token_resp.text}")

    tokens = token_resp.json()
    access_token = tokens["access_token"]
    refresh_token = tokens["refresh_token"]

    conn_resp = requests.get(
        "https://api.xero.com/connections",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    if conn_resp.status_code != 200:
        raise SystemExit(f"Couldn't fetch connections: {conn_resp.status_code} {conn_resp.text}")

    connections = conn_resp.json()
    print("Connected organisations:")
    tenants = {}
    for c in connections:
        print(f"  - {c['tenantName']}  (tenant_id: {c['tenantId']})")
        tenants[c["tenantName"]] = c["tenantId"]

    if len(tenants) < 3:
        print(f"\nWARNING: only {len(tenants)} organisation(s) connected, "
              f"expected 3. Re-run this script and make sure to tick all "
              f"three on Xero's consent screen.")

    with open(TOKENS_FILE, "w", encoding="utf-8") as f:
        json.dump({
            "refresh_token": refresh_token,
            "tenants": tenants,  # {"Ghosh Medical Limited": "tenant-id-...", ...}
        }, f, indent=2)

    print(f"\nSaved to {TOKENS_FILE}. Now confirm the organisation names "
          f"above match config.py's WALLET_CONFIG xero_org_name values "
          f"exactly, character for character.")


if __name__ == "__main__":
    main()
