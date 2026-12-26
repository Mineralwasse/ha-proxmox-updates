"""Tests for PVE's PBS inventory and explicit guest associations."""

from datetime import datetime, timezone
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import Mock

PBS = runpy.run_path(str(Path(__file__).resolve().parents[1] / "proxmox-agent/pbs.py"))
scan_pbs = PBS["scan_pbs"]
pbs_backup = PBS["pbs_backup"]
load_pbs_bindings = PBS["load_pbs_bindings"]
PBSConfigError = PBS["PBSConfigError"]
TIME = int(datetime(2026, 12, 26, tzinfo=timezone.utc).timestamp())
FINGERPRINT = "a" * 64
STORAGE = {
    "type": "pbs",
    "server": "pbs.example.test",
    "datastore": "test",
    "namespace": "a",
}


def row(guest="vm", vmid=100, created=TIME, verification="ok", storage="pbs-test"):
    timestamp = datetime.fromtimestamp(created, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    info = {
        "volid": f"{storage}:backup/{guest}/{vmid}/{timestamp}",
        "format": f"pbs-{guest}",
        "vmid": vmid,
        "ctime": created,
        "content": "backup",
    }
    if verification:
        info["verification"] = {"upid": "UPID:synthetic", "state": verification}
    return info


def inventory(*rows, config=STORAGE):
    runner = Mock(side_effect=(json.dumps(config), json.dumps(rows)))
    out = scan_pbs("test-node", ["pbs-test"], runner)
    return out, runner


class PBSVerificationTests(unittest.TestCase):
    def binding(
        self,
        data,
        kind="vm",
        vmid="100",
        fingerprint=FINGERPRINT,
        not_before=TIME - 100,
    ):
        status = pbs_backup(data, {}, kind, vmid, fingerprint, now=TIME + 100)
        return {
            f"{kind}/{vmid}": PBS["Binding"](
                "pbs-test",
                status["storage_identity"],
                status["identity"],
                not_before,
            )
        }

    def test_reads_pve_pbs_config_and_backup_list_from_node(self):
        data, runner = inventory(row())
        calls = [call.args[0] for call in runner.call_args_list]
        self.assertEqual(
            calls,
            [
                ("pvesh", "get", "/storage/pbs-test", "--output-format", "json"),
                (
                    "pvesh",
                    "get",
                    "/nodes/test-node/storage/pbs-test/content",
                    "--content",
                    "backup",
                    "--output-format",
                    "json",
                ),
            ],
        )
        # PBS verification is shown even before the administrator confirms the association.
        status = pbs_backup(data, {}, "vm", "100", FINGERPRINT, now=TIME + 86400)
        self.assertEqual(status["state"], "unconfirmed")
        self.assertEqual(status["verification"], "ok")
        self.assertEqual(status["age_days"], 1)
        self.assertEqual(
            pbs_backup(data, self.binding(data), "vm", "100", FINGERPRINT, now=TIME)[
                "state"
            ],
            "verified",
        )

    def test_id_reuse_and_storage_repointing_cannot_reuse_old_backup(self):
        data, _ = inventory(row())
        bound = self.binding(data)
        replacement = "b" * 64
        self.assertEqual(
            pbs_backup(data, bound, "vm", "100", replacement, now=TIME + 60)["state"],
            "mismatch",
        )
        rebound = self.binding(data, fingerprint=replacement, not_before=TIME + 10)
        self.assertEqual(
            pbs_backup(data, rebound, "vm", "100", replacement, now=TIME + 60)["state"],
            "missing",
        )
        moved, _ = inventory(row(), config={**STORAGE, "namespace": "b"})
        self.assertEqual(
            pbs_backup(moved, bound, "vm", "100", FINGERPRINT, now=TIME + 60)["state"],
            "mismatch",
        )

    def test_backup_remains_eligible_after_transient_config_lock_release(self):
        data, _ = inventory(row())
        binding = self.binding(data, not_before=TIME)
        # vzdump can update the config file mtime after the snapshot. Its stable
        # fingerprint survives the lock without advancing the operator's cutoff.
        lock_released_at = TIME + 10
        status = pbs_backup(
            data, binding, "vm", "100", FINGERPRINT, now=lock_released_at
        )
        self.assertEqual(status["state"], "verified")
        self.assertEqual(status["age_days"], 10 / 86400)
        unavailable_fingerprint = pbs_backup(
            data, binding, "vm", "100", None, now=lock_released_at
        )
        self.assertEqual(unavailable_fingerprint["state"], "unconfirmed")

    def test_ct_is_distinct_from_vm_and_latest_verification_is_authoritative(self):
        data, _ = inventory(
            row(),
            row(guest="ct", created=TIME - 20),
            row(guest="ct", verification="failed"),
        )
        binding = self.binding(data, kind="lxc")
        self.assertEqual(
            pbs_backup(data, binding, "lxc", "100", FINGERPRINT, now=TIME)["state"],
            "failed",
        )
        self.assertEqual(
            pbs_backup(data, binding, "lxc", "101", FINGERPRINT, now=TIME)["state"],
            "missing",
        )
        no_verification, _ = inventory(row(verification=None))
        self.assertEqual(
            pbs_backup(
                no_verification, self.binding(data), "vm", "100", FINGERPRINT, now=TIME
            )["state"],
            "unverified",
        )

    def test_future_and_mismatched_metadata_do_not_pass_verification(self):
        future, _ = inventory(row(created=TIME + 1))
        current_data, _ = inventory(row())
        binding = self.binding(current_data)
        self.assertEqual(
            pbs_backup(future, binding, "vm", "100", FINGERPRINT, now=TIME)["state"],
            "missing",
        )
        invalid, _ = inventory({**row(), "ctime": TIME - 1})
        self.assertEqual(
            pbs_backup(invalid, binding, "vm", "100", FINGERPRINT, now=TIME)["state"],
            "unavailable",
        )

    def test_unavailable_or_non_pbs_storages_cannot_pass_verification(self):
        data, runner = inventory(row(), config={"type": "dir"})
        self.assertEqual(runner.call_count, 1)
        self.assertEqual(data.unavailable_storages, ("pbs-test",))
        runner = Mock(side_effect=RuntimeError("command failed"))
        self.assertEqual(
            scan_pbs("test-node", ["pbs-test"], runner).unavailable_storages,
            ("pbs-test",),
        )

    def test_reads_only_well_formed_binding_file(self):
        data, _ = inventory(row())
        with tempfile.TemporaryDirectory() as workdir:
            path = Path(workdir) / "pbs.json"
            self.assertEqual(load_pbs_bindings(path), {})
            wanted = self.binding(data)
            item = wanted["vm/100"]
            binding = {
                "storage": item.storage,
                "storage_identity": item.storage_identity,
                "identity": item.identity,
                "not_before": item.not_before,
            }
            path.write_text(json.dumps({"vm/100": binding}))
            self.assertEqual(load_pbs_bindings(path), wanted)
            path.chmod(0o666)
            with self.assertRaises(PBSConfigError):
                load_pbs_bindings(path)
            path.chmod(0o600)
            path.write_text('{"vm/100": {}, "vm/100": {}}')
            with self.assertRaises(PBSConfigError):
                load_pbs_bindings(path)
            alias = path.with_name("symlink.json")
            alias.symlink_to(path)
            with self.assertRaises(PBSConfigError):
                load_pbs_bindings(alias)


if __name__ == "__main__":
    unittest.main()
