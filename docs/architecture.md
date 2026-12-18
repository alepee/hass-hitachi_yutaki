# Architecture

## Overview

The Hitachi Yutaki integration follows **Hexagonal Architecture** (Ports and Adapters) with a strict separation between pure business logic, infrastructure adapters, and Home Assistant entity registration. Entities are organized by **business domain** (e.g., circuit, DHW, compressor) rather than by HA entity type. Each architectural layer has explicit import rules enforced by convention: the domain layer depends on nothing external, adapters implement domain ports, and entities wire everything together for Home Assistant.

## Layer Diagram

```mermaid
graph TD
    HA["Home Assistant - External"]
    PF["Platform Files<br>sensor.py, climate.py, ..."]
    EL["Entity Layer<br>entities/ - domain-based"]
    DL["Domain Layer<br>domain/ - pure business logic"]
    AL["Adapters Layer<br>adapters/ - infrastructure"]
    API["API Layer<br>api/ - gateway communication"]

    HA --> PF --> EL --> DL --> AL --> API
```

> This chain shows the runtime call/wiring flow, **not** import-dependency direction. Import dependencies point the other way for the domain: adapters depend on the domain (they implement its ports), while the domain never imports from `adapters.*` (see [Strict Rules](#strict-rules)).

## Repository Structure

```
custom_components/hitachi_yutaki/
|
|-- domain/                      # Pure business logic (NO HA dependencies)
|   |-- models/                  # Data structures (dataclasses, NamedTuples)
|   |-- ports/                   # Interfaces (Protocols) defining contracts
|   +-- services/                # Business logic services
|       |-- cop.py               # COP calculation
|       |-- electrical.py        # Electrical power calculation
|       |-- timing.py            # Compressor timing
|       |-- defrost_guard.py     # Defrost cycle filtering
|       +-- thermal/             # Thermal energy (sub-package)
|           |-- calculators.py   # Pure thermal calculation functions
|           |-- accumulator.py   # Thermal energy accumulation
|           |-- service.py       # Thermal power service
|           +-- constants.py     # Thermal constants
|
|-- adapters/                    # Concrete implementations of domain ports
|   |-- derived_metrics.py       # Orchestrator wiring COP/thermal/electrical services
|   |-- calculators/             # Power calculation adapters
|   |-- providers/               # Data providers (coordinator, entity state, operation mode)
|   +-- storage/                 # Storage implementations (in-memory, recorder rehydrate)
|
|-- entities/                    # Domain-driven entity organization
|   |-- base/                    # Base classes for all entity types
|   |-- performance/             # COP sensors
|   |-- thermal/                 # Thermal energy sensors
|   |-- power/                   # Electrical power sensors
|   |-- gateway/                 # Gateway connectivity sensors
|   |-- hydraulic/               # Water pumps and hydraulic sensors
|   |-- compressor/              # Compressor sensors
|   |-- control_unit/            # Main control unit entities
|   |-- circuit/                 # Heating/cooling circuit entities (climate)
|   |-- dhw/                     # Domestic Hot Water entities (water_heater)
|   |-- pool/                    # Pool heating entities
|   +-- telemetry/               # Anonymous telemetry status sensor
|
|-- api/                         # Modbus communication layer
|   |-- modbus/                  # Shared Modbus client (ModbusApiClient)
|   |   |-- transport.py         # Modbus transport on HA's shared link (ModbusTransport)
|   |   |-- registers/           # Register definitions (ATW-MBS-02, ATW-MBS-02 pre-2016, HC-A(16/64)MB)
|   |   +-- hc_a_mb/             # HC-A(16/64)MB client: unit table, unit binding
|   +-- config_providers/        # Per-gateway config, profile detection, config entry rules
|
|-- profiles/                    # Heat pump model profiles (Yutaki S, S80, M, ...)
|
|-- sensor.py                    # HA platform orchestrator
|-- binary_sensor.py             # HA platform orchestrator
|-- switch.py                    # HA platform orchestrator
|-- number.py                    # HA platform orchestrator
|-- climate.py                   # HA platform orchestrator
|-- water_heater.py              # HA platform orchestrator
|-- select.py                    # HA platform orchestrator
+-- button.py                    # HA platform orchestrator
```

## Domain Layer

**Location:** `domain/`

The domain layer contains pure business logic. It is completely independent of Home Assistant and can be tested with no external dependencies or mocks.

### Structure

- **`models/`** -- Pure data models: `COPInput`, `COPQuality`, `PowerMeasurement`, `ThermalPowerInput`, `ThermalEnergyResult`, `CompressorTimingResult`, `ElectricalPowerInput`.
- **`ports/`** -- Interfaces defining contracts, including `Clock` for elapsed
  durations and installation-local civil time. Storage remains an injected
  abstraction.
- **`services/`** -- Business logic services listed below.

### Key Services

| Service | File | Responsibility |
|---------|------|----------------|
| COP | `services/cop.py` | Coefficient of Performance calculation with quality indicators and energy accumulation |
| Thermal | `services/thermal/` | Thermal power calculation, energy accumulation, heating/cooling separation |
| Electrical | `services/electrical.py` | Electrical power calculation from current and voltage |
| Timing | `services/timing.py` | Compressor run-time tracking and cycle history |
| Defrost guard | `services/defrost_guard.py` | Filters defrost cycles and post-cycle thermal inertia from measurements |
| Electrical energy | `services/electrical_energy.py` | Electrical kWh and tariff accumulation with bounded outage gaps |
| Circuit activity | `services/circuit.py` | Actual space-conditioning activity, separate from selected global mode |
| Maintenance alerts | `services/maintenance.py` | Persistent warning policy and age of refrigerant evidence |

### Strict Rules

1. **NEVER** import `homeassistant.*`.
2. **NEVER** import from `adapters.*` or `entities.*`.
3. **NEVER** use external libraries -- Python standard library only.
4. **ALWAYS** use `Protocol` classes to declare dependencies.
5. All public functions must have type hints and docstrings.

Domain services obtain time from an injected `Clock` or explicit timestamps.
Elapsed durations use monotonic time; calendar boundaries use the installation's
local civil time supplied by the adapter. Domain services do not call the system
clock themselves, and integration cannot decrease energy when an input clock
moves backwards.

See [Domain Services Reference](reference/domain-services.md) for details.

## Adapters Layer

**Location:** `adapters/`

Adapters are the concrete implementations of the ports defined in the domain. They bridge the gap between pure business logic and Home Assistant infrastructure, handling HA-specific concerns such as state retrieval and error handling.

### Structure

- **`derived_metrics.py`** -- `DerivedMetricsAdapter`, the central orchestrator wiring the COP, thermal, and electrical domain services together.
- **`calculators/`** -- `ElectricalPowerCalculatorAdapter` (retrieves voltage/power from HA entities, delegates to `domain.services.electrical`), `thermal_power_calculator_wrapper` (adapts signature for `COPService`).
- **`providers/`** -- `CoordinatorDataProvider` (implements `DataProvider`, reads from the coordinator cache), `EntityStateProvider` (implements `StateProvider`, reads HA entity states), plus `providers/operation_mode.py`.
- **`storage/`** -- `InMemoryStorage[T]` (implements `Storage[T]` using `collections.deque`), plus `storage/recorder_rehydrate.py`.

### Rules

1. Always implement a domain protocol.
2. Never expose business logic -- delegate calculations to domain services.
3. Handle HA-specific errors (`unknown`, `unavailable` states) before passing data to the domain.

Recorder replay retrieves and normalizes historical states, then uses the same
pure COP measurement rules as live updates. It must preserve directional thermal
power and measured-power priority, including a valid external power reading when
reported current is zero. Electrical energy and cost counters belong to the
domain accumulator, not the coordinator adapter.

## Entity Layer

**Location:** `entities/`

Entities are organized by **business domain**, not by HA entity type. Each domain subfolder contains builder functions that produce lists of HA entities, and the platform orchestrator files call those builders.

### Business Domains (11)

| Domain | Responsibility |
|--------|----------------|
| `gateway` | Communication gateway monitoring |
| `hydraulic` | Water pumps, flow, water temperatures |
| `compressor` | Primary and secondary compressor state |
| `control_unit` | Outdoor unit, diagnostics, global settings |
| `circuit` | Heating/cooling zones (climate entities) |
| `dhw` | Domestic hot water (water_heater entity) |
| `pool` | Pool heating |
| `performance` | COP calculation sensors |
| `thermal` | Thermal energy production sensors |
| `power` | Electrical power consumption sensors |
| `telemetry` | Anonymous telemetry status sensor |

### Builder Pattern

Each domain exposes one or more builder functions following a consistent signature:

```python
# entities/<domain>/sensors.py
def build_<domain>_sensors(
    coordinator: HitachiYutakiDataCoordinator,
    entry_id: str,
    # domain-specific params (circuit_id, compressor_id, ...)
) -> list[SensorEntity]:
    descriptions = _build_<domain>_sensor_descriptions()
    from ..base.sensor import _create_sensors
    return _create_sensors(coordinator, entry_id, descriptions, DEVICE_TYPE)
```

The `_create_sensors` (and equivalent functions for other entity types) factory in `entities/base/` handles conditional creation: each entity description can carry a `condition` callback that is evaluated against the coordinator to decide whether the entity should be instantiated.

Sensor descriptions also supply feature-specific attribute callbacks. Generic
base classes do not dispatch behavior by sensor key. Climate entities map a
domain circuit-activity verdict to `HVACAction`; DHW and pool production do not
imply space heating merely because global mode is set to Heat.

### Base Classes

`entities/base/` provides one module per HA entity type, each containing:

- An entity description dataclass (e.g., `HitachiYutakiSensorEntityDescription`)
- An entity class (e.g., `HitachiYutakiSensor`)
- A factory function (e.g., `_create_sensors()`)

Supported types: `sensor`, `binary_sensor`, `switch`, `number`, `select`, `button`, `climate`, `water_heater`.

See [Entity Patterns Reference](reference/entity-patterns.md) for patterns.

## Platform Layer

**Location:** Root-level files (`sensor.py`, `binary_sensor.py`, `switch.py`, `number.py`, `select.py`, `button.py`, `climate.py`, `water_heater.py`)

Each platform file implements `async_setup_entry()` as required by Home Assistant. Its only job is to import builders from the relevant domains, call them, and register the returned entities:

```python
async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    entities = []
    entities.extend(build_gateway_sensors(coordinator, entry.entry_id))
    entities.extend(build_performance_sensors(coordinator, entry.entry_id))
    # ... other domains
    async_add_entities(entities)
```

Platform files contain no business logic.

## API Layer

**Location:** `api/`

The API layer handles Modbus communication with the ATW-MBS-02 and HC-A(16/64)MB gateways. Register definitions live in `api/modbus/registers/` (`atw_mbs_02.py`, its pre-2016 variant `atw_mbs_02_pre2016.py`, and `hc_a_mb.py`); per-gateway config/detection lives in `api/config_providers/`. The gateway exposes two register ranges:

- **CONTROL** (read/write) -- commands sent to the heat pump.
- **STATUS** (read-only) -- actual state reported by the heat pump.

Sensor entities must always read from STATUS registers. Reading CONTROL registers only reflects what was last commanded, not the current running state.

Gateway-specific behaviour stays inside `api/`. The rest of the integration only uses gateway-agnostic extension points:

- **Client** (`HitachiApiClient`, created with `create_api_client`): `async_bind_unit` locates the entry's unit at setup and `async_verify_unit` tells the coordinator whether it still reads that unit. Both are no-ops on a single-unit gateway; `HcAMbApiClient` implements them with the gateway unit table, since a unit's slot moves when the bus is re-enumerated (#476). `connection_epoch` changes whenever the connection is replaced, including a reconnection inside a read or a write; the coordinator's `UnitIdentityGuard` (`domain/services/unit_identity.py`) binds the unit check to it, so readings taken on a new connection are checked before they are published, and the client checks the unit itself before retrying a write on a new connection.
- **Config provider** (`GatewayConfigProvider`): besides the config steps, the `unique_id` suffix, conflicts with entries already configured, the identity of the unit an entry is bound to, and the gateway section of the diagnostics.

The client exposes logical `base_keys` and `gateway_keys`, `supports_key`,
`can_write`, and `supported_unit_modes`. Consumers never inspect a concrete
register map to discover a feature. Read support and write support are separate,
and operating-mode controls only offer writable modes. A failed write is surfaced
to the entity caller.

`ModbusApiClient` holds the gateway logic (register maps, sentinel filtering,
module gating, pending-write shadowing) and reaches the gateway only through a
`ModbusTransport` (`api/modbus/transport.py`). The transport knows Modbus
alone: the link, its recovery, and the holding/input register reads and the
single-register write. The link belongs to Home Assistant: the transport holds
a unit on the shared connection of HA core's `modbus` integration
(`modbus-connection`), so every entry on one gateway endpoint uses the same TCP
connection, with queued requests (#419, #579). Setup takes a unit bound to its
config entry, released when the entry unloads (HA closes the link behind the
last holder); config flows take a temporary one for the duration of a probe.
The transport returns a Modbus exception response as a
value (`None` for a read, `False` for a write) and raises
`GatewayCommunicationError` (`api/base.py`) on a communication failure, so the
client keeps the decision to reconnect and retry: `_with_reconnect` reconnects
once on a `GatewayCommunicationError` and runs the read cycle or the write once
more (the transport's `connection_epoch` records every link that may be new:
the library's connection-lost report, and, for every transport of the
integration on the endpoint, a request sent on a dropped link, which the
library reopens on its own, a drop, or a request failing on a lost or
desynchronized link), while a refused write is reported as a failure without a reconnection
(the gateway answered, the link is fine). A write is retried only once
`async_verify_unit` proves the unit on the new connection (`before_retry`):
a reconnection is when a multi-unit gateway may have moved the unit, and a
command must not land on another one, so without that proof the write is
reported as failed. Reads keep their retry, the coordinator checks the unit
before publishing them. Repeating a write is deliberate: a
function 06 write sets an absolute value, so a second one after a lost
acknowledgement leaves the unit as one would; a second failure is reported as
failed and shadows nothing, so the next poll shows what the unit applied.

The poll and the commands from Home Assistant share one client, so access is
serialized at two levels. The transport runs one operation at a time: register
operations, `connect`, `reconnect` and `close` share one `asyncio.Lock`, so a
reconnection started by a failed read waits for a write in flight instead of
closing its socket. The client has a single write path, behind its own lock:
`write_value` (a command) and `restore_lost_values` (a write-back after a
reboot, #511) never overlap, and a write-back re-checks
`KeptValues.wanted()` inside that lock, so a command written since the plan
always wins. A command also withdraws a lost value the last read queued and
no plan took yet (the coordinator verifies the unit between the read and the
restore), so it is never overwritten by the old reference. Each write says whether it is a write-back (`by_restore`), so a
command is never mistaken for one. The entries of one endpoint send one
request at a time behind an endpoint lock taken outside `REQUEST_TIMEOUT`
(3 s, where the shared connection waits 10 s), so the timeout bounds the
request alone and entries polling together never time out by queueing. A
reconnection keeps a link that another holder reopened after the library
dropped the broken one; it drops the shared link only when its own request
failed and left it up (a gateway that keeps the socket open but stopped
answering), no request on the endpoint was answered since (the requests queued
ahead run first, and the drop never cuts one in flight), and no other entry got
an answer within `ANSWER_WINDOW` (30 s). One entry's failure, such as a unit
switched off behind a serial bridge, does not cut the link of the others nor
force them to check their unit again. The transport is the only module of the integration
that talks to the Modbus library (`homeassistant.components.modbus` and
`modbus-connection`): it translates every library and socket exception raised
by a register operation into `GatewayCommunicationError`, chained to the
original, and that is the only error clients and providers catch. An endpoint
already held by another integration with other link settings raises
`GatewayEndpointInUseError` when the client is built: setup retries later,
flows show `endpoint_in_use`. `connect` reports failure as `False` after its
retries, and `close()` never raises, so a failing close cannot replace the
result of a `finally` block. Closing a transport is final: the library reopens
a dropped link before a request, so a poll still in flight at unload would
otherwise bring the link back. After `close()`, register operations raise
`GatewayCommunicationError` and `connect`/`reconnect` return `False`, without
reaching the library; closing never drops the shared link, which HA closes
behind the last holder. A new setup builds a new client. Replacing the
transport (another bus) leaves the gateway logic and the providers untouched.

Providers validate connection readiness and own transport-derived fallback
identities and optional configuration URLs. Protocol exceptions are confined to
the transport and raw gateway state interpretation to the API. Callers must inspect `ReadResult`
before consuming fetched values.

Setup (`__init__.py`), the coordinator, the config flow and diagnostics call these, and never test `gateway_type`.

See [API Layer & Data Keys](development/api-data-keys.md).

## Data Flow

Data moves through the layers in a single direction during each polling cycle. The Modbus client in the API layer reads registers from the ATW-MBS-02 gateway. The coordinator (`coordinator.py`) caches the raw register values in `coordinator.data`. Domain services -- instantiated with adapter-provided dependencies -- consume that cached data through the `DataProvider` and `StateProvider` ports to compute derived values (COP, thermal energy, electrical power). Entity classes read either raw register values or computed service results and expose them as Home Assistant state. The full path is:

Modbus registers --> API client --> Coordinator cache --> Domain services --> Entity classes --> HA state machine

The coordinator wires polling, adapters and repair presentation. Persistent
maintenance-alert decisions come from the domain, including whether refrigerant
evidence is stale. The cycling monitor owns its verdict expiry. Telemetry's
`max_circuits` comes from the profile hardware capability, including zero; it is
not inferred from configured circuits.

Time-dependent state is a function of the state *and* of now, read through the `Clock`, never of the last event that happened to arrive: the COP window and the cycling verdict expire at read time even when no sample comes in.

Failure attribution follows the same boundary: only errors in the fetch path (connect, register reads) raise `UpdateFailed` and surface the `connection_error` repair issue, which follows the gateway link state alone (`_update_connection_issue`): a gateway that answers `GATEWAY_NOT_READY` is reachable and clears it; a failure in a post-fetch stage (derived-metrics enrichment, refrigerant issue update, telemetry collection) is logged as an integration bug with a stack trace and the raw register data is still returned, so register-backed entities remain available.

## Domain-to-Entity Matrix

| Domain | Sensor | Binary Sensor | Switch | Number | Climate | Water Heater | Select | Button |
|--------|--------|---------------|--------|--------|---------|--------------|--------|--------|
| gateway | x | x | | | | | | |
| hydraulic | x | x | | | | | | |
| compressor | x | x | | | | | | |
| control_unit | x | x | x | | | | x | |
| circuit | x | | x | x | x | | x | |
| dhw | x | x | x | x | | x | | x |
| pool | x | | x | x | | | | |
| performance | x | | | | | | | |
| thermal | x | | | | | | | |
| power | x | | | | | | | |
| telemetry | x | | | | | | | |

## Telemetry Architecture

The telemetry subsystem lives outside the hexagonal domain layer — it reads from coordinator data but doesn't participate in the Modbus → domain → entity pipeline.

```
Coordinator poll ──→ TelemetryCollector (circular buffer)
                           │
                     5-min flush timer
                           │
                     ┌──────┴──────┐
                     │ Anonymizer  │  (SHA-256 hash, 0.5°C rounding, geo rounding)
                     └──────┬──────┘
                            │
               ┌────────────┼────────────┐
               ▼            ▼            ▼
          MetricsBatch  InstallationInfo  RegisterSnapshot
               │            │            │
               ▼            ▼            ▼
          HttpTelemetryClient (gzip, retry, backoff)
               │
               ▼
     Cloudflare Worker (validate, rate-limit per type)
                         │
              ┌──────────┴───────────┐
              ▼                      ▼
     R2 (JSON archive,        Analytics Engine
     metrics/snapshots        (installation only,
     kept 30 days)            90-day fleet dashboard)
          │
          ▼  daily job (backend/lake/)
     Parquet data lake (NAS, copy in R2 lake/)
```

**Key design decisions:**
- Binary consent (Off / On) — stored in `entry.options`, changeable without reconfiguration
- Collector runs at poll frequency, flush runs on a 5-min timer — decoupled
- Installation info is re-sent once per UTC day boundary to keep the fleet dashboard's 90-day window populated — there is no in-memory daily-stats accumulator
- One-time sends (installation info, register snapshot) run in a background task of the config entry (`entry.async_create_background_task`), one at a time, with exponential backoff, so they never block the Modbus poll path and an unload cancels them. The periodic and catch-up flushes are entry background tasks too, owned by a `TelemetryFlushSchedule` (`telemetry/flush_schedule.py`). Home Assistant cancels an entry's background tasks only after `async_unload_entry` returns, so the unload stops the schedule first (`async_stop`: no new flush, the flush in flight cancelled and awaited, its points re-queued) and only then runs the final flush, once
- The fleet ping's "sent today" lives in one instance-wide `FleetPingLedger` that outlives the pinger: the day is claimed synchronously before the POST, so the pinger a reload starts cannot send the day a previous one has in flight
- `thermal_power`, `electrical_power`, `cop_instant` are NULL — they require per-entity domain service state and can be recomputed server-side from raw data
- Poll interval for time-based aggregations (compressor hours, energy kWh) is computed from actual point timestamps, not hardcoded
- Installation payloads are mirrored to Workers Analytics Engine (`hitachi_installations`, 90-day window) to power a Grafana fleet-inventory dashboard; R2 receives every payload; raw metrics and snapshots expire after 30 days, once a daily job (`backend/lake/`) has compacted them into a Parquet data lake whose copy under R2 `lake/` is the permanent archive
