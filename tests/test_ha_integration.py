"""Regression tests for the Proxmox Home Assistant integration."""

import asyncio
from copy import deepcopy
from hashlib import sha256
from inspect import unwrap
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

import pytest

from homeassistant.components.update import UpdateEntityFeature
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers.entity_registry import RegistryEntryDisabler

from custom_components.proxmox_updates import (
    PanelRuntime,
    _async_register_panel_entry,
    _async_unregister_panel_entry,
    _migrate_registry,
)
from custom_components.proxmox_updates.agent_client import (
    AgentClient,
    AgentError,
    AgentProtocolError,
    action_route,
    target_is_current,
    validate_url,
)
from custom_components.proxmox_updates.sensor import ProxmoxStatusSensor, SensorField
from custom_components.proxmox_updates.update import (
    ProxmoxTargetUpdate,
    update_versions,
)
from custom_components.proxmox_updates.websocket import _ws_action, _ws_job, _ws_status

GENERATION = "1" * 32


@pytest.fixture
def status():
    """A synthetic writable node with one valid host check."""
    return {
        "api_version": 2,
        "agent_id": "node-a",
        "node_name": "Test node",
        "inventory_generation": GENERATION,
        "capabilities": {"maintenance": True},
        "last_check": "2026-01-01T10:00:00+00:00",
        "last_error": None,
        "last_result": "idle",
        "checking": False,
        "updating": False,
        "progress": None,
        "progress_text": None,
        "total_updates": 1,
        "host": {
            "available": True,
            "stale": False,
            "can_update": True,
            "can_reboot": False,
            "updates": 1,
            "update_available": True,
            "packages": [{"name": "example", "installed": "1.0", "latest": "1.1"}],
            "error": None,
            "backup_age_days": None,
        },
        "lxcs": {},
        "vms": {},
        "docker": {},
    }


class JsonResponse:
    """Minimal aiohttp response for tests without network activity."""

    content_type = "application/json"

    def __init__(self, status, payload):
        self.status = status
        self.content = self
        self._data = json.dumps(payload).encode()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def iter_chunked(self, _):
        yield self._data


def test_endpoint_requires_secure_remote_transport():
    assert (
        str(validate_url("https://agent.example.test/proxmox/"))
        == "https://agent.example.test/proxmox"
    )
    assert str(validate_url("http://127.0.0.1:8099")) == "http://127.0.0.1:8099"
    assert str(validate_url("http://[::1]:8099")) == "http://[::1]:8099"
    with pytest.raises(ValueError):
        validate_url("http://agent.example.test:8099")


def test_client_validates_status_and_refuses_redirects(status):
    session = Mock()
    session.request.side_effect = [
        JsonResponse(200, status),
        JsonResponse(307, {}),
        JsonResponse(
            200,
            {
                key: value
                for key, value in status.items()
                if key != "inventory_generation"
            },
        ),
        JsonResponse(200, {"agent_version": "legacy"}),
    ]
    client = AgentClient(session, "https://agent.example.test/proxmox/", "test-key")
    assert asyncio.run(client.status()) == status
    args, kwargs = session.request.call_args
    assert (args[0], str(args[1])) == (
        "GET",
        "https://agent.example.test/proxmox/status",
    )
    assert not kwargs["allow_redirects"]
    with pytest.raises(AgentError) as err:
        asyncio.run(client.status())
    assert err.value.status == 307
    with pytest.raises(AgentProtocolError):
        asyncio.run(client.status())
    with pytest.raises(AgentProtocolError):
        asyncio.run(client.status())


def test_settings_keep_legacy_docker_names_and_limit_reboot():
    assert action_route("reboot", "host") is None
    assert action_route("reboot", "vm/123") == "/reboot/vm/123"
    assert action_route("update", "docker/Demo Stack") == "/update/docker/Demo Stack"
    session = Mock()
    session.request.return_value = JsonResponse(202, {"job_id": "job-1"})
    client = AgentClient(session, "https://agent.example.test", "test-key")
    assert (
        asyncio.run(
            client.start("update", "docker/Demo Stack", inventory_generation=GENERATION)
        )
        == "job-1"
    )
    assert session.request.call_args.args[1].raw_path == "/update/docker/Demo%20Stack"


def test_batch_requires_an_explicit_selection_and_sends_a_deterministic_digest():
    session = Mock()
    session.request.return_value = JsonResponse(202, {"job_id": "job-1"})
    client = AgentClient(session, "https://agent.example.test", "test-key")
    for selection in (None, [], ["host", "host"]):
        with pytest.raises(ValueError):
            asyncio.run(
                client.start(
                    "update",
                    "all",
                    expected_targets=selection,
                    inventory_generation=GENERATION,
                )
            )
    session.request.assert_not_called()
    selection = ["lxc/101", "host"]
    assert (
        asyncio.run(
            client.start(
                "update",
                "all",
                expected_targets=selection,
                inventory_generation=GENERATION,
            )
        )
        == "job-1"
    )
    assert (
        session.request.call_args.kwargs["headers"]["X-Update-Selection"]
        == sha256(b"host\nlxc/101").hexdigest()
    )


def test_client_sends_generation_on_maintenance_and_propagates_conflict():
    session = Mock()
    session.request.side_effect = [
        JsonResponse(202, {"job_id": "job-1"}),
        JsonResponse(409, {}),
    ]
    client = AgentClient(session, "https://agent.example.test", "test-key")
    with pytest.raises(ValueError):
        asyncio.run(client.start("update", "host"))
    session.request.assert_not_called()
    assert asyncio.run(client.start("check")) == "job-1"
    assert "X-Inventory-Generation" not in session.request.call_args.kwargs["headers"]
    with pytest.raises(AgentError) as err:
        asyncio.run(client.start("preview", "host", inventory_generation=GENERATION))
    assert err.value.status == 409
    assert (
        session.request.call_args.kwargs["headers"]["X-Inventory-Generation"]
        == GENERATION
    )


def test_websocket_compares_displayed_generation_then_passes_it_to_client(status):
    _, coordinator = _update_entity(status)
    coordinator.client.start = AsyncMock(return_value="job-1")
    entry = SimpleNamespace(runtime_data=coordinator)
    connection = Mock()
    action = unwrap(_ws_action)
    request = {
        "id": 1,
        "type": "proxmox_updates/action",
        "entry_id": "entry",
        "action": "preview",
        "target": "host",
    }
    with patch(
        "custom_components.proxmox_updates.websocket._entry", return_value=entry
    ):
        asyncio.run(action(Mock(), connection, request))
        asyncio.run(
            action(Mock(), connection, {**request, "inventory_generation": "0" * 32})
        )
        coordinator.client.start.assert_not_awaited()
        assert [item.args[1] for item in connection.send_error.call_args_list] == [
            "conflict",
            "conflict",
        ]
        asyncio.run(
            action(Mock(), connection, {**request, "inventory_generation": GENERATION})
        )
    coordinator.client.start.assert_awaited_once_with(
        "preview", "host", expected_targets=None, inventory_generation=GENERATION
    )
    connection.send_result.assert_called_once_with(1, {"job_id": "job-1"})


def test_websocket_refreshes_after_a_concurrent_inventory_conflict(status):
    _, coordinator = _update_entity(status)
    coordinator.client.start = AsyncMock(side_effect=AgentError(409))
    entry = SimpleNamespace(runtime_data=coordinator)
    connection = Mock()
    request = {
        "id": 1,
        "type": "proxmox_updates/action",
        "entry_id": "entry",
        "action": "preview",
        "target": "host",
        "inventory_generation": GENERATION,
    }
    with patch(
        "custom_components.proxmox_updates.websocket._entry", return_value=entry
    ):
        asyncio.run(unwrap(_ws_action)(Mock(), connection, request))
    assert connection.send_error.call_args.args[1] == "conflict"
    coordinator.async_request_refresh.assert_awaited_once()


def test_panel_is_registered_for_first_entry_and_removed_after_last_entry():
    async def run():
        panel = PanelRuntime("/test.js")
        hass = SimpleNamespace(data={"proxmox_updates": panel})
        with (
            patch(
                "custom_components.proxmox_updates.panel_custom.async_register_panel"
            ) as register,
            patch(
                "custom_components.proxmox_updates.ha_frontend.async_remove_panel"
            ) as remove,
        ):

            async def register_panel(*args, **kwargs):
                await asyncio.sleep(0)

            register.side_effect = register_panel
            await asyncio.gather(
                _async_register_panel_entry(hass, "one"),
                _async_register_panel_entry(hass, "two"),
            )
            register.assert_awaited_once()
            assert register.call_args.kwargs["require_admin"]
            await _async_unregister_panel_entry(hass, "one")
            remove.assert_not_called()
            await _async_unregister_panel_entry(hass, "two")
            remove.assert_called_once_with(
                hass, "proxmox-center", warn_if_unknown=False
            )

    asyncio.run(run())


@pytest.mark.parametrize("command", [_ws_status, _ws_action, _ws_job])
def test_websocket_commands_require_an_admin(command):
    connection = SimpleNamespace(user=SimpleNamespace(is_admin=False))
    with pytest.raises(Unauthorized):
        command(Mock(), connection, {"id": 1})


def test_stale_and_missing_checks_are_never_current(status):
    assert target_is_current(status, status["host"])
    assert not target_is_current(status, None)
    status["host"]["error"] = "Could not check the package index"
    assert not target_is_current(status, status["host"])
    status["host"]["error"] = None
    status["last_check"] = None
    assert not target_is_current(status, status["host"])


def test_registry_migration_preserves_entity_id_disables_legacy_maintenance_buttons():
    old_update = SimpleNamespace(
        entity_id="update.my_existing_host",
        unique_id="proxmox_host_update",
        platform="proxmox_updates",
        domain="update",
    )
    old_button = SimpleNamespace(
        entity_id="button.my_old_update_all",
        unique_id="proxmox_updates_install_all",
        platform="proxmox_updates",
        domain="button",
        disabled_by=None,
    )
    registry = Mock()
    with (
        patch("custom_components.proxmox_updates.er.async_get", return_value=registry),
        patch(
            "custom_components.proxmox_updates.er.async_entries_for_config_entry",
            return_value=[old_update, old_button],
        ),
    ):
        _migrate_registry(Mock(), SimpleNamespace(entry_id="old-entry"), "node-a")
    assert registry.async_update_entity.call_args_list == [
        call("update.my_existing_host", new_unique_id="node-a:proxmox_host_update"),
        call("button.my_old_update_all", disabled_by=RegistryEntryDisabler.INTEGRATION),
    ]


def _update_entity(status):
    coordinator = Mock()
    coordinator.data = status
    coordinator.last_update_success = True
    coordinator.async_request_refresh = AsyncMock()
    entity = ProxmoxTargetUpdate(coordinator, "host", "", status["host"])
    entity.async_write_ha_state = Mock()
    return entity, coordinator


def test_two_nodes_get_distinct_entity_ids_and_monitoring_has_no_install(status):
    first, _ = _update_entity(status)
    second_status = deepcopy(status)
    second_status["agent_id"] = "node-b"
    second_status["capabilities"]["maintenance"] = False
    second, _ = _update_entity(second_status)
    assert first.unique_id == "node-a:proxmox_host_update"
    assert second.unique_id == "node-b:proxmox_host_update"
    assert UpdateEntityFeature.INSTALL in first.supported_features
    assert UpdateEntityFeature.INSTALL not in second.supported_features
    assert first.installed_version == "1.0"
    assert first.latest_version == "1.1"
    status["host"]["stale"] = True
    assert not first.available
    assert first.latest_version is None


def test_node_update_count_distinguishes_stopped_targets_from_failed_checks(status):
    _, coordinator = _update_entity(status)
    sensor = ProxmoxStatusSensor(
        coordinator,
        "host",
        SensorField("Total", "proxmox_total", "total_updates", "mdi:test"),
        root=True,
    )
    guest = {
        **status["host"],
        "available": False,
        "stale": True,
        "inspection_state": "stopped",
    }
    status["lxcs"]["101"] = guest
    assert sensor.native_value == 1
    guest["inspection_state"] = "failed"
    assert sensor.native_value is None


def test_digest_changes_with_same_release_label_remain_visible(status):
    docker = {
        **status["host"],
        "installed_version": "1.0",
        "latest_version": "1.0",
    }
    installed, latest = update_versions(docker, "docker")
    assert installed != latest
    docker["update_available"] = False
    assert update_versions(docker, "docker") == ("1.0", "1.0")


def test_native_install_waits_for_terminal_result(status):
    entity, coordinator = _update_entity(status)
    coordinator.client.start = AsyncMock(return_value="job-1")
    coordinator.client.wait = AsyncMock(return_value={"state": "failed"})
    with pytest.raises(HomeAssistantError, match="update failed"):
        asyncio.run(entity.async_install(None, False))
    coordinator.client.start.assert_awaited_once_with(
        "update", "host", inventory_generation=GENERATION
    )
    coordinator.client.wait.assert_awaited_once_with(
        "job-1", on_update=entity._apply_progress
    )
    assert coordinator.async_request_refresh.await_count == 2
    assert not entity.in_progress


def test_native_update_disallows_reassigned_guest_during_loaded_entry(status):
    _, coordinator = _update_entity(status)
    guest = {**status["host"], "name": "First guest"}
    status["lxcs"]["101"] = guest
    entity = ProxmoxTargetUpdate(coordinator, "lxc", "101", guest)
    assert UpdateEntityFeature.INSTALL in entity.supported_features
    status["lxcs"]["101"] = {**guest, "name": "Different guest"}
    assert not entity.available
    assert UpdateEntityFeature.INSTALL not in entity.supported_features


def test_client_encodes_selected_maintenance_targets_and_routes():
    session = Mock()
    session.request.return_value = JsonResponse(202, {"job_id": "job-1"})
    client = AgentClient(session, "https://agent.example.test", "test-key")
    generation = "a" * 32

    with pytest.raises(ValueError):
        asyncio.run(
            client.start(
                "plan",
                expected_targets=["host", "lxc/101"],
                inventory_generation=generation,
            )
        )
    session.request.assert_not_called()

    asyncio.run(
        client.start(
            "plan",
            expected_targets=["docker/name, with spaces", "lxc/101"],
            inventory_generation=generation,
        )
    )
    call_args = session.request.call_args
    assert call_args.args[1].path == "/plan"
    assert call_args.kwargs["headers"]["X-Maintenance-Targets"] == (
        "docker%2Fname%2C%20with%20spaces,lxc%2F101"
    )
    assert call_args.kwargs["headers"]["X-Inventory-Generation"] == generation

    plan_id = "b" * 32
    asyncio.run(client.start("execute-plan", plan_id, inventory_generation=generation))
    assert session.request.call_args.args[1].path == f"/execute-plan/{plan_id}"

    asyncio.run(
        client.start(
            "rollback",
            "docker/name, with spaces",
            inventory_generation=generation,
            checkpoint_id="checkpoint-id",
        )
    )
    call_args = session.request.call_args
    assert call_args.args[1].path == "/rollback/docker/name, with spaces"
    assert call_args.kwargs["headers"]["X-Rollback-Checkpoint"] == "checkpoint-id"


def test_websocket_passes_only_the_current_rollback_checkpoint(status):
    status["docker"]["sample"] = {
        **status["host"],
        "available": False,
        "error": "Post-update health failed",
        "rollback": {"id": "current-checkpoint", "created_at": "2026-12-26T17:00:00Z"},
    }
    coordinator = SimpleNamespace(
        data=status,
        last_update_success=True,
        client=SimpleNamespace(start=AsyncMock(return_value="job-1")),
        async_request_refresh=AsyncMock(),
    )
    connection = Mock()
    params = {
        "id": 1,
        "entry_id": "entry-1",
        "action": "rollback",
        "target": "docker/sample",
        "inventory_generation": status["inventory_generation"],
        "checkpoint_id": "old-checkpoint",
    }
    with patch(
        "custom_components.proxmox_updates.websocket._entry",
        return_value=SimpleNamespace(runtime_data=coordinator),
    ):
        asyncio.run(unwrap(_ws_action)(Mock(), connection, params))
        assert connection.send_error.call_args.args[1] == "conflict"
        coordinator.client.start.assert_not_awaited()

        params["checkpoint_id"] = "current-checkpoint"
        asyncio.run(unwrap(_ws_action)(Mock(), connection, params))
        coordinator.client.start.assert_awaited_once_with(
            "rollback",
            "docker/sample",
            expected_targets=None,
            inventory_generation=status["inventory_generation"],
            checkpoint_id="current-checkpoint",
        )
