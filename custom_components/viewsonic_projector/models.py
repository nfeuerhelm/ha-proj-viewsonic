"""Runtime data shared between the ViewSonic projector platforms."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry  # type: ignore

if TYPE_CHECKING:
    from .binary_sensor import ProjectorConnectionSensor
    from .media_player import ViewSonicProjector


@dataclass
class ViewSonicData:
    """Objects owned by a single config entry."""

    projector: ViewSonicProjector
    connection: ProjectorConnectionSensor | None = None


type ViewSonicConfigEntry = ConfigEntry[ViewSonicData]
