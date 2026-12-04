# Detect Edge for Home Assistant

Design spec for a custom integration, domain `detect_edge`, that receives on-device detection events from Detect Edge models running on Nordic Thingy:53 devices.

This document is the contract between the Home Assistant integration (this repo) and the Thingy:53 firmware ([detectlabs/detect-firmware-thingy53](https://github.com/detectlabs/detect-firmware-thingy53)). No application code lands with this spec. Byte layout changes require a payload version bump and new test vectors in both repos.

The design follows Home Assistant's [BTHome integration](https://www.home-assistant.io/integrations/bthome/) and the [bthome-ble](https://github.com/Bluetooth-Devices/bthome-ble) library as the reference for discovery, passive advertisements, and AES-CCM bind keys. Detect Edge uses its own payload. BTHome's measurement objects cannot carry a model id, a class id, a confidence, and a label table as one event.

Distribution is HACS first. The repo goes public at launch. The layout and quality bar match what a later Home Assistant core submission expects, so that move is a packaging change rather than a rewrite.

## Goals

- A Thingy:53 that is already running a deployed Detect Edge model shows up in Home Assistant on its own: discovery prompt, one confirm step, entities live.
- Each new detection can trigger an automation (notification, light, siren) with the class and confidence available to the condition.
- The data path is local. Home Assistant talks to the device only through the existing Bluetooth stack, including ESPHome Bluetooth proxies. No cloud account and no MQTT broker are required for the basic path.
- Firmware and the integration can be built in parallel from the layouts in this spec.
- Encrypted advertisements are supported with a bind key, for deployments where a neighbor should not be able to read or forge events.

## Non-goals

- Collecting, labeling, or training data. That stays in the Detect Edge iOS and Android apps.
- Streaming raw sensor samples, audio, or inference tensors.
- Wi-Fi, MQTT, or Matter. The Thingy:53 radio path used here is BLE only.
- A life-safety channel. A missed burst, a dead proxy, or a forged unencrypted packet can drop or fake an event. Automations are for convenience (lights, notifications). Locks and anything that must not false-trigger need a different transport and an explicit product decision (see Decisions).
- Flashing firmware or models from Home Assistant in v1. The phone app already has that link.
- BLE coded PHY / long range, and extended advertisements, in v1.

## Target user experience

1. The user trains a model in the Detect Edge app and deploys it to a Thingy:53. The phone writes the model (which already embeds the class labels in `model-blob-v1`), the Home Assistant deployment metadata (`model_id`, `model_version`, class roles), and (if encryption is on) the bind key over the BLE connection it already has.
2. The device starts legacy Home Assistant advertising alongside its existing phone-app connectable advertising so the mobile app can still reconnect later for recording, redeploying, or OTA DFU.
3. Home Assistant, with the Bluetooth integration enabled, raises the usual discovery prompt: a Detect Edge device was found. This works for the host adapter and for an ESPHome Bluetooth proxy.
4. The user opens the prompt and confirms. If the advertisement has the encryption bit set, the flow asks for the 64-character hex bind key shown in the app, then confirms. Unencrypted devices skip that step. There is no YAML.
5. The device page shows a detection event, the last detection, a counter, and battery. RSSI, firmware build, and model version are on the device page as diagnostic entities. Firmware build is also the device's software version.
6. The user adds an automation from the device page: when the detection event fires and the type is `impact`, send a notification. The example below is that automation in YAML.

Renaming the device in the Home Assistant UI is supported and is the v1 way to replace the short advertised name with "Workshop" or "Front door".

## BLE transport

Home Assistant owns the scanner. The integration does not open a socket, does not use BlueZ directly, and does not start its own scan. It matches advertisements through the `bluetooth` integration, which already merges the host adapter with ESPHome Bluetooth proxies.

v1 devices send non-connectable, non-scannable legacy advertisements (`ADV_NONCONN_IND`) on the LE 1M PHY, primary channels 37/38/39 for Home Assistant traffic. The radio transmits and sleeps. It does not open a receive window, which is the lower-power advertising shape and the one a passive scanner can hear.

### Coexistence with the Detect Edge mobile app

Today's Thingy:53 firmware advertises connectable `ADV_IND` packets named `Thingy53` with Nordic manufacturer data (`0x0059` + `0xD0` + MAC) so the Detect Edge iOS and Android apps can connect at any time for recording, model deployment, encryption changes, and OTA DFU. Switching the device to `ADV_NONCONN_IND`-only on model deploy would lock the mobile app out.

In v1, firmware runs **two concurrent legacy advertising sets** on the nRF5340 (`CONFIG_BT_EXT_ADV_MAX_ADV_SET=2`):

- **Phone-app set (`ADV_IND`, slow idle interval):** preserves the existing `Thingy53` name and `0x0059` manufacturer payload (prefixed with `0xD0`) so the current mobile app discovers and connects without breaking backwards compatibility. Home Assistant ignores this set because it does not match the `0xDE` magic + v1 info byte prefix (`0xDE 0x22` / `0xDE 0x23`).
- **Home Assistant set (`ADV_NONCONN_IND`):** carries the Detect Edge detection bursts, 60 s heartbeats, and label chunks described in this spec.

If ultra-low-power deployments later need the connectable set off by default, a button-triggered connectable window (see D17) can replace the continuous slow connectable set without changing the Home Assistant wire format.

Every field the integration needs is in that advertisement. A scan response is not used: passive scanning never requests one, and this PDU type has nowhere to put one. The standard flags element is included, because BlueZ drops flag-less advertisements during passive scan (the same constraint BTHome documents):

```
02 01 06
```

`0x06` is LE General Discoverable and BR/EDR not supported.

### Discovery matcher

The manifest matcher is manufacturer-specific data, not a 128-bit service UUID. A 128-bit UUID consumes 18 bytes of the AD structure before any payload, which leaves 10 bytes. The v1 packet is 15 bytes cleartext and 23 bytes encrypted, so it only fits behind a 2-byte id.

```json
"bluetooth": [
  {
    "manufacturer_id": 89,
    "manufacturer_data_start": [222, 34],
    "connectable": false
  },
  {
    "manufacturer_id": 89,
    "manufacturer_data_start": [222, 35],
    "connectable": false
  }
]
```

Initial Thingy:53 / HACS releases use Nordic Semiconductor's Bluetooth Company Identifier `0x0059` (decimal `89`), which the Thingy:53 firmware already uses for its phone-app `0xD0` advertisements. Matching the 2-byte prefix `[222, 34]` (`0xDE 0x22`, v1 cleartext trigger) and `[222, 35]` (`0xDE 0x23`, v1 encrypted trigger) prevents false matches against the phone-app `0xD0` set and other Nordic devices. `connectable: false` opts in to passive-only controllers and to ESPHome proxies that cannot open a connection. Those proxies are how many installs hear devices in other rooms.

Detect Labs will apply for its own Bluetooth SIG Company Identifier before shipping custom commercial hardware or submitting to Home Assistant core (see D1). The company id is a single constant in firmware and an input to the AES-CCM nonce, so the integration passes the matched `manufacturer_id` into the parser/nonce and can later add Detect Labs' assigned id alongside `89` in `manifest.json` without breaking existing Thingy:53 units.

### What the scanner actually delivers

The integration subscribes with `bluetooth.async_register_callback` for the device address plus `manufacturer_id` (`89`, and later Detect Labs' assigned id) with `manufacturer_data_start` `[222]` (`0xDE`), `connectable: false`, and `BluetoothScanningMode.PASSIVE`. Address alone is not enough: the phone-app advertising set uses the same identity address and `0x0059` company id (prefixed with `0xD0`), and those `ADV_IND` packets must not reach the parser. Passive mode still receives `ADV_NONCONN_IND`. It does not request scan responses and does not force the adapter out of a user-selected passive mode.

Home Assistant suppresses callbacks when the advertisement payload is unchanged. Unencrypted repeats of one event are identical on purpose, so the stack delivers the first copy it hears. Encrypted repeats differ on every packet because the counter increments. The integration dedupes those on the detection sequence, not on the raw bytes.

Two proxies (or a proxy and the host dongle) can both hear one burst. The same sequence dedupe collapses that to one event. RSSI follows the advertisement Home Assistant hands us; the integration does not average radios.

### Interval, power, and reliability

Thingy:53 battery is a rechargeable Li-Po: 1350 mAh on hardware v1.0.0 and earlier, 1500 mAh on v1.1.0 and later. The nRF5340 radio draws about 3.4 mA while transmitting at 0 dBm (Nordic's published figure). A few seconds of advertising is small next to on-device inference. The interval below is aimed at the duty-cycled case: sleep, wake on a sensor threshold, run the model, advertise the result, sleep again.

Note on current firmware scope: `detect-firmware-thingy53` (`0.0.23`) currently stops accelerometer sampling on BLE disconnect and drops the ADXL362 to 12.5 Hz idle. Supporting Home Assistant unattended operation therefore requires adding **autonomous disconnected inference** (plus ADXL362 motion/activity wake-up for multi-week battery life) in firmware alongside the advertisement encoder.

| Parameter | v1 value |
| --- | --- |
| PHY | LE 1M, legacy PDU. No coded PHY, no 2M advertising. |
| TX power | 0 dBm on the nRF5340 SoC antenna path. The nRF21540 front-end (+20 dBm) stays off. |
| Detection burst | 100–110 ms interval for 3 seconds (about 30 packets). The 10 ms window lets the controller randomize and avoids two devices staying in lockstep. |
| Heartbeat | Every 60 s, three packets at the same interval. Carries the last detection, current age, battery, and firmware build. |
| Label rotation | For 15 minutes after boot or a model deploy, alternate heartbeat slots with the next label chunk, and send one immediate pass over the label table. |

ESPHome proxies stop scanning while they hold a GATT connection to some other device, so a single packet is not a reliable signal. The burst covers a proxy that is briefly busy. The heartbeat covers a proxy that missed the whole burst: Home Assistant fires the event when it first sees that sequence, including when the first copy arrives on a later heartbeat, as long as the event is still fresh (see age below).

Repeats of one detection share one sequence number. They exist so the radio hop succeeds, not so Home Assistant counts them separately.

## Advertisement format

Byte order is little-endian. Multi-byte fields are unsigned. The parser accepts a known version with extra trailing bytes and ignores the tail, so a later minor addition does not break an older integration. An unknown version is discarded. An unknown packet type is discarded and logged once, so a newer firmware can add types without taking the device offline.

### Size limits

| PDU | Advertisement data limit | v1 use |
| --- | --- | --- |
| Legacy (`ADV_NONCONN_IND`) | 31 bytes | Required. All v1 packets fit, flags included. |
| Extended, one `AUX_ADV_IND` | 254 bytes | Not used. Many host adapters and ESPHome proxies do not reliably surface extended advertisements. |
| Extended, chained | 1650 bytes | Not used. Reserved if a future firmware ever dumps a large label table in one shot. v1 parsers must not require it. |

Legacy budget with the flags element present:

| Wrapper | Bytes used before the Detect payload | Payload budget |
| --- | --- | --- |
| Flags `02 01 06` | 3 | — |
| Manufacturer element overhead (length, AD type `0xFF`, company id) | 4 | **24** |

The encrypted v1 packet is 23 bytes and the cleartext packet is 15, so both fit. The spare byte in the encrypted packet is margin. A new field needs a version bump and a field removed, or a move to a different packet type that is itself still inside 24 bytes.

### Info byte

Offset 1 of every payload (offset 0 is the magic):

```
bit 7..5  version      001 = v1
bit 4..2  reserved     0
bit 1     trigger      1 = event-driven advertiser
bit 0     encrypted    1 = body is AES-CCM ciphertext
```

v1 cleartext trigger packet: info = `0x22`. v1 encrypted trigger packet: info = `0x23`.

The trigger bit tells Home Assistant this device is quiet between events. Availability uses a long timeout (15 minutes without any packet) so a sensor that only heartbeats once a minute, and sometimes misses one because of a proxy, stays available.

### Packet types

| Type | Name | When the device sends it |
| --- | --- | --- |
| `0x01` | Detection | Burst immediately after a new inference that passed the on-device confidence threshold. |
| `0x02` | Heartbeat | On the 60 s timer, and when there has been no detection yet since boot. |
| `0x03` | Label | During the post-deploy label rotation. |

Detection and heartbeat share one 13-byte body so the parser and the firmware have a single struct. A heartbeat repeats the last detection with an updated age and battery. Home Assistant fires an event only on the first fresh sighting of a `(model_id, model_version, sequence, class_id)` tuple. A heartbeat therefore recovers a burst that every proxy missed, and it does not double-fire a burst that landed.

A heartbeat before any detection uses `class_id = 0xFF`, `sequence = 0`, `confidence = 0xFF`, `age_s = 0`. That refreshes battery and firmware and does not fire an event.

Class roles govern when firmware emits a `0x01` burst (Detect Edge models already assign each class a role of `background`, `event`, or `state`):

- **`background`** (e.g. `idle`, `other`, `quiet`): suppressed on-device; never increments `sequence` or triggers a `0x01` burst.
- **`event`** (e.g. `impact`, `knock`): triggers a `0x01` burst when confidence is at least the threshold, subject to a short on-device cooldown so one physical event does not fire multiple consecutive bursts.
- **`state`** (e.g. `open`, `closed`, `running`): triggers a `0x01` burst on **state transition** (entering a different debounced state at or above threshold), rather than repeating on every 1-second window while the state persists.

Top-1 is the v1 firmware behavior: one class per inference. The dedupe key includes `class_id`, so a later firmware can emit a second class for the same sequence (a second packet in the burst) without a version bump. Only the primary class is repeated on the heartbeat, so extra classes are best-effort.

### Cleartext payload (15 bytes)

| Offset | Size | Field | Meaning |
| --- | --- | --- | --- |
| 0 | 1 | magic | `0xDE` |
| 1 | 1 | info | `0x22` for a v1 cleartext trigger packet |
| 2 | 1 | type | `0x01` detection, `0x02` heartbeat, `0x03` label |
| 3 | 2 | model_id | Assigned by Detect Edge at export. `0` means unset. |
| 5 | 1 | model_version | Increments on every deploy of that model. `0` means unset. |
| 6 | 1 | class_id | Class inside the model. `0xFF` means "no detection". |
| 7 | 1 | confidence | 0–100 percent. `0xFF` means unknown. 101–254 are rejected as unknown. |
| 8 | 2 | sequence | Increments by 1 for each emitted detection: an `event`-class burst that passed cooldown, or a `state`-class transition. Background inferences do not increment it. Stays constant across that burst and across later heartbeats of the same detection. |
| 10 | 2 | age_s | Seconds since the inference. Firmware saturates at `0xFFFF`. |
| 12 | 1 | battery_pct | 0–100. `0xFF` means "no reading"; Home Assistant keeps the previous battery value. `0` is a real empty battery. |
| 13 | 2 | fw_build | Monotonic firmware build number (e.g. `major*10000 + minor*100 + patch`). `0` means unknown and does not overwrite the device software version. |

Device identity is the Bluetooth address, not a field in the packet. There is no spare room in the encrypted form for a serial number. Home Assistant's device id is that address.

### Label payload (type `0x03`)

Labels are short UTF-8 strings fragmented across advertisements.

| Offset | Size | Field | Meaning |
| --- | --- | --- | --- |
| 0 | 1 | magic | `0xDE` |
| 1 | 1 | info | Same info byte as other packets |
| 2 | 1 | type | `0x03` |
| 3 | 2 | model_id | Model this label belongs to |
| 5 | 1 | model_version | Deploy the label belongs to |
| 6 | 1 | class_id | Class being named |
| 7 | 1 | offset | Start of this chunk within the label |
| 8 | 1 | total_len | Full label length, 1–32 |
| 9 | n | chunk | UTF-8 bytes |

Cleartext chunk budget is 15 bytes (`24 - 9`). Encrypted chunk budget is 7 bytes (see below). A label of 16 bytes ("glass_break" is 11 and fits in one cleartext packet) may take two cleartext packets or more encrypted ones. The integration assembles chunks by `(model_id, model_version, class_id, offset)`. A chunk that disagrees with bytes already accepted for that offset is dropped, and that label is marked incomplete until a consistent set arrives. `total_len` above 32, an empty label, truncated UTF-8, and control characters other than space are rejected.

### Worked cleartext examples

Company id `0x0059` (Nordic Semiconductor, `59 00` little-endian on air; see D1). Displayed address `AA:BB:CC:DD:EE:FF`.

Detection, model `7` version `3`, class `1`, confidence `92`, sequence `300`, age `0`, battery `80`, firmware build `260`:

```
02 01 06
12 FF 59 00
DE 22 01 07 00 03 01 5C 2C 01 00 00 50 04 01
08 09 44 45 2D 45 45 46 46
```

The last element is the complete local name `DE-EEFF` (the last two address bytes, hex). It fits only in the cleartext packet, which uses 22 bytes before the name and has 9 left. Encrypted packets are 30 bytes with flags and omit the name. Home Assistant falls back to `Detect Edge EEFF` when no name has been heard. The name is cosmetic; the unique id is the full address.

As a single buffer the cleartext example is 31 bytes:

```
02010612FF5900DE2201070003015C2C010000500401080944452D45454646
```

Label chunk for class `1`, text `impact`:

```
DE 22 03 07 00 03 01 00 06 69 6D 70 61 63 74
```

### Encryption

Optional, selected per device from the Detect Edge app. Same framing as BTHome v2, upgraded to AES-256-CCM: 32-byte key (zero extra bytes on the wire), 4-byte message integrity code (MIC).

When info bit 0 is set, the payload is:

| Offset | Size | Field | In the clear? |
| --- | --- | --- | --- |
| 0 | 1 | magic `0xDE` | yes |
| 1 | 1 | info (`0x23`) | yes |
| 2 | 4 | counter, uint32, increments on every transmitted advertisement | yes |
| 6 | 13 | ciphertext of the 13-byte body (type through fw_build) | no |
| 19 | 4 | MIC | yes |

That is 23 bytes, inside the 24-byte budget. Label plaintext is `type` through the chunk (7 bytes plus the chunk). The encrypted plaintext budget is 14 bytes (`24 - 2 header - 4 counter - 4 MIC`), so an encrypted label chunk is at most 7 bytes. Detection and heartbeat bodies are 13 bytes and fit.

Nonce, 13 bytes, matching the BTHome layout with our wrapper id in place of their UUID:

```
address (6, on-air byte order) || company_id (2, on-air) || info (1) || counter (4, little-endian)
```

On-air address order is the reverse of the displayed string. Displayed `AA:BB:CC:DD:EE:FF` goes into the nonce as `FF EE DD CC BB AA`. Getting this backwards is the usual interop bug; the vector below is the check.

No additional authenticated data. The device address, company id, info byte, and counter are bound into the nonce, so changing any of them makes decryption fail.

The app generates a non-zero 32-byte key, writes it to the device over the phone's existing connection, and shows it as 64 hex characters. Home Assistant only accepts the paste. The key lives in the config entry and is never logged.

Replay protection, which the integration must actually implement (BTHome's own docs note that many receivers do not):

- The firmware persists a counter high-water mark in flash and never reuses a value. It does not write flash on every packet: it stores `last + 256` and starts there after reboot. A uint32 does not wrap in the life of the device at these rates.
- Home Assistant persists the highest accepted counter and rejects `counter <= last`.
- Once a bind key is stored, cleartext packets from that address are ignored. Accepting them would let anyone forge events with a cloned address, which is the hole BTHome leaves open.
- A failed MIC does not update entities. The options flow can replace the key or reset the stored counter after a re-flash that wiped the high-water mark.

Worked encrypted packet, same detection as above, counter `1`, key `000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f`, company id `0x0059`:

```
nonce      FF EE DD CC BB AA 59 00 23 01 00 00 00
body       01 07 00 03 01 5C 2C 01 00 00 50 04 01
ciphertext CA 56 0B E5 E5 A3 1F 2A 86 D3 FC 18 C9
mic        82 F3 22 19
```

Full advertisement (30 bytes, no local name):

```
0201061AFF5900DE2301000000CA560BE5E5A31F2A86D3FC18C982F32219
```

This key is a test fixture, not a device secret.

### Dedupe and freshness

Persisted per device:

- The set of recently fired `(sequence, class_id)` pairs, capped at 64.
- The highest AES-CCM counter, if encryption is on.
- The detection count.

Fire the event entity when all of the following hold:

- Packet type is detection or heartbeat, and `class_id` is not `0xFF`.
- `(sequence, class_id)` is not in the recent set.
- `age_s` is 90 or less.
- Confidence is absent or at least the options-flow minimum (default 0).

Then add the pair to the set and increment the detection count. A late second proxy, a HA-side duplicate callback, and a heartbeat of an event we already fired all fail the set check. A heartbeat of an event we never saw, still within 90 seconds, fires once. That covers the first 60-second heartbeat even if the burst was missed and the age has ticked a little past 60. The heartbeat after that (age around 120 seconds) does not fire. An older packet still updates battery, RSSI, and firmware. After a Home Assistant restart the persisted set prevents the next heartbeat from replaying the last event.

The 90-second freshness window is an integration constant. It is longer than one heartbeat period and much shorter than a packet left over from a previous day.

## Class labels and model updates

Class ids are integers with no meaning by themselves. The string people see comes from a label table. v1 gets that table from the device, not from the Detect Edge cloud.

`model-blob-v1` (`/lfs/model.bin`) already stores up to 16 UTF-8 class label strings of up to 32 bytes each (`MODEL_INFER_MAX_LABELS = 16`, `MODEL_INFER_MAX_LABEL_LEN = 32`), so firmware already has the label table on flash after a normal deploy without a separate string file. The additional metadata written at deploy time (as a small sidecar file in LittleFS or a future blob revision) is `model_id`, `model_version`, per-class roles (`background` / `event` / `state`), and optionally the bind key. The device broadcasts the label strings as type `0x03` packets. Home Assistant stores the assembled table locally, keyed by `(model_id, model_version, class_id)`, so a restart does not wait for another rotation.

Resolution order for the name shown in Home Assistant:

1. A user override from the options flow, if one exists for that triple.
2. The label assembled from advertisements.
3. `class_<id>` until a label arrives.

The event type is a slug of that name: ASCII lowercase, every other character run collapsed to `_`, trimmed, at most 32 characters. `Glass break` becomes `glass_break`. Two classes that slug to the same string get `_<class_id>` appended to the second. An empty slug stays `class_<id>`.

`model_id` and `model_version` are not yet present in `detect-edge-api` or `model-blob-v1` (which currently identify models by UUID and `payload_crc32`). Adding them at export in `detect-edge-api` (see D5) keeps automations stable across retrains: a class keeps its id for the life of that model when the user renames it; deleting a class retires the id; a different model gets a new `model_id`; every deploy bumps `model_version`.

When the live `(model_id, model_version)` changes, Home Assistant keeps the old table under the old key, switches the live map, and opens a repair: the model on this device changed, and automations that name an event type should be rechecked. Old event types stop being advertised on the entity. History is left as it was.

Cloud fetch of the same table is a phase-2 enrichment for labels the rotation has not delivered yet. It does not override a broadcast label or a user override, and a cloud failure does not make the device unavailable.

## Home Assistant integration

IoT class `local_push`. One config entry per device. Unique id is the Bluetooth address. No YAML schema. Entity naming follows the current Home Assistant policy: the device has the product name, the entity name is the object (`Detection`, `Battery`), `has_entity_name` behavior.

Minimum Home Assistant version: 2025.1.0.

### Config flow

| Step | Behavior |
| --- | --- |
| `bluetooth` | Matcher hit. Abort if this address is already configured. Parse far enough to know the version is 1. Encryption bit set and no key yet: go to `bindkey`. Otherwise go to `confirm`. |
| `user` | Manual "Add integration" path. Lists discovered addresses that are not yet configured. Abort with "no devices found" when the list is empty. |
| `bindkey` | One field (masked password input), 64 non-zero hex characters, case-insensitive. Decrypt the latest advertisement. On a bad MIC, show `decryption_failed` and stay on the step. Store the key in `ConfigEntry.data`. |
| `confirm` | Show the advertised name (or the fallback), address, firmware build, and model id. Create the entry. |

The bind-key field has a `data_description` telling the user where to copy it in the Detect Edge app. The flow does not ask for a name or a poll interval.

Options flow, stored in `ConfigEntry.options`, not in `data`:

- Minimum confidence, 0–100, default 0. Applies only to firing events. Battery and heartbeat still update.
- Label overrides, a mapping of `model_id:model_version:class_id` to a display string.
- Replace bind key.
- Reset the stored AES-CCM counter.

### Device registry

| Field | Source |
| --- | --- |
| Identifiers | `(detect_edge, address)` |
| Connections | `(bluetooth, address)` |
| Manufacturer | `Detect Labs` |
| Model | `Thingy:53` in v1. A future hardware id can replace this without a payload change if it arrives as a new packet type. |
| Name | Advertised local name, else `Detect Edge` plus the last two address bytes |
| Software version | `fw_build` as a decimal string, once it is non-zero |
| Via device | The Bluetooth adapter Home Assistant attributes the advertisement to |

The address is a stable identity address. Firmware must not use resolvable private addresses; those rotate and would show up as a new device every privacy cycle. Zephyr `CONFIG_BT_PRIVACY` stays off. The address is a public or static-random identity stored in the device and reused for the life of the unit.

### Entities

| Entity | Platform | State | Notes |
| --- | --- | --- | --- |
| Detection | `event` | Timestamp of the last fired event | One entity. `event_type` is the class slug. Extra attributes: `class_id`, `confidence`, `label`, `model_id`, `model_version`, `sequence`, `age_seconds`. `event_types` grows as labels arrive. |
| Last detection | `sensor` | Slug, or `unknown` before the first fresh event | Same attributes as the event. This is the one dashboards can show. |
| Detection count | `sensor` | Integer, `total_increasing` | Counts fired events. Restored across restarts. Counts what Home Assistant actually heard, not inferences a proxy missed and never retransmitted. |
| Battery | `sensor` | Percent | `device_class: battery`. |
| RSSI | `sensor` | dBm | `device_class: signal_strength`, diagnostic. From the advertisement, not the payload. |
| Firmware | `sensor` | Build number | Diagnostic. Mirrors device software version so automations can watch it. |
| Model version | `sensor` | Integer | Diagnostic. Attributes include `model_id`. |

Unique ids are `{address}_detection`, `{address}_last_detection`, `{address}_detection_count`, `{address}_battery`, `{address}_rssi`, `{address}_firmware`, `{address}_model_version`.

Icons: `mdi:radar` for the event and last detection, `mdi:counter` for the count, `mdi:chip` for firmware. Battery and RSSI use their device classes.

There is no separate "online" binary sensor. The device is available when a packet has been seen in the last 15 minutes, and unavailable after that. The trigger bit is why the timeout is 15 minutes rather than a couple of missed 60-second heartbeats.

### Diagnostics

`diagnostics.py` returns the config entry with the bind key replaced by `"**REDACTED**"`, plus last-seen time, RSSI, source adapter, last parsed packet (cleartext fields only), label table, label overrides, recent sequences, highest CCM counter, encryption on or off, firmware build, model id and version, detection count, and a count of parse and MIC failures. Raw ciphertext is omitted. Logger name `custom_components.detect_edge`.

### Example automation

After the device is named Workshop in the UI, the entity ids follow Home Assistant's default slug. From the device page this is a device trigger on the Detection event with event type `impact`. In YAML:

```yaml
alias: Notify on impact
description: Detect Edge on the workshop Thingy:53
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

`class_3` works in that condition before a label has arrived. After the label arrives, new events use the slug. Automations that must survive a model deploy should be rechecked when the repair appears; the class id attribute is the stable handle inside one `(model_id, model_version)`.

## Phase 2

Each item ships on its own. None of them change the v1 passive path.

### Connectable GATT configuration

A button on the Thingy:53 (it has one user button) starts a 60-second connectable advertising window. The integration may then connect and write:

- Confidence threshold (uint8, the value the firmware already applies before a detection burst).
- Armed / disarmed. Disarmed devices still heartbeat, and they do not emit type `0x01`.

Writes require an encrypted link (LE Secure Connections) with a bond created in that window. An unauthenticated write is not offered. Home Assistant exposes these as a number and a switch.

Limits to document in the integration README: a GATT connection needs a connectable adapter. Many ESPHome proxies cannot hold that connection, and while one is open the proxy scans poorly. Reading detections never depends on this window. v1 "disarm" is simply not automating the event, or turning the device off.

The same connection can read the full label table in one shot, which retires the slow rotation for devices that have a connectable radio nearby. Broadcast labels stay, for proxies that cannot connect.

### Firmware and model update entities

The phone remains the updater. It already deploys models and firmware over BLE. An `update` entity in Home Assistant, once an account is linked, shows the installed build (from `fw_build`) and the latest build (from the cloud) and links the user to the app. The entity does not implement MCUmgr / nRF5340 DFU. Doing that inside Home Assistant, through a proxy, is a poor fit for a dual-core Zephyr device.

### Detect Edge account linking

Optional config-flow step, OAuth or a pasted token, stored like any other HA credential. Used to fill in a friendly device name and any label the broadcast has not delivered. Local advertisements remain the source of events. Token expiry or a cloud outage leaves existing entities available.

## Firmware requirements

The Thingy:53 firmware can implement this without waiting on the integration. A packet that matches the vectors below is done. Note that current `detect-firmware-thingy53` (`0.0.23`) only runs inference while BLE-connected and streaming, so firmware work spans both **autonomous disconnected inference** (with ADXL362 motion wake-up) and the **Home Assistant advertisement encoder**.

Identity and radio:

- Stable public or static-random identity addresses (`CONFIG_BT_ID_MAX=2`). Privacy / RPA off.
- Two concurrent legacy advertising sets (`CONFIG_BT_EXT_ADV_MAX_ADV_SET=2`) on **distinct deterministic static identity addresses**: keep ID 0 / set 0 as the connectable `ADV_IND` set (`Thingy53`, `0x0059` `0xD0` manufacturer data) for the Detect Edge mobile app, and run ID 1 / set 1 as the non-connectable `ADV_NONCONN_IND` set (`DE-XXXX`, `0x0059` `0xDE`, LE 1M, channels 37/38/39, TX power 0 dBm on the SoC path, FEM off) using a deterministic static-random address derived from ID 0 (LSB bit 0 flipped). Separate identity addresses prevent BlueZ from overwriting `0x0059` manufacturer data between the two sets and prevent Home Assistant's built-in `switchbot` `0x0059` matcher from caching a stale match-history entry on the phone-app advertisement.
- Flags element always present.
- Company id (`0x0059` for initial Thingy:53 HACS releases; see D1) and `0xDE` magic as specified.
- Local name `DE-` plus the last two address bytes on the Home Assistant set, only when the cleartext packet has room.

On an autonomous inference whose confidence is at least the configured threshold (app default 50):

- Suppress `background` classes (never increment `sequence` or transmit type `0x01`).
- For `event` classes (subject to cooldown) and `state` classes (on debounced state transition):
  - Increment `sequence` by 1.
  - Advertise type `0x01` for 3 seconds at 100–110 ms, with that sequence, updating `age_s` if a packet happens to go out in a later second.
  - If encryption is on, increment the CCM counter on every single packet and persist the high-water mark in steps of 256.

Every 60 seconds, and once shortly after boot:

- Advertise type `0x02` three times. Before the first detection, use the "no detection" sentinels (`class_id` `0xFF`, sequence `0`, confidence `0xFF`).
- Include the current battery percent from the Thingy:53 battery ADC (`src/battery/battery.cpp`), or `0xFF` if the reading is unavailable.
- Include the firmware build.

On boot and after a model deploy, for 15 minutes:

- Interleave type `0x03` chunks covering every class from `/lfs/model.bin` (already capped at 16 classes × 32 UTF-8 bytes in `model-blob-v1`), and send one immediate full pass.

Encryption, when the app has armed it:

- AES-CCM as specified, including nonce address byte order.
- Refuse to transmit cleartext until the app turns encryption off.
- Never reuse a counter.

The app and API side of the same contract: `detect-edge-api` assigns `model_id` and `model_version` at export (already exporting `label_roles`), and at deploy the mobile app writes the HA metadata (`model_id`, `model_version`, class roles) and optionally the bind key alongside `/lfs/model.bin`, displaying the bind key when encryption is enabled.

`fw_build` is a uint16 that only goes up. Since `detect-firmware-thingy53` already versions firmware with semver git tags (e.g. `0.0.23`), derive `fw_build` deterministically at build time as `major * 10000 + minor * 100 + patch` (e.g. `0.0.23` → `23`, `1.2.3` → `10203`; fits in `uint16` up to `6.55.35`) rather than maintaining a separate manual build counter. The display string in Home Assistant is that number (a full semver string can wait for a GATT characteristic in phase 2).

## Testing

Parser tests have no Home Assistant imports and run under plain pytest. The parser entry point is a pure function: payload bytes, address bytes, and an optional bind key in, a typed packet or a typed error out.

Golden vectors live in `tests/fixtures/advertisements.json` in this repo. The firmware repo vendors that file. This repo is the source of truth for the wire format. The inline examples in this spec (cleartext detection, `impact` label, encrypted detection with the published nonce, ciphertext, and MIC) are the first three fixtures and must keep matching.

Parser cases:

- The three golden vectors, including decrypt-and-compare of the encrypted one.
- Trailing bytes on a known version are ignored.
- Unknown version, truncated packet, and bad UTF-8 are errors.
- Unknown packet type is a soft ignore.
- `battery_pct` and `confidence` sentinels.
- Sequence dedupe: burst copies and a second proxy do not fire twice; a heartbeat with a new sequence and age within 90 seconds does fire; age over 90 does not; the pre-detection sentinel does not.
- Label reassembly, overlapping disagreement, and the 32-byte cap.
- Encryption: bad MIC, reused counter, counter moving backwards, cleartext ignored once a key is set, wrong company id in the nonce, displayed-MAC byte order versus on-air order.

Integration tests use `pytest-homeassistant-custom-component`:

- Discovery creates a flow; a second discovery of the same address aborts.
- Passive (`connectable: false`) service info is accepted.
- Bind-key step: good key creates one entry, bad key does not, duplicate address does not create a second entry.
- Entities fire, restore the detection count, and mark the device unavailable after the timeout.
- Model id or version change records a repair and swaps the label map.
- Diagnostics output contains no bind key and no ciphertext.

Lint and types, run in CI: `ruff` and `mypy` on `custom_components/detect_edge`. Config-flow lines follow the core coverage expectation (fully covered) so a later core PR does not start from zero.

Manual checklist before the HACS repo goes public, on one Thingy:53 and one ESPHome proxy, with the host dongle disabled for the proxy case:

- Discovery prompt appears, confirm creates the device, an impact fires the event once.
- The same physical event is not duplicated when both the dongle and the proxy are on.
- A wrong bind key is rejected. A right key decrypts.
- Restart Home Assistant. The following heartbeat does not re-fire. A new detection does.
- Deploying a new model version raises the repair and new labels show up as event types.
- Battery percent matches the payload.

## Repo layout

HACS custom integration, component not at the repo root:

```
hacs.json
README.md
SPEC.md
custom_components/detect_edge/
  __init__.py
  manifest.json
  config_flow.py
  const.py
  parser.py            # no Home Assistant imports
  event.py
  sensor.py
  diagnostics.py
  repairs.py
  strings.json
  icons.json
  quality_scale.yaml   # checklist for a later core submission
tests/
  fixtures/advertisements.json
  test_parser.py
  test_config_flow.py
  test_event.py
  test_sensor.py
```

`hacs.json`:

```json
{
  "name": "Detect Edge",
  "content_in_root": false,
  "homeassistant": "2025.1.0",
  "render_readme": true
}
```

`manifest.json` shape:

```json
{
  "domain": "detect_edge",
  "name": "Detect Edge",
  "codeowners": ["@detectlabs"],
  "config_flow": true,
  "dependencies": ["bluetooth_adapters"],
  "documentation": "https://github.com/detectlabs/ha-detect-edge",
  "iot_class": "local_push",
  "integration_type": "device",
  "bluetooth": [
    {
      "manufacturer_id": 89,
      "manufacturer_data_start": [222, 34],
      "connectable": false
    },
    {
      "manufacturer_id": 89,
      "manufacturer_data_start": [222, 35],
      "connectable": false
    }
  ],
  "loggers": ["custom_components.detect_edge"]
}
```

`89` (`0x0059`, Nordic Semiconductor) is used for initial Thingy:53 HACS releases; when Detect Labs obtains its own Bluetooth SIG Company Identifier, add matching entries for the new id while keeping `89` for backwards compatibility with older Thingy:53 firmware. No `requirements` entry: the parser is in-tree, and `cryptography` (AES-CCM) ships with Home Assistant. A split-out `detect-edge-ble` package is the step to take when submitting to core, the way BTHome uses `bthome-ble`. It is not a v1 requirement.

`quality_scale` is omitted from the manifest until the rules actually pass. The design targets the Gold bar (config flow, unique id, discovery, translations, diagnostics, device registry, tests) without claiming the tier early.

English strings live in `strings.json`. Brand artwork (icon and logo) is needed for a polished HACS page and, later, the core brands repo. It is not needed to start M1.

## Milestones

Exit criteria only. No calendar attached.

| Milestone | Done when |
| --- | --- |
| M0 | This spec is accepted and the freeze decisions below are answered. |
| M1 | In-tree parser, the three golden vectors plus the rejection cases, pytest green, firmware repo vendoring the fixture file. |
| M2 | Unencrypted discovery, confirm flow, and the entity set on a dev Home Assistant instance. Sequence dedupe and the 15-minute availability timeout covered by tests. |
| M3 | Bind-key step, CCM vectors, replay rejection, cleartext dropped once a key is set. |
| M4 | Label assembly, options flow (threshold, overrides, key, counter reset), model-change repair, diagnostics redaction. |
| M5 | Public HACS repo: README (install, bind key, the automation, the life-safety limitation), English strings, CI, manual checklist signed off on a Thingy:53 and a proxy. |
| M6 | Phase 2, each feature its own change: GATT window, update entity that links to the app, account linking. |

M2 can start as soon as M1's cleartext vectors exist. Firmware work for the cleartext burst can start from this spec before M1 merges.

## Decisions for Kent

Implementations follow the recommendation in the meantime. **Freeze** items change the wire format or the production matcher. The rest can change in the app or the integration without a payload version bump.

| # | Decision | Recommendation | Blocks |
| --- | --- | --- | --- |
| D1 | Bluetooth Company Identifier | **Decided:** Use Nordic's `0x0059` (`89`) with 2-byte prefix `[0xDE, 0x22]` / `[0xDE, 0x23]` for initial Thingy:53 HACS releases. Apply for Detect Labs' own SIG Company ID later (before commercial hardware or HA core submission) and support both ids in `manifest.json` / parser during migration. | Unblocked for v1 / HACS. |
| D2 | Encryption at launch | Build it in v1 (M3). App default off, so the common setup stays one confirm step. Users who want it turn it on and paste the key. | Launch copy, not the format. The bit is already in the packet. |
| D3 | Classes per inference | Firmware sends the top class only. The packet can carry another class later as a second sequence-sharing advertisement. Heartbeats repeat only the primary class. | Product behavior. Not a layout freeze. |
| D4 | Label limits | 16 classes, 32 UTF-8 bytes each (already matches `model-blob-v1` caps). | App validation. Raise the cap only with a version bump. |
| D5 | Who assigns ids | Add `model_id` (uint16) and `model_version` (uint8) to `detect-edge-api` export metadata (not present today; API currently uses UUID + `payload_crc32`), and write them + `label_roles` with the model at deploy. Class ids are stable across renames inside one model; a new model gets a new `model_id`; every deploy bumps `model_version`. | API export schema, app, and firmware metadata storage. Does not change byte positions. |
| D6 | Where labels come from in v1 | From the device, broadcast out of `/lfs/model.bin` that the app already writes. No cloud dependency. Cloud fill-in is phase 2 and never overrides the device or a user rename. | Keeps v1 working offline. |
| D7 | Confidence threshold and class roles | Firmware suppresses `background` classes, fires `event` classes with cooldown, and fires `state` classes on debounced transitions, all gated on the configured threshold (app default 50). Home Assistant's option defaults to 0 and only gates the event, not battery. | App default and deploy metadata (`label_roles`). |
| D8 | One event entity or one per class | One event entity. `event_type` is the class slug. Per-class entities would orphan automations on every model deploy. | Automation UX. Say if the device-page picker needs one row per class instead. |
| D9 | Heartbeat and burst | 60 s heartbeat, 3 s burst at 100–110 ms, freshness window 90 s, availability timeout 15 min. | None. Not on the wire. Change it if a real proxy test shows missed events. |
| D10 | Product claim | Document the path as best-effort convenience automations. Missed bursts and forged cleartext packets are expected failure modes. | Marketing and docs. The technical limitation is in this spec either way. |
| D11 | License | Apache-2.0, so a core submission is possible later. | Repo license file, before the repo is public. |
| D12 | Artwork and code owner | Need an icon and a logo. Manifest code owner `@detectlabs` until a person is named. | Polished HACS listing, not M1. |
| D13 | Minimum Home Assistant | 2025.1.0. | `hacs.json` only. |
| D14 | Who owns the wire format | This repo. Firmware vendors `tests/fixtures/advertisements.json`. | Process. |
| D15 | Friendly name | Advertised `DE-XXXX` when it fits, otherwise `Detect Edge XXXX`. The user renames it in Home Assistant. The app's room name arrives with account linking or GATT, not in v1. | None for v1. |
| D16 | Arm / disarm in v1 | Out of v1. Phase 2 GATT, behind a button-opened connectable window and a bonded encrypted link. | None, unless launch needs a dashboard switch on day one. That would pull GATT into M5. |
| D17 | Phone-app BLE coexistence | Run two legacy advertising sets in v1 (existing slow connectable `ADV_IND` for the phone app + `ADV_NONCONN_IND` for Home Assistant) so deploying a model never locks the app out. Move to a button-triggered connectable window later only if battery profiling demands it. | Firmware advertising setup (does not change HA wire format). |
| D18 | `fw_build` encoding | Derive deterministically from firmware semver git tags (`major * 10000 + minor * 100 + patch`, e.g. `0.0.23` → `23`) so firmware does not maintain a second build counter. | Firmware CMake build config. |
