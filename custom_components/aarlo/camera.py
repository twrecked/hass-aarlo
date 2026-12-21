"""
Support for Arlo Cameras.

For more details about this platform, please refer to the documentation at
https://github.com/twrecked/hass-aarlo/blob/master/README.md
https://www.home-assistant.io/integrations/camera
"""
from __future__ import annotations

import asyncio
import base64
import logging
import voluptuous as vol
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit
from haffmpeg.camera import CameraMjpeg

import homeassistant.helpers.config_validation as cv
from homeassistant.components import websocket_api
from homeassistant.components.camera.const import (
    CameraState
)
from homeassistant.components.camera import (
    ATTR_FILENAME,
    Camera,
    CameraEntityFeature,
    DOMAIN as CAMERA_DOMAIN,
    StreamType,
    WebRTCAnswer,
    WebRTCClientConfiguration,
    WebRTCSendMessage,
)
from homeassistant.components.ffmpeg import DATA_FFMPEG
from homeassistant.const import (
    ATTR_ATTRIBUTION,
    ATTR_BATTERY_LEVEL,
    ATTR_ENTITY_ID,
)
from homeassistant.core import HomeAssistant, callback
from webrtc_models import RTCIceServer
from pyaarlo.sip import ArloSipError
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_platform
from homeassistant.helpers.typing import VolDictType
from homeassistant.helpers.aiohttp_client import async_aiohttp_proxy_stream
from homeassistant.helpers.config_validation import PLATFORM_SCHEMA
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.config_entries import ConfigEntry
from homeassistant.util import slugify
from .utils import get_entity_identifiers

import pyaarlo
from pyaarlo.constant import (
    ACTIVITY_STATE_KEY,
    CHARGER_KEY,
    CHARGING_KEY,
    CONNECTION_KEY,
    LAST_IMAGE_DATA_KEY,
    LAST_IMAGE_KEY,
    LAST_IMAGE_SRC_KEY,
    MEDIA_UPLOAD_KEY,
    PRIVACY_KEY,
    RECENT_ACTIVITY_KEY,
    SIREN_STATE_KEY,
)

from .const import (
    ATTR_BATTERY_TECH,
    ATTR_CHARGER_TYPE,
    COMPONENT_ATTRIBUTION,
    COMPONENT_BRAND,
    COMPONENT_CONFIG,
    COMPONENT_DATA,
    COMPONENT_DOMAIN,
    COMPONENT_SERVICES,
    CONF_ADD_AARLO_PREFIX,
    CONF_SAVE_UPDATES_TO,
    CONF_STREAM_SNAPSHOT,
    CONF_WEBRTC,
    DEFAULT_WEBRTC,
    STATE_ALARM_ARLO_ARMED,
    STATE_ALARM_ARLO_DISARMED,
)
from .utils import get_entity_from_domain


_LOGGER = logging.getLogger(__name__)

DEPENDENCIES = [COMPONENT_DOMAIN, "ffmpeg"]

ATTR_BRIGHTNESS = "brightness"
ATTR_FLIPPED = "flipped"
ATTR_MIRRORED = "mirrored"
ATTR_MOTION = "motion_detection_sensitivity"
ATTR_POWERSAVE = "power_save_mode"
ATTR_SIGNAL_STRENGTH = "signal_strength"
ATTR_UNSEEN_VIDEOS = "unseen_videos"
ATTR_RECENT_ACTIVITY = "recent_activity"
ATTR_IMAGE_SRC = "image_source"
ATTR_CHARGING = "charging"
ATTR_WIRED = "wired"
ATTR_WIRED_ONLY = "wired_only"
ATTR_LAST_VIDEO = "last_video"
ATTR_VOLUME = "volume"
ATTR_LAST_THUMBNAIL = "last_thumbnail"
ATTR_DURATION = "duration"
ATTR_TIME_ZONE = "time_zone"
ATTR_STATE = "state"

CONF_FFMPEG_ARGUMENTS = "ffmpeg_arguments"
DEFAULT_FFMPEG_ARGUMENTS = "-pred 1 -q:v 2 -r 5"

POWERSAVE_MODE_MAPPING = {1: "best_battery_life", 2: "optimized", 3: "best_video"}

PLATFORM_SCHEMA = PLATFORM_SCHEMA.extend({
    vol.Optional(CONF_FFMPEG_ARGUMENTS): cv.string,
})

CAMERA_SERVICE_SCHEMA = vol.Schema({vol.Required(ATTR_ENTITY_ID): cv.comp_entity_ids})
PTZ_FIELDS: VolDictType = {
    vol.Optional("pan"): vol.In(("left", "right")),
    vol.Optional("tilt"): vol.In(("up", "down")),
    vol.Optional("distance", default=0.05): vol.All(
        vol.Coerce(float), vol.Range(min=0, min_included=False, max=1)
    ),
    vol.Optional("home", default=False): cv.boolean,
}
CAMERA_SERVICE_SNAPSHOT = CAMERA_SERVICE_SCHEMA.extend({
    vol.Required(ATTR_FILENAME): cv.template
})

SERVICE_REQUEST_SNAPSHOT = "camera_request_snapshot"
SERVICE_REQUEST_SNAPSHOT_TO_FILE = "camera_request_snapshot_to_file"
SERVICE_REQUEST_VIDEO_TO_FILE = "camera_request_video_to_file"
SERVICE_STOP_ACTIVITY = "camera_stop_activity"
SERVICE_RECORD_START = "camera_start_recording"
SERVICE_RECORD_STOP = "camera_stop_recording"

ICE_GATHER_DEBOUNCE_SECONDS = 0.3
ICE_GATHER_MAX_WAIT_SECONDS = 2.0
SIREN_ON_SCHEMA = vol.Schema({
    vol.Required(ATTR_ENTITY_ID): cv.comp_entity_ids,
    vol.Required(ATTR_DURATION): cv.positive_int,
    vol.Required(ATTR_VOLUME): cv.positive_int,
})
SIREN_OFF_SCHEMA = vol.Schema({
    vol.Required(ATTR_ENTITY_ID): cv.comp_entity_ids,
})
RECORD_START_SCHEMA = vol.Schema({
    vol.Required(ATTR_ENTITY_ID): cv.comp_entity_ids,
    vol.Required(ATTR_DURATION): cv.positive_int,
})

WS_TYPE_VIDEO_URL = "aarlo_video_url"
WS_TYPE_LIBRARY = "aarlo_library"
WS_TYPE_STREAM_URL = "aarlo_stream_url"
WS_TYPE_SNAPSHOT_IMAGE = "aarlo_snapshot_image"
WS_TYPE_REQUEST_SNAPSHOT = "aarlo_request_snapshot"
WS_TYPE_VIDEO_DATA = "aarlo_video_data"
WS_TYPE_STOP_ACTIVITY = "aarlo_stop_activity"
WS_TYPE_SIREN_ON = "aarlo_camera_siren_on"
WS_TYPE_SIREN_OFF = "aarlo_camera_siren_off"
SCHEMA_WS_VIDEO_URL = websocket_api.BASE_COMMAND_MESSAGE_SCHEMA.extend({
    vol.Required("type"): WS_TYPE_VIDEO_URL,
    vol.Required("entity_id"): cv.entity_id,
    vol.Required("index"): cv.positive_int,
})
SCHEMA_WS_LIBRARY = websocket_api.BASE_COMMAND_MESSAGE_SCHEMA.extend({
    vol.Required("type"): WS_TYPE_LIBRARY,
    vol.Required("entity_id"): cv.entity_id,
    vol.Required("at_most"): cv.positive_int,
})
SCHEMA_WS_STREAM_URL = websocket_api.BASE_COMMAND_MESSAGE_SCHEMA.extend({
    vol.Required("type"): WS_TYPE_STREAM_URL,
    vol.Required("entity_id"): cv.entity_id,
    vol.Optional("user_agent"): cv.string,
})
SCHEMA_WS_SNAPSHOT_IMAGE = websocket_api.BASE_COMMAND_MESSAGE_SCHEMA.extend({
    vol.Required("type"): WS_TYPE_SNAPSHOT_IMAGE,
    vol.Required("entity_id"): cv.entity_id,
})
SCHEMA_WS_REQUEST_SNAPSHOT = websocket_api.BASE_COMMAND_MESSAGE_SCHEMA.extend({
    vol.Required("type"): WS_TYPE_REQUEST_SNAPSHOT,
    vol.Required("entity_id"): cv.entity_id,
})
SCHEMA_WS_VIDEO_DATA = websocket_api.BASE_COMMAND_MESSAGE_SCHEMA.extend({
    vol.Required("type"): WS_TYPE_VIDEO_DATA, vol.Required("entity_id"): cv.entity_id
})
SCHEMA_WS_STOP_ACTIVITY = websocket_api.BASE_COMMAND_MESSAGE_SCHEMA.extend({
    vol.Required("type"): WS_TYPE_STOP_ACTIVITY,
    vol.Required("entity_id"): cv.entity_id,
})
SCHEMA_WS_SIREN_ON = websocket_api.BASE_COMMAND_MESSAGE_SCHEMA.extend({
    vol.Required("type"): WS_TYPE_SIREN_ON,
    vol.Required("entity_id"): cv.entity_id,
    vol.Required(ATTR_DURATION): cv.positive_int,
    vol.Required(ATTR_VOLUME): cv.positive_int,
})
SCHEMA_WS_SIREN_OFF = websocket_api.BASE_COMMAND_MESSAGE_SCHEMA.extend({
    vol.Required("type"): WS_TYPE_SIREN_OFF, vol.Required("entity_id"): cv.entity_id
})


async def async_setup_entry(
        hass: HomeAssistant,
        _entry: ConfigEntry,
        async_add_entities: Callable[[list], None],
) -> None:
    """Set up an Arlo IP Camera."""

    arlo = hass.data[COMPONENT_DATA]
    aarlo_config = hass.data[COMPONENT_CONFIG][COMPONENT_DOMAIN]
    webrtc_enabled = aarlo_config.get(CONF_WEBRTC, DEFAULT_WEBRTC)

    cameras: list[ArloCam] = []
    cameras_with_siren = False
    for camera in arlo.cameras:
        if webrtc_enabled and hasattr(camera, "async_update_capabilities"):
            try:
                await camera.async_update_capabilities()
            except Exception as e:
                _LOGGER.debug(f"could not pre-fetch capabilities for {camera.name}: {e}")

        if webrtc_enabled and getattr(camera, "supports_sip_streaming", False):
            _LOGGER.info(f"{camera.name} supports SIP/WebRTC streaming")
            cameras.append(ArloSipCam(camera, aarlo_config, hass))
        else:
            cameras.append(ArloCam(camera, aarlo_config, hass))
        if camera.has_capability(SIREN_STATE_KEY):
            cameras_with_siren = True

    async_add_entities(cameras)
    entity_platform.async_get_current_platform().async_register_entity_service(
        "camera_ptz", PTZ_FIELDS, "async_ptz"
    )

    # Component services
    async def async_service_callback(call):
        """Call aarlo service handler."""
        _LOGGER.info("%s service called", call.service)
        if call.service == SERVICE_REQUEST_SNAPSHOT:
            await async_camera_snapshot_service(hass, call)
        elif call.service == SERVICE_REQUEST_SNAPSHOT_TO_FILE:
            await async_camera_snapshot_to_file_service(hass, call)
        elif call.service == SERVICE_REQUEST_VIDEO_TO_FILE:
            await async_camera_video_to_file_service(hass, call)
        elif call.service == SERVICE_STOP_ACTIVITY:
            await async_camera_stop_activity_service(hass, call)
        elif call.service == SERVICE_RECORD_START:
            await async_camera_start_recording_service(hass, call)
        elif call.service == SERVICE_RECORD_STOP:
            await async_camera_stop_recording_service(hass, call)

    if not hasattr(hass.data[COMPONENT_SERVICES], CAMERA_DOMAIN):
        _LOGGER.info("installing handlers")
        hass.data[COMPONENT_SERVICES][CAMERA_DOMAIN] = "installed"
        hass.services.async_register(
            COMPONENT_DOMAIN,
            SERVICE_REQUEST_SNAPSHOT,
            async_service_callback,
            schema=CAMERA_SERVICE_SCHEMA,
        )
        hass.services.async_register(
            COMPONENT_DOMAIN,
            SERVICE_REQUEST_SNAPSHOT_TO_FILE,
            async_service_callback,
            schema=CAMERA_SERVICE_SNAPSHOT,
        )
        hass.services.async_register(
            COMPONENT_DOMAIN,
            SERVICE_REQUEST_VIDEO_TO_FILE,
            async_service_callback,
            schema=CAMERA_SERVICE_SNAPSHOT,
        )
        hass.services.async_register(
            COMPONENT_DOMAIN,
            SERVICE_STOP_ACTIVITY,
            async_service_callback,
            schema=CAMERA_SERVICE_SCHEMA,
        )
        hass.services.async_register(
            COMPONENT_DOMAIN,
            SERVICE_RECORD_START,
            async_service_callback,
            schema=RECORD_START_SCHEMA,
        )
        hass.services.async_register(
            COMPONENT_DOMAIN,
            SERVICE_RECORD_STOP,
            async_service_callback,
            schema=CAMERA_SERVICE_SCHEMA,
        )

    # Websockets
    websocket_api.async_register_command(
        hass, WS_TYPE_VIDEO_URL, websocket_video_url, SCHEMA_WS_VIDEO_URL
    )
    websocket_api.async_register_command(
        hass, WS_TYPE_LIBRARY, websocket_library, SCHEMA_WS_LIBRARY
    )
    websocket_api.async_register_command(
        hass, WS_TYPE_STREAM_URL, websocket_stream_url, SCHEMA_WS_STREAM_URL
    )
    websocket_api.async_register_command(
        hass, WS_TYPE_SNAPSHOT_IMAGE, websocket_snapshot_image, SCHEMA_WS_SNAPSHOT_IMAGE
    )
    websocket_api.async_register_command(
        hass, WS_TYPE_REQUEST_SNAPSHOT, websocket_request_snapshot, SCHEMA_WS_REQUEST_SNAPSHOT
    )
    websocket_api.async_register_command(
        hass, WS_TYPE_VIDEO_DATA, websocket_video_data, SCHEMA_WS_VIDEO_DATA
    )
    websocket_api.async_register_command(
        hass, WS_TYPE_STOP_ACTIVITY, websocket_stop_activity, SCHEMA_WS_STOP_ACTIVITY
    )
    if cameras_with_siren:
        websocket_api.async_register_command(
            hass, WS_TYPE_SIREN_ON, websocket_siren_on, SCHEMA_WS_SIREN_ON
        )
        websocket_api.async_register_command(
            hass, WS_TYPE_SIREN_OFF, websocket_siren_off, SCHEMA_WS_SIREN_OFF
        )


class ArloCam(Camera):
    """An implementation of a Netgear Arlo IP camera."""

    _attr_suggested_object_id: str | None = None

    @property
    def suggested_object_id(self) -> str | None:
        return self._attr_suggested_object_id

    @suggested_object_id.setter
    def suggested_object_id(self, value: str | None) -> None:
        self._attr_suggested_object_id = value

    _camera: Any
    _state: str | None = None
    _recent: bool = False
    _last_image_source: str | None = None
    _ffmpeg_arguments: str = DEFAULT_FFMPEG_ARGUMENTS
    _stream_snapshot: bool = False
    _save_updates_to: str | None = None

    def __init__(self, camera, aarlo_config, hass):
        """Initialize an Arlo camera."""
        super().__init__()
        
        self._camera = camera
        self._state = None
        self._recent = False
        self._last_image_source = None
        self._stream_snapshot = aarlo_config.get(CONF_STREAM_SNAPSHOT)
        self._save_updates_to = aarlo_config.get(CONF_SAVE_UPDATES_TO)
        self._ffmpeg = hass.data[DATA_FFMPEG]
        self._recording_start_lock = asyncio.Lock()
        self._recording_consumer_task: asyncio.Task[None] | None = None

        self._attr_has_entity_name = True
        self._attr_name = None
        self._attr_unique_id, self.suggested_object_id = get_entity_identifiers(
            aarlo_config, camera
        )
        self.entity_id = f"{CAMERA_DOMAIN}.{self.suggested_object_id}"

        self._attr_brand = COMPONENT_BRAND
        # removed for issue #1019
        # self._attr_frontend_stream_type = StreamType.HLS
        self._attr_is_on = camera.is_on
        self._attr_model = camera.model_id
        self._attr_should_poll = False
        self._attr_supported_features = CameraEntityFeature.ON_OFF | CameraEntityFeature.STREAM
        self._attr_device_info = DeviceInfo(
            identifiers={(COMPONENT_DOMAIN, self._camera.device_id)},
            manufacturer=COMPONENT_BRAND,
        )
        _LOGGER.info(f"ArloCam: {self._camera.name} created")

    async def async_added_to_hass(self):
        """Register callbacks."""

        def update_state(_device, attr, value):
            _LOGGER.debug(f"callback:{self._camera.name}:{attr}:{str(value)[:120]}")

            # set state
            if attr == ACTIVITY_STATE_KEY or attr == CONNECTION_KEY:
                if value == "thermalShutdownCold":
                    self._state = "Offline, Too Cold"
                    self._attr_is_streaming = False
                    self._attr_is_recording = False
                    self.clear_stream()
                elif value == "unavailable":
                    self._state = "Unavailable"
                    self._attr_is_streaming = False
                    self._attr_is_recording = False
                    self.clear_stream()
                elif attr == CONNECTION_KEY:
                    # Connectivity notifications do not end camera activity.
                    pass
                elif value == "userStreamActive":
                    self._state = CameraState.STREAMING
                    self._attr_is_streaming = True
                    self._attr_is_recording = False
                elif value == "alertStreamActive":
                    self._state = CameraState.RECORDING
                    self._attr_is_streaming = False
                    self._attr_is_recording = True
                elif value == "fullFrameSnapshot":
                    self._attr_is_recording = True
                elif value == "startUserStream":
                    pass
                else:
                    self._state = CameraState.IDLE
                    self._attr_is_streaming = False
                    self._attr_is_recording = False
                    self.clear_stream()

            if attr == RECENT_ACTIVITY_KEY:
                self._recent = value

            # Trigger snapshot/capture/image updated events
            if attr == LAST_IMAGE_SRC_KEY:
                if (
                    self._last_image_source is not None
                    and self._last_image_source != value
                ):
                    if value.startswith("snapshot/"):
                        _LOGGER.debug("{0} snapshot updated".format(self.entity_id))
                        self.hass.bus.fire(
                            "aarlo_snapshot_updated",
                            {"entity_id": self.entity_id, "device_id": self.device_id},
                        )
                    else:
                        _LOGGER.debug("{0} capture updated".format(self.entity_id))
                        self.hass.bus.fire(
                            "aarlo_capture_updated",
                            {"entity_id": self.entity_id, "device_id": self.device_id},
                        )
                    self.hass.bus.fire(
                        "aarlo_image_updated",
                        {"entity_id": self.entity_id, "device_id": self.device_id},
                    )
                self._last_image_source = value

            # Save image if asked to
            if attr == LAST_IMAGE_DATA_KEY and self._save_updates_to != "":
                filename = "{}/{}.jpg".format(self._save_updates_to, self._attr_unique_id)
                _LOGGER.debug("saving to {}".format(filename))
                if not self.hass.config.is_allowed_path(filename):
                    _LOGGER.error("Can't write %s, no access to path!", filename)
                else:
                    with open(filename, "wb") as img_file:
                        img_file.write(value)

            # Is the camera on or off?
            if attr == PRIVACY_KEY:
                self._attr_is_on = not value

            # Signal changes.
            self.schedule_update_ha_state()

        self._camera.add_attr_callback(ACTIVITY_STATE_KEY, update_state)
        self._camera.add_attr_callback(CHARGER_KEY, update_state)
        self._camera.add_attr_callback(CHARGING_KEY, update_state)
        self._camera.add_attr_callback(CONNECTION_KEY, update_state)
        self._camera.add_attr_callback(LAST_IMAGE_KEY, update_state)
        self._camera.add_attr_callback(LAST_IMAGE_SRC_KEY, update_state)
        self._camera.add_attr_callback(LAST_IMAGE_DATA_KEY, update_state)
        self._camera.add_attr_callback(MEDIA_UPLOAD_KEY, update_state)
        self._camera.add_attr_callback(PRIVACY_KEY, update_state)
        self._camera.add_attr_callback(RECENT_ACTIVITY_KEY, update_state)

    async def handle_async_mjpeg_stream(self, request):
        """Generate an HTTP MJPEG stream from the camera."""
        video = await self.hass.async_add_executor_job(
            getattr, self._camera, "last_video"
        )

        if not video:
            error_msg = (
                f"Video not found for {self._camera.name}. "
                f"Is it older than {self._camera.min_days_vdo_cache} days?"
            )
            _LOGGER.error(error_msg)
            return

        stream = CameraMjpeg(self._ffmpeg.binary)
        await stream.open_camera(video.video_url, extra_cmd=self._ffmpeg_arguments)

        try:
            stream_reader = await stream.get_reader()
            return await async_aiohttp_proxy_stream(
                self.hass,
                request,
                stream_reader,
                self._ffmpeg.ffmpeg_stream_content_type,
            )
        finally:
            try:
                await stream.close()
            except Exception as e:
                _LOGGER.debug(f"problem with stream close for {self._camera.name} {str(e)}")

    def clear_stream(self):
        """Clear out inactive stream.

        Arlo stream changes frequently, so we trap that and clear down the stream device.
        """
        if hasattr(self, "stream"):
            if self.stream:
                _LOGGER.debug("clearing out stream variable")
                asyncio.run_coroutine_threadsafe(
                    self.stream.stop(), self.hass.loop
                )
                self.stream = None

    @property
    def device_id(self):
        """Return a unique ID."""
        return self._camera.device_id

    def turn_off(self) -> None:
        self.hass.async_create_task(self.async_turn_off())

    def turn_on(self) -> None:
        self.hass.async_create_task(self.async_turn_on())

    async def async_turn_off(self) -> None:
        await self._camera.turn_off()
        self._attr_is_on = False
        self.async_write_ha_state()

    async def async_turn_on(self) -> None:
        await self._camera.turn_on()
        self._attr_is_on = True
        self.async_write_ha_state()

    async def async_ptz(
        self, pan: str | None = None, tilt: str | None = None,
        distance: float = 0.05, home: bool = False,
    ) -> None:
        """Move once or return to the camera's saved home position."""
        if home == bool(pan or tilt):
            raise HomeAssistantError("Specify pan and/or tilt, or home alone")
        try:
            if home:
                accepted = await self._camera.async_ptz_home()
            else:
                x = {"left": -distance, "right": distance}.get(pan or "", 0.0)
                y = {"down": -distance, "up": distance}.get(tilt or "", 0.0)
                accepted = await self._camera.async_ptz_relative_move(x, y)
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        if not accepted:
            raise HomeAssistantError("Arlo did not accept the PTZ command")

    @property
    def extra_state_attributes(self):
        """Return the state attributes."""
        attrs = {
            name: value
            for name, value in (
                (ATTR_BATTERY_LEVEL, self._camera.battery_level),
                (ATTR_BATTERY_TECH, self._camera.battery_tech),
                (ATTR_BRIGHTNESS, self._camera.brightness),
                (ATTR_FLIPPED, self._camera.flip_state),
                (ATTR_MIRRORED, self._camera.mirror_state),
                (ATTR_MOTION, self._camera.motion_detection_sensitivity),
                (
                    ATTR_POWERSAVE,
                    POWERSAVE_MODE_MAPPING.get(self._camera.powersave_mode),
                ),
                (ATTR_SIGNAL_STRENGTH, self._camera.signal_strength),
                (ATTR_UNSEEN_VIDEOS, self._camera.unseen_videos),
                (ATTR_RECENT_ACTIVITY, self._camera.was_recently_active),
                (ATTR_IMAGE_SRC, self._camera.last_image_source),
                (ATTR_CHARGING, self._camera.is_charging),
                (ATTR_CHARGER_TYPE, self._camera.charger_type),
                (ATTR_WIRED, self._camera.has_charger),
                (ATTR_WIRED_ONLY, self._camera.is_charger_only),
                (ATTR_LAST_THUMBNAIL, self.last_thumbnail_url),
                (ATTR_LAST_VIDEO, self.last_video_url),
                (ATTR_TIME_ZONE, self._camera.timezone),
                (ATTR_STATE, self._camera.state),
                ("interface_version", self._camera.interface_version),
            )
            if value is not None
        }

        attrs.update({
            ATTR_ATTRIBUTION: COMPONENT_ATTRIBUTION,
            "name": self._camera.name,
            "has_siren": self._camera.has_capability(SIREN_STATE_KEY),
            "has_pan": self._camera.has_capability("pan"),
            "has_tilt": self._camera.has_capability("tilt"),
            "has_ai_captions": getattr(self._camera, "has_ai_captions", False),
            "has_vehicle_recognition": getattr(self._camera, "has_vehicle_recognition", False),
            "has_face_recognition": getattr(self._camera, "has_face_recognition", False),
            "device_brand": COMPONENT_BRAND,
            "device_id": self._camera.device_id,
            "device_model": self._camera.model_id,
            "frontend_stream_type": "web_rtc" if isinstance(self, ArloSipCam) else "hls",
            "sip_streaming": isinstance(self, ArloSipCam),
        })

        return attrs

    async def stream_source(self):
        """Return the source of the stream.

        Note, this is only used by `camera/stream` websocket, so we force the `User-Agent`
        to the original Arlo one. This means we get a `rtsps` stream back which the stream
        component can handle.
        """
        return await self._camera.get_stream("arlo")

    async def async_stream_source(self, user_agent=None):
        return await self._camera.get_stream(user_agent)

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return a still image response from the camera."""
        return self._camera.last_image_from_cache

    def camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return a still image response from the camera."""
        return self._camera.last_image_from_cache

    @property
    def last_video(self):
        return self._camera.last_video

    @property
    def last_thumbnail_url(self):
        # prefer video or what arlo says?
        #  video = self._camera.last_video
        #  if video is None:
        #  thumbnail =  self._camera.last_image
        #  else:
        #  thumbnail = video.thumbnail_url
        #  return thumbnail
        return self._camera.last_image

    @property
    def last_video_url(self):
        video = self._camera.last_video
        return video.video_url if video is not None else None

    def last_n_videos(self, count):
        return self._camera.last_n_videos(count)

    @property
    def last_capture_date_format(self):
        return self._camera.last_capture_date_format

    async def set_base_station_mode(self, mode):
        """Set the mode in the base station."""
        await self._camera.base_station.set_mode(mode)

    async def async_enable_motion_detection(self):
        """Enable the Motion detection in base station (Arm)."""
        self._attr_motion_detection_enabled = True
        await self.set_base_station_mode(STATE_ALARM_ARLO_ARMED)
        self.async_write_ha_state()

    async def async_disable_motion_detection(self):
        """Disable the motion detection in base station (Disarm)."""
        self._attr_motion_detection_enabled = False
        await self.set_base_station_mode(STATE_ALARM_ARLO_DISARMED)
        self.async_write_ha_state()

    def enable_motion_detection(self):
        self.hass.async_create_task(self.async_enable_motion_detection())

    def disable_motion_detection(self):
        self.hass.async_create_task(self.async_disable_motion_detection())

    async def _async_consume_recording_stream(
        self, source: str, timeout: int, launched: asyncio.Event
    ) -> None:
        """Keep the Arlo stream active without writing or remuxing an MP4."""
        try:
            url = urlsplit(source)
            if not url.hostname or url.scheme not in {"rtsp", "rtsps", "http", "https"}:
                raise ValueError
        except ValueError:
            raise HomeAssistantError("Unsupported Arlo recording stream URL") from None

        input_options: tuple[str, ...]
        if url.scheme in {"rtsp", "rtsps"}:
            input_options = (
                "-protocol_whitelist", "rtsp,rtsps,rtp,tcp,tls", "-rtsp_transport", "tcp"
            )
        else:
            input_options = ("-protocol_whitelist", "http,https,tcp,tls")

        process = None
        try:
            async with asyncio.timeout(timeout):
                process = await asyncio.create_subprocess_exec(
                    self._ffmpeg.binary,
                    "-nostdin", "-loglevel", "error",
                    *input_options,
                    "-i", source,
                    "-map", "0:v:0", "-c:v", "copy", "-f", "null", "-",
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.DEVNULL,
                    # FFmpeg errors may contain the signed Arlo URL.
                    stderr=asyncio.subprocess.DEVNULL,
                )
                launched.set()
                status = await process.wait()
                if status != 0:
                    raise HomeAssistantError(
                        f"Arlo recording stream consumer exited (FFmpeg status {status})"
                    )
                _LOGGER.debug("Arlo recording stream consumer finished for %s", self.entity_id)
        except TimeoutError:
            _LOGGER.debug(
                "Arlo recording stream consumer reached its time limit for %s", self.entity_id
            )
        except OSError as err:
            raise HomeAssistantError("Could not launch the Arlo recording stream consumer") from err
        finally:
            if process is not None and process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()

    async def _async_attach_recording_consumer(self, source: str, duration: int) -> bool:
        launched = asyncio.Event()

        async def wait_for_stream() -> bool:
            await launched.wait()
            return bool(await self._camera.wait_for_user_stream())

        consumer = self._recording_consumer_task = self.hass.async_create_background_task(
            # Allow up to 20 seconds for stream startup and 10 for recording teardown.
            self._async_consume_recording_stream(source, duration + 30, launched),
            f"aarlo recording stream consumer for {self.entity_id}",
        )
        consumer.add_done_callback(self._recording_consumer_finished)
        ready = asyncio.create_task(wait_for_stream())
        try:
            await asyncio.wait(
                (consumer, ready), timeout=20, return_when=asyncio.FIRST_COMPLETED
            )
            return not consumer.done() and ready.done() and ready.result()
        finally:
            ready.cancel()
            await asyncio.gather(ready, return_exceptions=True)

    def _recording_consumer_finished(self, task: asyncio.Task[None]) -> None:
        if self._recording_consumer_task is task:
            self._recording_consumer_task = None
        if not task.cancelled() and (err := task.exception()) is not None:
            _LOGGER.error("Recording stream consumer failed for %s: %s", self.entity_id, err)

    async def _async_stop_recording_consumer(self) -> None:
        if (consumer := self._recording_consumer_task) is not None:
            consumer.cancel()
            await asyncio.gather(consumer, return_exceptions=True)

    async def _async_start_snapshot_stream(self):
        if self._stream_snapshot:
            source = await self._camera.start_snapshot_stream()
            if source is not None:
                await self._camera.wait_for_user_stream()
            return source
        return None

    def _start_snapshot_stream(self):
        if self._stream_snapshot:
            return self.hass.async_create_task(self._async_start_snapshot_stream())
        return None

    async def async_request_snapshot(self):
        await self._async_start_snapshot_stream()
        await self._camera.request_snapshot()

    def request_snapshot(self):
        self.hass.async_create_task(self.async_request_snapshot())

    async def async_get_snapshot(self):
        await self._async_start_snapshot_stream()
        return await self._camera.get_snapshot()

    def get_snapshot(self):
        return self._camera.last_image_from_cache

    async def async_get_video(self):
        return await self._camera.get_video()

    def get_video(self):
        return self._camera.last_video

    async def async_create_stream(self):
        """Create a Stream for stream_source, ensuring dead streams are recreated."""
        if self.stream is not None and not getattr(self.stream, "available", True):
            _LOGGER.debug(
                "%s: stream is unavailable, stopping and recreating", self.unique_id
            )
            await self.async_stop_activity()
        return await super().async_create_stream()

    def stop_activity(self):
        """Move camera to idle state (sync wrapper)."""
        self.hass.async_create_task(self.async_stop_activity())
        return True

    async def async_stop_activity(self):
        # Serialize with HA's stream creation so reopening cannot reuse a
        # decoder whose Arlo source is about to be stopped.
        if self._create_stream_lock is None:
            self._create_stream_lock = asyncio.Lock()
        async with self._create_stream_lock:
            stream = self.stream
            try:
                if stream is not None:
                    # Stop this worker even when preloading is enabled. This
                    # changes the discarded stream, not saved camera options.
                    stream.dynamic_stream_settings.preload_stream = False
                    await stream.stop()
                    if self.stream is stream:
                        self.stream = None
            finally:
                # A local decoder failure must not prevent the requested
                # camera/cloud stop. Preserve errors instead of hiding them.
                if hasattr(self._camera, "stop_activity"):
                    stopped = await self._camera.stop_activity()
                else:
                    stopped = True
            return stopped

    async def async_siren_on(self, duration=30, volume=10):
        if self._camera.has_capability(SIREN_STATE_KEY):
            _LOGGER.debug(
                f"{self.unique_id} siren on {volume}/{duration}"
            )
            await self._camera.siren_on(duration=duration, volume=volume)
            return True
        return False

    async def async_siren_off(self):
        if self._camera.has_capability(SIREN_STATE_KEY):
            _LOGGER.debug(f"{self.unique_id} siren off")
            await self._camera.siren_off()
            return True
        return False

    def siren_on(self, duration=30, volume=10):
        self.hass.async_create_task(self.async_siren_on(duration=duration, volume=volume))
        return True

    def siren_off(self):
        self.hass.async_create_task(self.async_siren_off())
        return True

    async def async_start_recording(self, duration: int = 30) -> str | None:
        """Create a recording in the Arlo library."""
        async with self._recording_start_lock:
            if self._recording_consumer_task is not None:
                _LOGGER.warning("Recording stream consumer already running for %s", self.entity_id)
                return None
            source = await self._camera.start_recording_stream(user_agent="arlo")
            if not source:
                _LOGGER.warning("Arlo did not return a recording stream for %s", self.entity_id)
                return None

            started = False
            try:
                if not await self._async_attach_recording_consumer(source, duration):
                    _LOGGER.warning("Arlo recording stream did not become ready for %s", self.entity_id)
                    return None
                _LOGGER.info(
                    "Arlo recording stream ready for %s; requesting cloud recording", self.entity_id
                )
                started = bool(await self._camera.start_recording(
                    duration=duration, fallback_timezone=self.hass.config.time_zone
                ))
                if started:
                    _LOGGER.debug("Arlo accepted the cloud recording request for %s", self.entity_id)
                    return source
                _LOGGER.warning("Arlo cloud recording did not start for %s", self.entity_id)
                return None
            finally:
                if not started:
                    await self._async_stop_recording_consumer()
                    await self._camera.stop_recording_stream()

    async def async_stop_recording(self) -> None:
        async with self._recording_start_lock:
            await self._async_stop_recording_consumer()
            await self._camera.stop_recording_stream()

    async def async_will_remove_from_hass(self) -> None:
        try:
            async with self._recording_start_lock:
                if self._recording_consumer_task is not None:
                    await self._async_stop_recording_consumer()
                    await self._camera.stop_recording_stream()
        finally:
            await super().async_will_remove_from_hass()

    def start_recording(self, duration=30):
        self.hass.async_create_task(self.async_start_recording(duration=duration))

    def stop_recording(self):
        self.hass.async_create_task(self.async_stop_recording())


def _merge_trickled_candidates(
    offer_sdp: str, candidates: list[tuple[int, str]]
) -> str:
    """Splice trickled ICE candidates into their `m=` sections of an offer.

    `candidates` is `(sdp_m_line_index, candidate_line)` pairs, `candidate_line`
    already formatted as a bare `a=candidate:...` attribute line. Insertion
    happens from the last `m=` section backward so earlier insertions can't
    shift the line numbers of sections still to be processed.
    """
    if not candidates:
        return offer_sdp

    lines = offer_sdp.replace("\r\n", "\n").split("\n")
    m_line_positions = [i for i, line in enumerate(lines) if line.startswith("m=")]

    by_m_line: dict[int, list[str]] = {}
    for index, line in candidates:
        by_m_line.setdefault(index, []).append(line)

    for m_line_index in reversed(range(len(m_line_positions))):
        extra_lines = by_m_line.get(m_line_index)
        if not extra_lines:
            continue
        insert_at = m_line_positions[m_line_index] + 1
        lines[insert_at:insert_at] = extra_lines

    return "\r\n".join(line for line in lines if line != "") + "\r\n"


class ArloSipCam(ArloCam):
    """An Arlo camera that streams live video over SIP/WebRTC.

    SIP over WebSocket carries the offer/answer exchange and media flows
    peer-to-peer over WebRTC directly to the browser.
    """

    def __init__(self, camera, aarlo_config, hass):
        super().__init__(camera, aarlo_config, hass)
        self._ice_servers: list[RTCIceServer] = []
        self._sip_session_id: str | None = None
        self._pending_candidates: dict[str, tuple[list[tuple[int, str]], asyncio.Event]] = {}

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.hass.async_create_background_task(
            self._async_refresh_ice_servers(),
            f"aarlo sip ice servers {self.entity_id}",
        )

    async def _async_refresh_ice_servers(self) -> None:
        """Re-read Arlo's published STUN/TURN servers."""
        try:
            info = await self._camera.get_sip_info()
        except Exception as e:
            _LOGGER.debug(f"{self._attr_unique_id} could not refresh ICE servers: {e}")
            return
        self._ice_servers = [
            RTCIceServer(
                urls=server["urls"],
                username=server.get("username"),
                credential=server.get("credential"),
            )
            for server in info.get("ice_servers", [])
        ]

    @callback
    def _async_get_webrtc_client_configuration(self) -> WebRTCClientConfiguration:
        """Hand the browser Arlo's STUN/TURN servers."""
        config = WebRTCClientConfiguration()
        config.configuration.ice_servers.extend(self._ice_servers)
        return config

    async def _wait_for_ice_gathering(self, session_id: str) -> list[tuple[int, str]]:
        """Buffers trickled candidates until gathering looks finished."""
        candidates: list[tuple[int, str]] = []
        new_candidate = asyncio.Event()
        self._pending_candidates[session_id] = (candidates, new_candidate)
        try:
            deadline = self.hass.loop.time() + ICE_GATHER_MAX_WAIT_SECONDS
            while True:
                new_candidate.clear()
                remaining = deadline - self.hass.loop.time()
                if remaining <= 0:
                    break
                try:
                    await asyncio.wait_for(
                        new_candidate.wait(), timeout=min(ICE_GATHER_DEBOUNCE_SECONDS, remaining)
                    )
                except (asyncio.TimeoutError, TimeoutError):
                    break
        finally:
            self._pending_candidates.pop(session_id, None)
        return candidates

    async def async_handle_async_webrtc_offer(
        self, offer_sdp: str, session_id: str, send_message: WebRTCSendMessage
    ) -> None:
        """Negotiate a live stream for the browser's offer."""
        candidates = await self._wait_for_ice_gathering(session_id)
        full_offer_sdp = _merge_trickled_candidates(offer_sdp, candidates)
        try:
            await self._camera.stop_sip_stream()
            await self._camera.get_sip_info()
            answer_sdp = await self._camera.start_sip_stream(full_offer_sdp)
        except ArloSipError as e:
            raise HomeAssistantError(
                f"SIP negotiation failed for {self._camera.name}: {e}"
            ) from e

        self._sip_session_id = session_id
        _LOGGER.debug(f"{self._attr_unique_id} SIP session {session_id} established")
        send_message(WebRTCAnswer(answer_sdp))

        self.hass.async_create_background_task(
            self._async_refresh_ice_servers(),
            f"aarlo sip ice servers {self.entity_id}",
        )

    async def async_on_webrtc_candidate(self, session_id: str, candidate: Any) -> None:
        """Buffers a trickled candidate for the offer still being assembled."""
        pending = self._pending_candidates.get(session_id)
        if pending is None:
            return
        candidates, new_candidate = pending
        cand_str = getattr(candidate, "candidate", None)
        if cand_str:
            if not cand_str.startswith("candidate:") and not cand_str.startswith("a=candidate:"):
                cand_str = f"candidate:{cand_str}"
            if not cand_str.startswith("a="):
                cand_str = f"a={cand_str}"
            index = getattr(candidate, "sdp_m_line_index", 0) or 0
            candidates.append((index, cand_str))
        new_candidate.set()

    @callback
    def close_webrtc_session(self, session_id: str) -> None:
        """Hang up the SIP call behind a session the frontend has dropped."""
        if self._sip_session_id == session_id:
            self._sip_session_id = None
            _LOGGER.debug(f"{self._attr_unique_id} closing SIP session {session_id}")
            self.hass.async_create_task(self._camera.stop_sip_stream())
        super().close_webrtc_session(session_id)

    async def async_will_remove_from_hass(self):
        await super().async_will_remove_from_hass()
        if self._sip_session_id is not None:
            self.close_webrtc_session(self._sip_session_id)


@websocket_api.async_response
async def websocket_video_url(hass, connection, msg):
    try:
        camera = get_entity_from_domain(hass, CAMERA_DOMAIN, msg["entity_id"])
        video = camera.last_video
        url = video.video_url if video is not None else None
        url_type = video.content_type if video is not None else None
        thumbnail = video.thumbnail_url if video is not None else None
        connection.send_message(
            websocket_api.result_message(
                msg["id"],
                {
                    "url": url,
                    "url_type": url_type,
                    "thumbnail": thumbnail,
                    "thumbnail_type": "image/jpeg",
                },
            )
        )
    except HomeAssistantError as error:
        connection.send_message(
            websocket_api.error_message(
                msg["id"], "video_url_ws", "Unable to fetch url ({})".format(str(error))
            )
        )
        _LOGGER.warning("{} video url websocket failed".format(msg["entity_id"]))


@websocket_api.async_response
async def websocket_library(hass, connection, msg):
    try:
        camera = get_entity_from_domain(hass, CAMERA_DOMAIN, msg["entity_id"])
        videos = []
        _LOGGER.debug("library+" + str(msg["at_most"]))
        last_videos = camera.last_n_videos(msg["at_most"])
        arlo = hass.data.get(COMPONENT_DATA)
        captions_on = bool(arlo and hasattr(arlo, "feed") and arlo.feed.is_captions_enabled)
        if captions_on:
            needs_enrichment = [v for v in last_videos if getattr(v, "caption", None) is None]
            if needs_enrichment:
                await arlo.feed.enrich_videos(needs_enrichment)

        for v in last_videos:
            v_dict = {
                "created_at": v.created_at,
                "created_at_pretty": v.created_at_pretty(
                    camera.last_capture_date_format
                ),
                "duration": v.media_duration_seconds,
                "url": v.video_url,
                "url_type": v.content_type,
                "thumbnail": v.thumbnail_url,
                "thumbnail_type": "image/jpeg",
                "object": v.object_type,
                "object_region": v.object_region,
                "trigger": v.object_type,
                "trigger_region": v.object_region,
            }
            if captions_on:
                v_dict["caption"] = getattr(v, "caption", None)
                v_dict["people"] = getattr(v, "recognized_people", [])
                v_dict["vehicles"] = getattr(v, "recognized_vehicles", [])
            videos.append(v_dict)
        connection.send_message(
            websocket_api.result_message(
                msg["id"],
                {
                    "videos": videos,
                },
            )
        )
    except HomeAssistantError as error:
        connection.send_message(
            websocket_api.error_message(
                msg["id"],
                "library_ws",
                "Unable to fetch library ({})".format(str(error)),
            )
        )
        _LOGGER.warning("{} library websocket failed".format(msg["entity_id"]))


@websocket_api.async_response
async def websocket_stream_url(hass, connection, msg):
    try:
        camera = get_entity_from_domain(hass, CAMERA_DOMAIN, msg["entity_id"])
        _LOGGER.debug("stream_url for " + str(camera.unique_id))

        user_agent = msg.get("user_agent", "linux")
        if user_agent != "linux":
            user_agent = "!" + user_agent

        # start stream and force user agent to linux, this will return a `mpeg dash`
        # stream we can use directly from the Lovelace card
        stream = await camera.async_stream_source(user_agent=user_agent)
        connection.send_message(
            websocket_api.result_message(msg["id"], {"url": stream})
        )
    except HomeAssistantError as error:
        connection.send_message(
            websocket_api.error_message(
                msg["id"],
                "stream_url_ws",
                "Unable to fetch stream ({})".format(str(error)),
            )
        )
        _LOGGER.warning("{} stream url websocket failed".format(msg["entity_id"]))


@websocket_api.async_response
async def websocket_snapshot_image(hass, connection, msg):
    try:
        camera = get_entity_from_domain(hass, CAMERA_DOMAIN, msg["entity_id"])
        _LOGGER.debug("snapshot_image for " + str(camera.unique_id))

        image = await camera.async_get_snapshot()
        connection.send_message(
            websocket_api.result_message(
                msg["id"],
                {
                    "content_type": camera.content_type,
                    "content": base64.b64encode(image).decode("utf-8"),
                },
            )
        )
    except HomeAssistantError as error:
        connection.send_message(
            websocket_api.error_message(
                msg["id"],
                "snapshot_image_ws",
                "Unable to take snapshot ({})".format(str(error)),
            )
        )
        _LOGGER.warning("{} snapshot image websocket failed".format(msg["entity_id"]))


@websocket_api.async_response
async def websocket_request_snapshot(hass, connection, msg):
    try:
        camera = get_entity_from_domain(hass, CAMERA_DOMAIN, msg["entity_id"])
        _LOGGER.debug("request_snapshot_image for " + str(camera.unique_id))

        await camera.async_request_snapshot()
        connection.send_message(
            websocket_api.result_message(msg["id"], {"snapshot requested"})
        )
    except HomeAssistantError as error:
        connection.send_message(
            websocket_api.error_message(
                msg["id"],
                "requst_snapshot_ws",
                "Unable to request snapshot ({})".format(str(error)),
            )
        )
        _LOGGER.warning("{} snapshot request websocket failed".format(msg["entity_id"]))


@websocket_api.async_response
async def websocket_video_data(hass, connection, msg):
    try:
        camera = get_entity_from_domain(hass, CAMERA_DOMAIN, msg["entity_id"])
        _LOGGER.debug("video_data for " + str(camera.unique_id))

        video = await camera.async_get_video()
        connection.send_message(
            websocket_api.result_message(
                msg["id"],
                {
                    "content_type": "video/mp4",
                    "content": base64.b64encode(video).decode("utf-8"),
                },
            )
        )
    except HomeAssistantError as error:
        connection.send_message(
            websocket_api.error_message(
                msg["id"],
                "video_data_ws",
                "Unable to get video data ({})".format(str(error)),
            )
        )
        _LOGGER.warning("{} video data websocket failed".format(msg["entity_id"]))


@websocket_api.async_response
async def websocket_stop_activity(hass, connection, msg):
    try:
        camera = get_entity_from_domain(hass, CAMERA_DOMAIN, msg["entity_id"])
        _LOGGER.debug("stop_activity for " + str(camera.unique_id))

        stopped = await camera.async_stop_activity()
        connection.send_message(
            websocket_api.result_message(msg["id"], {"stopped": stopped})
        )
    except HomeAssistantError as error:
        connection.send_message(
            websocket_api.error_message(
                msg["id"],
                "stop_activity_ws",
                "Unable to stop activity ({})".format(str(error)),
            )
        )
        _LOGGER.warning("{} stop activity websocket failed".format(msg["entity_id"]))


@websocket_api.async_response
async def websocket_siren_on(hass, connection, msg):
    try:
        camera = get_entity_from_domain(hass, CAMERA_DOMAIN, msg["entity_id"])
        _LOGGER.debug("stop_activity for " + str(camera.unique_id))

        await camera.async_siren_on(duration=msg["duration"], volume=msg["volume"])
        connection.send_message(
            websocket_api.result_message(msg["id"], {"siren": "on"})
        )
    except HomeAssistantError as error:
        connection.send_message(
            websocket_api.error_message(
                msg["id"],
                "siren_on_ws",
                "Unable to turn siren on ({})".format(str(error)),
            )
        )
        _LOGGER.warning("{} siren on websocket failed".format(msg["entity_id"]))


@websocket_api.async_response
async def websocket_siren_off(hass, connection, msg):
    try:
        camera = get_entity_from_domain(hass, CAMERA_DOMAIN, msg["entity_id"])
        _LOGGER.debug("stop_activity for " + str(camera.unique_id))

        await camera.async_siren_off()
        connection.send_message(
            websocket_api.result_message(msg["id"], {"siren": "off"})
        )
    except HomeAssistantError as error:
        connection.send_message(
            websocket_api.error_message(
                msg["id"],
                "siren_off_ws",
                "Unable to turn siren off ({})".format(str(error)),
            )
        )
        _LOGGER.warning("{} siren off websocket failed".format(msg["entity_id"]))


async def async_camera_snapshot_service(hass, call):
    for entity_id in call.data["entity_id"]:
        try:
            _LOGGER.info("%s snapshot", entity_id)
            camera = get_entity_from_domain(hass, CAMERA_DOMAIN, entity_id)
            if hasattr(camera, "async_get_snapshot"):
                await camera.async_get_snapshot()
            else:
                camera.get_snapshot()
            hass.bus.fire(
                "aarlo_snapshot_ready",
                {
                    "entity_id": entity_id,
                    "device_id": camera.device_id,
                },
            )
        except HomeAssistantError:
            _LOGGER.warning("%s snapshot service failed", entity_id)


def camera_snapshot_service(hass, call):
    hass.async_create_task(async_camera_snapshot_service(hass, call))


async def async_camera_snapshot_to_file_service(hass, call):
    for entity_id in call.data["entity_id"]:
        try:
            camera = get_entity_from_domain(hass, CAMERA_DOMAIN, entity_id)
            filename = call.data[ATTR_FILENAME]
            filename.hass = hass
            snapshot_file = filename.async_render(variables={ATTR_ENTITY_ID: camera})
            _LOGGER.info("%s snapshot(filename=%s)", entity_id, filename)

            # check if we allow to access to that file
            if not hass.config.is_allowed_path(snapshot_file):
                _LOGGER.error("Can't write %s, no access to path!", snapshot_file)
                return

            # Get and write snapshot
            if hasattr(camera, "async_get_snapshot"):
                snapshot = await camera.async_get_snapshot()
            else:
                snapshot = camera.get_snapshot()

            def _write():
                with open(snapshot_file, "wb") as out_file:
                    out_file.write(snapshot)

            await hass.async_add_executor_job(_write)

            hass.bus.fire(
                "aarlo_snapshot_ready",
                {
                    "entity_id": entity_id,
                    "device_id": camera.device_id,
                    "file": snapshot_file,
                },
            )
        except OSError as err:
            _LOGGER.error("Can't write snapshot to file: %s", err)
        except HomeAssistantError:
            _LOGGER.warning("%s snapshot to file service failed", entity_id)


def camera_snapshot_to_file_service(hass, call):
    hass.async_create_task(async_camera_snapshot_to_file_service(hass, call))


async def async_camera_video_to_file_service(hass, call):
    for entity_id in call.data["entity_id"]:
        try:
            camera = get_entity_from_domain(hass, CAMERA_DOMAIN, entity_id)
            filename = call.data[ATTR_FILENAME]
            filename.hass = hass
            video_file = filename.async_render(variables={ATTR_ENTITY_ID: camera})
            _LOGGER.info("%s video to file %s", entity_id, filename)

            # check if we allow to access to that file
            if not hass.config.is_allowed_path(video_file):
                _LOGGER.error("Can't write %s, no access to path!", video_file)
                return

            # Get and write video
            if hasattr(camera, "async_get_video"):
                video = await camera.async_get_video()
            else:
                video = camera.get_video()

            def _write():
                with open(video_file, "wb") as out_file:
                    out_file.write(video)

            await hass.async_add_executor_job(_write)

            hass.bus.fire(
                "aarlo_video_ready", {"entity_id": entity_id, "file": video_file}
            )
        except OSError as err:
            _LOGGER.error("Can't write image to file: %s", err)
        except HomeAssistantError:
            _LOGGER.warning("%s video to file service failed", entity_id)
        _LOGGER.debug("%s video to file finished", entity_id)


def camera_video_to_file_service(hass, call):
    hass.async_create_task(async_camera_video_to_file_service(hass, call))


async def async_camera_stop_activity_service(hass, call):
    for entity_id in call.data["entity_id"]:
        try:
            _LOGGER.info("%s stop activity", entity_id)
            camera = get_entity_from_domain(hass, CAMERA_DOMAIN, entity_id)
            if hasattr(camera, "async_stop_activity"):
                await camera.async_stop_activity()
            else:
                await hass.async_add_executor_job(camera.stop_activity)
        except HomeAssistantError:
            _LOGGER.warning("%s stop activity service failed", entity_id)


def camera_stop_activity_service(hass, call):
    hass.async_create_task(async_camera_stop_activity_service(hass, call))


async def async_camera_start_recording_service(hass, call):
    for entity_id in call.data["entity_id"]:
        try:
            duration = call.data[ATTR_DURATION]
            _LOGGER.info("%s start recording(duration=%s)", entity_id, duration)
            camera = get_entity_from_domain(hass, CAMERA_DOMAIN, entity_id)
            if hasattr(camera, "async_start_recording"):
                await camera.async_start_recording(duration=duration)
            else:
                camera.start_recording(duration=duration)
        except HomeAssistantError as e:
            _LOGGER.warning("%s start recording service failed - %s", entity_id, str(e))


def camera_start_recording_service(hass, call):
    hass.async_create_task(async_camera_start_recording_service(hass, call))


async def async_camera_stop_recording_service(hass, call):
    for entity_id in call.data["entity_id"]:
        try:
            _LOGGER.info("%s stop recording", entity_id)
            camera = get_entity_from_domain(hass, CAMERA_DOMAIN, entity_id)
            if hasattr(camera, "async_stop_recording"):
                await camera.async_stop_recording()
            else:
                camera.stop_recording()
        except HomeAssistantError as e:
            _LOGGER.warning("%s stop recording service failed - %s", entity_id, str(e))


def camera_stop_recording_service(hass, call):
    hass.async_create_task(async_camera_stop_recording_service(hass, call))
