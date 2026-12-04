# Aarlo v0.9.0-beta.9 — Release Notes

## Battery level statistics

Battery level sensors now specify `state_class: measurement`. This allows Home Assistant to track battery levels in long-term statistics, display them in historical graphs, and include them in device statistic dashboards (fixes [#1199](https://github.com/twrecked/hass-aarlo/issues/1199)).

## PyArlo 0.9.0b7

Home Assistant now installs `pyaarlo==0.9.0b7` from PyPI without requiring Git.

- **V3 Custom Mode Per-Device Control:** Fixed an issue where changing the mode of one SmartHub or standalone Wi-Fi device in an account with multiple hubs could mutate other devices sharing the same custom mode name.
- **Distinct State Tracking:** Location mode and device custom modes are tracked independently.
- **Stream Noise Immunity:** Real-time event parsing filters out spurious active mode transitions to keep local states stable.
- **CLI Commands:** Includes new `pyaarlo location get-mode`, `pyaarlo device get-mode`, and `pyaarlo device set-mode` commands.

## Upgrading via HACS

Back up Home Assistant. Open **HACS → Aarlo → Redownload**, enable beta versions, select `v0.9.0-beta.9`, and restart Home Assistant.
