"""Tests for Aarlo event captions and recognition integration."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.const import ATTR_DEVICE_ID, ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from pyaarlo.constant import (
    CAPTION_UPDATE_KEY,
    LAST_CAPTURE_KEY,
    LAST_VIDEO_CAPTION_KEY,
    LAST_VIDEO_CREATED_KEY,
    LAST_VIDEO_PEOPLE_KEY,
    LAST_VIDEO_VEHICLES_KEY,
)

from custom_components.aarlo import async_setup_entry, async_unload_entry, update_listener
from custom_components.aarlo.camera import ArloCam
from custom_components.aarlo.const import (
    ATTR_CAPTION,
    ATTR_CAPTURED_AT,
    ATTR_PEOPLE,
    ATTR_RECOGNIZED_PEOPLE,
    ATTR_RECOGNIZED_VEHICLES,
    ATTR_UPDATE,
    ATTR_VEHICLES,
    COMPONENT_CONFIG,
    COMPONENT_DATA,
    COMPONENT_DOMAIN,
    CONF_EVENT_CAPTIONS,
    EVENT_CAPTION_UPDATED,
)
from custom_components.aarlo.sensor import ArloSensor, SENSOR_TYPES


DEVICE_ID = "cam-driveway-123"
TIMESTAMP_MS = 1716573880000


class FakeCamera:
    def __init__(self, device_id=DEVICE_ID, name="Driveway"):
        self.device_id = device_id
        self.name = name
        self.unique_id = f"aarlo_{device_id}"
        self.model_id = "VMC4040P"
        self.last_video_url = "https://example.com/video.mp4"
        self.last_video_thumbnail_url = "https://example.com/thumb.jpg"
        self.last_video_object_type = "vehicle"
        self.last_video_object_region = None
        self.last_video_caption = "Steve's Car drives away"
        self.last_video_people = []
        self.last_video_vehicles = ["Steve's Car"]
        self.has_ai_captions = True
        self.has_vehicle_recognition = True
        self.has_face_recognition = False
        self.timezone = "America/New_York"
        self.state = "idle"
        self.is_on = True
        self.interface_version = "i001"
        self.created = TIMESTAMP_MS
        self.callbacks = {}

    def add_attr_callback(self, attr, cb):
        self.callbacks.setdefault(attr, []).append(cb)

    def attribute(self, attr, default=None):
        if attr == LAST_VIDEO_CREATED_KEY:
            return self.created
        if attr == LAST_CAPTURE_KEY:
            return "05-24 18:04"
        if attr == LAST_VIDEO_CAPTION_KEY:
            return self.last_video_caption
        if attr == LAST_VIDEO_PEOPLE_KEY:
            return self.last_video_people
        if attr == LAST_VIDEO_VEHICLES_KEY:
            return self.last_video_vehicles
        return default

    def fire_callback(self, attr, value):
        for cb in self.callbacks.get(attr, []):
            cb(self, attr, value)


def test_sensor_last_capture_attributes():
    camera = FakeCamera()
    sensor_value = SENSOR_TYPES["last_capture"]
    sensor = ArloSensor(None, camera, {}, "last_capture", sensor_value)

    attrs = sensor.extra_state_attributes
    assert attrs[ATTR_CAPTURED_AT] == "2024-05-24T18:04:40.000+00:00"
    assert attrs[ATTR_CAPTION] == "Steve's Car drives away"
    assert attrs[ATTR_RECOGNIZED_PEOPLE] is None
    assert attrs[ATTR_RECOGNIZED_VEHICLES] == ["Steve's Car"]


def test_sensor_last_capture_attributes_when_disabled():
    camera = FakeCamera()
    arlo = MagicMock()
    arlo.feed.is_captions_enabled = False
    sensor_value = SENSOR_TYPES["last_capture"]
    sensor = ArloSensor(arlo, camera, {}, "last_capture", sensor_value)

    attrs = sensor.extra_state_attributes
    assert attrs[ATTR_CAPTURED_AT] == "2024-05-24T18:04:40.000+00:00"
    assert ATTR_CAPTION not in attrs
    assert ATTR_RECOGNIZED_PEOPLE not in attrs
    assert ATTR_RECOGNIZED_VEHICLES not in attrs


@pytest.mark.asyncio
async def test_sensor_caption_updates_trigger_state_update():
    camera = FakeCamera()
    sensor_value = SENSOR_TYPES["last_capture"]
    sensor = ArloSensor(None, camera, {}, "last_capture", sensor_value)
    sensor.schedule_update_ha_state = MagicMock()

    await sensor.async_added_to_hass()
    camera.fire_callback(LAST_VIDEO_CAPTION_KEY, "New Caption")

    sensor.schedule_update_ha_state.assert_called_once()


def test_camera_has_ai_captions_attributes():
    from types import SimpleNamespace
    from custom_components.aarlo.camera import DATA_FFMPEG

    device = MagicMock()
    device.has_ai_captions = True
    device.has_vehicle_recognition = True
    device.has_face_recognition = False
    device.has_capability.return_value = False
    hass = SimpleNamespace(data={DATA_FFMPEG: MagicMock()})
    cam_entity = ArloCam(device, {}, hass)
    attrs = cam_entity.extra_state_attributes
    assert attrs["has_ai_captions"] is True
    assert attrs["has_vehicle_recognition"] is True
    assert attrs["has_face_recognition"] is False


@pytest.mark.asyncio
async def test_caption_update_event_firing():
    hass = MagicMock()
    hass.async_add_executor_job = AsyncMock(return_value="")
    events = []
    hass.bus.async_fire.side_effect = lambda ev_type, ev_data: events.append((ev_type, ev_data))

    camera = FakeCamera()
    arlo = MagicMock()
    arlo.name = "Arlo Hub"
    arlo.device_id = "hub-1"
    arlo.model_id = "VMB5000"
    arlo.devices = []
    arlo.cameras = [camera]
    arlo.feed = MagicMock()
    arlo.is_connected = True

    entry = MagicMock()
    entry.title = "Aarlo"
    entry.data = {}
    entry.options = {CONF_EVENT_CAPTIONS: True}

    with (
        patch("custom_components.aarlo.async_login", AsyncMock(return_value=arlo)),
        patch("homeassistant.helpers.device_registry.async_get"),
        patch("homeassistant.helpers.entity_registry.async_get") as mock_er,
        patch.object(hass.config_entries, "async_forward_entry_setups", AsyncMock(return_value=True)),
    ):
        mock_er.return_value.async_get_entity_id.return_value = "camera.aarlo_driveway"
        success = await async_setup_entry(hass, entry)
        assert success is True
        arlo.feed.enable_captions.assert_called_with(True)

        # Fire caption update
        camera.fire_callback(CAPTION_UPDATE_KEY, {
            "device_id": DEVICE_ID,
            "created": TIMESTAMP_MS,
            "caption": "Steve's Car drives away",
            "people": [],
            "vehicles": ["Steve's Car"],
            "captured_at": "2024-05-24T18:04:40.000+00:00",
            "update": False,
        })

    assert len(events) == 1
    ev_type, ev = events[0]
    assert ev_type == EVENT_CAPTION_UPDATED
    assert ev[ATTR_ENTITY_ID] == "camera.aarlo_driveway"
    assert ev[ATTR_DEVICE_ID] == DEVICE_ID
    assert ev[ATTR_CAPTION] == "Steve's Car drives away"
    assert ev[ATTR_PEOPLE] == []
    assert ev[ATTR_VEHICLES] == ["Steve's Car"]
    assert ev[ATTR_CAPTURED_AT] == "2024-05-24T18:04:40.000+00:00"
    assert ev[ATTR_UPDATE] is False
