"""One Home Assistant coordinator per Proxmox node."""

from __future__ import annotations

from datetime import timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .agent_client import (
    AgentAuthError,
    AgentClient,
    AgentError,
    AgentProtocolError,
    AgentStatus,
)
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


class ProxmoxCoordinator(DataUpdateCoordinator[AgentStatus]):
    """Track status, retaining the last successful response while offline."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: AgentClient,
        interval: int,
    ) -> None:
        self.client = client
        self.agent_id: str | None = entry.data.get("agent_id")
        self._normal_interval = timedelta(seconds=interval)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=self._normal_interval,
        )

    async def _async_update_data(self) -> AgentStatus:
        try:
            status = await self.client.status()
        except AgentAuthError as err:
            raise ConfigEntryAuthFailed(
                "The Proxmox agent did not accept the API key"
            ) from err
        except AgentProtocolError as err:
            if not self.data:
                raise ConfigEntryError(
                    "The Proxmox agent must support API version 2"
                ) from err
            raise UpdateFailed(
                "The Proxmox agent returned an unsupported status"
            ) from err
        except AgentError as err:
            raise UpdateFailed("The Proxmox agent is unavailable") from err

        if self.agent_id is not None and status["agent_id"] != self.agent_id:
            if not self.data:
                raise ConfigEntryError(
                    "The configured endpoint belongs to a different Proxmox agent"
                )
            raise UpdateFailed(
                "The configured endpoint belongs to a different Proxmox agent"
            )

        self.agent_id = status["agent_id"]
        self.update_interval = (
            timedelta(seconds=3)
            if status.get("active_job") or status["checking"] or status["updating"]
            else self._normal_interval
        )
        return status


ProxmoxConfigEntry = ConfigEntry[ProxmoxCoordinator]
