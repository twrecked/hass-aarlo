# Aarlo v0.9.0-beta.13 — Release Notes

## Arlo Intelligence Event Captions & Recognition

Aarlo now surfaces Arlo Intelligence event captions, recognized people, and recognized vehicles directly in Home Assistant ([#1215](https://github.com/twrecked/hass-aarlo/pull/1215)). Huge thanks to Yuval Oren (@yuvaloren) for the initial implementation and research.

### What's New

- **Sensor Attributes**: The camera's `last_capture` sensor now includes:
  - `caption`: Plain-English summary of what happened in the recording.
  - `recognized_people`: List of names identified in the recording.
  - `recognized_vehicles`: List of vehicle names identified in the recording.
- **Real-Time Event**: Fires `aarlo_caption_updated` on the Home Assistant event bus as soon as captions or recognition labels arrive, enabling responsive notifications and automations.
- **Smart Capability Detection**: Cameras expose `has_ai_captions`, `has_vehicle_recognition`, and `has_face_recognition` based on their cloud subscription features.
- **Toggle Option**: Event captions are enabled by default and can be toggled per integration entry in **Settings → Devices & Services → Aarlo → Configure**.

### Automation Example

```yaml
alias: Notify on Vehicle Recognition
trigger:
  - platform: event
    event_type: aarlo_caption_updated
condition:
  - condition: template
    value_template: "{{ trigger.event.data.vehicles | length > 0 }}"
action:
  - action: notify.notify
    data:
      title: "{{ trigger.event.data.vehicles | join(', ') }} Detected"
      message: "{{ trigger.event.data.caption or 'Vehicle detected at ' ~ trigger.event.data.entity_id }}"
```

## Backend Improvements in PyArlo v0.9.0-beta.11

Home Assistant now depends on [`pyaarlo` v0.9.0-beta.11](https://github.com/twrecked/pyaarlo/releases/tag/v0.9.0-beta.11):
- **Push-First Delivery**: Arlo's `feedNotification` MQTT packets are parsed directly in real-time, drastically reducing cloud API lookups.
- **Rate-Limit Resilience**: Dedicated HTTP 429 backoff support gracefully pauses setup via `ConfigEntryNotReady` if Arlo or Cloudflare applies temporary throttling.
- **Label Resolution**: Shared accounts can resolve recognition names via location Feed preferences.

## Upgrading via HACS

Back up Home Assistant. Open **HACS → Aarlo → Redownload**, enable beta versions, select `v0.9.0-beta.13`, and restart Home Assistant.
