# ha-sleeper — project guide for AI assistants and contributors

Home Assistant (HA) custom integration for Sleeper fantasy football (NFL), distributed
through HACS. Goal: **Bronze** on the HA integration quality scale, written as if it were a
core integration.

## Layout

- `custom_components/sleeper/` — the integration. Only this folder ships to users.
  - `api.py` — async Sleeper client. **No HA imports allowed here**; it will be extracted
    to a PyPI package (`aiosleeper`) later. All Sleeper-specific JSON handling lives here
    and is turned into frozen dataclasses. Everything else consumes those models only.
  - `coordinator.py` — `DataUpdateCoordinator`, `SleeperConfigEntry`, bus events.
  - `models.py` — `SleeperData`, `SleeperLeagueData` and what is derived from them. No I/O.
  - `config_flow.py`, `entity.py`, `sensor.py`, `const.py` — standard core layout.
  - `trigger.py` + `triggers.yaml` — integration-defined triggers (`Trigger` subclasses,
    HA 2025.10+ style); `logbook.py` describes the bus events they are built on.
  - `translations/en.json` is what HA loads at runtime; `strings.json` is kept identical.
  - `quality_scale.yaml` — per-rule status. Update it when a rule's status changes.
- `tests/` — pytest with `pytest-homeassistant-custom-component`. Coverage target: 100%
  of the integration.
- `config/` — dev HA config dir. Only `configuration.yaml` and the symlink are committed.
- `scripts/` — `setup`, `develop`, `test`, `lint` (`--fix`). Use these, not ad-hoc commands.

## Environment

- Python venv in `.venv` managed by `uv`. HA is **pinned to the production instance's
  version** in `requirements-dev.txt` together with the matching
  `pytest-homeassistant-custom-component`. Bump both and the
  constraints URL there together, on purpose.
- Dev HA: `scripts/develop` → http://localhost:8123. IDE debug configs exist for VS Code
  (`.vscode/launch.json`) and PyCharm (`.run/`). Both IDEs are first-class; keep IDE-specific
  files thin.
- Reference source: the installed HA package in `.venv/lib/python3.14/site-packages/homeassistant/`.
  Model code on core integrations with `integration_type: service`, `iot_class: cloud_polling`
  and `quality_scale: bronze`. `components/chess_com` is the structural reference this
  project's file layout was copied from (same shape: online service, username config flow,
  polling); it is only a pattern source, not related to the project.
- Docs: https://developers.home-assistant.io/ (fetch pages as needed).

## Rules

- Async only. Never block the event loop; the client uses HA's shared aiohttp session via
  `async_get_clientsession(hass)`. No I/O in constructors.
- Config flow: test the connection before creating the entry, set `unique_id` to the
  Sleeper `user_id`, abort on duplicates. Store runtime objects in `entry.runtime_data`.
- Entities: `_attr_has_entity_name = True`, unique IDs `f"{entry.unique_id}_{key}"`,
  `translation_key` + entries in `translations/en.json` and `icons.json`, no hard-coded
  names. Add new platforms to `PLATFORMS` in `__init__.py`.
- Errors: map client exceptions (`SleeperConnectionError`, `SleeperNotFoundError`) to
  `UpdateFailed` in the coordinator and to form errors in the config flow. Never let raw
  aiohttp exceptions escape `api.py`, nor decode errors: every public fetch method of the
  client gets `@_decodes_answer`, which turns a malformed answer into a
  `SleeperMalformedAnswerError` (a connection error). A malformed draft only costs its league
  the draft data (`_async_load_draft`). Any other error while loading a league leaves that
  league out of the data (`league_failures`, entities unavailable); it must not fail the
  update of the whole account.
- Null counts like a missing value in the API models (`_int`, `or`): Sleeper's fields are
  undocumented, and one odd league must not break the others.
- Bus events go through `_queue_event`, which fires them after the entities are written.
- Tests for every change: config flow paths, setup/unload, entity states via
  `hass.states`, client behaviour via `aioclient_mock`. Run `scripts/lint` and
  `scripts/test` before considering work done.
- Sleeper API etiquette: no auth, stay far below 1000 requests/min, the `/players/nfl`
  endpoint is >10 MB and may be fetched at most once per day.
- Version: bump `version` in `manifest.json` in the same commit as the release tag
  (`vX.Y.Z`); the release workflow checks they match.
- Do not touch the production HA instance from this repo. Prod testing happens only via a
  HACS install after a backup.

## Open design notes

- A league has a new ID every season. The coordinator keeps last season's league until it
  is renewed (off-season only) and moves its device and entity unique IDs to the renewed
  league (`previous_league_id`), reloading the entry when that happens at runtime. Do not
  key anything persistent on a league ID without handling this hand-over.

- A league whose device the user disabled is not followed (`disabled_leagues`): this is the
  way to opt out of a league, there is no league picker on purpose. Home Assistant reloads the
  entry when the device is enabled again.

- League formats: `SleeperLeague.is_chopped`, `is_playoff_league` and `is_head_to_head` decide
  which sensors exist. Leagues without opponents must not go through `opponent_matchup`; use
  `relevant_matchups` for everything that follows the week's games. A league only has
  matchups while `state.season_type` equals its own `season_type`.

- Playoff leagues (`season_type` `post`) are only found through GraphQL. Unconfirmed until the
  first ones are played (Wild Card kickoff 2027-01-16): that `state.week` counts 1-4 then
  and matches the league's matchup weeks, that Playoff Chopped sets `settings.eliminated` to
  the round like chopped leagues do, and whether Sleeper publishes projections.

- The account device has no entities. The NFL week/season/season type sensors were removed
  on 2026-09-15 (sport-wide, duplicated per account, available as attributes); `__init__.py`
  deletes their registry entries on setup. Sport-wide data, if phase 2 adds any (trending
  players etc.), belongs in a per-sport config entry, not on the account device.

- Unconfirmed, do not fix before checking against the real API: if Sleeper lists keepers in
  `draft/{id}/picks` before their turn, `next_pick_no` (highest pick + 1) and
  `_detect_new_picks` (picks above the last highest) go wrong until the draft has passed the
  last keeper. To check: look at the picks of a keeper league's running draft. The fix would
  be the first free pick number and a set of the pick numbers seen.

## Quality scale (Bronze) — where each rule is satisfied

| Rule | Where |
|---|---|
| config-flow, unique-config-entry, test-before-configure | `config_flow.py` |
| config-flow-test-coverage | `tests/test_config_flow.py` |
| test-before-setup, runtime-data | `__init__.py` (`async_config_entry_first_refresh`) |
| common-modules | `coordinator.py`, `entity.py` |
| entity-unique-id, has-entity-name | `entity.py`, `sensor.py` |
| appropriate-polling | `coordinator.py` (adaptive: `LIVE_UPDATE_INTERVAL` / idle intervals in `const.py`) |
| dependency-transparency | `manifest.json` has no requirements; client is in-package |
| brands | `custom_components/sleeper/brand/` (placeholder icons) |
| docs-* | `README.md` sections Installation, Configuration, Removal |
| docs-triggers | `README.md` section Triggers, `trigger.py`, `triggers.yaml` |
| action-setup, docs-actions, docs-conditions, entity-event-setup | exempt, see `quality_scale.yaml` |

Full checklist: https://developers.home-assistant.io/docs/core/integration-quality-scale/checklist
