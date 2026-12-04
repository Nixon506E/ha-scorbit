# Scorbit for Home Assistant

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg?style=for-the-badge)](https://github.com/hacs/integration)
[![GitHub Release](https://img.shields.io/github/release/nixon506e/ha-scorbit.svg?style=for-the-badge)](https://github.com/nixon506e/ha-scorbit/releases)

A standalone, zero-container Home Assistant custom integration that connects directly to the **Scorbit Real-Time Data Feed** (`@scorbit/feed` SSE transport) for instant pinball game state, live scores, active modes, high-score tracking, and automation events.

*Powered by Scorbit.*

---

## Features

- **Pure Python & Zero Sidecars:** Connects directly to `https://api.scorbit.io` and Scorbit's Centrifugo SSE stream using Home Assistant's native `aiohttp` session—no Docker sidecar or Node.js runtime required.
- **UI Config Flow & Machine Discovery:** Enter your `sb_live_` API key in the Home Assistant UI to automatically discover and select machines (or follow an entire venue scope).
- **Per-Machine Devices & Entities:**
  - **Status:** `playing` or `idle` (stays online through brief reconnects; marks `Unavailable` if the feed stops or enters an error state).
  - **Current Ball:** Active ball number in play (`Unavailable` when idle).
  - **Active Modes:** Live game modes such as `MB:Multiball` (`Unavailable` when idle).
  - **Player 1–4 Score:** Live score in `pts` with player display name, initials, username, and Scorbit avatar (`entity_picture`). Automatically updates the sensor's display name to the registered player's name and marks inactive player slots `Unavailable`.
  - **High Score & Reset Button:** Tracks the top 5 completed scores locally per machine until you press **Reset High Scores**. Defaults to a 30-day rolling expiration on player names (configurable in **Configure**).
  - **Feed Connection Switch:** Connect or disconnect the live feed on demand (ideal for smart-plug power automations).
- **Real-Time Home Assistant Events:** Fires `scorbit_update`, `scorbit_machines`, and `scorbit_new_high_score` immediately on the Home Assistant event bus.
- **Automatic Outage Recovery:** Enters an `error` state after consecutive connection failures and probes every 5 minutes to reconnect automatically when internet access returns.

---

## Prerequisites

1. A **Scorbit account** with Data Feed capability enabled (contact Scorbit to enable feeds for venues/machines you own or operate).
2. Accept the [Scorbit Developer Terms](https://scorbit.io/developer-terms-of-use/) in the [Scorbit Console](https://console.scorbit.io) under **Account settings → Developer**.
3. Generate an API key (`sb_live_...`) scoped to your venue or specific machines.

---

## Installation

### Option 1: HACS (Recommended)
1. Open **HACS** in Home Assistant.
2. Click the three-dot menu (**⋮**) in the top right → **Custom repositories**.
3. Add `https://github.com/Nixon506E/ha-scorbit` and select **Integration** as the category.
4. Search for **Scorbit** and click **Download**.
5. **Restart Home Assistant**.

### Option 2: Manual Installation
1. Download the latest release from the [Releases](https://github.com/Nixon506E/ha-scorbit/releases) page.
2. Copy the `custom_components/scorbit` folder into your Home Assistant `/config/custom_components/` directory.
3. **Restart Home Assistant**.

---

## Configuration

1. Go to **Settings → Devices & Services → + Add Integration**.
2. Search for **Scorbit**.
3. Paste your `sb_live_...` API key and click **Submit**.
4. Select specific machines from the dropdown, or leave it blank to track your key's entire scope.

---

## Branding & Attribution Requirements

Per the [Scorbit Developer Terms](https://scorbit.io/developer-terms-of-use/), any screen, dashboard, or stream displaying Scorbit Feed Data must:
- Visibly display **"Scorbit"** or **"Powered by Scorbit"** alongside the official unmodified Scorbit logo.
- Not alter the logo or imply Scorbit sponsorship/endorsement.

Because Scorbit's logo assets are proprietary trademarks (`© 2026 Spinner Systems, Inc.`), they are not bundled in this repository. Download the official brand kit from **Scorbit Console → Account settings → Developer → Media and branding** and place the unmodified files in:
- `/config/custom_components/scorbit/brand/icon.png` (256×256) and `logo.png` (for the Devices & Services UI)

---

## Example Automations

### Celebrate a New #1 High Score
```yaml
automation:
  - alias: "Pinball Grand Champion Announcement"
    trigger:
      - platform: event
        event_type: scorbit_new_high_score
    action:
      - service: notify.notify
        data:
          title: "New Grand Champion on {{ trigger.event.data.game_name }}!"
          message: >
            {{ trigger.event.data.player_name }} scored
            {{ '{:,}'.format(trigger.event.data.score) }} pts!
```

### Flash Lights on Multiball
```yaml
automation:
  - alias: "Multiball Light Show"
    trigger:
      - platform: state
        entity_id: sensor.monster_bash_active_modes
    condition:
      - condition: template
        value_template: "{{ 'Multiball' in trigger.to_state.state }}"
    action:
      - service: light.turn_on
        target:
          entity_id: light.game_room
        data:
          effect: "strobe"
```

### Connect Feed When Arcade Smart Plug Turns On
```yaml
automation:
  - alias: "Toggle Scorbit Feed with Pinball Power"
    trigger:
      - platform: numeric_state
        entity_id: sensor.pinball_smart_plug_power
        above: 15
        id: "power_on"
      - platform: numeric_state
        entity_id: sensor.pinball_smart_plug_power
        below: 5
        for:
          minutes: 5
        id: "power_off"
    action:
      - choose:
          - conditions:
              - condition: trigger
                id: "power_on"
            sequence:
              - service: switch.turn_on
                target:
                  entity_id: switch.scorbit_feed_connection
          - conditions:
              - condition: trigger
                id: "power_off"
            sequence:
              - service: switch.turn_off
                target:
                  entity_id: switch.scorbit_feed_connection
```

---

## Disclaimer

This is an unofficial community integration and is not affiliated with, endorsed by, or supported by Spinner Systems, Inc. (Scorbit). SCORBIT® and the Scorbit logo are registered trademarks of Spinner Systems, Inc.
