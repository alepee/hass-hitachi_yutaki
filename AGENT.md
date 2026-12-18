# AGENT.md: agent & contributor guide

Canonical, tool-agnostic guidance for any AI coding agent (Claude Code, Codex, Cursor, Aider, …) or human contributor working in this repository. Tool-specific entrypoints (`CLAUDE.md`, editor configs) should defer to this file rather than duplicate it.

## Project Overview

Home Assistant custom integration for Hitachi air-to-water heat pumps (Yutaki and Yutampo models). Communicates via Modbus with ATW-MBS-02 and HC-A(16/64)MB gateways, over the shared connection of Home Assistant's `modbus` integration. Follows hexagonal architecture. The version source of truth is `manifest.json`. See [`docs/`](docs/) for detailed documentation.

## Development Commands

All commands are available as `make` targets. Run `make help` to list them.

```bash
make setup           # Full project setup (deps + pre-commit hooks)
make install         # Install/reinstall all dependencies
make check           # Run all code quality checks (lint + format)
make lint            # Run ruff linter with auto-fix
make typecheck       # Type-check the domain layer with ty (advisory, beta tool)
make test            # Run all tests
make test-domain     # Run domain layer tests only (pure Python, no HA)
make test-coverage   # Run tests with coverage report
make ha-run          # Start a local HA dev instance with debug config
make bump            # Bump version (patch by default)
make bump PART=minor # Bump minor version (e.g., 2.0.2 → 2.1.0)
make bump PART=major # Bump major version (e.g., 2.1.0 → 3.0.0)
```

Pre-commit hooks are installed by `make setup` and run ruff on every commit.

## Architecture

This integration follows **Hexagonal Architecture** (Ports and Adapters) with strict separation of concerns. See [docs/architecture.md](docs/architecture.md) for the full picture.

### Critical Architecture Rules

**Domain Layer** (`domain/`):
- **NEVER** import `homeassistant.*`
- **NEVER** import from `adapters.*` or `entities.*`
- **NEVER** use external libraries (stdlib only)
- **ALWAYS** use Protocols for dependencies
- Inject elapsed time and installation-local calendar time through the `Clock`
  port (or supply explicit timestamps). Never capture the system clock inside
  domain services. Duration calculations must tolerate invalid/backward inputs.
- Pure business logic that can be tested without HA mocks

**Adapters Layer** (`adapters/`):
- Implements domain ports/protocols
- Bridges domain with Home Assistant infrastructure
- Delegates business logic to domain services
- Handles HA-specific concerns (state retrieval, entity data)
- Recorder replay normalizes historical inputs and calls the same pure COP
  measurement rules as live updates; it does not maintain a second calculator.

**Entity Layer** (`entities/`):
- Organized by **business domain** (not by entity type)
- Each domain has builder functions that return entity lists
- Uses base classes from `entities/base/` for common HA entity patterns
- Platform files (`sensor.py`, etc.) call builders and register entities

## Key Domain Concepts

See [docs/reference/domain-services.md](docs/reference/domain-services.md) for detailed service documentation.

### Heat Pump Profiles
- Auto-detected from Modbus data; a profile declares capabilities (DHW, pool, circuits, compressors, water circuit, extended compressor sensors) and temperature ranges.
- Base class: `HitachiHeatPumpProfile` (`profiles/base.py`); models register in `profiles/__init__.py` (`PROFILES`).
- Capability flags gate entity creation (via `condition` callbacks), e.g. a DHW-only Yutampo R32 sets `supports_water_circuit=False` and `supports_extended_compressor_sensors=False`.
- `profile.max_circuits` is the hardware limit, including zero for DHW-only
  units. Do not replace it with the number of currently configured circuits.

### Gateway API Boundary
- Consumers use logical `base_keys`/`gateway_keys`, `supports_key`, `can_write`
  and `supported_unit_modes`; concrete register maps stay inside `api/`.
- A readable key is not necessarily writable. UI commands must use writable
  capabilities and propagate failed writes: entities send writes through
  `async_send_command` (`entities/base/command.py`), never test a write's
  `bool` themselves.
- Every `RegisterDefinition` declares a **codec** (`api/modbus/registers/codecs/`)
  that decodes reads and encodes writes: no register is read or written raw.
  Pick it from the documented type (`SIGNED` for 16-bit (*1), `SIGNED_BYTE`
  for a signed low byte (HC-A Te, #582), `TENTHS` for tenths,
  `HALF_DEGREE` for a room setpoint or room temperature, which the unit
  applies by half degrees (#540), an `EnumCodec` for a closed list of values,
  `UNSIGNED` otherwise). Codecs
  are generic; the documented values (states, modes, models) are declared by
  each gateway's register map. `0xFFFF`
  is -1 on a signed register (#533) and no value elsewhere. Writers pass the
  stored value (22.5, `"points"`), never a raw word.
- Values the hardware forgets on reboot are declared with
  `RegisterDefinition.keep` and written back by the provider (#511); the
  coordinator only persists the references and raises the repair issue.
- Gateway access is serialized: the transport runs one operation at a time
  (register operations, connect, reconnect and close share one lock), and the
  client has a single write path behind its own lock, which write-backs
  re-check `KeptValues.wanted()` inside so a newer command always wins. Do not
  write to the transport around `write_value`/`_write`.
- The link is Home Assistant's: every transport holds a unit on the shared
  connection of HA core's `modbus` integration (manifest dependency, minimum
  HA 2026.9), so all the entries on one gateway endpoint share one TCP
  connection with queued requests (#419). Setup takes a unit bound to the
  entry (`create_api_client(hass, data, entry)`, released at unload, HA closes
  the link behind the last holder); flows and one-off probes take a temporary
  one (`async_temporary_api_client`, providers' `async_temporary_transport`).
  An endpoint already held with other link settings raises
  `GatewayEndpointInUseError`: not ready at setup, `endpoint_in_use` in flows.
- On a multi-unit gateway, the unit check (`async_verify_unit`) is bound to the
  client's `connection_epoch`: any new link, even one reopened inside a read,
  voids the proof before readings are published (`UnitIdentityGuard`). The
  epoch advances on the library's connection-lost report, and for every
  transport of the integration on the endpoint (`LinkPeers`) when one of them
  sends a request on a dropped link, drops the link, or sees a request fail on
  a lost or desynchronized link (the library does not tell the other holders). A write that reconnects is
  retried only after `async_verify_unit` proves the unit on the new link;
  otherwise it fails.
- The transports of one endpoint send one request at a time behind the
  `LinkPeers` endpoint lock (always taken after the transport's own lock),
  acquired outside `REQUEST_TIMEOUT` (3 s; the shared connection's own default
  is 10 s), which bounds the request alone: a wait behind other entries never
  counts against it. `reconnect()` never drops a link the library already
  dropped and another holder reopened: it drops the shared link only when its
  own failed request left it up, no request on the endpoint was answered since
  (queued ones run first, and an in-flight one is never cut), no other entry
  got an answer within `ANSWER_WINDOW` (30 s; a silent unit behind a serial
  bridge is not a dead link) and no new link was counted.
- Providers own transport-specific validation, fallback identity and optional
  configuration URLs. Setup and config flows do not interpret Modbus states or
  exceptions.
- Only `api/modbus/transport.py` (`ModbusTransport`) talks to the Modbus
  library (`homeassistant.components.modbus` and `modbus-connection`). It
  translates every library and socket exception raised by a register operation
  into `GatewayCommunicationError` (`api/base.py`); a Modbus exception response
  is a value (`None`/`False`), and `connect` reports failure as `False`.
  Clients and providers catch that error alone, and `close()` never raises.
  Closing a transport is final: afterwards nothing reaches the library (whose
  requests reopen a dropped link), register operations raise and
  `connect`/`reconnect` return `False`; it never drops the shared link of the
  other holders. Never import the Modbus library elsewhere in the integration
  (the diagnostic scripts under `scripts/` are outside this rule and still use
  pymodbus).

### COP Calculation
- Coefficient of Performance monitoring using energy accumulation over time.
- Quality levels: `no_data`, `insufficient_data`, `preliminary`, `optimal` (`domain/services/cop.py`).

### Thermal Energy Tracking
- Separate tracking for heating and cooling (real-time power, daily energy, total energy).
- **Defrost filtering** and **post-cycle lock** prevent measurement noise.

### Refrigerant Anomaly Detection
- Continuous, local early-warning for a **slow refrigerant charge loss** (`domain/services/refrigerant.py`, `RefrigerantMonitor`). Advisory only; complements, does not replace, the mandatory F-Gas inspection.
- Tracks the joint drift of gas-line superheat (`Tg − Te`, THMg gas-pipe thermistor, a condensing-side lift ~40-60 K in heating, not a suction superheat) and outdoor expansion-valve opening (`EVO`) against a per-installation baseline learned over ~2 weeks; gas-line superheat is the season-robust primary signal, `EVO` is compared only at equivalent outdoor temperature.
- Surfaces `sensor.*_refrigerant_charge_status` (ENUM `learning`/`ok`/`watch`/`alert`), a `Reset Refrigerant Baseline` button, and a fixable repair issue on sustained alert. In season the issue clears on recovery; off-season a frozen alert does not self-clear (a slow loss does not repair itself), so it is annotated as stale (`last_valid_day`/`days_since_valid_data` attributes) and offers a "circuit was serviced" fix flow that resets the baseline. Baseline persists via a HA `Store`. **Opt-in and off by default** (`CONF_REFRIGERANT_DETECTION`), surfaced as one toggle of the "Preventive maintenance" section in the "Advanced features (beta)" panel, in the setup flow and the options flow, plus an onboarding repair issue (`enable_refrigerant_detection_{entry_id}`, `EnableRefrigerantDetectionRepairFlow`) for existing installs on capable profiles. The detector, its sensor, the reset button and the repair issue all require both the capability (`supports_extended_compressor_sensors`, so never the Yutampo R32) and the user's consent (`coordinator.refrigerant_detection_active`).
- See [docs/reference/refrigerant-monitoring.md](docs/reference/refrigerant-monitoring.md).

### Compressor Short-Cycling Detection
- Local, opt-in early warning for a compressor that starts and stops too often in **space heating** (`domain/services/cycling.py`, `CyclingMonitor`). Advisory only.
- **Second detection pattern of the domain**: an *absolute threshold per regime*, with **no learned baseline**, because short cycling is a stable state rather than a drift (a baseline would learn the fault). The refrigerant detector remains the reference for the *learned baseline, relative drift* pattern. Ask of any new detector: is this a drift, or a state?
- A day is valid at 4+ measured cycle periods and faulted when **both** `peak starts >= 6 per 60 min` **and** `median cycle period <= 15 min`; 3 consecutive faulted days raise a non-fixable repair issue that clears on its own, and the verdict **expires after 14 calendar days without a valid heating day** (`STALE_AFTER_DAYS`) so an alert does not freeze all summer, unlike the refrigerant one which must not self-clear. Thresholds calibrated by replaying the telemetry archive (the literature's 3 starts/h flags a third of the fleet).
- Measurement hygiene: 30 s debounce, data-hole guard (4x median poll interval, 90 s floor), defrost guard, heating-only regime, first observed state never counted as a start. Intra-day buffers are deliberately not persisted; daily aggregates and the streak live in a HA `Store`.
- **Per-installation diagnosis** (#512, `domain/services/cycling_diagnosis.py`): a heat balance on each thermo-off cycle (output from flow and water delta-T, absorbed heat `P x run / (run + rest)`, effective loop volume from the outlet swing) gives the repair issue the unit's own numbers instead of a generic list; generic text without a flow reading. Validated by replaying the archive through the real monitor (`backend/analysis/replay_cycling_diagnosis.py`).
- Surfaces `sensor.*_compressor_cycling`. **Opt-in, off by default** (`CONF_CYCLING_DETECTION`), no capability gate (every profile has a compressor).
- See [docs/reference/cycling-monitoring.md](docs/reference/cycling-monitoring.md).

### Preventive Maintenance Consent
- The beta detectors are grouped in a **"Preventive maintenance" section** of the "Advanced features (beta)" panel, with **one toggle per detector** (`_preventive_maintenance_schema` in `config_flow.py`). The panel is reached by every profile; a toggle is hidden where its capability is missing.
- A config-flow `section` nests its values under the section key, so `_flatten_preventive_maintenance` **flattens them on write**: options stay flat (`refrigerant_detection`, `cycling_detection`) and no options migration is needed. Keep it that way, presentation must not dictate storage.
- See [docs/reference/preventive-maintenance.md](docs/reference/preventive-maintenance.md).

### Anonymous Telemetry
- Binary consent (Off / On) stored in `entry.options["telemetry_level"]` (`CONF_TELEMETRY_LEVEL`, default `"off"`).
- **Package** (`telemetry/`): models (three payloads: `InstallationInfo`, `MetricsBatch`, `RegisterSnapshot`), collector (circular buffer), anonymizer (SHA-256 hash, temperature/geolocation rounding; `hash_instance_id` for the per-household `instance_hash` and `hash_device_id` for the per-unit `device_hash`, derived from `f"{instance_id}:{entry.unique_id}"`), HTTP client (gzip + retry), noop client.
- **Buffering**: the collector's buffer holds 30 minutes of points; `flush()` returns at most `MAX_FLUSH_POINTS` (80) of them, oldest first, and leaves the rest buffered so a backlog cannot grow past the endpoint's 256 KB payload limit (at the cap a batch is ~88 KB on the narrowest profile and ~187 KB on the widest, so the margin is 27% in the worst case). A failed send re-queues its points (`requeue`, dropping anything older than `MAX_POINT_AGE`); the clients return a `SendResult` rather than a bool so the coordinator drops, instead of retrying, a batch refused with HTTP 413.
- **Detector feedback**: running detectors write their verdict into `coordinator.data`, so it reaches every metrics point (the Worker keeps any primitive metric key); `test_detector_keys_sent_to_telemetry_are_frozen` pins that set. The daily installation info adds the consent per detector, refrigerant baseline resets per source (`RESET_SOURCE_BUTTON`/`RESET_SOURCE_SERVICED`, counted in their own `maintenance_events` Store because a reset wipes the detector's) and dismissed repair issues (`_maintenance_telemetry`). Never in the fleet ping.
- **Configuration and value sources**: the installation info carries one `<key>_configured` boolean per optional external entity (`EXTERNAL_ENTITY_KEYS`, never the entity_id), and each metrics point says which input produced its values (`electrical_power_source`: `measured`/`estimated`/`none` and `voltage_source`: `measured`/`default`/`none`, both resolved by the domain `resolve_electrical_power`; `water_*_temp_source`: `external`/`gateway`/`none`, `none` while the defrost guard discards the temperatures), including the fallback when a configured entity is unavailable.
- **Coordinator wiring**: collect on each poll, 5-min metrics flush, one-time installation info + register snapshot on first successful poll (a single background task of the config entry, `entry.async_create_background_task`, with exponential backoff; the periodic and catch-up flushes are entry background tasks too, owned by `TelemetryFlushSchedule` in `telemetry/flush_schedule.py`; HA cancels them only after `async_unload_entry` returns, so the unload calls `async_stop()` first, which cancels and awaits the flush in flight so its points are re-queued before the single final flush), and a daily re-send of the installation payload at the UTC day boundary (keeps WAE's 90-day window populated). There is no separate daily-stats aggregator.
- **Backend**: Cloudflare Worker (ingestion/validation/rate-limit per payload type) → R2 (JSON archive, partitioned Hive-style, metrics and snapshots gzipped and kept 30 days by a bucket lifecycle rule). A daily job (`backend/lake/`, a CronJob on the maintainer's cluster) compacts each day into a Parquet data lake on a NAS, copied to R2 under `lake/`: that copy is the permanent archive. Both the rate limit and the R2 archive keys are keyed per unit (`device_hash`), not per household, so a multi-gateway installation no longer has its units starve each other's rate-limit budget. Installation payloads are mirrored to Workers Analytics Engine (dataset `hitachi_installations`) for a Grafana fleet dashboard, which keeps `instance_hash` as its index (`blob1`, unchanged, so existing panels keep working) and appends `device_hash` as `blob8`; the integration re-sends installation daily to keep WAE's 90-day window populated.
- **Consent at emission** (`telemetry/consent.py`): the single owner of the consent policy (`is_telemetry_enabled`, `is_fleet_ping_enabled`, telemetry ON implies the ping). Senders receive a small port (`TelemetryConsent`, `FleetPingConsent`), implemented by `ConfigEntryConsent`, which reads the entry's **current** options at each call: `HttpTelemetryClient` asks before every attempt (retries and the unload flush included) and returns `SendResult.NOT_CONSENTED`, which the coordinator drops rather than re-queues; `FleetPinger` asks each registered entry before listing its unit. Never capture consent at setup, an options update only reloads the entry afterwards.
- **Consent flows**: options flow step (after sensors), repair flow for existing users.
- **Diagnostic entity**: `sensor.telemetry_status` (ENUM off/on) with attributes (`points_buffered`, `last_send`, `send_failures`).
- **Fleet ping** (#468, `telemetry/fleet_ping.py`): a separate, anonymous, once-a-day payload per HA instance (`FleetPing`/`FleetPingUnit`, **no hash of any kind**, Köppen zone computed locally from `telemetry/koppen_lookup.json`, a byte-identical copy of the worker's table, pinned by a test). Its own consent `CONF_FLEET_PING` (opt-out, default on); telemetry ON implies it (`is_fleet_ping_enabled`). One `FleetPinger` per instance in `hass.data`, entries register a unit provider (`coordinator.fleet_ping_unit`); the pinger owns its send task and cancels it on stop. "Sent today" is owned by one `FleetPingLedger` per HA run (`hass.data`, never dropped, backed by a `Store`): the day is claimed before the POST so a pinger restarted by a reload cannot send it again, and a cancelled send counts as delivered (at most once a day). Options flow: `fleet_ping` step after `telemetry` when telemetry is off; one-time `fleet_ping_notice_{entry_id}` repair issue (`FleetPingNoticeRepairFlow`). Worker: `POST /v1/ping` (strict validation, Analytics Engine dataset `hitachi_fleet_ping`, no R2, no rate limit), daily cron publishing `public/stats.json` to R2, served by `GET /v1/stats` to the public page `docs/tools/fleet-stats.html`. **Public stats are one distribution per attribute, never a cross-tabulation**: keep it that way.
- To build a local test dataset from the archive, see [docs/development/telemetry-dataset.md](docs/development/telemetry-dataset.md).
- See [docs/reference/telemetry.md](docs/reference/telemetry.md).

### Devices Created
- **Gateway**, **Control Unit**, **Primary Compressor** (always present).
- **Secondary Compressor** (S80 only), **Circuit 1 & 2**, **DHW**, **Pool** (created when the profile/`system_config` declares them).

## Important Development Notes

### When Adding New Entities
Follow the domain builder pattern. See [docs/development/adding-entities.md](docs/development/adding-entities.md). **Never** add business logic to entity classes; gate optional entities with a `condition` callback on the entity description.
Feature-specific sensor attributes belong in description callbacks, not in
sensor-key dispatch inside generic base classes. Climate entities translate the
domain's actual-activity verdict; selected global mode alone does not establish
that a circuit is heating while the unit produces DHW or heats the pool. When the
observations do not settle a verdict, the domain says so with an explicit
`UNKNOWN` member rather than a plausible default.

### When Modifying Calculations
Domain logic goes in `domain/services/`, adapter logic in `adapters/`. See [docs/reference/domain-services.md](docs/reference/domain-services.md). The domain layer must remain HA-agnostic.

### Modbus Register Access
**Always read from STATUS registers** for sensor entities: CONTROL registers only reflect what was commanded, not the actual running state. Register definitions carry both a read (STATUS) address and a `write_address` (CONTROL). See [docs/development/api-data-keys.md](docs/development/api-data-keys.md).

### Circuit Climate Architecture
- **Operating mode is global**: the `unit_mode` register (STATUS `1051` / CONTROL `1001` on the 2016 map) controls heat/cool/auto for **all** circuits at once.
- **Circuit power is per-circuit**: `circuit1_power` (STATUS `1052` / CONTROL `1002`) and `circuit2_power` (STATUS `1064` / CONTROL `1013`) toggle each circuit independently. (Addresses differ on the pre-2016 map; reference the register keys, not raw numbers.)
- **Single circuit active**: the climate entity exposes `off`/`heat`/`cool`/`auto` and controls both power and global mode.
- **Two circuits active**: climate entities expose only `off`/`heat_cool` (power toggle); the global mode is controlled exclusively via the control-unit operating-mode select (`operation_mode_heat` or `operation_mode_full`, per `entities/control_unit/selects.py`) to avoid side-effects between circuits.

### When Modifying Telemetry
- **Integration side**: models/collector in `telemetry/`, wiring in `coordinator.py`, consent in `config_flow.py` + `repairs.py`.
- **Backend side**: Cloudflare Worker in `backend/worker/src/`.
- Fields must match across Python models (`to_dict()`) and the Worker validator (field whitelists).
- Telemetry entities read from coordinator attributes (not `coordinator.data`).
- Deploy Worker changes with `make worker-deploy`, which runs the Worker suite first and refuses to deploy unless `CLOUDFLARE_ACCOUNT_ID` names the target account (set it in the gitignored `backend/worker/.env`). Calling `npx wrangler deploy` directly risks deploying to whichever account the local OAuth token belongs to.

### Entity Migration
- `entity_migration.py` handles `unique_id` migrations; it runs automatically during integration setup.

### Translations
- **Source of truth**: `translations/en.json` is edited by developers in the repo.
- **Other languages**: edited directly in the JSON files or via [Weblate](https://hosted.weblate.org/engage/hass-hitachi_yutaki/) (two-way sync). When editing a JSON file also touched on Weblate, check for conflicts on the same keys.

## Code Quality Standards
- **Linting**: Ruff with the Home Assistant ruleset (configured in `pyproject.toml` under `[tool.ruff]`).
- **Type checking**: `ty` (Astral, pinned while pre-1.0), advisory only and scoped to the pure-Python domain layer via `make typecheck`. Not part of `make check`, pre-commit, or required CI checks until ty reaches 1.0; a non-blocking CI job (`typecheck` in `ci.yml`) surfaces findings on PRs.
- **Type hints**: required for all function signatures.
- **Docstrings**: required for all public functions/classes.
- **Import conventions**: use the aliases from `[tool.ruff.lint.flake8-import-conventions.extend-aliases]` in `pyproject.toml` (e.g., `vol`, `cv`, `dt_util`).

## Testing
Tests live in `tests/` (mirrors the package layout):
- `tests/domain/`: domain-layer unit tests (pure Python, no HA).
- `tests/entities/`, `tests/adapters/`, `tests/api/`, `tests/profiles/`: layer-specific tests.
- `tests/test_telemetry_*.py`: telemetry unit + integration tests.
- Uses `pytest` and `pytest-asyncio`. Run with `make test`.
- CI (`ci.yml`) runs the suite, in parallel with `pytest -n auto`, on the oldest supported HA (2026.9.0, with the `modbus-connection` and `tmodbus` releases it pins) and on the HA version locked in `uv.lock`, both on Python 3.14. `uv run` must be called with `--no-sync` after pinning a phac version, otherwise it re-syncs the environment back to the lock; `UV_PYTHON` selects the matrix Python over `.python-version`.
- `ci.yml` skips on a PR the jobs its files cannot break (a docs-only PR runs none; a push to `main` runs all) and cancels a PR's superseded runs. Its `ci` job is the **only required status check**: it passes when every job passed or was skipped. Add any new blocking job to its `needs`.
- A daily canary (`ha-beta.yml`, not a required check) runs the latest stable release and `main` against each new HA beta published through `pytest-homeassistant-custom-component`, and opens a `ha-beta-regression` issue for tests that fail on the beta but pass on the current stable HA.

## Dependencies
All dependencies are declared in `pyproject.toml` (single source of truth).
- **Runtime**: Home Assistant core (>= 2026.9) and its `modbus` integration, which brings `modbus-connection` and `tmodbus`; no requirement of our own.
- **Dev**: `pytest-homeassistant-custom-component`, `modbus-connection[tmodbus]` and `tmodbus` (phac does not install component requirements), `pymodbus` (diagnostic scripts), `ruff`, `ty`, `pre-commit`, `pytest`, `pytest-asyncio`.

## Operating Modes (preserved conventions)

These workflows are stable; do not change them without explicit request. See [CONTRIBUTING.md](CONTRIBUTING.md) for the full contributor workflow.

### Branch Strategy
- **`main`**: single branch, all development and releases happen here.
- **Feature branches**: created from `main`, named `feat/...`, `fix/...`, or `chore/...`.
- **PRs to `main`**: squash-merged (one commit per PR).

### Git Conventions
- **No AI signature**: do not add "Co-Authored-By: …" trailers in commit messages.
- Use conventional-commit style (`fix:`, `feat:`, `docs:`, `chore:`, `test:`, `release:`) when appropriate.
- **Changelog**: every behavior-affecting PR must add an entry under `[Unreleased]` in `CHANGELOG.md` (Keep a Changelog format). PRs with no user-facing effect may use the `skip-changelog` label.

### Version Management
Version lives in two files, kept in sync by `make bump` (which also refreshes `uv.lock`, since the lockfile records the project version and CI rejects a stale one):
- `manifest.json` → `"version"`: **source of truth** (read by HA core + HACS at runtime).
- `pyproject.toml` → `version`: metadata only (build tools).

Use `make bump [PART=minor|major]` to increment and update both files.

### Release Process
Release flow: `make bump` on `main` → commit → push → create a GitHub release with the tag. **When drafting a release, follow the release template so the title and description stay consistent with past releases**: [docs/development/release-template.md](docs/development/release-template.md).

## Keeping Documentation in Sync

Documentation is part of the definition of done: treat it like tests. This replaces any external doc-sync tooling with a plain, tool-agnostic convention.

**Rule**: a PR that changes behavior, architecture, registers, entities, or a public workflow **must** update the affected docs in the same PR. Do not assume a doc is correct; verify statements against the code before relying on or copying them.

Code-area → doc-file map (update the right doc when you touch that area):

| You changed… | Update… |
|---|---|
| Layers, data flow, import rules | [docs/architecture.md](docs/architecture.md), this file |
| A domain service / calculation | [docs/reference/domain-services.md](docs/reference/domain-services.md) |
| Entity builders / new entity | [docs/development/adding-entities.md](docs/development/adding-entities.md), [docs/reference/entities.md](docs/reference/entities.md), [docs/reference/entity-patterns.md](docs/reference/entity-patterns.md) |
| A profile / capability flag | [docs/development/profiles.md](docs/development/profiles.md), [docs/reference/model-nomenclature.md](docs/reference/model-nomenclature.md) |
| Registers / gateway map / data keys | [docs/development/api-data-keys.md](docs/development/api-data-keys.md), [docs/gateway/](docs/gateway/) |
| Telemetry (integration or backend) | [docs/reference/telemetry.md](docs/reference/telemetry.md), [docs/development/telemetry-dataset.md](docs/development/telemetry-dataset.md) |
| Commands, conventions, operating modes | this file, [CONTRIBUTING.md](CONTRIBUTING.md) |

The PR checklist ([.github/pull_request_template.md](.github/pull_request_template.md)) restates this so it is enforced at review time.

## Documentation Index
- [Architecture](docs/architecture.md): hexagonal layers, data flow, domain matrix.
- [Development guides](docs/development/): getting started, adding entities, registers/data keys, profiles, telemetry dataset.
- [Reference](docs/reference/): entity reference, entity patterns, domain services, preventive maintenance (refrigerant, cycling), quality scale, telemetry, model nomenclature.
- [Gateway docs](docs/gateway/): register maps, scan reference, sentinel values, datasheets.
- [Troubleshooting](docs/troubleshooting.md).
