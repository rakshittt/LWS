"""Console only. Migrations, secret provisioning and job execution happen elsewhere."""
import os

# This entrypoint is exclusively for the invitation-only hosted application.
os.environ["LWS_MODE"] = "pilot"
os.environ["LWS_COOKIE_SECURE"] = "true"
# Vercel routes multiple exact hostnames to one deployment. VERCEL_URL
# alone only identifies the generated deployment, not its stable aliases.
hosts = os.getenv("LWS_DASHBOARD_HOSTS", "").split(",")
for name in ("VERCEL_URL", "VERCEL_PROJECT_PRODUCTION_URL", "VERCEL_BRANCH_URL"):
    hosts.append(os.getenv(name, ""))
os.environ["LWS_DASHBOARD_HOSTS"] = ",".join(h.strip() for h in hosts if h.strip() and "*" not in h)

from lws.console.dashboard import app  # noqa: E402

print(
    "lws vercel start",
    "auth_db=" + ("set" if os.getenv("LWS_SAAS_DATABASE_URL") or os.getenv("DATABASE_URL") else "missing"),
    "dashboard_db=" + ("set" if os.getenv("LWS_DASHBOARD_DATABASE_URL") or os.getenv("DATABASE_URL") else "missing"),
    "session=" + ("set" if len(os.getenv("LWS_SESSION_SECRET", "")) >= 32 else "missing"),
    flush=True,
)

__all__ = ["app"]
