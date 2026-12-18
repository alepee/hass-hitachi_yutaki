# Telemetry

## Why?

This integration can collect anonymous performance data to:

- **Ensure stability** — detect regressions and validate fixes across all heat pump models and configurations.
- **Optimize energy consumption** — build realistic datasets that feed future energy-saving features while maintaining comfort.

## What is collected?

No personal information is ever collected. All data is identified by a non-reversible hash — there is no way to trace it back to you or your Home Assistant instance.

| Setting | Data | Frequency |
|---------|------|-----------|
| **Off** | Nothing | — |
| **On** | Installation info (model, gateway type, configuration) + fine-grained metrics (temperatures, compressor frequency, power consumption) + a one-time register snapshot | Metrics every 5 min; installation info re-sent once per day; snapshot once after opt-in |

### Electric heaters

Every metrics point includes two booleans from the gateway, even when the
corresponding binary sensors are disabled. `is_dhw_heater_active` reports the
domestic hot water heater and `is_space_heater_active` the space heating
element. When either is active and `electrical_power_source` is `measured`,
the [COP calculation](domain-services.md#cop-calculation) skips that reading. The power
reading remains in telemetry and counts toward energy and cost.

### Preventive-maintenance detectors

When telemetry is on, the data also says how the opt-in [preventive-maintenance detectors](preventive-maintenance.md) behave, so their thresholds can be checked against real installations instead of a replay:

- **In every metrics point**, while a detector runs, its current verdict and counters: `refrigerant_charge_status`, `_superheat_delta`, `_exv_delta`, `_evaporation_temp_delta`, `_baseline_days`, `_valid_days`, `_alert_streak`, `_last_valid_day`, `_days_since_valid_data` for the refrigerant detector; `compressor_cycling_status`, `_cycles_today`, `_peak_starts`, `_median_period`, `_median_run`, `_valid_days`, `_alert_streak`, `_last_valid_day`, `_days_since_valid_day`, and the heat balance behind it `_output_kw`, `_absorbed_kw`, `_loop_volume_l` (null until a day is measured), for the short-cycling detector. This set is pinned by a test, so a new key cannot reach the archive unnoticed.
- **In the daily installation info**, what the points cannot tell:
  - `refrigerant_detection` (`unsupported`, `undecided`, `off` or `on`) and `cycling_detection` (`off` or `on`): the consent, so a missing verdict reads as "turned off" rather than "unknown".
  - `refrigerant_resets_button`, `refrigerant_resets_serviced`, `refrigerant_days_since_reset`: how often the refrigerant baseline was reset, and from where. A reset confirmed through the "circuit was serviced" repair flow is the closest thing to a confirmed alert the detector can get; a reset with the button right after an alert may just silence it.
  - `refrigerant_issue_dismissed`, `cycling_issue_dismissed`: whether you ignored the detector's repair issue.

None of this goes into the [fleet ping](#fleet-ping).

### External entities and value sources

The optional external entities chosen in the options (power meter, voltage, energy, electricity price, water inlet and outlet temperature) change where some values come from, and a configured meter that goes unavailable makes the integration fall back to its estimate for that poll. So that an analysis can tell a measured value from an estimated one:

- **In the daily installation info**, one boolean per optional entity: `power_entity_configured`, `voltage_entity_configured`, `energy_entity_configured`, `electricity_price_entity_configured`, `water_inlet_temp_entity_configured`, `water_outlet_temp_entity_configured`. **Booleans only**: the entity_id you chose never leaves your instance, and the endpoint drops any value that is not a boolean.
- **In every metrics point**, the source actually used for that poll:
  - `electrical_power_source`: `measured` (the power meter supplied `electrical_power`), `estimated` (computed from the compressor current, with the voltage entity or the default voltage: no meter configured, or the meter unavailable), or `none` (no meter reading and no current reading; `electrical_power` is then 0).
  - `voltage_source`: for an `estimated` power, `measured` (the voltage entity supplied the voltage) or `default` (the nominal 230 V single-phase or 400 V three-phase: no voltage entity configured, or the entity unavailable); `none` when the power was not estimated (`electrical_power_source` is `measured` or `none`). It is resolved with the power, so the two always agree.
  - `water_inlet_temp_source`, `water_outlet_temp_source`: `external` (the configured entity supplied the temperature used for the thermal power and the COP), `gateway` (the gateway register did: no entity configured, or the entity unavailable), or `none` (no value, or the value was discarded by the defrost guard during a defrost and its recovery, so it fed nothing). The `water_inlet_temp` / `water_outlet_temp` keys themselves always carry the gateway reading.

These fields are archived in R2 and the Parquet lake only; they are not mirrored to the Analytics Engine fleet dashboard, and none of them goes into the fleet ping.

## Identities

Every payload carries two non-reversible SHA-256 hashes:

- `instance_hash`: a hash of the Home Assistant instance id. One per **household**: every Hitachi config entry on the same HA instance shares it.
- `device_hash`: a hash of `f"{instance_id}:{entry.unique_id}"`, where `entry.unique_id` derives from the gateway hardware identifier plus a per-unit suffix: the unit's `(Ou, Iu)` pair on an HC-A(16/64)MB entry created since #476, its slot on older entries (left unchanged so their hash is preserved) and on the single-unit ATW-MBS-02. One per **heat-pump unit**.

The ingestion endpoint rate-limits at 1 request per 60 seconds per `(device_hash, payload_type)`. An installation with several Hitachi gateways therefore gets one independent rate-limit budget per unit instead of sharing a single one, so no unit's flushes are starved by another's. A payload sent without `device_hash` (older client versions) falls back to the instance identity for backward compatibility, matching the pre-#395 behavior.

## Buffering and retries

Data points are buffered locally and sent every 5 minutes. If a send fails, its points go back into the buffer and are retried on the next cycle, so a short network outage no longer loses them. Two bounds keep that safe:

- Points older than 30 minutes are discarded: stale data has no analytical value, and a misreading unit cannot keep replaying it. The buffer holds exactly that same window, whatever the poll cadence, so the two bounds express one rule rather than two.
- One request is bounded in bytes, not in points: the batch is filled up to 180 KB of serialized body, measured on the oldest point, and never exceeds 80 points. A point carries one field per register plus the derived metrics, so its size is a property of the heat-pump profile, roughly 1.1 KB on the narrowest and 3 KB on the widest. A point count alone would therefore leave a margin that varies with the profile: 80 points of the widest measure about 233 KB against the endpoint's 256 KB limit. A wide profile now sends fewer points per request instead of an oversized body. A batch refused as too large is still dropped rather than retried, with a warning naming the config entry.
- A backlog is drained one request per cycle, plus one catch-up request 65 seconds later when a delivered batch left points behind; the endpoint accepts one request per minute per unit, so the catch-up sits just past that window and well before the next regular flush. On the widest profiles the byte budget lets one request carry fewer points than a 5-second poll produces in 5 minutes (about 52 to 56 against 60), so without the catch-up the buffer would slowly saturate and evict points. No catch-up follows a failed send: that backlog waits for the next cycle. On unload or restart, whatever a last single flush cannot carry is discarded and the count is logged.
- Every send runs as a background task of its config entry (the periodic flush, the catch-up and the installation info and register snapshot). Unloading or reloading the entry cancels a send still in flight, so it cannot keep retrying with a client the reload replaced. Home Assistant cancels those tasks only after `async_unload_entry` returns, so the unload stops the flush schedule itself first (`TelemetryFlushSchedule.async_stop`, `telemetry/flush_schedule.py`): no new flush starts, the flush in flight is cancelled and awaited so its points are back in the collector, then the final flush sends them once.

Because a flush is capped, a poll faster than roughly 3.75 seconds would produce more points per cycle than one request can carry: the buffer would saturate and silently discard the surplus. Collection is therefore decimated to match, keeping one poll out of N so a cycle never produces more than a flush can send. The default 5-second interval, and anything slower, is unaffected and collects every poll. When the stride applies, it is logged once at setup. Any point a full buffer still evicts is counted and reported in the log, so the loss is never silent.

A batch the endpoint has almost certainly already stored is not re-queued. The endpoint commits its rate-limit slot only once a payload is durably archived and the window is shorter than the flush cycle, so a rate-limit rejection that follows an attempt of ours whose answer never arrived means that attempt landed. Re-queueing there would archive the same points twice.

## Fleet ping

The fleet ping is a separate feature from telemetry, with its own setting. Once a day, the integration sends one tiny anonymous payload per Home Assistant instance, so I know how many installations are active and which hardware they run. That's what lets me prioritize work, decide when an old Home Assistant version can be dropped, and follow how fast a release is adopted.

### What is sent

This is the complete payload:

```json
{
  "type": "ping",
  "integration_version": "2.2.0",
  "ha_version": "2026.10.1",
  "climate_zone": "Cfb",
  "units": [
    {
      "profile": "yutaki_s80",
      "gateway_type": "modbus_atw_mbs_02",
      "power_supply": "three",
      "has_dhw": true,
      "has_pool": false,
      "has_cooling": true,
      "max_circuits": 2,
      "has_secondary_compressor": true
    }
  ]
}
```

### What is not sent

- **No identifier**: no hash, no entry id, no serial number. Two pings from the same installation cannot be linked.
- **No location**: the Köppen climate zone is computed inside Home Assistant from its configured location, and only the zone leaves it.
- **No measurement**: no temperature, power, energy or register value.

The endpoint keeps nothing about the request itself: no IP address, no request log. It turns each unit of the ping into one anonymous counter row, and that's all.

### How often

At most once per UTC day per Home Assistant instance, whatever the number of Hitachi units and restarts. The day of the last delivered ping is stored locally (`.storage/hitachi_yutaki_fleet_ping`). The day is claimed before the request leaves and the claim outlives a reload of the integration, so a reload while a ping is in flight cannot send a second one. A ping interrupted mid-flight (reload or shutdown) counts as sent: at worst a day is missed, never counted twice. The first attempt comes 10 minutes after Home Assistant starts, so every unit has been polled; a failed attempt is retried every hour. Counting the pings received on a day gives the number of active installations that day, without any identifier.

### Public stats

The aggregated results are public: [fleet stats](https://alepee.github.io/hass-hitachi_yutaki/fleet-stats.html), refreshed daily, raw data at `https://hitachi-telemetry.lepee.dev/v1/stats`. Each chart shows **one attribute on its own** (versions, climate zone, model, gateway, power supply, circuits, capabilities), never a combination of attributes, so no installation can be singled out.

### Consent

| | Telemetry | Fleet ping |
|---|---|---|
| Default | Off (opt-in) | **On (opt-out)** |
| Content | Fine-grained metrics, pseudonymous hashes | Anonymous installation profile, no identifier |

- **Telemetry On implies the fleet ping**: telemetry already shares a superset of this information.
- **Telemetry Off leaves the fleet ping on its own toggle.**
- A one-time repair notice presents the fleet ping and lets you turn it off. Afterwards, change it in **Settings → Devices & Services → Hitachi Yutaki → Configure**: the fleet ping step follows the telemetry step when telemetry is off.
- With several Hitachi units on one instance, the ping only lists the units whose entry has it enabled, and is not sent if none does.
- **Consent is checked when sending, not when the integration starts.** Saving the options writes your choice immediately and reloads the entry a moment later. Every send asks the entry's current options right before it leaves: telemetry metrics, installation info, register snapshot, each retry of these, the last flush when the entry unloads, and the fleet ping (which lists a unit only while its entry still consents). Turning telemetry off therefore drops whatever was still buffered instead of sending it with the reload. One module (`telemetry/consent.py`) owns this policy; the senders receive it as a small consent port.

## How to enable or disable telemetry

Go to **Settings → Devices & Services → Hitachi Yutaki → Configure** and select the telemetry step. You can enable or disable telemetry at any time.

## Community discussion

See [Discussion #200](https://github.com/alepee/hass-hitachi_yutaki/discussions/200) for context and community feedback on this feature.

### Circuit Capacity

In installation telemetry and fleet ping, `max_circuits` is the profile's hardware
limit, not the number of configured or currently active circuits. It is zero for
the DHW-only Yutampo R32, one for single-circuit profiles, and two for dual-circuit
profiles even when only one circuit is configured. `has_dhw`, `has_pool`, and
`has_cooling` continue to describe configured equipment and modes;
`has_secondary_compressor` remains a profile capability.
