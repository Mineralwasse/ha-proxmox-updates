"""Admin-only maintenance and node status for the Proxmox Center."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback

from .agent_client import (
    JOB_ACTIONS,
    AgentError,
    action_route,
    get_target,
    target_is_current,
)
from .const import DOMAIN
from .coordinator import ProxmoxConfigEntry, ProxmoxCoordinator

STATUS_TYPE = f"{DOMAIN}/status"
ACTION_TYPE = f"{DOMAIN}/action"
JOB_TYPE = f"{DOMAIN}/job"


@callback
def async_register_websocket(hass: HomeAssistant) -> None:
    """Register the panel's websocket commands."""
    for command in (_ws_status, _ws_action, _ws_job):
        websocket_api.async_register_command(hass, command)


@callback
def _entry(hass: HomeAssistant, entry_id: str) -> ProxmoxConfigEntry | None:
    entry = hass.config_entries.async_get_entry(entry_id)
    if (
        entry is not None
        and entry.domain == DOMAIN
        and entry.state is ConfigEntryState.LOADED
        and isinstance(getattr(entry, "runtime_data", None), ProxmoxCoordinator)
    ):
        return entry
    return None


@websocket_api.websocket_command({vol.Required("type"): STATUS_TYPE})
@websocket_api.require_admin
@callback
def _ws_status(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    nodes = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        loaded = _entry(hass, entry.entry_id)
        coordinator = loaded.runtime_data if loaded else None
        nodes.append(
            {
                "entry_id": entry.entry_id,
                "title": entry.title,
                "online": bool(coordinator and coordinator.last_update_success),
                "status": coordinator.data if coordinator else None,
            }
        )
    connection.send_result(msg["id"], {"nodes": nodes})


@websocket_api.websocket_command(
    {
        vol.Required("type"): ACTION_TYPE,
        vol.Required("entry_id"): vol.All(str, vol.Length(min=1, max=128)),
        vol.Required("action"): vol.In(JOB_ACTIONS),
        vol.Optional("target"): vol.All(str, vol.Length(min=1, max=160)),
        vol.Optional("inventory_generation"): vol.All(str, vol.Length(min=32, max=32)),
        vol.Optional("checkpoint_id"): vol.All(str, vol.Length(min=1, max=128)),
        vol.Optional("expected_targets"): vol.All(
            [vol.All(str, vol.Length(min=1, max=160))],
            vol.Length(min=1, max=4096),
        ),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def _ws_action(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    entry = _entry(hass, msg["entry_id"])
    if entry is None:
        connection.send_error(msg["id"], "not_found", "Proxmox node is not loaded")
        return
    coordinator = entry.runtime_data
    status = coordinator.data
    if not status or not coordinator.last_update_success:
        connection.send_error(msg["id"], "not_ready", "Proxmox agent is unavailable")
        return
    if not status["capabilities"]["maintenance"]:
        connection.send_error(
            msg["id"], "unauthorized", "The configured agent key allows monitoring only"
        )
        return

    action, target = msg["action"], msg.get("target")
    if action_route(action, target) is None:
        connection.send_error(
            msg["id"], "invalid_target", "The action does not support this target"
        )
        return
    generation = msg.get("inventory_generation")
    if action != "check" and generation != status["inventory_generation"]:
        connection.send_error(
            msg["id"],
            "conflict",
            "The inventory changed. Refresh and review the target before continuing",
        )
        return
    if (
        action in {"plan", "execute-plan"}
        and status["capabilities"].get("maintenance_plan") is not True
    ):
        connection.send_error(
            msg["id"], "not_ready", "This agent does not offer maintenance planning"
        )
        return
    if action == "rollback":
        info = get_target(status, target)
        checkpoint = info.get("rollback") if info else None
        if not checkpoint or checkpoint["id"] != msg.get("checkpoint_id"):
            connection.send_error(
                msg["id"],
                "conflict",
                "Review the current rollback checkpoint before continuing",
            )
            return
    elif target and target != "all" and action != "execute-plan":
        info = get_target(status, target)
        if not target_is_current(status, info):
            connection.send_error(
                msg["id"], "not_ready", "The target has no current successful check"
            )
            return
        if not info or (
            (action == "update" and not info["can_update"])
            or (action == "reboot" and not info["can_reboot"])
            or (action == "preview" and not info.get("can_preview", True))
        ):
            connection.send_error(
                msg["id"], "not_ready", "The target does not allow this action"
            )
            return
    checkpoint_params = (
        {"checkpoint_id": msg["checkpoint_id"]} if "checkpoint_id" in msg else {}
    )
    try:
        job_id = await coordinator.client.start(
            action,
            target,
            expected_targets=msg.get("expected_targets"),
            inventory_generation=generation,
            **checkpoint_params,
        )
    except ValueError:
        connection.send_error(
            msg["id"],
            "invalid_selection",
            "Confirm the current selection of update targets",
        )
        return
    except AgentError as err:
        _send_agent_error(connection, msg["id"], err)
        if err.status == 409:
            await coordinator.async_request_refresh()
        return
    connection.send_result(msg["id"], {"job_id": job_id})
    await coordinator.async_request_refresh()


@websocket_api.websocket_command(
    {
        vol.Required("type"): JOB_TYPE,
        vol.Required("entry_id"): vol.All(str, vol.Length(min=1, max=128)),
        vol.Required("job_id"): vol.All(str, vol.Length(min=1, max=128)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def _ws_job(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    entry = _entry(hass, msg["entry_id"])
    if entry is None:
        connection.send_error(msg["id"], "not_found", "Proxmox node is not loaded")
        return
    try:
        job = await entry.runtime_data.client.job(msg["job_id"])
    except ValueError:
        connection.send_error(msg["id"], "invalid_job", "Invalid job ID")
        return
    except AgentError as err:
        _send_agent_error(connection, msg["id"], err)
        return
    connection.send_result(msg["id"], job)
    if job["state"] in {"succeeded", "failed"}:
        await entry.runtime_data.async_request_refresh()


def _send_agent_error(
    connection: websocket_api.ActiveConnection, message_id: int, error: AgentError
) -> None:
    code, message = {
        401: ("unauthorized", "Agent authentication failed"),
        403: ("unauthorized", "The agent refused this maintenance action"),
        404: ("not_found", "The agent could not find this target or job"),
        409: (
            "conflict",
            "The inventory changed, another job is running, or maintenance prerequisites are missing",
        ),
        422: ("precondition", "Maintenance prerequisites are missing"),
    }.get(error.status, ("agent_error", "The agent could not complete the request"))
    connection.send_error(message_id, code, message)
