import argparse
import os

import uvicorn

from .envload import load_local_env
from .saas import pilot_mode, saas_database_url, saas_mode


def main():
    load_local_env()
    parser = argparse.ArgumentParser(description="Run the LWS admin console / control plane.")
    parser.add_argument("--host", default="", help="bind address (default 127.0.0.1, or 0.0.0.0 in SaaS mode)")
    parser.add_argument("--port", type=int, default=8090)
    args = parser.parse_args()
    if pilot_mode():
        if not saas_database_url() or not os.getenv("LWS_DASHBOARD_DATABASE_URL") or len(os.getenv("LWS_SESSION_SECRET", "")) < 32:
            raise SystemExit("Configure the pilot auth and report connections and a separate session secret.")
        uvicorn.run("lws.console.dashboard:app", host=args.host or "127.0.0.1", port=args.port, access_log=False)
        return
    if saas_mode():
        if not saas_database_url():
            raise SystemExit("Set DATABASE_URL (or LWS_SAAS_DATABASE_URL) for SaaS mode.")
        if len(os.environ.get("LWS_CREDENTIALS_KEY", "")) < 32 and len(os.environ.get("LWS_CREDENTIALS_KEY", "")) != 64:
            # allow 32+ char secrets or 64-hex; LoadKey checks more carefully at encrypt time
            if len(os.environ.get("LWS_CREDENTIALS_KEY", "")) < 32:
                raise SystemExit("Set LWS_CREDENTIALS_KEY (32+ character secret or 64 hex chars).")
        if len(os.environ.get("LWS_SESSION_SECRET", "") or os.environ.get("LWS_CREDENTIALS_KEY", "")) < 32:
            raise SystemExit("Set LWS_SESSION_SECRET (or reuse a long LWS_CREDENTIALS_KEY).")
        os.environ.setdefault("LWS_DASHBOARD_DATABASE_URL", saas_database_url())
        os.environ.setdefault("LWS_ISSUES_DATABASE_URL", saas_database_url())
        host = args.host or "0.0.0.0"
        uvicorn.run("lws.console.dashboard:app", host=host, port=args.port, access_log=False)
        return
    if not os.environ.get("LWS_DASHBOARD_DATABASE_URL"):
        raise SystemExit("Set LWS_DASHBOARD_DATABASE_URL to a read-only Postgres connection.")
    if len(os.environ.get("LWS_DASHBOARD_PROXY_TOKEN", "")) < 32:
        raise SystemExit("Set LWS_DASHBOARD_PROXY_TOKEN to your identity proxy's shared secret (at least 32 characters).")
    host = args.host or "127.0.0.1"
    uvicorn.run("lws.console.dashboard:app", host=host, port=args.port, access_log=False)


if __name__ == "__main__":
    main()
