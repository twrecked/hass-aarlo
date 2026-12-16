"""Single-step movement controls for motorized Arlo cameras."""

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from pyaarlo.camera import ArloCamera

from .const import COMPONENT_DATA, COMPONENT_DOMAIN


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Create buttons only for axes advertised by this hardware revision."""
    buttons = []
    for camera in hass.data[COMPONENT_DATA].cameras:
        pan = camera.has_capability("pan")
        tilt = camera.has_capability("tilt")
        if pan:
            buttons.append(PtzButton(camera, "Pan left", "arrow-left", -0.05, 0))
            buttons.append(PtzButton(camera, "Pan right", "arrow-right", 0.05, 0))
        if tilt:
            buttons.append(PtzButton(camera, "Tilt up", "arrow-up", 0, 0.05))
            buttons.append(PtzButton(camera, "Tilt down", "arrow-down", 0, -0.05))
        if pan or tilt:
            buttons.append(PtzButton(camera, "Return home", "home", 0, 0))
    async_add_entities(buttons)


class PtzButton(ButtonEntity):
    """One directional step or a return to the stored home position."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self, camera: ArloCamera, name: str, icon: str, pan: float, tilt: float
    ) -> None:
        self._camera = camera
        self._pan = pan
        self._tilt = tilt
        self._attr_name = name
        self._attr_icon = f"mdi:{icon}"
        self._attr_unique_id = f"{camera.device_id}_ptz_{icon}"
        self._attr_device_info = DeviceInfo(
            identifiers={(COMPONENT_DOMAIN, camera.device_id)}
        )

    async def async_press(self) -> None:
        try:
            if self._pan or self._tilt:
                accepted = await self._camera.async_ptz_relative_move(self._pan, self._tilt)
            else:
                accepted = await self._camera.async_ptz_home()
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        if not accepted:
            raise HomeAssistantError("Arlo did not accept the PTZ command")
