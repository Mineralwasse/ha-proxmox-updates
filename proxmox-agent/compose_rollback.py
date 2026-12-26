"""Capture and apply an image-only Compose rollback on a managed LXC."""

import json
import re
import uuid
from datetime import UTC, datetime
from pathlib import PurePosixPath

_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
_REPO_DIGEST = re.compile(r"[a-z0-9][a-z0-9._:/-]*@sha256:[0-9a-f]{64}\Z")
_SERVICE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\Z")
_CONTAINER = re.compile(r"[0-9a-f]{12,64}\Z")


class RollbackError(Exception):
    """The saved Compose state cannot safely be restored."""


class RollbackUnavailable(RollbackError):
    """The running Compose project cannot be recorded as a safe checkpoint."""


def _repository(reference):
    """Normalize name aliases Docker uses when reporting repository digests."""
    name = reference.split("@", 1)[0]
    path, slash, tail = name.rpartition("/")
    name = path + slash + tail.split(":", 1)[0]
    first, separator, _ = name.partition("/")
    if not separator or (
        "." not in first and ":" not in first and first != "localhost"
    ):
        name = f"docker.io/{name}"
    elif first == "index.docker.io":
        name = f"docker.io/{name.partition('/')[2]}"
    if name.startswith("docker.io/") and name.count("/") == 1:
        name = f"docker.io/library/{name.partition('/')[2]}"
    return name


def _binding(target):
    if not target.guest_identity:
        raise RollbackUnavailable("The managed guest identity could not be established")
    return [target.route, target.vmid, target.guest_name, target.guest_identity]


def _safe_files(directory, paths):
    base = PurePosixPath(directory)
    files = [PurePosixPath(item) for item in paths]
    return bool(files) and all(
        file.is_absolute()
        and file.is_relative_to(base)
        and ".." not in file.parts
        and file != base
        for file in files
    )


class ComposeRollback:
    def __init__(
        self,
        *,
        compose_config,
        compose_ps,
        compose_replicas,
        compose_fingerprint,
        docker_inspect,
        target_command,
        command_error=(),
    ):
        self.config = compose_config
        self.ps = compose_ps
        self.replicas = compose_replicas
        self.fingerprint = compose_fingerprint
        self.image = docker_inspect
        self.command = target_command
        self.command_error = command_error

    def _container(self, target, identifier):
        if not isinstance(identifier, str) or not _CONTAINER.fullmatch(identifier):
            raise RollbackError("Compose returned an invalid container identity")
        raw = self.command(
            target,
            (
                "docker",
                "container",
                "inspect",
                "--format",
                '{"image":{{json .Image}},'
                '"files":{{json (index .Config.Labels "com.docker.compose.project.config_files")}}}',
                "--",
                identifier,
            ),
        )
        try:
            info = json.loads(raw)
            if not _IMAGE_ID.fullmatch(info["image"]) or not isinstance(
                info["files"], str
            ):
                raise ValueError
        except (ValueError, KeyError, TypeError) as error:
            raise RollbackError(
                "Compose returned incomplete container identity"
            ) from error
        return info

    def _compose(self, target, files, override, args, *, timeout=30):
        command = [
            "env",
            f"COMPOSE_PROFILES={','.join(target.profiles)}",
            "COMPOSE_REMOVE_ORPHANS=false",
            "docker",
            "compose",
            "--project-directory",
            target.directory,
        ]
        for path in files:
            command.extend(("-f", path))
        for profile in target.profiles:
            command.extend(("--profile", profile))
        if override is not None:
            # The fixed script only forwards positional arguments and override bytes.
            # Compose accepts the final -f - from stdin without a guest-side file.
            return self.command(
                target,
                (
                    "sh",
                    "-c",
                    'data=$1; shift; printf "%s" "$data" | "$@"',
                    "compose-override",
                    json.dumps(override),
                    *command,
                    "-f",
                    "-",
                    *args,
                ),
                timeout=timeout,
                operation="Docker Compose image rollback",
            )
        return self.command(
            target,
            (*command, *args),
            timeout=timeout,
            operation="Docker Compose rollback preflight",
        )

    def _resolved(self, target, files, override=None):
        raw = self._compose(target, files, override, ("config", "--format", "json"))
        try:
            config = json.loads(raw)
            if not isinstance(config["services"], dict):
                raise ValueError
        except (ValueError, KeyError, TypeError) as error:
            raise RollbackError(
                "The Compose override did not produce a valid configuration"
            ) from error
        return config

    def capture(self, target, plan, expected_ids):
        """Record verified immutable image references before any service is recreated."""
        binding = _binding(target)
        changed = {}
        file_list = None
        try:
            for service, reference in plan["services"].items():
                if not _SERVICE.fullmatch(service):
                    raise RollbackUnavailable(
                        "Compose contains an unsupported service name"
                    )
                replicas = plan["running_replicas"][service]
                containers = [
                    self._container(target, identifier) for identifier in replicas
                ]
                images = {container["image"] for container in containers}
                if len(images) != 1:
                    raise RollbackUnavailable(
                        f"Compose service {service} has mixed image identities"
                    )
                before = next(iter(images))
                after = expected_ids[reference]
                if not _IMAGE_ID.fullmatch(after):
                    raise RollbackUnavailable(
                        "The new Compose image has no valid local identity"
                    )
                if before == after:
                    continue
                for container in containers:
                    # A previously applied stdin override is temporary and intentionally omitted.
                    files = [
                        path for path in container["files"].split(",") if path != "-"
                    ]
                    if not _safe_files(target.directory, files) or (
                        file_list is not None and files != file_list
                    ):
                        raise RollbackUnavailable(
                            "Running Compose services do not share approved configuration paths"
                        )
                    file_list = files
                details = self.image(target, before)
                digests = sorted(
                    digest
                    for digest in details.get("RepoDigests") or ()
                    if _REPO_DIGEST.fullmatch(digest)
                    and _repository(digest) == _repository(reference)
                )
                if details.get("Id") != before or not digests:
                    raise RollbackUnavailable(
                        f"No retained registry digest for Compose service {service}"
                    )
                old_ref = next(
                    (
                        digest
                        for digest in digests
                        if self.image(target, digest).get("Id") == before
                    ),
                    None,
                )
                if old_ref is None:
                    raise RollbackUnavailable(
                        f"The previous digest of Compose service {service} is ambiguous"
                    )
                changed[service] = {
                    "image": old_ref,
                    "before": before,
                    "after": after,
                    "replicas": len(replicas),
                }
            if not changed:
                raise RollbackUnavailable("No Compose image changed")
            if (
                self.fingerprint(self._resolved(target, file_list))
                != plan["config_fingerprint"]
            ):
                raise RollbackUnavailable(
                    "The running Compose configuration files no longer match the project"
                )
        except RollbackError as error:
            raise RollbackUnavailable(str(error)) from error
        return {
            "id": uuid.uuid4().hex,
            "created_at": datetime.now(UTC).isoformat(),
            "binding": binding,
            "files": file_list,
            "fingerprint": plan["config_fingerprint"],
            "services": changed,
        }

    def _verify_current(self, target, checkpoint):
        if self.fingerprint(self.config(target)) != checkpoint["fingerprint"]:
            raise RollbackError(
                "The Compose configuration changed since the checkpoint"
            )
        services = checkpoint["services"]
        running = self.replicas(services, self.ps(target))
        for service, ids in running.items():
            entry = services[service]
            if len(ids) != entry["replicas"]:
                raise RollbackError(
                    f"The replica count of Compose service {service} changed"
                )
            if any(
                self._container(target, identifier)["image"]
                not in {entry["before"], entry["after"]}
                for identifier in ids
            ):
                raise RollbackError(
                    f"Compose service {service} runs an image outside this checkpoint"
                )
        return running

    def apply(self, target, checkpoint, progress):
        """Restore only the recorded services and verify their resulting image and health."""
        if checkpoint["binding"] != _binding(target) or not _safe_files(
            target.directory, checkpoint["files"]
        ):
            raise RollbackError(
                "The rollback checkpoint belongs to a different Compose target"
            )
        services = checkpoint["services"]
        if not services or not all(
            _SERVICE.fullmatch(name)
            and _REPO_DIGEST.fullmatch(item["image"])
            and _IMAGE_ID.fullmatch(item["before"])
            and _IMAGE_ID.fullmatch(item["after"])
            and type(item["replicas"]) is int
            and item["replicas"] > 0
            for name, item in services.items()
        ):
            raise RollbackError("The rollback checkpoint is invalid")
        running = self._verify_current(target, checkpoint)
        progress("Verifying previous Compose image digests")
        for item in services.values():
            try:
                previous = self.image(target, item["image"])
            except self.command_error:
                self.command(
                    target,
                    ("docker", "image", "pull", "--", item["image"]),
                    timeout=600,
                    operation="Fetch the recorded Compose image digest",
                )
                previous = self.image(target, item["image"])
            if previous.get("Id") != item["before"]:
                raise RollbackError(
                    "The recorded registry digest no longer resolves to the previous image"
                )
        override = {
            "services": {
                name: {"image": item["image"]} for name, item in services.items()
            }
        }
        base = self.config(target)
        resolved = self._resolved(target, checkpoint["files"], override)
        for service, item in services.items():
            if resolved["services"].get(service, {}).get("image") != item["image"]:
                raise RollbackError("Compose did not use the recorded image digest")
            resolved["services"][service]["image"] = base["services"][service]["image"]
        if (
            self.fingerprint(resolved) != checkpoint["fingerprint"]
            or self._verify_current(target, checkpoint) != running
        ):
            raise RollbackError("The Compose project changed during rollback preflight")
        progress("Restoring and verifying the recorded Compose images")
        scales = [
            arg
            for service, item in services.items()
            for arg in ("--scale", f"{service}={item['replicas']}")
        ]
        self._compose(
            target,
            checkpoint["files"],
            override,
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
                *scales,
                "--",
                *services,
            ),
            timeout=None,
        )
        rows = self.ps(target)
        restored = self.replicas(services, rows)
        for service, ids in restored.items():
            item = services[service]
            if len(ids) != item["replicas"]:
                raise RollbackError(
                    f"Compose service {service} has an unexpected restored replica count"
                )
            if any(
                row.get("Health") not in (None, "", "healthy")
                for row in rows
                if row.get("Service") == service
            ):
                raise RollbackError(f"Restored Compose service {service} is unhealthy")
            if any(
                self._container(target, identifier)["image"] != item["before"]
                for identifier in ids
            ):
                raise RollbackError(
                    f"Compose service {service} did not restore the recorded image"
                )
        return {
            "checkpoint_id": checkpoint["id"],
            "services": sorted(services),
            "scope": "images_only",
        }
