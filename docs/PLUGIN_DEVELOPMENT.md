# Atlas OS Plugin Development Guide (Manifest v2)

Atlas OS plugins run as **isolated worker processes** with explicit user consent, an immutable audit log (`data/plugin_audit.jsonl`), automatic AI tool registration, Kiosk full-screen QML apps, and policy-gated hardware/OS access through `atlas-helper`.

---

## 1. Plugin Directory Layout

Place your plugin in `plugins/<plugin-name>/`:

```text
plugins/
└── my-plugin/
    ├── atlas-plugin.yaml   # Manifest v2 (required)
    ├── main.py             # Worker entry point (default: main:Plugin)
    ├── icon.png            # Optional icon file (or Unicode glyph in manifest)
    └── ui/
        └── Main.qml        # Optional full-screen Kiosk UI app
```

Plugin names must match `^[a-z0-9][a-z0-9_-]{0,40}$`.

---

## 2. Manifest v2 Reference (`atlas-plugin.yaml`)

Manifest v1 manifests remain supported, while Manifest v2 (`manifest_version: 2`) adds `ai_tools`, `api_routes`, `ui`, and `services`.

```yaml
manifest_version: 2
name: room-climate
version: 1.0.0
description: Read I2C temperature/humidity sensor and control fan relay
author: Atlas Developer
license: MIT
entry_point: main:Plugin
atlas_version: ">=0.1.0"
dependencies: []

permissions:
  - i2c
  - gpio
  - ui.overlay

ui:
  name: Climate Control
  icon: "\u2600"            # Glyph or relative image path e.g. "assets/icon.png"
  qml_entry: ui/Main.qml    # Opened full-screen when tapped on Kiosk home grid
  fullscreen: true
  category: hardware

ai_tools:
  - name: read_room_climate
    description: Read current room temperature from the I2C sensor
    handler: read_room_climate
    permission_level: read_only
    trigger_phrases:
      - "room temperature"
      - "climate reading"
    parameters: []

  - name: set_fan_relay
    description: Turn the cooling fan GPIO relay on or off
    handler: set_fan_relay
    permission_level: confirmation   # Triggers on-screen confirmation popup
    parameters:
      - name: on
        type: boolean
        description: True to turn fan on, False for off
        required: true

api_routes:
  - method: GET
    path: /reading
    handler: get_reading
    description: Return latest sensor reading
    auth: user

  - method: POST
    path: /relay
    handler: set_fan_relay
    description: Switch fan relay state
    auth: admin

services:
  - name: climate-poller
    entry: main:Plugin
    auto_start: true
    restart_policy: on-failure
```

### Field Reference

| Section | Field | Description |
|---------|-------|-------------|
| Root | `manifest_version` | Set to `2` for AI tools, UI apps, routes, and services. |
| Root | `name`, `version` | Unique plugin slug (`a-z0-9_-`) and semantic version. |
| Root | `entry_point` | `module:Class` inside the plugin directory (default `main:Plugin`). |
| Root | `dependencies` | Strictly pinned packages only (`pkg==1.2.3`). |
| Root | `permissions` | Explicit list of required permissions (see Section 3). |
| `ui` | `name`, `icon`, `qml_entry`, `fullscreen` | Shown on Kiosk Home / Apps grid; relative `qml_entry` renders full-screen on tap. |
| `ai_tools` | `name`, `description`, `handler`, `permission_level`, `parameters`, `trigger_phrases` | Auto-registered into `ToolRegistry` when enabled. `permission_level` is `read_only`, `confirmation`, or `admin`. |
| `api_routes` | `method`, `path`, `handler`, `auth` | Dispatched at `/v1/plugins/<name>/routes/<path>` inside the plugin worker. `auth` is `user` or `admin`. |
| `services` | `name`, `entry`, `auto_start`, `restart_policy` | Background worker lifecycle metadata. |

---

## 3. Permissions, Consent, and Security Model

### Sandbox Isolation
- Plugins **never execute inside the main Atlas API/AI Python process**.
- Each active plugin runs as an isolated worker (`python -m atlas.plugins.worker`) over stdio JSON-RPC.
- On Linux / Raspberry Pi 5, workers run inside a hardened `systemd-run` scope:
  - `NoNewPrivileges=yes`, `CapabilityBoundingSet=` (empty capabilities)
  - `ProtectSystem=strict`, `ProtectHome=read-only`, `PrivateTmp=yes`
  - `ReadWritePaths` restricted to the plugin's own data directory
  - `RestrictAddressFamilies=AF_UNIX` (network sockets `AF_INET`/`AF_INET6` unlocked only when `network` is declared)
- Host environment API keys and auth secrets are stripped from worker environments.

### Kiosk Consent Prompt & Audit Log
- Before a plugin declaring permissions can launch, the Kiosk displays a **Permission Consent Prompt** showing each permission and its risk badge.
- Changing manifest permissions invalidates previous consent and prompts again.
- All consent prompts, grants/denials, worker starts/stops, tool calls, and helper actions are recorded in `data/plugin_audit.jsonl` (readable via `GET /v1/plugins/audit`).

### Available Permissions

| Permission | Risk | Purpose |
|-----------|------|---------|
| `filesystem.read` | `low` | Read permitted data files |
| `audio` | `low` | Access audio output streams |
| `ui.overlay` | `low` | Display full-screen Kiosk QML views |
| `ai.inference` | `low` | Query local AI models |
| `memory.read` | `low` | Read conversational memory |
| `filesystem.write` | `medium` | Write files in plugin data directory |
| `network` | `medium` | Outbound HTTP/TCP/UDP access |
| `bluetooth` | `medium` | Inspect/control Bluetooth devices |
| `memory.write` | `medium` | Write conversational memory |
| `mqtt` | `medium` | MQTT publish/subscribe |
| `gpio` | `high` | GPIO pin reads/writes via `atlas-helper` |
| `i2c` | `high` | I2C bus scan/read/write via `atlas-helper` |
| `spi` | `high` | SPI transfers via `atlas-helper` |
| `serial` | `high` | Serial UART/USB I/O via `atlas-helper` |
| `plugin.manage` | `high` | Manage other plugins (requires consent confirmation) |
| `services` | `high` | Inspect/control non-protected systemd services via `atlas-helper` |
| `packages` | `dangerous` | Apt package inspection/install/remove (requires confirmation) |
| `reboot` | `dangerous` | Reboot or power off device (requires confirmation) |
| `system.admin` | `dangerous` | Privileged administrative changes (requires confirmation) |
| `shell` | `dangerous` | **Disabled by default.** Blocked by `atlas-helper` unless `ATLAS_HELPER_ALLOW_SHELL=1`, dangerous consent granted, AND explicit per-action confirmation provided. |

---

## 4. Machine-Level Control via `atlas-helper`

Privileged hardware and OS operations are executed exclusively by the small root daemon **`atlas-helper`** (`systemd/atlas-helper.service`), listening on `/run/atlas/helper.sock` (or local TCP socket during PC dev).

### Allowed Actions

| Action | Required Permission | Parameters |
|--------|---------------------|------------|
| `gpio.read` | `gpio` | `{"pin": 17, "chip": "gpiochip0"}` |
| `gpio.write` | `gpio.write` (`gpio`) | `{"pin": 17, "value": 1, "chip": "gpiochip0"}` |
| `i2c.scan` | `i2c` | `{"bus": 1}` |
| `i2c.read` | `i2c` | `{"bus": 1, "address": 0x76, "register": 0xD0}` |
| `i2c.write` | `i2c` | `{"bus": 1, "address": 0x76, "register": 0xF4, "value": 0x27}` |
| `spi.transfer` | `spi` | `{"bus": 0, "device": 0, "tx": [1, 128, 0]}` |
| `serial.list` | `serial` | `{}` |
| `serial.transfer` | `serial` | `{"port": "/dev/ttyUSB0", "baudrate": 9600, "data": "AT\r\n"}` |
| `service.status` | `services` | `{"unit": "mosquitto.service"}` |
| `service.control` | `services` + confirmation | `{"unit": "mosquitto.service", "verb": "restart"}` |
| `package.list` | `packages` | `{}` |
| `package.install` / `remove` | `packages` + confirmation | `{"packages": ["i2c-tools"]}` |
| `system.reboot` / `poweroff` | `reboot` + confirmation | `{}` |
| `shell.exec` | `shell` + confirmation + `allow_shell=1` | `{"command": "..."}` (blocked by default) |

Protected core services (`ssh`, `dbus`, `polkit`, `atlas-helper`, `atlas-firstboot`, `systemd-journald`) can never be stopped or altered by plugins.

Calling `atlas-helper` from your plugin worker (`PluginWorkerContext`):

```python
result = await self.ctx.helper_call("gpio.write", {"pin": 17, "value": 1})
if not result.get("ok"):
    raise RuntimeError(result.get("error"))
```

---

## 5. AI Tools & On-Screen Confirmation

Every enabled plugin's `ai_tools` are automatically registered into `ToolRegistry` at startup and whenever plugins change.

- **`permission_level: read_only`** — Runs immediately when invoked by local AI.
- **`permission_level: confirmation` or `admin`** — Blocked at `ToolRegistry.execute()` until a user taps **Confirm Action** on the Kiosk on-screen dialog (or approves via `POST /v1/confirmations/{id}/approve`).
- Approvals are single-use and bound by SHA-256 digest to `(tool_name, arguments)`.

---

## 6. Kiosk QML App Authoring

When the user taps your plugin icon on the Kiosk Home/Apps grid, `Main.qml` loads `ui.qml_entry` full-screen (`AtlasUI 1.0` `Theme` is available):

```qml
import QtQuick
import AtlasUI 1.0

Rectangle {
    anchors.fill: parent
    color: Theme.bgPrimary

    Column {
        anchors.centerIn: parent
        spacing: 16

        Text {
            text: "My Atlas App"
            color: Theme.accentCyan
            font.pixelSize: 28
            font.bold: true
            anchors.horizontalCenter: parent.horizontalCenter
        }

        Text {
            text: "Running sandboxed in Atlas OS"
            color: Theme.textPrimary
            font.pixelSize: 16
            anchors.horizontalCenter: parent.horizontalCenter
        }
    }
}
```

Atlas OS automatically renders the top-right **✕ Home** pill so the user can exit any full-screen plugin app cleanly back to the launcher.

---

## 7. Complete Starter Template

### `plugins/hello-gpio/atlas-plugin.yaml`
```yaml
manifest_version: 2
name: hello-gpio
version: 0.1.0
description: Sample plugin blinking GPIO 17 with AI confirmation
author: You
entry_point: main:Plugin
permissions:
  - gpio
  - ui.overlay
ui:
  name: GPIO Blinker
  icon: "\u26A1"
  qml_entry: ui/Main.qml
ai_tools:
  - name: blink_status_led
    description: Set GPIO pin 17 high or low
    handler: set_led
    permission_level: confirmation
    parameters:
      - name: on
        type: boolean
        description: True to turn LED on
        required: true
```

### `plugins/hello-gpio/main.py`
```python
from __future__ import annotations

from typing import Any


class Plugin:
    def __init__(self) -> None:
        self.ctx: Any = None
        self.led_on = False

    async def initialize(self, context: Any = None) -> None:
        self.ctx = context

    async def set_led(self, on: bool = True) -> dict[str, Any]:
        val = 1 if on else 0
        resp = await self.ctx.helper_call("gpio.write", {"pin": 17, "value": val})
        if not resp.get("ok"):
            return {"ok": False, "error": resp.get("error")}
        self.led_on = bool(on)
        return {"ok": True, "pin": 17, "value": val}

    async def shutdown(self) -> None:
        return None
```
