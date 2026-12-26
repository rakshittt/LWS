"""Stage only explicitly selected, pre-created Railway services. Never apply changes."""
import argparse
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
SERVICES = json.loads((ROOT / "deploy/railway/services.json").read_text())


def config_flags(image, names):
    if not re.fullmatch(r"ghcr\.io/[a-z0-9_.-]+/[a-z0-9_.-]+/worker@sha256:[0-9a-f]{64}", image):
        raise ValueError("Expected a verified GHCR worker digest")
    flags = []
    for name in names:
        flags.extend(["--service-config", name, "source.image", image])
        for key, value in SERVICES[name].items():
            flags.extend(["--service-config", name, "deploy." + key, str(value)])
    return flags


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--release", type=Path, required=True)
    cli.add_argument("--repo", required=True)
    cli.add_argument("--tag", required=True)
    cli.add_argument("--project", required=True)
    cli.add_argument("--environment", required=True)
    cli.add_argument("--stage", action="store_true", help="send staged settings to Railway (default is a dry run)")
    cli.add_argument("services", nargs="+", choices=SERVICES)
    args = cli.parse_args()
    subprocess.run(["bash", ROOT / "scripts/verify-release.sh", args.release, args.repo, args.tag], check=True)
    image, = [line.removeprefix('  worker: "').removesuffix('"') for line in
              (args.release / "release-values.yaml").read_text().splitlines() if line.startswith('  worker: "')]
    print("Verified worker", image)
    print("Target", args.project, args.environment, ", ".join(args.services))
    flags = config_flags(image, args.services)
    if not args.stage:
        print("Dry run. No Railway changes.")
        return
    version = subprocess.check_output(["railway", "--version"], text=True, stderr=subprocess.STDOUT)
    if "5.91.2" not in version.split():
        cli.error("Use the pinned @railway/cli 5.91.2")
    subprocess.run(["railway", "environment", "edit", "--project", args.project,
                    "--environment", args.environment, "--stage", *flags], check=True)
    print("Staged. Review the diff, secret references, networking and schedules before applying.")


if __name__ == "__main__":
    main()
