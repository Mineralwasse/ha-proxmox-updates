"""Installer checks using synthetic configuration and an isolated filesystem."""

import argparse
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / "proxmox-agent" / "installer.py"
SPEC = importlib.util.spec_from_file_location("proxmox_installer", SOURCE)
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)


class InstallerTest(unittest.TestCase):
    def test_existing_read_key_and_settings_survive_upgrade(self):
        previous = b"# Node settings\nAPI_TOKEN='old-test-reader'\nPORT=18099\nBACKUP_DIR=/var/lib/vz/dump"
        result = installer.configure(previous, enable_maintenance=False)
        self.assertIn(previous, result)
        self.assertEqual(installer.parse_settings(result), {
            "API_TOKEN": "old-test-reader", "PORT": "18099", "BIND_HOST": "127.0.0.1",
        })

    def test_maintenance_key_is_explicit_and_never_replaces_reader(self):
        previous = b"API_TOKEN=old-test-reader\nAPI_WRITE_TOKEN=\n"
        current = installer.configure(previous, enable_maintenance=True)
        config = installer.parse_settings(current)
        self.assertEqual(config["API_TOKEN"], "old-test-reader")
        self.assertTrue(config["API_WRITE_TOKEN"])
        self.assertNotEqual(config["API_WRITE_TOKEN"], config["API_TOKEN"])
        self.assertEqual(installer.configure(current, enable_maintenance=True), current)

    def test_invalid_key_configuration_stops_before_install(self):
        with self.assertRaises(installer.InstallError):
            installer.configure(b"API_TOKEN=test-same\nAPI_WRITE_TOKEN=test-same\n", False)
        with self.assertRaises(installer.InstallError):
            installer.configure(b"API_TOKEN=first\nAPI_TOKEN=second\n", False)

    def test_probe_uses_configured_port_and_requires_validated_tls(self):
        self.assertEqual(installer.probe_url({"PORT": "18099"}, None), "http://127.0.0.1:18099")
        with self.assertRaises(installer.InstallError):
            installer.probe_url({}, "http://pve.example.test:18099")
        with self.assertRaises(installer.InstallError):
            installer.probe_url({}, "https://pve.example.test:70000")
        with self.assertRaises(installer.InstallError):
            installer.probe_url({"BIND_HOST": "0.0.0.0"}, "https://pve.example.test:8099")
        with self.assertRaises(installer.InstallError):
            installer.probe_url({"TLS_CERT_FILE": "/tmp/synthetic.pem"}, None)
        with self.assertRaises(installer.InstallError):
            installer.probe_url({"TLS_CERT_FILE": "/tmp/synthetic.pem", "TLS_KEY_FILE": "/tmp/key.pem"},
                                "http://127.0.0.1:8099")

    def test_preview_job_is_treated_as_busy_even_without_legacy_flags(self):
        with patch.object(installer, "get_json", return_value={
            "updating": False, "checking": False, "active_job": "synthetic-job",
        }):
            with self.assertRaisesRegex(installer.InstallError, "Agent is busy"):
                installer.require_idle("http://127.0.0.1:8099", "old-test-reader")

    def test_unhealthy_upgrade_restores_previous_active_service(self):
        with tempfile.TemporaryDirectory() as workdir:
            root = Path(workdir)
            unit = root / installer.UNIT_NAME
            old_env = b"API_TOKEN=old-test-reader\nPORT=18099\n"
            (root / ".env").write_bytes(old_env)
            (root / "agent.py").write_bytes(b"old agent")
            unit.write_bytes(b"old unit")
            stacks = root / "stacks.json"
            stacks.write_text('{"synthetic": {}}')
            candidate = root / "next.env"
            candidate.write_bytes(old_env + b"BIND_HOST=192.0.2.10\nTLS_CERT_FILE=/tmp/cert.pem\nTLS_KEY_FILE=/tmp/key.pem\n")
            candidate.chmod(0o600)
            options = argparse.Namespace(
                enable_maintenance=True, env_file=candidate, health_url="https://node.example.test:18099",
                previous_health_url=None,
            )
            with (
                patch.object(installer, "INSTALL_DIR", root), patch.object(installer, "UNIT", unit),
                patch.object(installer, "read_managed_file", side_effect=lambda path: path.read_bytes() if path.exists() else None),
                patch.object(installer, "systemctl", return_value=0) as service,
                patch.object(installer, "require_idle") as idle,
                patch.object(installer, "require_healthy", side_effect=installer.InstallError("health failed")) as health,
            ):
                with self.assertRaisesRegex(installer.InstallError, "health failed"):
                    installer.install_locked(options, {"agent.py": b"new agent", "pbs.py": b"new helper"}, "2.0.0")
            idle.assert_called_once_with("http://127.0.0.1:18099", "old-test-reader")
            self.assertEqual(health.call_args.args[:3], ("https://node.example.test:18099", "old-test-reader", "2.0.0"))
            service.assert_any_call("restart", installer.UNIT_NAME)
            service.assert_any_call("start", installer.UNIT_NAME)
            self.assertEqual((root / "agent.py").read_bytes(), b"old agent")
            self.assertFalse((root / "pbs.py").exists())
            self.assertEqual((root / ".env").read_bytes(), old_env)
            self.assertEqual(unit.read_bytes(), b"old unit")
            self.assertEqual(stacks.read_text(), '{"synthetic": {}}')
            self.assertEqual(len(list(root.glob("*.bak.*"))), 3)


if __name__ == "__main__":
    unittest.main()
