"""Home Assistant pan/tilt controls."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import voluptuous as vol
from homeassistant.exceptions import HomeAssistantError

from custom_components.aarlo.button import async_setup_entry
from custom_components.aarlo.camera import ArloCam, PTZ_FIELDS
from custom_components.aarlo.const import COMPONENT_DATA


@pytest.mark.asyncio
async def test_ptz_buttons_only_for_supported_axes():
    fixed = SimpleNamespace(has_capability=lambda axis: False)
    pan = SimpleNamespace(
        device_id="garden",
        has_capability=lambda axis: axis == "pan",
        async_ptz_relative_move=AsyncMock(return_value=True),
        async_ptz_home=AsyncMock(return_value=True),
    )
    hass = SimpleNamespace(data={COMPONENT_DATA: SimpleNamespace(cameras=[fixed, pan])})
    buttons = []
    await async_setup_entry(hass, MagicMock(), buttons.extend)
    assert len(buttons) == 3
    for button in buttons:
        await button.async_press()
    pan.async_ptz_relative_move.assert_any_await(-0.05, 0)
    pan.async_ptz_relative_move.assert_any_await(0.05, 0)
    pan.async_ptz_home.assert_awaited_once()


@pytest.mark.asyncio
async def test_ptz_action_validation_and_diagonal():
    camera = MagicMock(spec=ArloCam)
    camera._camera = AsyncMock()
    schema = vol.Schema(PTZ_FIELDS)
    await ArloCam.async_ptz(camera, **schema({"pan": "left", "tilt": "up"}))
    camera._camera.async_ptz_relative_move.assert_awaited_once_with(-0.05, 0.05)
    with pytest.raises(vol.Invalid):
        schema({"pan": "right", "distance": 2})
    with pytest.raises(HomeAssistantError):
        await ArloCam.async_ptz(camera, **schema({"home": True, "tilt": "up"}))
    camera._camera.async_ptz_home.assert_not_awaited()
