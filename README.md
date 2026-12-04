# Scorbit for Home Assistant

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg?style=for-the-badge)](https://github.com/hacs/integration)
[![GitHub Release](https://img.shields.io/github/release/nixon506e/ha-scorbit.svg?style=for-the-badge)](https://github.com/nixon506e/ha-scorbit/releases)

A Home Assistant custom integration that connects directly to the **Scorbit Real-Time Data Feed API** using Server-Sent Events (SSE)—giving you live pinball machine status, active ball and mode telemetry, player avatars and scores, persisted Top 5 high score leaderboards, and ball-by-ball session graphs without requiring external bridges or webhooks.

*Powered by Scorbit.*

---

## Features

- **Pure Python & Zero Sidecars:** Connects directly to `https://api.scorbit.io` and Scorbit's Centrifugo SSE stream using Home Assistant's native `aiohttp` session—no Docker sidecar or Node.js runtime required.
- **UI Config Flow & Machine Discovery:** Enter your `sb_live_` API key in the Home Assistant UI to automatically discover and select machines (or follow an entire venue scope).
- **Per-Machine Devices & Entities:**
  - **Status:** `playing` or `idle`.
  - **Current Ball:** Active ball number in play.
  - **Active Modes:** Live game modes such as `MB:Multiball`.
  - **Player 1–4 Score:** Live score in `pts` with player display name, initials, username, and avatar.
  - **High Scores & Session Graphs:** Records completed games locally, fires a `scorbit_new_high_score` event when a new #1 Grand Champion score is set, and captures ball-by-ball score and mode graphs.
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

### Options (**Settings → Devices & Services → Scorbit → Configure**)
* **Retain player names and initials past 30 days:** Off by default to comply with Scorbit's Developer Terms 30-day data retention policy.
* **Save ball-by-ball session graphs on Top 5 high scores:** On by default; stores a compact timeline of ball transitions and active modes on each Top 5 entry so you can inspect past high-score games on your dashboard.
* **Auto-clear last game graph after (minutes, 0 = never):** Clears the most recent game's in-memory session graph after the specified delay (Defaults to `0`, which keeps it available until the next game starts).

---

## Entities & Events

### Feed Service Device (`<Scope Name> Feed`)

| Entity | Category | Description |
| :--- | :--- | :--- |
| `switch.<scope>_feed` | Configuration | Connects or disconnects the live Scorbit SSE feed. |
| `sensor.<scope>_feed_status` | Diagnostic | Shows feed state (`live`, `connecting`, `reconnecting`, `error`, `stopped`). |

### Per-Machine Devices (`<Game Name> (<UUID>)`)

| Entity | Description |
| :--- | :--- |
| `sensor.<machine>_status` | `playing` or `idle` (includes `active_player`, `game_name`, `machine_uuid`, and `feed_status`). |
| `sensor.<machine>_current_ball` | Active ball number. |
| `sensor.<machine>_active_modes` | Comma-separated active modes on the ball in progress. |
| `sensor.<machine>_player_1` – `4` | Live score for each active player slot, dynamically named with the player's Scorbit display name and avatar. |
| `sensor.<machine>_high_score` | Persisted #1 Grand Champion score with `top_scores` (Top 5) and `session_history` attributes. |
| `button.<machine>_reset_high_scores` | Clears the locally persisted Top 5 high scores for that machine. |

### Events
* `scorbit_new_high_score`: Fired whenever a completed game beats the #1 score on a machine (`machine_uuid`, `game_name`, `score`, `previous_score`, `player_name`, `initials`, `is_nfc_verified`).
* `scorbit_feed_update`: Fired on every incoming feed publication.
* `scorbit_feed_machines`: Fired when machines are added to or removed from the feed scope.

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
