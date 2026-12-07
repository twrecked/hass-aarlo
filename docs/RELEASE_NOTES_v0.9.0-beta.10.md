# Aarlo v0.9.0-beta.10 — Release Notes

Home Assistant now installs [`pyaarlo==0.9.0b8`](https://pypi.org/project/pyaarlo/0.9.0b8/) from PyPI.

- Load cloud capabilities before discovering devices, so devices such as the Arlo Chime 2 are found even with an empty or expired capability cache ([pyaarlo#239](https://github.com/twrecked/pyaarlo/issues/239)).
- Refresh expired capability documents during long-running sessions.
- Detect the Essential 3 XL (`VMC3082A`) siren and spotlight even when its cloud capability document is unavailable ([pyaarlo#241](https://github.com/twrecked/pyaarlo/issues/241)).

## Upgrading via HACS

Back up Home Assistant. Open **HACS → Aarlo → Redownload**, enable beta versions, select `v0.9.0-beta.10`, and restart Home Assistant.
