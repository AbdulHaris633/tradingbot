"""One-time helper: obtain a cTrader Open API access token via OAuth.

Run:  python get_token.py
It prints a URL -> open it in your browser -> log in to cTrader ID and
approve -> your browser is redirected to a localhost URL that will fail to
load (that's fine) -> copy the `code=...` value from the address bar and
paste it here. The script exchanges it for an access token and prints the
lines to put in your .env.

Your credentials stay on your machine; nothing is sent anywhere except to
cTrader's official OAuth endpoints.
"""
import urllib.parse

import requests

from config import settings

AUTH_URL = "https://openapi.ctrader.com/apps/auth"
TOKEN_URL = "https://openapi.ctrader.com/apps/token"
# Must exactly match a Redirect URI you configured on your app at
# https://openapi.ctrader.com
REDIRECT_URI = "http://localhost:8000/callback"


def main():
    if not settings.client_id or not settings.client_secret:
        raise SystemExit("Fill CTRADER_CLIENT_ID and CTRADER_CLIENT_SECRET in .env first.")

    params = urllib.parse.urlencode(
        {
            "client_id": settings.client_id,
            "redirect_uri": REDIRECT_URI,
            "scope": "trading",
        }
    )
    print("\n1) Open this URL in your browser and approve access:\n")
    print(f"   {AUTH_URL}?{params}\n")
    print("2) After approving, the browser goes to a localhost URL like")
    print("   http://localhost/?code=XXXXXXXX  (the page won't load - that's OK)\n")
    code = input("3) Paste the value of code= here: ").strip()

    resp = requests.get(
        TOKEN_URL,
        params={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "client_id": settings.client_id,
            "client_secret": settings.client_secret,
        },
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()
    if "accessToken" not in data:
        raise SystemExit(f"Token exchange failed: {data}")

    print("\nSuccess. Put these in your .env:\n")
    print(f"CTRADER_ACCESS_TOKEN={data['accessToken']}")
    print(f"# refresh token (expires later, keep it safe): {data.get('refreshToken', '')}")
    print(f"# expires in seconds: {data.get('expiresIn', '')}")


if __name__ == "__main__":
    main()
