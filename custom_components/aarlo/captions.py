"""
Event captions for Arlo recordings.

Arlo's Feed has an event for each recording: a caption that describes it, and
the people and vehicles Arlo recognized in it. With the option on, this looks
each new recording up there, keeps what it finds for the camera's last-capture
sensor and fires `aarlo_caption_updated`.
"""

import asyncio
import itertools
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_DEVICE_ID, ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from pyaarlo import FeedMetadataError
from pyaarlo.constant import LAST_VIDEO_CREATED_KEY

from .const import (
    ATTR_CAPTION,
    ATTR_CAPTURED_AT,
    ATTR_PEOPLE,
    ATTR_RECOGNIZED_PEOPLE,
    ATTR_RECOGNIZED_VEHICLES,
    ATTR_UPDATE,
    ATTR_VEHICLES,
    COMPONENT_CONFIG,
    COMPONENT_DOMAIN,
    EVENT_CAPTION_UPDATED,
    SIGNAL_CAPTION_UPDATED,
)
from .utils import get_entity_identifiers

_LOGGER = logging.getLogger(__name__)

# Seconds to wait before each further look at a new recording; Arlo can attach
# the caption and the names after the recording appears.
RECHECK_DELAYS = (5, 10, 20, 40, 90)
LABELS_MAX_AGE = timedelta(hours=1)
# An unknown label id re-reads the labels, but no more often than this.
LABELS_RETRY_AGE = timedelta(minutes=5)

# The pyaarlo Feed calls an older pyaarlo does not have.
FEED_HELPERS = ("feed_item", "feed_labels")
# Arlo Feed item and label fields.
FEED_CREATED = "utcCreatedDate"
FEED_ID = "feedId"
FEED_LABEL_IDS = "identifications"
FEED_CATEGORIES = "objCategories"
FEED_NAMED_CATEGORIES = ("Person", "Vehicle")
FEED_CAPTIONS = "harlem"
FEED_CAPTION = "shortCaption"
LABEL_ID = "labelId"
LABEL_NAME = "labelName"
LABELS_PEOPLE = "knownFaces"
LABELS_VEHICLES = "knownVehicles"
FEED_DAY_FORMAT = "%Y%m%d"


@dataclass(frozen=True)
class Caption:
    """What Arlo's Feed says about one recording."""

    created: Any
    text: str | None
    people: list[str]
    vehicles: list[str]


@dataclass(frozen=True)
class _Recording:
    """A camera's recording to look up."""

    camera: Any
    created: Any  # Arlo's `utcCreatedDate`: the start in ms, and the recording's key in the Feed
    start: datetime
    new: bool  # a new recording is looked at until Arlo has said all it will, and fires the event


@dataclass(frozen=True)
class _Labels:
    """An owner's labels, label id -> (group, name), and when they were read."""

    names: dict[str, tuple[str, str]]
    read_at: datetime


def _recording_start(created: Any) -> datetime | None:
    """Return when a recording started, None if Arlo's `utcCreatedDate` is not a time."""
    try:
        return dt_util.utc_from_timestamp(int(created) / 1000)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def captured_at(created: Any) -> str | None:
    """Return a recording's start as ISO 8601 UTC, None if it has none."""
    start = _recording_start(created)
    return start.isoformat(timespec="milliseconds") if start is not None else None


def _feed_days(start: datetime) -> list[str]:
    """Return the Feed days a recording can be filed under, latest first.

    Arlo files by day; which time zone decides the day is not known, so try both.
    """
    days = {start.date(), dt_util.as_local(start).date()}
    return [day.strftime(FEED_DAY_FORMAT) for day in sorted(days, reverse=True)]


def _parse_labels(labels: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """Return label id -> (group, name) for Arlo's `labels`; unnamed labels have name ""."""
    return {
        str(label[LABEL_ID]): (group, str(label.get(LABEL_NAME) or ""))
        for group, members in labels.items() if isinstance(members, list)
        for label in members if isinstance(label, dict) and label.get(LABEL_ID) is not None
    }


def _stale(labels: _Labels, ids: list[str]) -> bool:
    """Tell whether the labels are due a re-read before naming these ids."""
    age = dt_util.utcnow() - labels.read_at
    unknown = any(label_id not in labels.names for label_id in ids)
    return age > LABELS_MAX_AGE or (unknown and age > LABELS_RETRY_AGE)


def _label_ids(item: dict[str, Any] | None) -> list[str]:
    ids = item.get(FEED_LABEL_IDS) if item else None
    return [str(label_id) for label_id in ids] if isinstance(ids, list) else []


def _caption_text(item: dict[str, Any] | None) -> str | None:
    captions = item.get(FEED_CAPTIONS) if item else None
    if isinstance(captions, list) and captions and isinstance(captions[0], dict):
        return str(captions[0].get(FEED_CAPTION) or "") or None
    return None


def _can_be_named(item: dict[str, Any]) -> bool:
    """Arlo names people and vehicles only, never an animal or a package."""
    categories = str(item.get(FEED_CATEGORIES) or "")
    return not categories or any(named in categories for named in FEED_NAMED_CATEGORIES)


class ArloCaptions:
    """Looks up Arlo's caption for each camera's recordings.

    One instance lives as long as the PyArlo object: pyaarlo has no way to
    remove an attribute callback, so the cameras are watched once and the
    lookups are turned on and off with `enable()`.
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, arlo: Any) -> None:
        self._hass = hass
        self._entry = entry
        self._arlo = arlo
        self._started = dt_util.utcnow()
        self._enabled = False
        # Per camera, the start of the latest recording pyaarlo has reported.
        self._latest: dict[str, datetime] = {}
        self._captions: dict[str, Caption] = {}
        self._active: set[tuple[str, Any]] = set()
        self._locations: dict[str, str] = {}
        self._labels: dict[str, _Labels] = {}
        self._labels_lock = asyncio.Lock()
        self._failing = False
        for camera in arlo.cameras:
            camera.add_attr_callback(LAST_VIDEO_CREATED_KEY, self._new_recording)

    @callback
    def enable(self, enabled: bool) -> None:
        """Turn the lookups on or off.

        Turning them on looks up every camera's last recording. It is history,
        whenever it was made: one look, no event.
        """
        if enabled and not all(hasattr(self._arlo, helper) for helper in FEED_HELPERS):
            _LOGGER.warning("event captions are off: the installed pyaarlo has no Feed item and label calls")
            enabled = False
        turned_on = enabled and not self._enabled
        self._enabled = enabled
        if turned_on:
            for camera in self._arlo.cameras:
                created = camera.attribute(LAST_VIDEO_CREATED_KEY)
                start = _recording_start(created)
                if start is not None:
                    self._start(_Recording(camera, created, start, new=False))

    def attributes(self, camera: Any, created: Any) -> dict[str, Any]:
        """Return the caption attributes for a camera's recording `created`.

        The lists are None until Arlo has answered for that recording.
        """
        if not self._enabled:
            return {}
        caption = self._captions.get(camera.device_id)
        if caption is not None and caption.created != created:
            caption = None
        return {
            ATTR_CAPTION: caption.text if caption else None,
            ATTR_RECOGNIZED_PEOPLE: caption.people if caption else None,
            ATTR_RECOGNIZED_VEHICLES: caption.vehicles if caption else None,
        }

    def _new_recording(self, camera: Any, _attr: str, created: Any) -> None:
        """pyaarlo's callback: a camera's last recording changed."""
        # pyaarlo calls this in the middle of updating the camera, from whichever
        # thread it runs in: only hand over to the event loop, where an error stays.
        self._hass.loop.call_soon_threadsafe(self._recorded, camera, created)

    @callback
    def _recorded(self, camera: Any, created: Any) -> None:
        """Look up a camera's new last recording."""
        start = _recording_start(created)
        if start is None:
            return
        previous = self._latest.get(camera.device_id)
        self._latest[camera.device_id] = max(start, previous or start)
        if not self._enabled:
            return
        # New means made after Aarlo started and later than every recording the
        # camera has reported. A clip already recording when Aarlo started is
        # history, and so is one that is last again because a later one was deleted.
        new = start >= self._started and (previous is None or start > previous)
        # The sensor shows the recording now, with no caption until Arlo answers.
        async_dispatcher_send(self._hass, SIGNAL_CAPTION_UPDATED.format(camera.device_id))
        self._start(_Recording(camera, created, start, new))

    @callback
    def _start(self, recording: _Recording) -> None:
        """Start a recording's lookup, unless one is running."""
        key = (recording.camera.device_id, recording.created)
        if key not in self._active:
            self._active.add(key)
            self._entry.async_create_background_task(
                self._hass, self._look_up(recording), f"aarlo caption {recording.camera.name}"
            )

    async def _look_up(self, recording: _Recording) -> None:
        """Run a recording's lookup and note whether Arlo answered."""
        camera = recording.camera
        try:
            await self._follow(recording)
        except FeedMetadataError as err:
            # The lookups are turned off when Aarlo stops: that is not Arlo failing.
            if self._enabled:
                self._set_failing(True, err)
        else:
            self._set_failing(False)
        finally:
            self._active.discard((camera.device_id, recording.created))

    async def _follow(self, recording: _Recording) -> None:
        """Look at a recording's Feed item: once, or if new until Arlo has said all it will."""
        camera = recording.camera
        owner = camera.owner_id or camera.user_id
        item: dict[str, Any] | None = None
        said: Caption | None = None  # what the last event for this recording carried
        for look, delay in enumerate((0, *RECHECK_DELAYS) if recording.new else (0,), 1):
            await asyncio.sleep(delay)
            item = await self._feed_item(recording, owner, item)
            ids = _label_ids(item)
            people, vehicles = await self._names(owner, ids)
            if not self._enabled:
                return  # turned off during this look: nothing of it is kept, and the lookup ends
            caption = Caption(recording.created, _caption_text(item), people, vehicles)
            changed = caption != said and bool(caption.text or people or vehicles)
            self._publish(camera, caption, fire=changed and recording.new, update=said is not None)
            if changed:
                said = caption
                _LOGGER.debug(
                    "%s: caption %r, names %s, %.0f s after the recording started (look %d)",
                    camera.name, caption.text, people + vehicles,
                    (dt_util.utcnow() - recording.start).total_seconds(), look,
                )
            # Done once Arlo has written the caption and identified who it can.
            if item is not None and caption.text and (ids or not _can_be_named(item)):
                return
        if item is None:
            _LOGGER.debug("%s: recording %s is not in Arlo's Feed", camera.name, recording.created)

    async def _feed_item(
        self, recording: _Recording, owner: str, item: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """Return the recording's Feed item, or None while Arlo does not list it."""
        device_id = recording.camera.device_id
        if item is not None and item.get(FEED_ID):
            return await self._arlo.feed_item(owner, self._locations[device_id], item[FEED_ID]) or item

        known = self._locations.get(device_id)
        locations = [known] if known else [location.device_id for location in self._arlo.locations]
        error: FeedMetadataError | None = None
        answered = False
        for location, day in itertools.product(locations, _feed_days(recording.start)):
            try:
                items = await self._arlo.feed_items(owner, location, day, device_id=device_id)
            except FeedMetadataError as err:
                error = err
                continue
            answered = True
            for candidate in items:
                if str(candidate.get(FEED_CREATED)) == str(recording.created):
                    self._locations[device_id] = location
                    return candidate
        if error is not None and not answered:
            raise error
        return None

    async def _names(self, owner: str, ids: list[str]) -> tuple[list[str], list[str]]:
        """Return the (people, vehicles) the label ids name, in Arlo's order."""
        if not ids:
            return [], []
        async with self._labels_lock:
            labels = self._labels.get(owner)
            if labels is None or _stale(labels, ids):
                names = _parse_labels(await self._arlo.feed_labels(owner))
                labels = self._labels[owner] = _Labels(names, dt_util.utcnow())
        named: dict[str, list[str]] = {LABELS_PEOPLE: [], LABELS_VEHICLES: []}
        for label_id in ids:
            group, name = labels.names.get(label_id, ("", ""))
            if name and group in named and name not in named[group]:
                named[group].append(name)
        return named[LABELS_PEOPLE], named[LABELS_VEHICLES]

    @callback
    def _publish(self, camera: Any, caption: Caption, fire: bool, update: bool) -> None:
        """Keep the caption if its recording is still the camera's last one; fire the event.

        The event carries all that is known of the recording; `update` marks one
        that follows an earlier event for the same recording.
        """
        last = camera.attribute(LAST_VIDEO_CREATED_KEY) == caption.created
        if last and self._captions.get(camera.device_id) != caption:
            self._captions[camera.device_id] = caption
            async_dispatcher_send(self._hass, SIGNAL_CAPTION_UPDATED.format(camera.device_id))
        if fire:
            unique_id, _ = get_entity_identifiers(
                self._hass.data[COMPONENT_CONFIG][COMPONENT_DOMAIN], camera
            )
            self._hass.bus.async_fire(EVENT_CAPTION_UPDATED, {
                ATTR_ENTITY_ID: er.async_get(self._hass).async_get_entity_id(
                    CAMERA_DOMAIN, COMPONENT_DOMAIN, unique_id
                ),
                ATTR_DEVICE_ID: camera.device_id,
                ATTR_CAPTION: caption.text,
                ATTR_PEOPLE: caption.people,
                ATTR_VEHICLES: caption.vehicles,
                ATTR_CAPTURED_AT: captured_at(caption.created),
                ATTR_UPDATE: update,
            })

    def _set_failing(self, failing: bool, err: FeedMetadataError | None = None) -> None:
        """Log a change between lookups failing and working, once."""
        if failing and not self._failing:
            _LOGGER.warning("Arlo's Feed is not answering, no event captions: %s", err)
        elif self._failing and not failing:
            _LOGGER.info("Arlo's Feed is answering again")
        self._failing = failing
