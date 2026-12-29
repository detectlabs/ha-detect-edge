# Detect Edge for Home Assistant

[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2025.1%2B-blue.svg)](https://www.home-assistant.io/)
[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=detectlabs&repository=ha-detect-edge&category=integration)

Local-push Bluetooth Low Energy (BLE) custom integration (`detect_edge`) for [Detect Edge](https://detectlabs.com) on-device machine learning models running on Nordic Thingy:53 sensors.

Detections, heartbeats, battery percentage, and class labels are broadcast directly from your Thingy:53 over passive BLE advertisements—no cloud account, Wi-Fi, or MQTT broker required. Works with both local Home Assistant Bluetooth adapters (such as Home Assistant Yellow) and [ESPHome Bluetooth Proxies](https://esphome.io/components/bluetooth_proxy.html).

## Features

- **Automatic Bluetooth discovery:** Thingy:53 sensors running a deployed Detect Edge model (`0.1.0` or newer) appear automatically under **Settings → Devices & Services**.
- **ESPHome Bluetooth Proxy support:** Uses passive, non-connectable legacy BLE advertisements (`ADV_NONCONN_IND`) with multi-proxy sequence deduplication so overlapping radios never double-fire automations.
- **Optional AES-256-CCM encryption:** Protect detection broadcasts against eavesdropping and spoofing with a 64-character hex bind key, strict monotonic replay counter, and fail-closed cleartext rejection.
- **Over-the-air class labels & model-change repairs:** Learns your deployed model's label names automatically and raises a Home Assistant repair when a new model version is deployed.
- **Rich entities:** `event` entity for automations plus `last_detection`, `detection_count`, `battery`, `rssi`, `firmware`, and `model_version` sensors.

## Requirements

- Home Assistant **2025.1.0** or newer with the **Bluetooth** integration enabled (local adapter and/or ESPHome Bluetooth Proxy).
- A Nordic **Thingy:53** running Detect Edge firmware **`0.1.0`** or newer with a model deployed from the Detect Edge mobile app.

## Installation

### Home Assistant Marketplace / HACS (Recommended)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=detectlabs&repository=ha-detect-edge&category=integration)

**Home Assistant 2026.11 or newer:**

1. Go to **Settings → Marketplace** in Home Assistant (or click the button above).
2. Search for **Detect Edge** and install it.
3. Restart Home Assistant.

**Older Home Assistant versions (before 2026.11):**

1. Open **HACS** in Home Assistant (or click the button above).
2. Search for **Detect Edge** and select it.
3. Click **Download**, then confirm **Download**.
4. Restart Home Assistant.

<details>
<summary>Fallback: adding the repository manually</summary>

If **Detect Edge** does not appear in search yet:

- **Home Assistant 2026.11 or newer:** Go to **Settings → Marketplace → Add from link**, enter `https://github.com/detectlabs/ha-detect-edge`, install **Detect Edge**, and restart Home Assistant.
- **Older versions (HACS):** Open **HACS**, open the three-dot menu (`⋮`) in the top right, and select **Custom repositories**. Add `https://github.com/detectlabs/ha-detect-edge` with category **Integration**, then search for **Detect Edge**, click **Download**, and restart Home Assistant.

</details>

### Manual

1. Copy `custom_components/detect_edge` into your Home Assistant `config/custom_components/detect_edge` directory.
2. Restart Home Assistant.

## Setup

1. Train and deploy a model to your Thingy:53 using the **Detect Edge** iOS or Android app.
2. *(Optional — recommended)* Enable encryption in the Detect Edge mobile app:
   - Open the **Home Assistant** card on the **Home** screen (or **Device Settings → Home Assistant Settings**).
   - Enable **Encrypt broadcasts**, tap **Save to Device**, and copy or share the **64-character hex bind key**.
3. In Home Assistant, go to **Settings → Devices & Services**.
4. Your Thingy:53 (`DE-XXXX`) will appear as a discovered **Detect Edge** device. Click **Add**:
   - **Unencrypted:** Click **Submit** to confirm and add the device.
   - **Encrypted:** Confirm the device, then paste the 64-character hex bind key from the Detect Edge mobile app when prompted. Home Assistant verifies the key against the latest live advertisement before creating the device.
5. **Already added as unencrypted?** Tap **Save to Device** in the mobile app first, then in Home Assistant go to **Settings → Devices & Services → Detect Edge → Configure** and paste the 64-character hex key into **Replace bind key**.

> **Tip:** You can also add a discovered sensor manually via **Settings → Devices & Services → + Add Integration → Detect Edge**.

## Entities

| Entity | Platform | Description |
| --- | --- | --- |
| **Detection** | `event` | Fires on each new detection. `event_type` is the class slug (e.g. `impact`, `knock`). Attributes: `class_id`, `confidence`, `label`, `model_id`, `model_version`, `sequence`, `age_seconds`. |
| **Last detection** | `sensor` | Most recent class slug (or `unknown` before the first fresh detection). Useful for dashboard cards. |
| **Detection count** | `sensor` | Monotonic total of fired detections heard by Home Assistant (restored across restarts). |
| **Battery** | `sensor` | Thingy:53 battery percentage (`%`). |
| **Signal strength** | `sensor` | Last advertisement RSSI (`dBm`, diagnostic). |
| **Firmware version** | `sensor` | Decoded firmware version (e.g. `0.1.0`, diagnostic). |
| **Model version** | `sensor` | Deployed model version with `model_id` attribute (diagnostic). |

Devices stay available as long as any detection burst or 60-second heartbeat has been received within the last **15 minutes**.

## Example Automation

After renaming your device in Home Assistant (for example, to **Workshop**), trigger automations from the `event` entity:

```yaml
alias: Notify on workshop impact
description: Send a notification when the Workshop Thingy:53 detects an impact
triggers:
  - trigger: state
    entity_id: event.workshop_detection
conditions:
  - condition: template
    value_template: >
      {{ trigger.to_state.attributes.event_type == 'impact'
         and (trigger.to_state.attributes.confidence | int(0)) >= 80 }}
actions:
  - action: notify.notify
    data:
      message: >
        Impact detected ({{ trigger.to_state.attributes.confidence }}%).
```

## Options & Model Updates

Open **Settings → Devices & Services → Detect Edge → Configure** on any device to:

- **Minimum confidence (%):** Ignore detections below this threshold in Home Assistant while still updating battery and heartbeats.
- **Label overrides:** Map `model_id:model_version:class_id=Display Name` (one per line) to customize or pre-populate class names.
- **Replace bind key:** Paste a new 64-character hex bind key after rotating keys in the Detect Edge mobile app.
- **Reset stored AES-CCM replay counter:** Use only after a full flash erase / re-flash that reset the sensor's counter high-water mark.

When you deploy a newer model version to the sensor, Home Assistant automatically creates a **Repair** item under **Settings → System → Repairs** reminding you to review any automations referencing old event types, and learns the new model's labels from the post-deploy label rotation.

## Limitations & Safety Notice

> **Not for life-safety or security-critical control.** Passive BLE advertisements are best-effort: a busy Bluetooth proxy, radio interference, dead battery, or (if unencrypted) a spoofed packet can delay, drop, or forge an event. Use Detect Edge automations for convenience (notifications, lights, dashboards, logging)—do **not** use them to unlock doors, disarm alarms, or control life-safety equipment.

## Technical Specification

For full wire-format layouts, AES-256-CCM nonce construction, golden test vectors, and replay-protection rules, see [SPEC.md](SPEC.md).
