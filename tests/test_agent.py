"""Offline agent regression tests using synthetic system data and loopback HTTP."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from http.client import HTTPConnection
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest.mock import Mock, call, patch

MODULE = Path(__file__).resolve().parents[1] / "proxmox-agent" / "agent.py"
SPEC = spec_from_file_location("pve_update_agent", MODULE)
agent = module_from_spec(SPEC)
sys.modules[SPEC.name] = agent
sys.path.insert(0, str(MODULE.parent))
SPEC.loader.exec_module(agent)

BASE_ENV = {
    "API_TOKEN": "synthetic-monitoring-key",
    "API_WRITE_TOKEN": "synthetic-maintenance-key",
}
HOST = agent.Target("host", name="pve")
CONTAINER = agent.Target("lxc", "101", "Debian")
VM = agent.Target("vm", "102", "Ubuntu")
DOCKER = agent.Target(
    "docker", "sample stack", "sample", vmid="101", directory="/opt/example"
)


class SettingsTests(unittest.TestCase):
    def test_guest_identity_survives_backup_lock_and_snapshot_metadata(self):
        base = "hostname: sample\nrootfs: local:sample-volume\n"
        identity, locked = agent.guest_config_identity("lxc", "101", base)
        changed = (
            "lock: backup\nparent: snapshot\n"
            + base
            + "[snapshot]\nrootfs: local:historical"
        )
        self.assertEqual(
            agent.guest_config_identity("lxc", "101", changed), (identity, True)
        )
        self.assertFalse(locked)
        self.assertNotEqual(
            agent.guest_config_identity(
                "lxc", "101", base.replace("sample-volume", "replacement")
            )[0],
            identity,
        )

    def test_requires_distinct_authentication_keys_and_tls_for_non_loopback(self):
        for overrides in (
            {"API_TOKEN": ""},
            {"API_TOKEN": "\t"},
            {"API_TOKEN": "\x00"},
            {"API_WRITE_TOKEN": BASE_ENV["API_TOKEN"]},
            {"BIND_HOST": "0.0.0.0"},
            {"TLS_CERT_FILE": "/test.pem"},
            {"UPDATE_MAX_BACKUP_AGE_DAYS": "nan"},
            {"CHECK_INTERVAL_SEC": "0"},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                agent.Settings.from_env(BASE_ENV | overrides)
        settings = agent.Settings.from_env(BASE_ENV | {"API_WRITE_TOKEN": ""})
        self.assertEqual(settings.bind_host, "127.0.0.1")
        self.assertFalse(settings.allow_host_updates)
        self.assertFalse(settings.write_token)

    def test_service_secrets_are_not_in_command_environment(self):
        process = subprocess.CompletedProcess([], 0, "data", "")
        with (
            patch.dict(os.environ, BASE_ENV),
            patch.object(agent.subprocess, "run", return_value=process) as run,
        ):
            self.assertEqual(agent.external(("synthetic-command",)), "data")
        env = run.call_args.kwargs["env"]
        self.assertFalse(BASE_ENV.keys() & env.keys())


class OperationTests(unittest.TestCase):
    def test_apt_plan_records_explicit_removals_and_rejects_missing_result(self):
        output = """Inst curl [1.0] (2.0 Debian:stable)
Inst new-package (3.0 Debian:stable)
Remv unused [1.0]
1 upgraded, 1 newly installed, 1 to remove and 0 not upgraded.
"""
        plan = agent.parse_apt(output)
        self.assertEqual(plan["removals"], ["unused"])
        self.assertEqual(
            plan["packages"],
            [
                {"name": "curl", "installed": "1.0", "latest": "2.0"},
                {"name": "new-package", "installed": "", "latest": "3.0"},
            ],
        )
        with self.assertRaises(agent.AgentError):
            agent.parse_apt("")
        with self.assertRaisesRegex(agent.AgentError, "enumerate"):
            agent.parse_apt(
                "1 upgraded, 0 newly installed, 0 to remove and 0 not upgraded."
            )
        self.assertIn("--no-remove", agent.APT_INSTALL)

    def test_failed_apt_refresh_stops_before_simulation(self):
        with (
            patch.object(
                agent, "target_command", side_effect=agent.AgentError("refresh failed")
            ) as command,
            self.assertRaisesRegex(agent.AgentError, "refresh failed"),
        ):
            agent.apt_plan(HOST, refresh=True)
        command.assert_called_once_with(
            HOST, agent.APT_REFRESH, timeout=120, operation="APT index refresh"
        )

    def test_vm_requires_definitive_success_from_qemu_guest_agent(self):
        with patch.object(
            agent,
            "external",
            return_value='{"exited":true,"exitcode":0,"out-data":"response"}',
        ) as run:
            self.assertEqual(
                agent.target_command(VM, ("apt-get", "--version")), "response"
            )
            self.assertEqual(
                run.call_args.args[0],
                (
                    "qm",
                    "guest",
                    "exec",
                    "102",
                    "--timeout",
                    "30",
                    "--",
                    "apt-get",
                    "--version",
                ),
            )
        for reply in (
            '{"pid":10}',
            '{"exited":true,"exitcode":1}',
            '{"exited":true,"exitcode":0,"out-truncated":true}',
        ):
            with (
                self.subTest(reply=reply),
                patch.object(agent, "external", return_value=reply),
                self.assertRaises(agent.AgentError),
            ):
                agent.target_command(VM, ("apt-get", "--version"))

    def test_haos_does_not_run_apt_detection(self):
        with (
            patch.object(agent, "external", return_value="agent: 1\n"),
            patch.object(agent, "target_command", return_value='ID="haos"\n') as run,
        ):
            with self.assertRaisesRegex(
                agent.AgentError, "Unsupported operating system"
            ):
                agent.apt_supported(VM)
            run.assert_called_once_with(
                VM, ("cat", "/etc/os-release"), operation="Linux identification"
            )

    def test_local_backup_requires_complete_archive_name_for_guest_type_and_id(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            names = [
                "vzdump-lxc-101-2026_12_26-00_00_00.tar.zst",
                "vzdump-qemu-102-2026_12_26-00_00_00.vma.zst",
                "vzdump-qemu-104-2026_12_26-00_00_00.vma.zst.log",
                "vzdump-lxc-101-2026_12_26-00_00_00.tar.zst.tmp",
            ]
            for name in names:
                (root / name).write_bytes(b"synthetic archive marker")
            (root / "vzdump-lxc-103-2026_12_26-00_00_00.tar.zst").touch()
            future_archive = root / "vzdump-lxc-106-2026_12_26-00_00_00.tar.zst"
            future_archive.write_bytes(b"synthetic archive marker")
            future = time.time() + 86400
            os.utime(future_archive, (future, future))
            (root / "vzdump-lxc-105-2026_12_26-00_00_00.tar.zst").symlink_to(
                root / names[0]
            )
            self.assertEqual(
                set(agent.scan_backup_ages(root)), {("lxc", "101"), ("vm", "102")}
            )
            self.assertIsNone(agent.scan_backup_ages(root / "missing"))

    def test_discovered_compose_stack_is_read_only_and_prefers_compose_yaml(self):
        response = "/opt/sample/docker-compose.yml\0/opt/sample/compose.yaml\0"
        with patch.object(
            agent, "target_command", side_effect=["yes", "version", response]
        ):
            stacks = agent.discovered_stacks(CONTAINER, set())
        self.assertEqual(len(stacks), 1)
        self.assertRegex(stacks[0].identifier, r"^auto-101-[a-f0-9]{16}$")
        self.assertFalse(stacks[0].approved)
        self.assertEqual(stacks[0].compose_file, "compose.yaml")

    def test_compose_uses_argument_vector_and_selected_profiles(self):
        target = replace(DOCKER, compose_file="compose.yaml", profiles=("tools",))
        with patch.object(agent, "target_command", return_value="") as command:
            agent.compose(target, ("ps",))
        self.assertEqual(
            command.call_args.args[1],
            (
                "env",
                "COMPOSE_PROFILES=tools",
                "COMPOSE_REMOVE_ORPHANS=false",
                "docker",
                "compose",
                "--project-directory",
                "/opt/example",
                "-f",
                "/opt/example/compose.yaml",
                "--profile",
                "tools",
                "ps",
            ),
        )

    def test_docker_failed_pull_does_not_restart_or_clean_images(self):
        configuration = {"services": {"app": {"image": "sample:latest"}}}
        plan = {
            "services": {"app": "sample:latest"},
            "images": ["sample:latest"],
            "outdated": ["sample:latest"],
            "expected": {},
            "config_fingerprint": agent.compose_fingerprint(configuration),
            "running_replicas": {"app": ["synthetic-id"]},
        }
        with (
            patch.object(
                agent, "compose", side_effect=agent.AgentError("pull failed")
            ) as command,
            patch.object(agent, "compose_config", return_value=configuration),
            patch.object(
                agent,
                "compose_ps",
                return_value=[
                    {"Service": "app", "State": "running", "ID": "synthetic-id"},
                ],
            ),
            self.assertRaisesRegex(agent.AgentError, "pull failed"),
        ):
            agent.install_docker(DOCKER, plan, Mock())
        command.assert_called_once_with(
            DOCKER, ("pull", "--policy", "always", "--", "app"), timeout=600
        )

    def test_docker_verifies_digests_and_running_replica_id(self):
        digest = "sha256:" + "1" * 64
        image_id = "sha256:" + "2" * 64
        configuration = {"services": {"app": {"image": "sample:latest"}}}
        plan = {
            "services": {"app": "sample:latest"},
            "images": ["sample:latest"],
            "outdated": ["sample:latest"],
            "expected": {"sample:latest": [digest]},
            "config_fingerprint": agent.compose_fingerprint(configuration),
            "running_replicas": {"app": ["synthetic-id"]},
        }
        rows = [
            {
                "Service": "app",
                "State": "running",
                "Health": "healthy",
                "ID": "synthetic-id",
            }
        ]
        with (
            patch.object(agent, "compose") as command,
            patch.object(agent, "compose_config", return_value=configuration),
            patch.object(
                agent,
                "docker_inspect",
                return_value={"Id": image_id, "RepoDigests": [f"sample@{digest}"]},
            ),
            patch.object(agent, "compose_ps", return_value=rows),
            patch.object(agent, "target_command", return_value=image_id),
        ):
            self.assertEqual(
                agent.install_docker(DOCKER, plan, Mock())["services"], ["app"]
            )
        self.assertEqual(
            command.call_args_list,
            [
                call(DOCKER, ("pull", "--policy", "always", "--", "app"), timeout=600),
                call(
                    DOCKER,
                    (
                        "up",
                        "-d",
                        "--no-deps",
                        "--no-build",
                        "--pull",
                        "never",
                        "--wait",
                        "--wait-timeout",
                        "120",
                        "--scale",
                        "app=1",
                        "--",
                        "app",
                    ),
                    timeout=None,
                ),
            ],
        )

    def test_docker_config_change_during_pull_prevents_restart(self):
        digest = "sha256:" + "1" * 64
        original = {"services": {"app": {"image": "sample:latest"}}}
        changed = {"services": {"app": {"image": "sample:latest", "privileged": True}}}
        plan = {
            "services": {"app": "sample:latest"},
            "images": ["sample:latest"],
            "outdated": ["sample:latest"],
            "expected": {"sample:latest": [digest]},
            "config_fingerprint": agent.compose_fingerprint(original),
            "running_replicas": {"app": ["synthetic-id"]},
        }
        with (
            patch.object(agent, "compose") as command,
            patch.object(agent, "compose_config", side_effect=[original, changed]),
            patch.object(
                agent,
                "compose_ps",
                return_value=[
                    {"Service": "app", "State": "running", "ID": "synthetic-id"},
                ],
            ),
            patch.object(
                agent,
                "docker_inspect",
                return_value={"Id": digest, "RepoDigests": [f"sample@{digest}"]},
            ),
            self.assertRaisesRegex(agent.AgentError, "changed during"),
        ):
            agent.install_docker(DOCKER, plan, Mock())
        command.assert_called_once_with(
            DOCKER, ("pull", "--policy", "always", "--", "app"), timeout=600
        )

    def test_docker_preflight_allows_mixed_stack_with_local_build(self):
        plan = {
            "services": {"app": "sample:latest"},
            "managed_services": ["app", "local-worker"],
        }
        rows = [{"Service": "app", "State": "running", "ID": "sample-id"}]
        with (
            patch.object(agent, "docker_plan", return_value=plan),
            patch.object(agent, "compose_ps", return_value=rows),
        ):
            updated = agent.docker_update_plan(DOCKER)
        self.assertEqual(updated["running_replicas"], {"app": ["sample-id"]})

    def test_docker_preflight_rejects_missing_or_stopped_services(self):
        plan = {"services": {"app": "sample:latest"}, "managed_services": ["app"]}
        for rows in ([], [{"Service": "app", "State": "exited", "ID": "sample-id"}]):
            with (
                self.subTest(rows=rows),
                patch.object(agent, "docker_plan", return_value=plan),
                patch.object(agent, "compose_ps", return_value=rows),
                self.assertRaises(agent.AgentError),
            ):
                agent.docker_update_plan(DOCKER)


class StateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.settings = agent.Settings.from_env(
            BASE_ENV
            | {
                "STATE_FILE": str(root / "status.json"),
                "STACKS_FILE": str(root / "stacks.json"),
                "BACKUP_DIR": str(root),
                "UPDATE_MAX_BACKUP_AGE_DAYS": "2",
            }
        )
        self.agent = agent.Agent(self.settings)

    def put_target(self, target, *, checked_at=None):
        self.agent.targets[target.route] = target
        self.agent.last_check = agent.now_iso()
        self.agent._record(
            target,
            {
                "name": target.name,
                "supported": True,
                "available": True,
                "checked_at": checked_at or agent.now_iso(),
                "updates": 2,
                "update_available": True,
                "error": None,
            },
        )

    def test_backup_age_blocks_update_and_keeps_preview_available(self):
        self.put_target(CONTAINER)
        blocked = self.agent.status(True)["lxcs"]["101"]
        self.assertFalse(blocked["can_update"])
        self.assertTrue(blocked["can_preview"])
        self.agent.backup_ages = {CONTAINER.guest: 1.99}
        self.assertTrue(self.agent.status(True)["lxcs"]["101"]["can_update"])
        self.assertFalse(self.agent.status(False)["lxcs"]["101"]["can_update"])
        self.assertFalse(self.agent.status(False)["lxcs"]["101"]["can_preview"])

    def test_expired_cached_check_cannot_be_used_for_maintenance(self):
        self.put_target(CONTAINER, checked_at="2000-01-01T00:00:00+00:00")
        self.agent.backup_ages = {CONTAINER.guest: 1}
        status = self.agent.status(True)
        self.assertEqual(status["total_updates"], 0)
        self.assertTrue(status["lxcs"]["101"]["stale"])
        self.assertFalse(status["lxcs"]["101"]["can_update"])

    def test_failed_check_preserves_last_good_data_but_marks_unavailable(self):
        self.put_target(CONTAINER)
        self.agent._record_inspection(
            CONTAINER, {"error": "check failed", "available": False, "supported": False}
        )
        target = self.agent.status(True)["lxcs"]["101"]
        self.assertEqual(target["updates"], 2)
        self.assertEqual(target["error"], "check failed")
        self.assertTrue(target["stale"])

    def test_agent_id_persists_but_cached_status_requires_fresh_inventory(self):
        self.put_target(HOST)
        self.agent._persist()
        restarted = agent.Agent(self.settings)
        self.assertEqual(restarted.agent_id, self.agent.agent_id)
        self.assertNotEqual(
            restarted.inventory_generation, self.agent.inventory_generation
        )
        self.assertTrue(restarted.status(True)["stale"])
        self.assertFalse(restarted.status(True)["host"]["available"])

    def test_overlapping_operations_conflict_and_shutdown_prevents_admission(self):
        entered = threading.Event()
        release = threading.Event()

        def run(*_):
            entered.set()
            if not release.wait(5):
                raise agent.AgentError("test timed out")
            return {"checked_targets": 0}

        with patch.object(self.agent, "_execute", side_effect=run):
            identifier = self.agent.queue("check", "all")
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.agent.job(identifier)["state"], "running")
                with self.assertRaises(agent.RequestError) as error:
                    self.agent.queue("check", "all")
                self.assertEqual(error.exception.status, 409)
                self.agent.closing = True
                with self.assertRaises(agent.RequestError) as error:
                    self.agent.queue("check", "all")
                self.assertEqual(error.exception.status, 503)
            finally:
                release.set()
                self.assertTrue(self.agent.idle.wait(5))
        self.assertEqual(self.agent.job(identifier)["state"], "succeeded")

    def test_bulk_preflight_runs_all_targets_and_no_install_after_failure(self):
        with (
            patch.object(
                self.agent,
                "_prepare_update",
                side_effect=[{}, agent.AgentError("preflight failed")],
            ) as prepare,
            patch.object(self.agent, "_update_one") as update,
        ):
            result = self.agent._update_all([CONTAINER, VM], Mock())
        self.assertEqual(prepare.call_count, 2)
        update.assert_not_called()
        self.assertEqual(result["targets"]["lxc/101"]["state"], "skipped")
        self.assertEqual(result["failed_targets"], ["vm/102"])

    def test_bulk_selection_is_bound_to_the_actual_eligible_targets(self):
        self.put_target(CONTAINER)
        self.agent.backup_ages = {CONTAINER.guest: 1}
        generation = self.agent.status(True)["inventory_generation"]
        for selection in (None, "f" * 64):
            with (
                self.subTest(selection=selection),
                self.assertRaises(agent.RequestError) as error,
            ):
                self.agent.queue(
                    "update",
                    "all",
                    selection=selection,
                    inventory_generation=generation,
                )
            self.assertEqual(error.exception.status, 409)
            self.assertIsNone(self.agent.active_id)
        confirmed = hashlib.sha256(CONTAINER.route.encode()).hexdigest()
        with patch.object(self.agent, "_execute", return_value={}) as execute:
            identifier = self.agent.queue(
                "update", "all", selection=confirmed, inventory_generation=generation
            )
            self.assertTrue(self.agent.idle.wait(5))
        self.assertEqual(self.agent.job(identifier)["state"], "succeeded")
        self.assertEqual(execute.call_args.args[2], [CONTAINER])

    def test_stopped_and_unsupported_guests_are_not_query_failures(self):
        stopped = self.agent._inspect(replace(CONTAINER, running=False))
        self.assertEqual(stopped["inspection_state"], "stopped")
        self.assertIsNone(stopped["error"])
        with patch.object(
            agent, "apt_supported", side_effect=agent.UnsupportedTarget("HAOS")
        ):
            unsupported = self.agent._inspect(VM)
        self.assertEqual(unsupported["inspection_state"], "unsupported")
        self.assertIsNone(unsupported["error"])

    def test_replaced_guest_cannot_inherit_a_previous_backup_check(self):
        approved = replace(
            CONTAINER, guest_name="old-container", guest_generation=(4, 10)
        )
        for replacement in (
            replace(approved, name="new-container", guest_name="new-container"),
            replace(approved, guest_generation=(5, 10)),
        ):
            with (
                self.subTest(replacement=replacement),
                patch.object(agent, "discover_guests", return_value=[replacement]),
                patch.object(agent, "scan_backup_ages") as backup,
            ):
                with self.assertRaisesRegex(agent.AgentError, "Guest identity"):
                    self.agent._verify_target(approved, backup=True)
                backup.assert_not_called()

    def test_new_inventory_requires_fresh_confirmation_even_when_guest_id_is_reused(
        self,
    ):
        old_guest = replace(CONTAINER, guest_name="old")
        replacement = replace(CONTAINER, name="Replacement", guest_name="replacement")
        self.put_target(old_guest)
        original = self.agent.status(True)["inventory_generation"]
        record = {
            "name": replacement.name,
            "available": True,
            "supported": True,
            "error": None,
            "checked_at": agent.now_iso(),
            "updates": 1,
            "update_available": True,
        }
        with (
            patch.object(agent, "discover_guests", return_value=[replacement]),
            patch.object(agent, "discovered_stacks", return_value=[]),
            patch.object(
                agent, "scan_backup_ages", return_value={replacement.guest: 1}
            ),
            patch.object(self.agent, "_inspect", return_value=record),
        ):
            identifier = self.agent.queue("check", "all")
            self.assertTrue(self.agent.idle.wait(5))
        self.assertEqual(self.agent.job(identifier)["state"], "succeeded")
        refreshed = self.agent.status(True)
        self.assertRegex(refreshed["inventory_generation"], r"^[a-f0-9]{32}$")
        self.assertNotEqual(refreshed["inventory_generation"], original)
        self.assertEqual(refreshed["lxcs"]["101"]["name"], "Replacement")
        for action in ("update", "preview", "reboot"):
            for generation in (None, original):
                with (
                    self.subTest(action=action, generation=generation),
                    self.assertRaises(agent.RequestError) as error,
                ):
                    self.agent.queue(
                        action, old_guest.route, inventory_generation=generation
                    )
                self.assertEqual(error.exception.status, 409)
                self.assertIsNone(self.agent.active_id)
        with patch.object(self.agent, "_execute", return_value={}) as execute:
            identifier = self.agent.queue(
                "preview",
                replacement.route,
                inventory_generation=refreshed["inventory_generation"],
            )
            self.assertTrue(self.agent.idle.wait(5))
        self.assertEqual(self.agent.job(identifier)["state"], "succeeded")
        self.assertEqual(execute.call_args.args[2], [replacement])

    def test_partial_check_preserves_successful_targets_and_failed_discovery(self):
        self.put_target(CONTAINER)
        automatic = replace(DOCKER, identifier="auto-101-example", approved=False)
        self.put_target(automatic)
        self.agent._cached(automatic).update(approved=False, vmid="101")

        def healthy(_target):
            return {
                "available": True,
                "supported": True,
                "error": None,
                "inspection_state": "current",
                "checked_at": agent.now_iso(),
                "updates": 0,
                "update_available": False,
            }

        with (
            patch.object(agent, "discover_guests", return_value=[CONTAINER]),
            patch.object(
                agent,
                "discovered_stacks",
                side_effect=agent.AgentError("discovery error"),
            ),
            patch.object(self.agent, "_inspect", side_effect=healthy),
        ):
            identifier = self.agent.queue("check", "all")
            self.assertTrue(self.agent.idle.wait(5))
        job = self.agent.job(identifier)
        self.assertEqual(job["state"], "failed")
        self.assertEqual(job["progress"], 100)
        self.assertEqual(
            job["result"]["docker_discovery_errors"], {"101": "discovery error"}
        )
        status = self.agent.status(True)
        self.assertFalse(status["stale"])
        self.assertFalse(status["lxcs"]["101"]["stale"])
        self.assertTrue(status["docker"][automatic.identifier]["stale"])
        self.assertEqual(
            status["docker"][automatic.identifier]["error"], "discovery error"
        )

    def test_loopback_api_contract_and_capabilities(self):
        # Ephemeral test port only. No package or hypervisor commands run.
        runtime = agent.Agent(replace(self.settings, port=0))
        with (
            agent.Server(runtime, None) as server,
            patch.object(runtime, "_execute", return_value={"checked_targets": 0}),
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            worker = pool.submit(server.serve_forever)
            host, port = server.server_address

            def request(method, path, key=None, *, extra_headers=None):
                connection = HTTPConnection(host, port, timeout=3)
                try:
                    headers = {"X-API-Key": key} if key else {}
                    connection.request(
                        method, path, headers=headers | (extra_headers or {})
                    )
                    reply = connection.getresponse()
                    return reply.status, json.loads(reply.read())
                finally:
                    connection.close()

            try:
                status, health = request("GET", "/health")
                self.assertEqual(status, 200)
                self.assertEqual(health["api_version"], 2)
                self.assertEqual(health["agent_version"], agent.AGENT_VERSION)
                self.assertEqual(request("GET", "/status")[0], 401)
                self.assertEqual(request("POST", "/check", self.settings.token)[0], 403)
                status, monitor = request("GET", "/status", self.settings.token)
                self.assertEqual(status, 200)
                self.assertFalse(monitor["capabilities"]["maintenance"])
                self.assertTrue(monitor["stale"])
                status, write = request("GET", "/status", self.settings.write_token)
                self.assertEqual(status, 200)
                self.assertTrue(write["capabilities"]["maintenance"])
                generation = write["inventory_generation"]
                self.assertEqual(
                    request("POST", "/reboot/host", self.settings.write_token)[0], 404
                )
                for headers, expected in (
                    ({}, 409),
                    (
                        {
                            "X-Inventory-Generation": generation,
                            "x-inventory-generation": generation,
                        },
                        409,
                    ),
                    ({"X-Inventory-Generation": generation}, 404),
                ):
                    # The target is unknown. A single correct generation allows the lookup.
                    self.assertEqual(
                        request(
                            "POST",
                            "/preview/lxc/101",
                            self.settings.write_token,
                            extra_headers=headers,
                        )[0],
                        expected,
                    )
                status, started = request("POST", "/check", self.settings.write_token)
                self.assertEqual(status, 202)
                self.assertTrue(runtime.idle.wait(5))
                status, done = request(
                    "GET", f"/jobs/{started['job_id']}", self.settings.token
                )
                self.assertEqual(status, 200)
                self.assertEqual(done["state"], "succeeded")
                self.assertEqual(done["result"], {"checked_targets": 0})
            finally:
                server.shutdown()
                worker.result(5)


if __name__ == "__main__":
    unittest.main()
