# Aarlo v0.9.0-beta.11 — Release Notes

Home Assistant now installs [`pyaarlo==0.9.0b9`](https://pypi.org/project/pyaarlo/0.9.0b9/) from PyPI. This restores the moisture binary sensor for the Arlo All-in-One Sensor (`MS1001`) and allows it to report wet and dry states again ([pyaarlo#243](https://github.com/twrecked/pyaarlo/pull/243)).

## Upgrading via HACS

Back up Home Assistant. Open **HACS → Aarlo → Redownload**, enable beta versions, select `v0.9.0-beta.11`, and restart Home Assistant.
