"""Console only. Migrations, secret provisioning and job execution happen elsewhere."""
import os

# This entrypoint is exclusively for the invitation-only hosted application.
os.environ["LWS_MODE"] = "pilot"
os.environ["LWS_COOKIE_SECURE"] = "true"
hosts = os.getenv("LWS_DASHBOARD_HOSTS", "").split(",")
if os.getenv("VERCEL_URL"):
    hosts.append(os.environ["VERCEL_URL"])
os.environ["LWS_DASHBOARD_HOSTS"] = ",".join(h.strip() for h in hosts if h.strip() and "*" not in h)

from lws.console.dashboard import app  # noqa: E402

__all__ = ["app"]
