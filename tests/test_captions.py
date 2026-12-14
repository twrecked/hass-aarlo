"""Event captions: synthetic Arlo Feed answers, no network access."""

import asyncio
import logging
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util
from pyaarlo import FeedMetadataError, PyArlo
from pyaarlo.constant import LAST_CAPTURE_KEY, LAST_VIDEO_CREATED_KEY

from custom_components.aarlo import async_setup_entry, async_unload_entry, update_listener
from custom_components.aarlo import captions as captions_module
from custom_components.aarlo.captions import (
    FEED_HELPERS,
    LABELS_MAX_AGE,
    LABELS_RETRY_AGE,
    RECHECK_DELAYS,
    ArloCaptions,
    _feed_days,
    captured_at,
)
from custom_components.aarlo.config_flow import ArloOptionsFlowHandler
from custom_components.aarlo.const import (
    COMPONENT_CAPTIONS,
    COMPONENT_CONFIG,
    COMPONENT_DATA,
    COMPONENT_DOMAIN,
    CONF_EVENT_CAPTIONS,
    EVENT_CAPTION_UPDATED,
    SIGNAL_CAPTION_UPDATED,
)
from custom_components.aarlo.sensor import SENSOR_TYPES, ArloSensor

try:
    # Home Assistant's own dependency, not listed in requirements-test.txt: Home Assistant
    # 2025.1 installs it, 2026.12 does not.
    import voluptuous_serialize
except ImportError:
    voluptuous_serialize = None

REAL_SLEEP = asyncio.sleep  # the harness stands in for asyncio.sleep
OWNER, LOCATION, DEVICE = "OWNER-1", "location-1", "CAM-1"
CAMERA_ENTITY = "camera.aarlo_front_door"
# Aarlo starts at START and the tests run at NOW; NEW was recorded in between,
# OLD a minute before the start.
START = datetime(2026, 5, 24, 18, 0, 0, tzinfo=timezone.utc)
NOW = START + timedelta(minutes=5)
NEW = int((NOW - timedelta(seconds=20)).timestamp() * 1000)
OLD = int((START - timedelta(minutes=1)).timestamp() * 1000)
NOT_TIMES = [None, "soon", [1], float("nan"), 10**30]
ALEX, SAM, VAN, STRANGER = "6", "7", "131073", "22"
LABELS = {
    "knownFaces": [{"labelId": ALEX, "labelName": "Alex"}, {"labelId": SAM, "labelName": "Sam"}],
    "unknownFaces": [{"labelId": STRANGER, "labelName": ""}],
    "knownVehicles": [{"labelId": VAN, "labelName": "The Van"}],
    "unknownVehicles": [],
}
REFUSED = FeedMetadataError("Arlo Feed request failed: feederror:refused")
CAPTION = "Person walks on deck"
NO_ANSWER = {"caption": None, "recognized_people": None, "recognized_vehicles": None}


def shown(caption=None, people=(), vehicles=()):
    """The caption attributes of a last-capture sensor once Arlo has answered."""
    return {"caption": caption, "recognized_people": list(people), "recognized_vehicles": list(vehicles)}


def feed_item(created, ids=None, categories="Person", caption=CAPTION,
              feed_id=f"com.arlo.alert.2c467fba_{DEVICE}:::{DEVICE}!"):
    """A Feed item in the shape Arlo answers with."""
    item = {
        "name": str(created),
        "utcCreatedDate": created,
        "objCategories": categories,
        "harlem": [{"shortCaption": caption, "aiDigest": []}],
    }
    if feed_id is not None:
        item["feedId"] = f"{feed_id}{created}"
    if ids is not None:
        item["identifications"] = ids
    return item


class FakeCamera:
    def __init__(self, device_id=DEVICE, name="Front Door", owner_id=None):
        self.device_id, self.name, self.entity_id = device_id, name, name.lower().replace(" ", "_")
        self.owner_id, self.user_id = owner_id, OWNER
        self.created = None
        self.callbacks = []

    def add_attr_callback(self, attr, cb):
        self.callbacks.append((attr, cb))

    def attribute(self, attr, default=None):
        return self.created if attr == LAST_VIDEO_CREATED_KEY else default

    def record(self, created):
        """A new recording arrives, as pyaarlo reports it."""
        self.created = created
        for attr, cb in self.callbacks:
            cb(self, attr, created)


class FakeArlo:
    """The Feed calls of pyaarlo; each answers with its next queued reply."""

    def __init__(self, cameras=None, locations=(LOCATION,)):
        self.cameras = cameras if cameras is not None else [FakeCamera()]
        self.locations = [SimpleNamespace(device_id=location) for location in locations]
        self.listings, self.items, self.labels = [], [], [LABELS]
        self.calls = []

    @staticmethod
    def _next(queue):
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(reply, Exception):
            raise reply
        return reply

    async def feed_items(self, owner_id, location_id, from_date, device_id=None):
        self.calls.append(("items", owner_id, location_id, from_date, device_id))
        return self._next(self.listings)

    async def feed_item(self, owner_id, location_id, feed_id):
        self.calls.append(("item", owner_id, location_id, feed_id))
        return self._next(self.items)

    async def feed_labels(self, owner_id):
        self.calls.append(("labels", owner_id))
        return self._next(self.labels)

    def count(self, kind):
        return len([call for call in self.calls if call[0] == kind])


class Harness:
    """Event captions as Aarlo sets them up; `last` is the camera's last recording at the start."""

    def __init__(self, arlo=None, enabled=True, last=None):
        self.arlo = arlo or FakeArlo()
        self.camera = self.arlo.cameras[0]
        self.camera.created = last
        self.slept, self.tasks = [], []
        self.hass = MagicMock()
        self.hass.loop = asyncio.get_running_loop()
        self.hass.data = {COMPONENT_CONFIG: {COMPONENT_DOMAIN: {}}}
        self.entry = SimpleNamespace(async_create_background_task=self._create_task)
        self.captions = ArloCaptions(self.hass, self.entry, self.arlo)
        self.captions.enable(enabled)

    def _create_task(self, _hass, coro, _name):
        self.tasks.append(asyncio.ensure_future(coro))

    async def settle(self):
        while self.tasks:
            await self.tasks.pop(0)

    async def arrive(self, created, camera=None):
        """pyaarlo reports a recording; its lookup is started, not run."""
        (camera or self.camera).record(created)
        await REAL_SLEEP(0)

    async def record(self, created, camera=None):
        await self.arrive(created, camera)
        await self.settle()

    @property
    def attributes(self):
        """What the camera's last-capture sensor shows."""
        return self.captions.attributes(self.camera, self.camera.created)

    @property
    def events(self):
        return [call.args for call in self.hass.bus.async_fire.call_args_list]


@pytest.fixture
def harness():
    """Build harnesses with time, sleeping, the dispatcher and the entity registry stood in."""
    made = []
    clock = SimpleNamespace(now=START)

    async def sleep(delay):
        made[-1].slept.append(delay)
        await REAL_SLEEP(0)

    registry = SimpleNamespace(async_get_entity_id=lambda *_args: CAMERA_ENTITY)
    with (
        patch.object(captions_module.asyncio, "sleep", sleep),
        patch.object(captions_module.dt_util, "utcnow", lambda: clock.now),
        patch.object(captions_module.er, "async_get", return_value=registry),
        patch.object(captions_module, "async_dispatcher_send") as dispatcher,
    ):
        def make(*args, **kwargs):
            clock.now = START
            made.append(Harness(*args, **kwargs))
            made[-1].dispatcher, made[-1].clock = dispatcher, clock
            clock.now = NOW
            return made[-1]

        yield make


ALL_LOOKS = 1 + len(RECHECK_DELAYS)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "created, listings, items, published, looks",
    [
        pytest.param(NEW, [[feed_item(NEW, [ALEX, VAN, ALEX], "Vehicle,Person", "Alex parks")]], [],
                     [("Alex parks", ["Alex"], ["The Van"])], 1, id="captioned and named on the first look"),
        pytest.param(NEW, [[feed_item(NEW)]], [feed_item(NEW), feed_item(NEW, [SAM])],
                     [(CAPTION,), (CAPTION, ["Sam"])], 3, id="the names come after the caption"),
        pytest.param(NEW, [[feed_item(NEW, [SAM], caption=None)]],
                     [feed_item(NEW, [SAM], caption=None), feed_item(NEW, [SAM])],
                     [(None, ["Sam"]), (CAPTION, ["Sam"])], 3, id="the caption comes after the names"),
        pytest.param(NEW, [[], [feed_item(NEW, [SAM])]], [], [(CAPTION, ["Sam"])], 2, id="listed late"),
        pytest.param(NEW, [[feed_item(NEW)]], [feed_item(NEW)], [(CAPTION,)], ALL_LOOKS, id="never named"),
        pytest.param(NEW, [[feed_item(NEW, [ALEX], caption=None)]], [feed_item(NEW, [ALEX], caption=None)],
                     [(None, ["Alex"])], ALL_LOOKS, id="named, never captioned"),
        pytest.param(NEW, [[feed_item(NEW)]], [None], [(CAPTION,)], ALL_LOOKS, id="item gone"),
        pytest.param(NEW, [[]], [], [], ALL_LOOKS, id="never listed"),
        pytest.param(NEW, [[feed_item(NEW, categories="Animal", caption="Cat crosses")]], [],
                     [("Cat crosses",)], 1, id="an animal has no name"),
        pytest.param(NEW, [[feed_item(NEW, [STRANGER])]], [], [(CAPTION,)], 1, id="an unnamed face"),
        pytest.param(NEW, [[feed_item(NEW, "6")]], [feed_item(NEW, "6")],
                     [(CAPTION,)], ALL_LOOKS, id="ids that are not a list"),
        pytest.param(NEW, [[feed_item(NEW, feed_id=None)], [feed_item(NEW, [SAM], caption=7)]], [],
                     [(CAPTION,), ("7", ["Sam"])], 2, id="an item without an id is listed again"),
        pytest.param(OLD, [[feed_item(OLD, [ALEX])]], [], [(CAPTION, ["Alex"])], 1,
                     id="made before the start: shown, no event"),
        pytest.param(OLD, [[feed_item(OLD, caption=None)]], [], [], 1, id="made before the start: one look"),
    ],
)
async def test_a_new_recording_is_looked_up_until_arlo_has_said_all_it_will(
    harness, created, listings, items, published, looks
):
    """`published` is what the sensor shows, change by change.

    A new recording fires an event for each change, with all that is known; each after the first is an update.
    """
    h = harness()
    h.arlo.listings, h.arlo.items = listings, items

    await h.record(created)

    assert h.attributes == shown(*published[-1] if published else ())
    assert h.slept == [0, *RECHECK_DELAYS][:looks]
    assert h.arlo.count("items") + h.arlo.count("item") == looks
    assert h.events == [
        (EVENT_CAPTION_UPDATED, {
            "entity_id": CAMERA_ENTITY,
            "device_id": DEVICE,
            "caption": change["caption"],
            "people": change["recognized_people"],
            "vehicles": change["recognized_vehicles"],
            "captured_at": captured_at(created),
            "update": earlier > 0,
        })
        for earlier, change in enumerate(shown(*change) for change in published if created == NEW)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first, later, labels",
    [
        pytest.param(feed_item(NEW), feed_item(NEW, [ALEX]), 1, id="named on the second look"),
        pytest.param(feed_item(NEW, categories="Animal", caption=None), None, 0,
                     id="never captioned: the schedule and no more"),
    ],
)
async def test_the_listing_is_the_cameras_and_the_rechecks_read_one_item(harness, first, later, labels):
    h = harness()
    h.arlo.listings, h.arlo.items = [[feed_item(OLD, [ALEX]), first]], [later]

    await h.record(NEW)

    rechecks = 1 if later else len(RECHECK_DELAYS)
    assert h.arlo.calls == [
        ("items", OWNER, LOCATION, "20260524", DEVICE),
        *[("item", OWNER, LOCATION, first["feedId"])] * rechecks,
        *[("labels", OWNER)] * labels,
    ]
    assert not h.tasks
    h.dispatcher.assert_called_with(h.hass, SIGNAL_CAPTION_UPDATED.format(DEVICE))


@pytest.mark.asyncio
async def test_a_new_recording_has_no_caption_until_arlo_answers_for_it(harness):
    h = harness()
    h.arlo.listings = [[feed_item(NEW, [ALEX])], [feed_item(NEW + 1000, [SAM])]]
    await h.record(NEW)
    assert h.attributes == shown(CAPTION, ["Alex"])
    h.dispatcher.reset_mock()

    # The sensor never shows a recording with the caption of an earlier one,
    # not even before the event loop has handled pyaarlo's callback.
    h.camera.record(NEW + 1000)
    assert h.attributes == NO_ANSWER
    await REAL_SLEEP(0)
    h.dispatcher.assert_called_once_with(h.hass, SIGNAL_CAPTION_UPDATED.format(DEVICE))
    assert h.attributes == NO_ANSWER

    await h.settle()
    assert h.attributes == shown(CAPTION, ["Sam"])


@pytest.mark.asyncio
async def test_a_caption_reaches_the_sensor_only_while_its_recording_is_the_last(harness):
    h = harness()
    first, second = NEW, NEW + 15000
    listing = [feed_item(first, [ALEX]), feed_item(second, [STRANGER], caption="Someone leaves")]
    first_listing = asyncio.Event()
    waiting = [first_listing]

    async def feed_items(*_args, **_kwargs):
        if waiting:
            await waiting.pop().wait()
        return listing

    h.arlo.feed_items = feed_items
    await h.arrive(first)
    await h.arrive(second)
    await h.tasks.pop()
    assert h.attributes == shown("Someone leaves")

    first_listing.set()
    await h.settle()

    # The late answer for the first recording still fires its event.
    assert [event[1]["captured_at"] for event in h.events] == [captured_at(second), captured_at(first)]
    assert h.attributes == shown("Someone leaves")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "listings, items, labels, events",
    [
        pytest.param([REFUSED], [], [LABELS], 0, id="the listing"),
        pytest.param([[feed_item(NEW), feed_item(NEW + 1000)]], [REFUSED], [LABELS], 2, id="the item"),
        pytest.param([[feed_item(NEW, [ALEX]), feed_item(NEW + 1000, [ALEX])]], [], [REFUSED], 0, id="the labels"),
    ],
)
async def test_arlo_not_answering_warns_once(harness, caplog, listings, items, labels, events):
    h = harness()
    h.arlo.listings, h.arlo.items, h.arlo.labels = listings, items, labels
    caplog.set_level(logging.INFO, logger=captions_module.__name__)

    await h.record(NEW)
    await h.record(NEW + 1000)

    assert len(h.events) == events
    assert h.attributes == (shown(CAPTION) if events else NO_ANSWER)
    assert [(r.levelno, r.name) for r in caplog.records] == [(logging.WARNING, "custom_components.aarlo.captions")]
    assert caplog.records[0].getMessage() == (
        "Arlo's Feed is not answering, no event captions: Arlo Feed request failed: feederror:refused"
    )

    h.arlo.listings, h.arlo.items, h.arlo.labels = [[feed_item(NEW + 2000, [ALEX])]], [], [LABELS]
    await h.record(NEW + 2000)

    assert h.attributes == shown(CAPTION, ["Alex"])
    assert [r.levelno for r in caplog.records] == [logging.WARNING, logging.INFO]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "age, ids, reads",
    [
        (timedelta(0), [ALEX], 1),
        (LABELS_RETRY_AGE - timedelta(seconds=1), ["999"], 1),
        (LABELS_RETRY_AGE + timedelta(seconds=1), ["999"], 2),
        (LABELS_RETRY_AGE + timedelta(seconds=1), [STRANGER], 1),
        (LABELS_MAX_AGE - timedelta(seconds=1), [ALEX], 1),
        (LABELS_MAX_AGE + timedelta(seconds=1), [ALEX], 2),
    ],
)
async def test_labels_are_read_again_when_old_or_for_an_unknown_id(harness, age, ids, reads):
    h = harness()
    h.arlo.listings = [[feed_item(NEW, [ALEX])]]
    await h.record(NEW)

    h.clock.now = NOW + age
    later = int(h.clock.now.timestamp() * 1000)
    h.arlo.listings = [[feed_item(later, ids)]]
    await h.record(later)

    assert h.arlo.count("labels") == reads


@pytest.mark.asyncio
async def test_every_camera_is_looked_up_and_only_while_the_option_is_on(harness):
    back = FakeCamera("CAM-2", "Back")
    h = harness(FakeArlo([FakeCamera(), back]), enabled=False)
    h.arlo.listings = [[feed_item(NEW, [ALEX]), feed_item(NEW + 1000, [SAM])]]

    await h.record(NEW)
    await h.record(NEW, back)
    assert not h.arlo.calls
    assert h.captions.attributes(back, NEW) == {}

    h.captions.enable(True)
    await h.settle()
    await h.record(NEW + 1000, back)
    assert [call[4] for call in h.arlo.calls if call[0] == "items"] == [DEVICE, "CAM-2", "CAM-2"]
    assert h.attributes == shown(CAPTION, ["Alex"])
    assert h.captions.attributes(back, NEW + 1000) == shown(CAPTION, ["Sam"])
    assert [event[1]["device_id"] for event in h.events] == ["CAM-2"]

    h.captions.enable(False)
    assert h.attributes == {}
    await h.record(NEW + 2000)
    assert h.arlo.count("items") == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "created, arrives",
    [
        pytest.param(OLD, False, id="the last recording at the start"),
        pytest.param(NEW, True, id="a recording made while the option was off"),
    ],
)
async def test_turning_the_option_on_gives_the_last_recording_one_look_and_no_event(harness, created, arrives):
    h = harness(enabled=False, last=None if arrives else created)
    h.arlo.listings = [[feed_item(created)]]
    if arrives:
        await h.record(created)

    h.captions.enable(True)
    h.captions.enable(False)
    h.captions.enable(True)  # on again while the look is running: no second look
    assert len(h.tasks) == 1
    await h.settle()
    h.captions.enable(True)  # an options change that leaves it on

    assert h.attributes == shown(CAPTION)
    assert (h.slept, h.events, h.tasks) == ([0], [], [])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "enabled, events",
    [
        pytest.param(True, 2, id="the option on from the start"),
        pytest.param(False, 0, id="the option turned on after both recordings"),
    ],
)
async def test_a_recording_that_is_the_last_again_is_not_new_again(harness, enabled, events):
    h = harness(enabled=enabled)
    h.arlo.listings = [[feed_item(NEW, [ALEX]), feed_item(NEW + 1000, [SAM])]]
    await h.record(NEW)
    await h.record(NEW + 1000)
    h.captions.enable(True)
    await h.settle()
    h.slept.clear()

    # The later recording was deleted in Arlo.
    await h.record(NEW)

    assert h.attributes == shown(CAPTION, ["Alex"])
    assert (h.slept, len(h.events)) == ([0], events)


@pytest.mark.asyncio
async def test_pyaarlos_callback_only_hands_over_to_the_event_loop(harness):
    h = harness()
    h.arlo.listings = [[feed_item(NEW, [ALEX])]]
    handled_in = []
    h.dispatcher.side_effect = lambda *_args: handled_in.append(threading.get_ident())

    await asyncio.to_thread(h.camera.record, NEW)
    await REAL_SLEEP(0)  # the handler is queued by now
    await h.settle()

    assert h.attributes == shown(CAPTION, ["Alex"])
    assert set(handled_in) == {threading.get_ident()}


@pytest.mark.asyncio
async def test_an_error_while_handling_a_recording_stays_out_of_pyaarlo(harness):
    h = harness()
    errors = []
    h.hass.loop.set_exception_handler(lambda _loop, context: errors.append(context["exception"]))
    h.dispatcher.side_effect = RuntimeError("no dispatcher")

    h.camera.record(NEW)
    await REAL_SLEEP(0)
    h.hass.loop.set_exception_handler(None)

    assert [str(error) for error in errors] == ["no dispatcher"]
    assert not h.tasks


@pytest.mark.asyncio
@pytest.mark.parametrize("created", NOT_TIMES, ids=repr)
async def test_a_last_recording_that_is_not_a_time_is_not_looked_up(harness, created):
    h = harness(last=created)

    await h.record(created)

    assert h.attributes == NO_ANSWER
    assert not h.tasks and not h.arlo.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("listing", [[feed_item(NEW, [ALEX])], REFUSED], ids=["it finds a caption", "it is refused"])
async def test_a_lookup_that_ends_after_the_option_was_turned_off_is_dropped(harness, caplog, listing):
    h = harness()
    h.arlo.listings = [listing]

    await h.arrive(NEW)
    h.captions.enable(False)  # an options change, or Aarlo unloading
    await h.settle()

    assert h.attributes == {}
    assert not h.events and not caplog.records
    h.captions.enable(True)
    assert h.attributes == NO_ANSWER
    await h.settle()


@pytest.mark.asyncio
async def test_a_lookup_ends_when_the_option_is_turned_off(harness):
    """Turning the option on again does not resume it, so no update comes without a first event."""
    h = harness()
    h.arlo.listings, h.arlo.items = [[feed_item(NEW)]], [feed_item(NEW, [SAM])]
    read_item = h.arlo.feed_item

    async def read_item_with_the_option_on_again(*args):
        h.captions.enable(True)
        return await read_item(*args)

    h.arlo.feed_item = read_item_with_the_option_on_again
    await h.arrive(NEW)
    h.captions.enable(False)
    await h.settle()

    assert h.slept == [0]
    assert not h.events


@pytest.mark.asyncio
async def test_a_pyaarlo_without_the_feed_calls_leaves_event_captions_off(harness, caplog):
    arlo = SimpleNamespace(cameras=[FakeCamera()], locations=[])
    h = harness(arlo)

    await h.record(NEW)

    assert h.attributes == {}
    assert not h.tasks and not h.events
    assert [(r.levelno, r.name, r.getMessage()) for r in caplog.records] == [(
        logging.WARNING, "custom_components.aarlo.captions",
        "event captions are off: the installed pyaarlo has no Feed item and label calls",
    )]


@pytest.mark.asyncio
async def test_the_location_and_the_owner_that_answer_are_used(harness):
    camera = FakeCamera(owner_id="OWNER-2")
    h = harness(FakeArlo([camera], locations=("location-0", LOCATION)))
    h.arlo.listings = [REFUSED, [feed_item(NEW, [ALEX])], [feed_item(NEW + 1000, [ALEX])]]

    await h.record(NEW)
    await h.record(NEW + 1000)

    assert [call[1:3] for call in h.arlo.calls if call[0] == "items"] == [
        ("OWNER-2", "location-0"), ("OWNER-2", LOCATION), ("OWNER-2", LOCATION),
    ]
    assert h.attributes == shown(CAPTION, ["Alex"])


@pytest.mark.parametrize(
    "time_zone, start, days",
    [
        ("UTC", datetime(2026, 5, 24, 23, 30, tzinfo=timezone.utc), ["20260524"]),
        ("America/Los_Angeles", datetime(2026, 5, 25, 1, 30, tzinfo=timezone.utc), ["20260525", "20260524"]),
        ("Pacific/Auckland", datetime(2026, 5, 24, 23, 30, tzinfo=timezone.utc), ["20260525", "20260524"]),
    ],
)
def test_a_recording_is_looked_for_under_its_utc_and_its_local_day(time_zone, start, days):
    with patch.object(dt_util, "DEFAULT_TIME_ZONE", dt_util.get_time_zone(time_zone)):
        assert _feed_days(start) == days


@pytest.mark.parametrize(
    "created, when",
    [
        (1779645600123, "2026-05-24T18:00:00.123+00:00"),
        ("1779645600123", "2026-05-24T18:00:00.123+00:00"),
        *[(created, None) for created in NOT_TIMES],
    ],
    ids=repr,
)
def test_captured_at_is_the_recording_start_in_utc(created, when):
    assert captured_at(created) == when


def make_sensor(captions, created=NEW):
    camera = FakeCamera()
    camera.created = created
    camera.model_id = "VMC4040P"
    camera.last_video_url = None
    sensor = ArloSensor(None, camera, {}, "last_capture", SENSOR_TYPES["last_capture"], captions)
    sensor.hass = MagicMock()
    return sensor, camera


@pytest.mark.parametrize(
    "created, answered, attributes",
    [
        pytest.param(NEW, shown(CAPTION, ["Alex"]), {"captured_at": captured_at(NEW), **shown(CAPTION, ["Alex"])},
                     id="the option on"),
        pytest.param(NEW, {}, {"captured_at": captured_at(NEW)}, id="the option off"),
        pytest.param(NEW, None, {"captured_at": captured_at(NEW)}, id="a sensor without event captions"),
        pytest.param(None, NO_ANSWER, NO_ANSWER, id="no recording yet"),
        pytest.param("soon", None, {}, id="a recording start that is not a time"),
    ],
)
def test_last_capture_sensor_shows_when_and_the_caption(created, answered, attributes):
    captions = MagicMock() if answered is not None else None
    if captions is not None:
        captions.attributes.return_value = answered
    sensor, camera = make_sensor(captions, created)

    attrs = sensor.extra_state_attributes

    assert {key: attrs[key] for key in ("captured_at", *NO_ANSWER) if key in attrs} == attributes
    if captions is not None:
        captions.attributes.assert_called_once_with(camera, created)


@pytest.mark.asyncio
async def test_last_capture_sensor_updates_when_its_caption_does():
    sensor, camera = make_sensor(MagicMock())
    sensor.schedule_update_ha_state = MagicMock()
    sensor.async_on_remove = MagicMock()

    with patch("custom_components.aarlo.sensor.async_dispatcher_connect") as connect:
        await sensor.async_added_to_hass()

    signal, updated = connect.call_args.args[1:]
    assert signal == SIGNAL_CAPTION_UPDATED.format(camera.device_id)
    sensor.async_on_remove.assert_called_once_with(connect.return_value)
    updated()
    sensor.schedule_update_ha_state.assert_called_once_with()
    assert [attr for attr, _cb in camera.callbacks] == [LAST_CAPTURE_KEY]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "saved, submitted, kept",
    [
        pytest.param(None, {}, False, id="never set: off"),
        pytest.param(None, {CONF_EVENT_CAPTIONS: True}, True, id="true turns it on"),
        pytest.param(True, {}, True, id="left out: it stays on"),
        pytest.param(True, {CONF_EVENT_CAPTIONS: False}, False, id="false turns it off"),
    ],
)
async def test_options_flow_has_a_boolean_for_event_captions(saved, submitted, kept):
    flow = ArloOptionsFlowHandler(SimpleNamespace(options={} if saved is None else {CONF_EVENT_CAPTIONS: saved}))
    form = await flow.async_step_sensor(None)

    # What the options flow shows over Home Assistant's API.
    if voluptuous_serialize is not None:
        field = voluptuous_serialize.convert(form["data_schema"], custom_serializer=cv.custom_serializer)[-1]
        assert field == {"type": "boolean", "name": CONF_EVENT_CAPTIONS, "required": True, "default": bool(saved)}

    # Home Assistant fills in the form's defaults before it calls the step
    # (data_entry_flow.py, `user_input = data_schema(user_input)`).
    user_input = form["data_schema"](submitted)
    with patch.object(flow, "async_step_switch", new_callable=AsyncMock) as next_step:
        await flow.async_step_sensor(user_input)

    next_step.assert_awaited_once_with(None)
    assert flow._config[CONF_EVENT_CAPTIONS] is kept
    assert flow._config["sensor_last_capture"] is True


def make_loaded_hass(captions):
    hass = MagicMock()
    hass.data = {COMPONENT_DATA: MagicMock(stop=AsyncMock()), COMPONENT_CAPTIONS: captions}
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    hass.async_add_executor_job = AsyncMock(return_value="{}")
    return hass


OPTION_VALUES = [
    pytest.param({CONF_EVENT_CAPTIONS: True}, True, id="on"),
    pytest.param({CONF_EVENT_CAPTIONS: False}, False, id="off"),
    pytest.param({}, False, id="never set"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("options, enabled", OPTION_VALUES)
async def test_setup_turns_event_captions_on_as_the_options_say(options, enabled):
    arlo = MagicMock(devices=[], all_devices=[], cameras=[], base_stations=[], device_id="ARLO")
    arlo.name = "ARLO"
    hass = make_loaded_hass(None)
    entry = MagicMock(data={"username": "test@example.invalid"}, options=options)

    with (
        patch("custom_components.aarlo.async_login", return_value=arlo),
        patch("custom_components.aarlo._async_get_or_create_momentary_device_in_registry", new_callable=AsyncMock),
        patch("custom_components.aarlo.ArloCaptions") as captions,
    ):
        assert await async_setup_entry(hass, entry)

    captions.assert_called_once_with(hass, entry, arlo)
    assert hass.data[COMPONENT_CAPTIONS] is captions.return_value
    captions.return_value.enable.assert_called_once_with(enabled)


@pytest.mark.asyncio
@pytest.mark.parametrize("options, enabled", OPTION_VALUES)
async def test_an_options_change_takes_effect_before_the_sensors_return(options, enabled):
    captions = MagicMock()
    hass = make_loaded_hass(captions)
    hass.config_entries.async_forward_entry_setups.side_effect = (
        lambda *_args: captions.enable.assert_called_once_with(enabled)
    )

    await update_listener(hass, SimpleNamespace(title="Test", data={}, options=options))

    hass.config_entries.async_forward_entry_setups.assert_awaited_once()


@pytest.mark.asyncio
async def test_an_options_change_that_races_an_unload_still_reaches_the_platforms():
    hass = make_loaded_hass(MagicMock())
    del hass.data[COMPONENT_CAPTIONS]

    await update_listener(hass, SimpleNamespace(title="Test", data={}, options={}))

    hass.config_entries.async_forward_entry_setups.assert_awaited_once()


@pytest.mark.asyncio
async def test_unload_turns_event_captions_off_before_the_client_stops():
    captions = MagicMock()
    hass = make_loaded_hass(captions)
    client = hass.data[COMPONENT_DATA]
    client.stop.side_effect = lambda **_kwargs: captions.enable.assert_called_once_with(False)

    assert await async_unload_entry(hass, SimpleNamespace(title="Test"))

    client.stop.assert_awaited_once_with(logout=True)
    assert COMPONENT_CAPTIONS not in hass.data


class FeedBackend:
    """Arlo's Feed as pyaarlo's backend sees it; the envelopes are the ones Arlo answers with."""

    def __init__(self, listing, item, refuse=False):
        self.listing, self.item, self.refuse = listing, item, refuse
        self.requests = []

    def _answer(self, data):
        if self.refuse:
            return {"success": False, "data": {"code": 500, "message": "feederror:refused"}}
        return {"success": True, "data": data}

    async def post_with_status(self, path, params, raw=False):
        self.requests.append(("POST", path, params["fromDate"]))
        return 200, self._answer({"groupByEvents": {"2c467fba": [{DEVICE: self.listing}]}})

    async def get(self, path, params=None, raw=False):
        self.requests.append(("GET", path, params))
        if path.endswith("/labels"):
            return self._answer({"labels": LABELS})
        return self._answer({"deviceEvents": [self.item]})


def make_pyarlo(backend):
    arlo = PyArlo.__new__(PyArlo)
    arlo._core = SimpleNamespace(be=backend)
    arlo._objs = SimpleNamespace(cameras=[FakeCamera()], locations=[SimpleNamespace(device_id=LOCATION)])
    return arlo


needs_feed_calls = pytest.mark.skipif(
    not all(hasattr(PyArlo, helper) for helper in FEED_HELPERS),
    reason="needs a pyaarlo with feed_item() and feed_labels()",
)


@needs_feed_calls
@pytest.mark.asyncio
async def test_event_captions_through_pyaarlos_feed_calls(harness):
    found = feed_item(NEW)
    backend = FeedBackend([found], feed_item(NEW, [ALEX, VAN]))
    h = harness(make_pyarlo(backend))

    await h.record(NEW)

    assert backend.requests == [
        ("POST", f"/hmsfeeds/users/{OWNER}/{LOCATION}/{DEVICE}/metadata", "20260524"),
        ("GET", f"/hmsfeeds/users/{OWNER}/{LOCATION}/data", {"feedId": found["feedId"]}),
        ("GET", f"/hmsfeeds/users/{OWNER}/labels", None),
    ]
    assert h.attributes == shown(CAPTION, ["Alex"], ["The Van"])
    assert [(event[1]["people"], event[1]["update"]) for event in h.events] == [([], False), (["Alex"], True)]


@needs_feed_calls
@pytest.mark.asyncio
async def test_a_refusal_through_pyaarlos_feed_calls(harness, caplog):
    h = harness(make_pyarlo(FeedBackend([], None, refuse=True)))

    await h.record(NEW)

    assert h.attributes == NO_ANSWER
    assert not h.events
    assert "feederror:refused" in caplog.records[0].getMessage()
