# Aarlo v0.9.0-beta.12 — Release Notes

## Pan and tilt controls

Aarlo now adds buttons for each direction your camera supports, plus **Return home**. Find them on the camera's device page in Home Assistant. Fixed cameras get no movement buttons.

To test the new `aarlo.camera_ptz` action in **Developer Tools → Actions**, replace the entity ID below with your camera's ID:

```yaml
action: aarlo.camera_ptz
target:
  entity_id: camera.aarlo_garden
data:
  pan: right
  distance: 0.05
```

Use `pan: left` or `pan: right` for horizontal movement and `tilt: up` or `tilt: down` for vertical movement. Combine both for a diagonal step. The default distance is `0.05`. To return to the saved home position, use `home: true` alone under `data`.

If you're testing a VMC3083A, please report which buttons appear and whether each direction and **Return home** work with and without live view in [#1209](https://github.com/twrecked/hass-aarlo/issues/1209).

## Fixes in PyArlo

Home Assistant now installs [`pyaarlo==0.9.0b10`](https://pypi.org/project/pyaarlo/0.9.0b10/) from PyPI.

- **V3 custom modes:** Empty mode names could make an armed device appear disarmed. PyArlo now prioritizes explicit mode IDs and repairs conflicting cached mappings ([#1210](https://github.com/twrecked/hass-aarlo/issues/1210)).
- **Offline base stations:** The first `2059 Device is offline` response to a periodic ping still produces a warning. Repeated responses are logged at debug level until the base station recovers ([pyaarlo#246](https://github.com/twrecked/pyaarlo/pull/246)).

## Upgrading via HACS

Back up Home Assistant. Open **HACS → Aarlo → Redownload**, enable beta versions, select `v0.9.0-beta.12`, and restart Home Assistant.
