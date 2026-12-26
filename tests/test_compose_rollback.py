"""Offline Compose rollback checks exercising only simulated guest commands."""

import copy
import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import unittest

SPEC = importlib.util.spec_from_file_location(
    "compose_rollback",
    Path(__file__).resolve().parents[1] / "proxmox-agent/compose_rollback.py",
)
rollback = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rollback)

OLD = f"sha256:{'a' * 64}"
NEW = f"sha256:{'b' * 64}"
OTHER = f"sha256:{'c' * 64}"
DIGEST = f"docker.io/library/example@sha256:{'d' * 64}"
CONTAINERS = ["1" * 64, "2" * 64]
UNRELATED = "3" * 64


class CommandError(Exception):
    pass


def fingerprint(configuration):
    return hashlib.sha256(
        json.dumps(configuration, sort_keys=True).encode()
    ).hexdigest()


class StackFixture:
    def __init__(self):
        self.target = SimpleNamespace(
            route="docker/demo",
            vmid="100",
            directory="/opt/demo",
            profiles=(),
            guest_generation=(11, 12),
            guest_identity="a" * 64,
            guest_name="synthetic-guest",
        )
        self.base = {
            "name": "demo",
            "services": {
                "worker": {"image": "example:latest"},
                "unrelated": {"image": "unrelated:latest"},
            },
        }
        self.commands = []
        self.running_images = {
            **{identifier: OLD for identifier in CONTAINERS},
            UNRELATED: OTHER,
        }
        self.running = list(CONTAINERS)
        self.health = "healthy"
        self.post_health = "healthy"
        self.local_image = OLD
        self.change_during_pull = False
        self.change_in_override = False
        self.plan = {
            "services": {"worker": "example:latest", "unrelated": "unrelated:latest"},
            "running_replicas": {"worker": CONTAINERS, "unrelated": [UNRELATED]},
            "config_fingerprint": fingerprint(self.base),
        }
        self.engine = rollback.ComposeRollback(
            compose_config=lambda _: copy.deepcopy(self.base),
            compose_ps=self.status,
            compose_replicas=self.replicas,
            compose_fingerprint=fingerprint,
            docker_inspect=self.inspect,
            target_command=self.command,
            command_error=CommandError,
        )

    def status(self, _):
        return [
            {
                "Service": "worker",
                "State": "running",
                "Health": self.health,
                "ID": identifier,
            }
            for identifier in self.running
        ] + [{"Service": "unrelated", "State": "running", "ID": UNRELATED}]

    def replicas(self, services, rows):
        return {
            service: sorted(row["ID"] for row in rows if row["Service"] == service)
            for service in services
        }

    def inspect(self, _, image):
        if image == OLD:
            return {"Id": OLD, "RepoDigests": [DIGEST]}
        if image == DIGEST and self.local_image:
            return {"Id": self.local_image}
        raise CommandError("Synthetic image unavailable locally")

    def command(self, _, args, **kwargs):
        self.commands.append(args)
        if args[:2] == ("docker", "container"):
            return json.dumps(
                {
                    "image": self.running_images[args[-1]],
                    "files": "/opt/demo/compose.yaml",
                }
            )
        if args[:3] == ("docker", "image", "pull"):
            self.local_image = OLD
            if self.change_during_pull:
                self.running.pop()
            return ""
        if args[-3:] == ("config", "--format", "json"):
            base = copy.deepcopy(self.base)
            if args[0] == "sh":
                for name, changes in json.loads(args[4])["services"].items():
                    base["services"][name].update(changes)
                if self.change_in_override:
                    base["services"]["unrelated"]["image"] = "unexpected:latest"
            return json.dumps(base)
        if args[0] == "sh" and "up" in args:
            self.running_images.update({identifier: OLD for identifier in self.running})
            self.health = self.post_health
            return ""
        raise AssertionError(args)

    def activate_new(self):
        self.running_images.update({identifier: NEW for identifier in CONTAINERS})

    def capture(self):
        return self.engine.capture(
            self.target, self.plan, {"example:latest": NEW, "unrelated:latest": OTHER}
        )

    def apply(self, checkpoint):
        return self.engine.apply(self.target, checkpoint, lambda _: None)

    def up_calls(self):
        return [args for args in self.commands if "up" in args]


class ComposeRollbackTests(unittest.TestCase):
    def test_records_changed_images_by_immutable_repository_digest(self):
        stack = StackFixture()
        checkpoint = stack.capture()
        self.assertRegex(checkpoint["id"], r"^[0-9a-f]{32}$")
        self.assertEqual(
            checkpoint["services"],
            {"worker": {"image": DIGEST, "before": OLD, "after": NEW, "replicas": 2}},
        )
        self.assertNotIn("example:latest", json.dumps(checkpoint))

    def test_restores_only_selected_services_and_preserves_replica_count(self):
        stack = StackFixture()
        checkpoint = stack.capture()
        stack.activate_new()
        result = stack.apply(checkpoint)
        [command] = stack.up_calls()
        self.assertIn("--no-deps", command)
        self.assertIn("--no-build", command)
        self.assertIn("--wait", command)
        self.assertIn("worker=2", command)
        self.assertEqual(command[-2:], ("--", "worker"))
        self.assertEqual(result["scope"], "images_only")
        self.assertEqual(stack.running_images[UNRELATED], OTHER)
        self.assertFalse(
            any(args[:3] == ("docker", "image", "pull") for args in stack.commands)
        )

    def test_rejects_replaced_guest_or_changed_config_before_up(self):
        stack = StackFixture()
        checkpoint = stack.capture()
        stack.activate_new()
        stack.target.guest_identity = "b" * 64
        with self.assertRaisesRegex(rollback.RollbackError, "different Compose target"):
            stack.apply(checkpoint)
        stack.target.guest_identity = "a" * 64
        stack.base["services"]["worker"]["image"] = "example:other"
        with self.assertRaisesRegex(rollback.RollbackError, "configuration changed"):
            stack.apply(checkpoint)
        self.assertFalse(stack.up_calls())

    def test_rejects_unexpected_current_image_before_up(self):
        stack = StackFixture()
        checkpoint = stack.capture()
        stack.activate_new()
        stack.running_images[CONTAINERS[1]] = OTHER
        with self.assertRaisesRegex(rollback.RollbackError, "outside this checkpoint"):
            stack.apply(checkpoint)
        self.assertFalse(stack.up_calls())

    def test_recovers_old_digest_only_and_rechecks_running_replicas(self):
        stack = StackFixture()
        checkpoint = stack.capture()
        stack.activate_new()
        stack.local_image = None
        stack.change_during_pull = True
        with self.assertRaisesRegex(rollback.RollbackError, "replica count"):
            stack.apply(checkpoint)
        self.assertIn(("docker", "image", "pull", "--", DIGEST), stack.commands)
        self.assertFalse(stack.up_calls())

    def test_rejects_non_image_changes_from_override(self):
        stack = StackFixture()
        checkpoint = stack.capture()
        stack.activate_new()
        stack.change_in_override = True
        with self.assertRaisesRegex(
            rollback.RollbackError, "changed during rollback preflight"
        ):
            stack.apply(checkpoint)
        self.assertFalse(stack.up_calls())

    def test_unhealthy_restored_service_fails_the_job(self):
        stack = StackFixture()
        checkpoint = stack.capture()
        stack.activate_new()
        stack.post_health = "unhealthy"
        with self.assertRaisesRegex(rollback.RollbackError, "unhealthy"):
            stack.apply(checkpoint)
        self.assertEqual(len(stack.up_calls()), 1)


if __name__ == "__main__":
    unittest.main()
