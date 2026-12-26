"""Home Assistant integration for the versioned Proxmox update agent."""

from __future__ import annotations

from asyncio import Lock
from dataclasses import dataclass, field
from pathlib import Path

from homeassistant.components import frontend as ha_frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration

from .agent_client import AgentClient
from .const import (
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    PANEL_PATH,
)
from .coordinator import ProxmoxConfigEntry, ProxmoxCoordinator
from .websocket import async_register_websocket

PLATFORMS = (Platform.UPDATE, Platform.SENSOR, Platform.BINARY_SENSOR)
_STATIC_URL = "/proxmox_updates_frontend"


@dataclass
class PanelRuntime:
    """Track the panel across load, reload and removal of multiple nodes."""

    module_url: str
    entries: set[str] = field(default_factory=set)
    lock: Lock = field(default_factory=Lock)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register shared routes once for this Home Assistant instance."""
    integration = await async_get_integration(hass, DOMAIN)
    frontend_dir = Path(__file__).parent / "frontend"
    await hass.http.async_register_static_paths(
        [StaticPathConfig(_STATIC_URL, str(frontend_dir), False)]
    )
    hass.data[DOMAIN] = PanelRuntime(
        f"{_STATIC_URL}/proxmox-updates-panel.js?v={integration.version}"
    )
    async_register_websocket(hass)
    return True


@callback
def _migrate_registry(
    hass: HomeAssistant, entry: ProxmoxConfigEntry, agent_id: str
) -> None:
    registry = er.async_get(hass)
    for registered in er.async_entries_for_config_entry(registry, entry.entry_id):
        if registered.platform != DOMAIN:
            continue
        if registered.domain == Platform.BUTTON:
            if registered.disabled_by is None:
                registry.async_update_entity(
                    registered.entity_id,
                    disabled_by=er.RegistryEntryDisabler.INTEGRATION,
                )
        elif registered.unique_id.startswith(
            "proxmox_"
        ) and not registered.unique_id.startswith(f"{agent_id}:"):
            registry.async_update_entity(
                registered.entity_id, new_unique_id=f"{agent_id}:{registered.unique_id}"
            )


async def async_migrate_entry(hass: HomeAssistant, entry: ProxmoxConfigEntry) -> bool:
    """Retain the connection settings of a v1 entry until it reconnects."""
    if entry.version == 1:
        hass.config_entries.async_update_entry(entry, version=2)
    return entry.version == 2


async def async_setup_entry(hass: HomeAssistant, entry: ProxmoxConfigEntry) -> bool:
    """Connect, bind registry identity and forward the native entities."""
    try:
        client = AgentClient(
            async_get_clientsession(hass),
            entry.data["url"],
            entry.data.get("api_key", ""),
        )
    except (KeyError, ValueError) as err:
        raise ConfigEntryAuthFailed(
            "Configure a secure agent URL and an API key"
        ) from err

    interval = entry.data.get("scan_interval", DEFAULT_SCAN_INTERVAL)
    if (
        type(interval) is not int
        or not MIN_SCAN_INTERVAL <= interval <= MAX_SCAN_INTERVAL
    ):
        interval = DEFAULT_SCAN_INTERVAL

    coordinator = ProxmoxCoordinator(hass, entry, client, interval)
    await coordinator.async_config_entry_first_refresh()
    agent_id = coordinator.data["agent_id"]
    for other in hass.config_entries.async_entries(DOMAIN):
        if other.entry_id != entry.entry_id and (
            other.unique_id == agent_id or other.data.get("agent_id") == agent_id
        ):
            raise ConfigEntryError("This Proxmox agent is already configured")
    _migrate_registry(hass, entry, agent_id)
    if entry.unique_id != agent_id or entry.data.get("agent_id") != agent_id:
        hass.config_entries.async_update_entry(
            entry, unique_id=agent_id, data={**entry.data, "agent_id": agent_id}
        )
    entry.runtime_data = coordinator

    await _async_register_panel_entry(hass, entry.entry_id)
    forwarded = False
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        forwarded = True
    finally:
        if not forwarded:
            await _async_unregister_panel_entry(hass, entry.entry_id)
    return True


async def _async_register_panel_entry(hass: HomeAssistant, entry_id: str) -> None:
    panel: PanelRuntime = hass.data[DOMAIN]
    async with panel.lock:
        if not panel.entries:
            try:
                await panel_custom.async_register_panel(
                    hass,
                    webcomponent_name="proxmox-updates-panel",
                    frontend_url_path=PANEL_PATH,
                    sidebar_title="Proxmox Center",
                    sidebar_icon="mdi:server-network",
                    module_url=panel.module_url,
                    require_admin=True,
                )
            except ValueError as err:
                raise ConfigEntryError(
                    "The Proxmox Center URL is already in use"
                ) from err
        panel.entries.add(entry_id)


async def _async_unregister_panel_entry(hass: HomeAssistant, entry_id: str) -> None:
    panel: PanelRuntime = hass.data[DOMAIN]
    async with panel.lock:
        if entry_id not in panel.entries:
            return
        panel.entries.remove(entry_id)
        if not panel.entries:
            ha_frontend.async_remove_panel(hass, PANEL_PATH, warn_if_unknown=False)


async def async_unload_entry(hass: HomeAssistant, entry: ProxmoxConfigEntry) -> bool:
    """Unload node entities and remove the panel when the final node leaves."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False

    await _async_unregister_panel_entry(hass, entry.entry_id)
    return True
