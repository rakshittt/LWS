"""A green CLI exit alone can represent a static site with no API."""
import json
from pathlib import Path
import sys


def check(output):
    routes = json.loads((output / "config.json").read_text())["routes"]
    function = output / "functions/lws/vercel.py.func"
    if not any(r.get("dest") == "/lws/vercel.py" for r in routes):
        raise SystemExit("Missing FastAPI route")
    if json.loads((function / ".vc-config.json").read_text())["runtime"] != "python3.13":
        raise SystemExit("Unexpected Vercel runtime")
    for path in ("lws/vercel.py", "lws/console/dashboard.py", "lws/console/static/index.html",
                 "lws/console/site/home.html", "lws/console/sdk/python/lws.py",
                 "lws/console/sdk/python/import_records.py", "lws/console/sdk/typescript/lws.ts.txt",
                 "_vendor/fastapi", "_vendor/psycopg", "_vendor/python_multipart",
                 "_vendor/cryptography", "_vendor/redis"):
        if not (function / path).exists():
            raise SystemExit("Incomplete Vercel function: " + path)
    if any(p.is_file() for p in (output / "static").rglob("*")):
        raise SystemExit("Unexpected public files outside the ASGI application")
    if any(p.name.startswith(".env") or p.name == ".neon" for p in output.rglob("*")):
        raise SystemExit("Local configuration in the Vercel deployment")
    print("PASS Vercel Python 3.13 function, routes, assets, dependencies and public file check")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
