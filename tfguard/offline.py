"""Plan azurerm configurations without an Azure account.

The azurerm provider insists on a token before it will plan, even when the plan
only creates resources and never calls Azure. This starts a stand-in managed
identity endpoint on 127.0.0.1 that hands out an unsigned dummy token. The token
is worthless to Azure, so anything that really needs the API (data sources,
refresh, apply) still fails.
"""
import base64
import contextlib
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ZERO = "00000000-0000-0000-0000-000000000000"


def _segment(data):
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


def _token():
    now = int(time.time())
    claims = {"oid": ZERO, "tid": ZERO, "sub": ZERO, "appid": ZERO,
              "iat": now, "nbf": now, "exp": now + 3600}
    return ".".join([_segment({"alg": "none", "typ": "JWT"}), _segment(claims), "offline"])


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"access_token": _token(), "expires_in": "3600",
                           "expires_on": str(int(time.time()) + 3600),
                           "resource": "offline", "token_type": "Bearer"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def for_version(lock_text):
    """Changes to the settings below for the azurerm version in the lock file. None removes one.

    Setting names changed over time, and a provider stops when it sees a name it
    does not accept or both the old and the new one.
    """
    found = re.search(r'provider "[^"]*/hashicorp/azurerm" \{\s*version\s*=\s*"(\d+)', lock_text)
    if not found or int(found[1]) >= 5:
        return {}
    changes = {"ARM_PROVIDER_ENHANCED_VALIDATION": "false", "ARM_PROVIDER_ENHANCED_VALIDATION_LOCATIONS": None,
               "ARM_PROVIDER_ENHANCED_VALIDATION_RESOURCE_PROVIDERS": None}
    if int(found[1]) < 4:
        changes |= {"ARM_SKIP_PROVIDER_REGISTRATION": "true", "ARM_RESOURCE_PROVIDER_REGISTRATIONS": None}
    return changes


@contextlib.contextmanager
def offline_env():
    """Yield the environment variables that point azurerm at the stand-in."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield {
            "ARM_USE_MSI": "true", "ARM_USE_CLI": "false", "ARM_USE_OIDC": "false",
            "ARM_MSI_ENDPOINT": f"http://127.0.0.1:{server.server_port}/token",
            "ARM_SUBSCRIPTION_ID": ZERO, "ARM_TENANT_ID": ZERO,
            "ARM_CLIENT_ID": "", "ARM_CLIENT_SECRET": "",
            "ARM_RESOURCE_PROVIDER_REGISTRATIONS": "none",
            # Skips a lookup of locations and resource providers in the subscription.
            "ARM_PROVIDER_ENHANCED_VALIDATION_LOCATIONS": "false",
            "ARM_PROVIDER_ENHANCED_VALIDATION_RESOURCE_PROVIDERS": "false",
        }
    finally:
        server.shutdown()
        server.server_close()
