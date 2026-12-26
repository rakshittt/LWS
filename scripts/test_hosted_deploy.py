import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import stage_railway
from scripts.check_vercel import check


class HostedDeploymentTests(unittest.TestCase):
    def test_railway_settings_require_verified_image_and_explicit_staging(self):
        with tempfile.TemporaryDirectory() as root:
            image = "ghcr.io/example/repo/worker@sha256:" + "a" * 64
            Path(root, "release-values.yaml").write_text(f'images:\n  worker: "{image}"\n')
            args = ["stage", "--release", root, "--repo", "example/repo", "--tag", "v0.1.0",
                    "--project", "project", "--environment", "pilot", "lws-collector", "lws-writer"]
            with patch("sys.argv", args), patch("subprocess.run") as run, patch("builtins.print"):
                stage_railway.main()
                self.assertEqual(run.call_count, 1)
                self.assertEqual(run.call_args.args[0][1].name, "verify-release.sh")
                self.assertTrue(run.call_args.kwargs["check"])
                args.append("--stage")
                with patch("subprocess.check_output", return_value="railway 5.91.2"):
                    stage_railway.main()
                command = run.call_args.args[0]
                self.assertIn("--stage", command)
                self.assertEqual(command.count(image), 2)
                self.assertIn("python -m lws.ledger --direct", command)
                self.assertIn("/readyz", command)
                self.assertNotIn("lws-openai", command)
        with self.assertRaises(ValueError):
            stage_railway.config_flags("ghcr.io/example/repo/worker:latest", ["lws-writer"])

    def test_vercel_rejects_static_only_output(self):
        with tempfile.TemporaryDirectory() as root:
            Path(root, "config.json").write_text(json.dumps({"routes": [{"dest": "/404.html"}]}))
            with self.assertRaisesRegex(SystemExit, "Missing FastAPI route"):
                check(Path(root))
