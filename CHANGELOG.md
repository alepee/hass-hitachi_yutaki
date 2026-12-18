# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [2.6.0-beta.1] - 2026-12-19

### Changed
- **Entries on one gateway now share one connection** (#419). The integration talks to the gateway through Home Assistant's built-in Modbus integration, which keeps a single TCP connection per gateway and queues the requests of every entry on it. Four units on one HC-A(16/64)MB gateway no longer open four connections, which some gateways dropped (#579). The pymodbus requirement is gone.
- **Home Assistant 2026.9 or later is now required.** Installations on an older release stay on 2.5.x.

## [2.5.0] - 2026-12-18

This release makes commands to the heat pump reliable around reconnections and gateway reboots: writes go one at a time, a command is never sent to another unit, and a command the unit did not apply is reported as an error. It decodes every register by its documented type, moves the gateway settings to a Reconfigure flow, and explains short cycling with your installation's own heat balance. It also stops the room temperature sent to the unit from being biased downwards, reads -1 °C and negative HC-A evaporating temperatures correctly, and keeps electric backup heating out of the COP measured with a power meter.

### Added
- **Telemetry now says which values come from your own sensors.** When telemetry is on, the daily installation info reports, for each optional external entity (power, voltage, energy, electricity price, water inlet and outlet temperature), only whether one is configured: a true or false, never the entity itself. Each metrics point also says where the electrical power came from (`measured` by your power meter, `estimated` from the compressor current, or `none`), which voltage an estimate used (`voltage_source`: `measured` by your voltage entity, the `default` 230 V or 400 V, or `none` when the power was not estimated), and where the water temperatures used for the thermal power and COP came from (`external` entity, `gateway`, or `none`, including while the defrost guard discards them). Falling back to the estimate when a meter goes unavailable, and to the default voltage when the voltage entity does, is not new: only reporting it is, so the data can now tell an estimate from a real reading. Nothing changes on the instance.
- **The short-cycling alert now explains your own installation** (#512). When the unit reports its water flow, the detector applies a heat balance to every cycle it ends itself and the repair issue quotes the numbers: what the heat pump produces while it runs, what your emitters actually absorb, the water volume your loop behaves like, and how long each run and pause last. On a cascade unit (S80) whose secondary compressor runs a significant share of the time, it also gives the water target at which it engages. The same figures are attributes of the `Compressor cycling` sensor. Without a flow reading, the alert keeps the generic list of causes.

### Changed
- Every Modbus register now declares a **codec** that decodes what is read and encodes what is written (#534), picked from the register's documented type: signed, unsigned, tenths, or a closed list of values. Nothing is read or written raw any more, and the conversion functions duplicated across the gateway maps are gone. Developer-facing; the user-visible effects are listed under Fixed.
- **Gateway settings moved to "Reconfigure".** The gateway type, connection details, hardware generation, heat pump model and power supply are now changed from the entry's **Reconfigure** menu item (⋮), which validates the connection, refuses a unit or an outdoor cycle already used by another entry, keeps the entry's history, and does not reload the integration when nothing changed. Gateway values the new connection did not return are no longer carried over from the previous configuration. The **Configure** cog keeps only what is meant to change over time: external sensors, beta features and telemetry, so it no longer walks through the gateway steps first. During setup, the power supply (single or three phase) is now asked on the model step.
- The Modbus TCP connection now lives in its own transport class, separate from the gateway logic, and is the only part of the integration that depends on pymodbus (#519). No change to what the integration reads or writes; this prepares the move to Home Assistant's shared Modbus connection (#419). A request the gateway refuses (write, identity or unit-table read) now logs a `Gateway refused …` warning with the Modbus exception code.
- A write the gateway refuses (Modbus exception response) no longer triggers a reconnection and a second write of the same value (#528): the gateway answered, so the link is fine, and reconnecting cannot fix what made it refuse the command (unconfigured register, out-of-range value, function disabled on the controller). The write still fails and the failure still reaches the UI; the log shows the transport's `Gateway refused write to register <address>` warning, with the Modbus exception code, and an error naming the register, instead of the reconnection sequence. A dropped connection is still reconnected and the read or write retried once, now through one shared policy.

### Fixed
- **The room temperature sent to the heat pump is no longer biased downwards** (#540). The unit applies the room temperature and the room setpoint by half degrees and truncates the rest, so 23.4 °C sent through `hitachi_yutaki.set_room_temperature` or the Room temperature entity was regulated as 23.0 °C, and the heat pump heated as if the room were up to 0.4 °C colder than it was. These values are now written rounded to the nearest half degree (23.4 °C becomes 23.5 °C, 23.2 °C becomes 23.0 °C), and the room temperature read back shows the value the unit applies. Automations that already round to the half degree are unaffected.
- **A temperature of exactly -1 °C is no longer reported as unknown** (#533). The raw value of -1 (`0xFFFF`) was mistaken for a sensor error, so the outdoor, water and refrigerant-circuit temperatures went `unknown` each time they read -1 °C, on all gateways. They now read -1 °C; absent sensors are still detected through their own values (-127, -67).
- Decode negative HC-A evaporating temperatures correctly so that -6 °C no longer appears as 250 °C or skews refrigerant superheat (#582). Home Assistant does not rewrite previously recorded long-term statistics.
- **Electric backup heating no longer distorts heat pump COP measured with a whole-unit power meter** (#426). COP skips readings while the DHW or space heater is active, including recorded history where heater status is available, without bridging the excluded intervals. Compressor-based estimates, energy and cost are unchanged.
- **COP rebuilt from history after a restart now falls back to the compressor estimate while the power meter was unavailable**, as live measurement already did, instead of reusing the meter's last reading.
- **A setting changed while the integration restores values after a reboot is no longer overwritten.** After a gateway or controller reboot the integration writes back the room settings the unit forgot (#511). A command sent from Home Assistant at that moment, such as a new room setpoint or room temperature, could be overwritten by the older value being written back, with no message: the setpoint showed 23.0 °C and the unit kept 21.5 °C. Writes to a gateway now go one at a time, a write-back is dropped when Home Assistant wrote the same setting meanwhile, and a command sent during a write-back is applied after it.
- **A connection drop no longer cuts off a command in flight.** The poll and the commands from Home Assistant share the gateway connection; when a read failed, the reconnection could close the socket while a write was still waiting for its acknowledgement, so the command was sent a second time and could be reported as failed although the unit applied it. Reads, writes, reconnections and closes now run one at a time on each gateway. A write whose connection drops is still sent once more after reconnecting (setting a register twice to the same value is harmless), and this retry policy is now documented.
- **HC-A(16/64)MB: a command is no longer sent to another unit after a gateway reboot** (#476). A write whose connection dropped was sent again as soon as the integration reconnected, without checking which unit now sat at the entry's address; after a reboot that shifted the units, the command could reach another heat pump. The write is now retried only once the unit is confirmed on the new connection, and reported as failed otherwise.
- **HC-A(16/64)MB: readings are withheld after a reconnection even when the unit could never be checked** (#476). When the very first unit check after setup could not be made, every later reconnection published its readings unchecked. The first readings still stand on the setup binding, so setup is not blocked, but readings from a new connection whose unit cannot be checked are now withheld like after a successful check.
- **A setting changed right after a gateway reboot is no longer overwritten by the value restored** (#511). A command sent from Home Assistant while the poll that found the setting lost was still checking the unit was written, then overwritten by the older value written back. The command now withdraws that write-back.
- **Unloading the integration no longer leaves a connection open on the gateway.** A poll still in flight when the entry unloaded reopened the Modbus connection after it was closed, leaving an orphan connection on gateways that accept only a few. A closed connection now stays closed.
- **HC-A(16/64)MB: another unit's data is no longer published after a gateway reboot** (#476). When the gateway rebooted between two polls less than a minute apart, the integration reconnected on its own in the middle of the read and skipped the unit check, which only ran once a minute or after a failed poll. If a unit missing at re-enumeration had shifted the others, the entry then showed, for up to a minute, the readings of the unit now sitting at its address. Every new connection, including one reopened silently in the middle of a read, now triggers the unit check before anything is published: a unit that moved reloads the entry as before, and readings whose unit cannot be checked right after a reconnection are withheld until the next poll confirms it.
- **A command the heat pump did not apply is now reported as an error instead of looking successful.** Changing a climate entity's mode, target temperature, room temperature or preset, turning the water heater on or off or changing its operation mode or temperature, toggling a switch and pressing the anti-legionella button no longer pass silently when the gateway refuses or does not answer the write: the action fails with a translated message and the entity shows the state the heat pump actually reports. A command made of several writes (switching a circuit on then changing the operating mode, switching DHW on then enabling high demand) stops at the first refused write and says which part was already applied. Selects and numbers already raised; their messages are now translated too.
- **`climate.set_temperature` with an `hvac_mode` now applies the mode**. The mode was ignored, so `set_temperature(temperature=20, hvac_mode=off)` changed the setpoint and left the circuit running. The mode is now applied first, through the same writes as `climate.set_hvac_mode`, then the temperature, and a failure of either is reported.
- **Turning telemetry off now stops every send at once.** Saving the options writes the new consent first and reloads the entry afterwards, but the senders built at setup still held the old answer: the unload flush of that reload sent the buffered metrics backlog anyway, a retry already scheduled could go out, and the fleet ping could still be sent after both telemetry and the ping were turned off. Every send (metrics, installation info, register snapshot, fleet ping, the unload flush and each retry) now checks the entry's current options right before it leaves, and a payload withheld this way is dropped rather than retried.
- **Reloading the integration no longer sends a second fleet ping the same day.** A reload while the daily ping was in flight started a new pinger that did not know about it, so the instance was counted twice that day. The day is now claimed before the ping leaves, in a record that outlives the reload; a ping interrupted by a reload or a shutdown counts as sent, so a day may be missed but is never counted twice.
- **Telemetry sends no longer outlive their config entry.** The installation info and register snapshot send, and the periodic and catch-up metrics flushes, now run as background tasks of the config entry, so unloading or reloading it cancels them instead of letting them keep retrying with the previous configuration.
- **The final telemetry flush at unload no longer races a periodic flush.** Home Assistant cancels an entry's background tasks only after the entry has unloaded, so a periodic flush still in flight ran beside the final unload flush: two sends at once on an endpoint that accepts one per minute, and the points of the periodic flush, put back once it was cancelled, were silently lost. The unload now stops the periodic flushes first, waits for the one in flight to put its points back, then sends them once.
- **The COP no longer stays "optimal" on stale samples.** Samples were only dropped from the 30-minute window when a new one came in, so once the compressor stopped, the COP sensors kept their last value and quality for hours. Both are now evaluated against the current time on every poll, and expire with their samples.
- **An expired short-cycling alert no longer comes back after a restart.** After a Home Assistant restart or a re-enable of the detector, an alert that had gone stale (14 days without a valid heating day) stayed displayed until the next midnight. It is now dropped on the first poll.
- **The "connection error" repair issue clears as soon as the gateway answers again**, even while it is still initializing or desynchronized from the heat pump, instead of waiting for the first fully successful poll.
- **The "settings not restored" repair issue clears as soon as you set the value yourself** from Home Assistant, instead of on the next poll.
- **A stopped compressor no longer adds thermal energy.** After the compressor stops, only the inertia of what it was producing is counted, until the water ΔT falls inside a 0.5 K deadband. Then nothing is counted in either direction until it restarts. Before, a water ΔT that inverted while the compressor was off (e.g. the circuit cooling down after a heating cycle) was added to the cooling energy, a thermistor offset of a few tenths of a degree could keep adding heating energy for hours, and after a Home Assistant restart with the compressor off any ΔT was counted.
- **A climate entity no longer shows "heating" when the unit's activity cannot be read.** When the operation state is unreadable or undocumented while the compressor runs, the climate entity now reports no current action instead of falling back to the selected heat or cool mode: the unit may be producing DHW or heating the pool. The same applies when the circuit power cannot be read.
- The defrost guard no longer reuses the direction (heating or cooling) learned during a previous defrost when the current one starts without a water ΔT, and treats a ΔT within 0.5 K as unknown. In both cases it now waits for its 5-minute timeout before trusting the measurements again.
- **HC-A(16/64)MB: a gateway without heat pump data no longer reports the "auto" mode.** Its empty reading (`0xFFFF`) was decoded as auto; the mode is now unknown until a real one is read.
- **A garbage reading no longer shows up as a value.** Switches and modes only accept the values the gateway documents, anything else now reads as unknown (e.g. a unit mode of 65472 seen in the field); a reading of 65535 on a frequency, a current or a valve opening also reads as unknown instead of 65535.
- **An invalid value is refused instead of written.** A water law (OTC) method the gateway does not know used to be written as "disabled"; any value a register cannot hold now fails the write, with an error naming the register.
- **Reconnection after a broken connection.** If the old socket still reported itself open but failed to close, every reconnection attempt stopped before opening a new connection, and since the old one was never replaced the integration could stay disconnected until it was reloaded. The broken socket is now discarded and replaced.
- Use Home Assistant's native temperature API for climate and water heater entities to clear the deprecation warnings (#573). Home Assistant 2025.1 and later remain supported.

## [2.4.0] - 2026-11-06

This release restores the external room sensor and room target that a gateway or controller reboot clears, hides the false 0 readings and raises a repair issue while the heat pump reports an alarm, and adds three diagnostics from registers the gateways already document (central control mode, mixing valve position, S80 secondary expansion valve).

### Added
- **Three diagnostics from registers the gateways already document.** A `Central Control Mode` ENUM sensor on the Gateway device (local / air / water / full, the LCD's central mode: in `local` the unit ignores Modbus writes), read from ATW-MBS-02 `1088` (Before Line-up 2016 `1073`) and, new on that map, HC-A(16/64)MB offset `139`. A `Mixing Valve Position` sensor on the Circuit 2 device ("MVP" register, ATW-MBS-02 `1216` / Before Line-up 2016 `1215` / HC-A(16/64)MB offset `160`), disabled by default: the gateway reports `0` rather than a sentinel when no mixing kit is fitted, so its presence cannot be detected and owners of a kit enable the sensor themselves. A Yutaki S80 sensor for a value the integration already polled but never showed, disabled by default: `Secondary Compressor Expansion Valve Opening`. New read-only data key `circuit2_mixing_valve_position`.
- **Repair issue while the heat pump reports an alarm** (#457). It names the alarm code and when Home Assistant first saw it, and clears by itself once the unit no longer reports it. Alarm 03 (lost contact with the outdoor unit) gets its own text: what it means, what to check, and why the outdoor sensors go unavailable.

### Changed
- The **compressor short-cycling** repair issue explains what short cycling almost always means (the heating circuit cannot absorb the unit's minimum output) and lists **too few open emitters** (thermostatic radiator valves or zone valves that close) as a cause. The heating curve stays the first thing to try but is no longer presented as the strongest correlation measured on the fleet, which a corrected analysis did not confirm.

### Fixed
- **External room sensor and room target lost after a reboot** (#511): a reboot of the ATW-MBS-02 clears the circuit's External room sensor switch, so the heat pump silently fell back to its water law; a reboot of the controller board zeroes the room target, so it stopped heating; a building-wide power cut does both. The integration now remembers the last value of each (what you set from Home Assistant, or the last valid reading) across restarts and writes it back after the next successful poll, once the gateway has resynchronized: a room temperature the reboot zeroed is seeded with the target, as when you turn the switch on by hand (the heat pump idles instead of heating on 0 °C), then the target, then the switch, each step once the unit has confirmed the previous one. A switch turned off from Home Assistant stays off. When a value cannot be restored (no known value, or three unsuccessful attempts) the integration raises a repair issue, which clears once the values read right; fixing the issue retries the write-back, and raises it again if the values still do not stick. The real room temperature comes back with whatever feeds it.
- **Outdoor sensors no longer show a false 0 while the outdoor unit is unreachable** (#457). On alarm 03 the indoor unit reports 0 for every reading it relays from the outdoor unit; the outdoor temperature and the outdoor-side compressor data (discharge and evaporator temperatures, outdoor expansion valve, frequency, current) at 0 now show as unavailable during that alarm. A non-zero outdoor temperature, from an auxiliary sensor wired to the indoor unit, is kept.
- The **Alarm** sensor's `code` attribute was shown even without an alarm, set to the alarm's internal key rather than its number. It now carries the numeric code and only appears while the unit reports an alarm.

## [2.3.0] - 2026-10-28

### Added
- **Firmware versions in the device info.** The Control Unit device shows the heat pump's software numbers as its firmware version (`PCB H-0289 / LCD H-0272`, the notation of the LCD controller's About → System Information screen), read from the gateway's "Software PCB" / "Software LCD" registers (ATW-MBS-02 `1095`/`1096`, Before Line-up 2016 `1085`/`1084`, HC-A(16/64)MB offsets `146`/`147`). On the Before Line-up 2016 map the Gateway device also shows the ATW-MBS-02's own hardware and software version numbers (`hw_version` / `sw_version`, status registers `1081` / `1082`); the Line-up 2016 map and HC-A(16/64)MB do not document an equivalent. New read-only data keys `software_pcb`, `software_lcd`, `gateway_hw_version` and `gateway_sw_version`; no new entity.

- **Room temperature** number on each circuit: the room temperature Home Assistant reports to the heat pump, in 0.5 °C steps, the same register as the `set_room_temperature` action, which stays for automations with their own logic. The number is unavailable while the circuit's **External room sensor** switch is off, since the heat pump would ignore the value, and a refused write now raises an error instead of passing silently. Turning the switch on first seeds the room temperature with the circuit's setpoint, so the unit stays idle until Home Assistant writes the real value rather than regulating on whatever the register held; re-enabling an already enabled switch leaves the room value alone. The switch is not gated on the room-thermostat bits of `system_config`: a field test on an S80 with a bound wireless thermostat and central control in Air mode showed the flag is inert there, the unit regulates on the Modbus room value either way (#137).
- **Room regulation notice**: when a heating circuit reports no Hitachi room thermostat and its External room sensor switch is off, a one-time repair notice explains that the heat pump runs on its water law, and how to let Home Assistant provide the room temperature. It writes nothing to the unit, clears on its own once the switch is on, and does not come back once confirmed.

### Fixed

- The circuit **Thermostat** switch was never created on any gateway: its visibility read a `circuit{id}_thermostat_available` data key that nothing produced, so the gateway's "Thermostat Available" flag was unreachable from the UI. It is replaced by the **External room sensor** switch above, created wherever the gateway map can write the flag, like the eco-mode switch (every map for circuit 1; before Line-up 2016 the flag is global, so circuit 1 only). A `0xFFFF` garbage read of the flag is filtered on every map instead of reporting the external room sensor as enabled (#338).

## [2.2.0] - 2026-10-25

This release adds two opt-in preventive-maintenance detectors (slow refrigerant charge loss and compressor short cycling), an anonymous daily fleet ping with public statistics, and per-entry diagnostics. It makes HC-A(16/64)MB multi-unit installations robust to unit renumbering, fixes several energy accounting errors (power sensor ignored at 0 A, under-counted consumption at slow polling, negative daily statistics, zero after restart), reads ATW-MBS-02 settings from STATUS registers, and stops written settings from bouncing back for 15-20 s. It is ready for Home Assistant 2026.11.

### Added
- **Refrigerant charge-loss detection (beta, opt-in)**: a local early warning for a slow refrigerant charge loss, built from the compressor signals the integration already reads. A diagnostic sensor `Refrigerant Charge Status` (`learning`/`ok`/`watch`/`alert`, Primary Compressor device) tracks the joint drift of the gas-line superheat (`Tg − Te`) and the outdoor expansion-valve opening (`EVO`) against a per-installation baseline learned over about two weeks of heating; `EVO` is only compared at equivalent outdoor temperature. A repair issue is raised when the alert persists for several days: it clears on recovery in season, is annotated as stale (`last_valid_day` / `days_since_valid_data`) when frozen at the end of the heating season, and offers a "circuit was serviced" fix that resets the baseline, as does the `Reset Refrigerant Baseline` button. Plausibility bounds live per heat-pump profile. Advisory only: it complements and does not replace the mandatory F-Gas inspection, and an alert is a hint to look closer, not a diagnosis. Off by default; not available on the Yutampo R32 (#310, #393).
- **Compressor short-cycling detection (beta, opt-in)**: a diagnostic sensor warns when the compressor starts and stops too often in space heating, which wears it out and costs seasonal efficiency (heating curve too high, too little buffer volume, oversized unit). A day is faulted when the compressor reaches at least 6 starts within an hour *and* a median cycle period at or under 15 minutes; three faulted days raise a repair issue that clears on its own and expires after two weeks without a heating day. Thresholds were calibrated on the anonymous telemetry archive: the usual "3 starts per hour" rule flags about a third of real installations. No learned baseline, since short cycling is a stable state rather than a drift. Off by default; available on every profile.
- "Advanced features (beta)" panel, in the setup flow and the integration options, with a **"Preventive maintenance" section holding one consent toggle per detector**. Existing installations on a capable profile get a one-time notification offering the refrigerant detector.
- **Anonymous daily fleet ping** (#468), separate from telemetry and with its own setting. Once a day, one tiny payload per Home Assistant instance: integration and Home Assistant versions, Köppen climate zone (computed locally), and the model, gateway and capabilities of each heat pump. No identifier, no location, no measurement. On by default, turned off from the integration options (telemetry On implies it); a one-time repair notice presents it. Aggregated results are public, one chart per attribute: [fleet stats](https://alepee.github.io/hass-hitachi_yutaki/fleet-stats.html).
- Telemetry (when enabled) reports whether each preventive-maintenance detector is on, how often the refrigerant baseline was reset and whether a detector's repair issue was ignored; detector verdicts are part of the metrics. Nothing changes in the fleet ping.
- Diagnostics download for each entry (device page, "Download diagnostics"): settings with the gateway address removed, the last poll, and, on an HC-A(16/64)MB gateway, which unit the entry is bound to (#476).
- Repair issue when the gateway answers but receives no data from the heat pump (every register reads `0xFFFF`), asking to check that the whole system is powered on and connected (#404).
- Catalan translation, open for review on [Weblate](https://hosted.weblate.org/engage/hass-hitachi_yutaki/).

### Changed
- Compressor cycle, run and rest times show the median of recent cycles instead of the mean, ignore stops longer than 60 minutes (standby), and are rebuilt from the last 48 hours after a restart instead of 6. A long standby no longer makes the cycle time jump from ~13 to ~50 min for hours.
- Written settings (switch, select, number, climate, water heater) are published immediately. The gateway's STATUS registers only reflect a write once it has travelled over H-LINK and back, so the value used to revert for 15-20 s; stale reads of that key are now ignored for up to 30 s, and a refused command still reverts after that (#322).
- `thermal_energy_heating_daily` and `thermal_energy_cooling_daily` use `state_class: total_increasing`. With `total`, each midnight reset was recorded as negative production, so their long-term statistics and the Energy dashboard drifted around zero. Existing statistics keep their history.
- Telemetry on multi-gateway installations: each entry sends its own `device_hash`, so units no longer share one rate-limit budget nor overwrite each other's archives. Requests are bounded in bytes, the buffer holds 30 minutes at any poll cadence, failed sends are re-queued instead of dropped, a backlog drains through a catch-up flush, and unloading no longer waits on an unreachable endpoint (#395).
- Docs: `electrical_power` and `power_consumption` are documented as compressor-only estimates (`P ≈ U × I × cosφ`) unless a Power Sensor is configured (#373).
- Gateway capabilities, transport metadata and errors stay behind the API boundary; energy/cost accumulation, time dependencies and maintenance alert decisions go through domain services.

### Fixed
- ATW-MBS-02: settings are read from STATUS registers instead of CONTROL, which only reflect what was last commanded. Fixes silent divergences when the unit overrides a setpoint (anti-legionella, OTC adjustment, central control) on both Line-up 2016 and Before Line-up 2016 maps (#293, #295).
- A configured Power Sensor (`power_entity`) is read even when the compressor reports 0 A. Standby draw was never counted, and where the gateway always reports 0 A (HC-A(16/64)MB secondary refrigerant cycle) `electrical_power`, `power_consumption` and `electricity_cost` were stuck at 0 (#403).
- `power_consumption` and `electricity_cost` no longer under-count at polling intervals above 10 s (down to about 1% at 20 s): the gap tolerance now derives from the configured interval, and a longer gap is clamped instead of dropped (#403).
- `power_consumption`, `electricity_cost` and the `thermal_energy_*` totals no longer publish `0.0` for one poll after a restart or reload, which statistics read as a meter reset and re-added the whole total to `sum` (#432).
- Setup is deferred while the gateway is not ready (H-LINK initializing or desynchronized) instead of creating devices without entities until a manual reload; a garbage `system_config` (`0xFFFF`) no longer creates phantom Circuit 2, DHW and Pool devices; a circuit, DHW or pool device the heat pump no longer declares can be deleted (#404).
- HC-A(16/64)MB: each entry stays bound to its own heat pump when the gateway renumbers its units, by recording the unit's outdoor cycle and indoor address; if the unit is missing the entry waits with a repair issue instead of reading another unit. Adding a unit on an outdoor cycle already used by another entry is refused, and a unit is no longer wrongly refused as "already configured". Existing entries migrate on their own (#404, #476).
- Operating-mode selectors only offer modes the gateway can write, and circuit climate activity follows the actual operation state, including idle circuits while the unit produces domestic hot water.
- COP history replay uses the same rules as live measurements, and energy integration is protected against backward clock steps.
- Setup no longer fails on Home Assistant 2026.11, which removes the restore-state cache used to restore the energy, electricity cost and thermal energy totals (#458).
- No more deprecated `via_device` warning at startup on Home Assistant 2026.9 and later.
- Repair issues left behind by a removed entry can be dismissed, and removing an entry now deletes its stored detector state and repair issues. Removing the last entry also clears the domain-wide issues (connection error, desync, initializing), including on Home Assistant 2025.1 (#385, #409).
- A crash in a post-poll stage (derived metrics, telemetry, repair update) is logged as an integration bug instead of being reported as a gateway `connection_error` that made every entity unavailable (#386).
- Dutch: clearer power setup titles, and the refrigerant alert state reads "Waarschuwing" instead of the heat pump's "Alarm".
- Telemetry backend: an R2 archive is written even when the database insert fails (#284).

## [2.1.6] - 2026-07-21

### Added
- ATW-MBS-02 (Before Line-up 2016): ECO mode support. Unlike the 2016+ line-up where ECO is controlled per circuit, pre-2016 units expose a single global "Space mode" toggle (address 1027, read/write on the same address) and a single global ECO offset (STATUS 1090 / CONTROL 1030, range 1~10) shared by all circuits. They surface as a new ECO Mode switch and Eco Offset number on the Control Unit device, created only when the active register map defines these registers (#253).

### Fixed
- CI/tooling: raised `requires-python` from `>=3.13` to `>=3.13.2`, which collapses a stale `uv.lock` resolution fork. Because `>=3.13` allowed 3.13.0/3.13.1, the resolver forked to an ancient `homeassistant 2024.1.5` (which we never support -- our floor is 2025.1.0) that pinned `orjson==3.9.9`; that sdist fails to build under recent `uv`, so any lockfile-regenerating dependency PR broke on the lint/test jobs. The lock is now single-version.
- Yutampo R32: stop creating entities for hardware a DHW-only unit does not have. The ATW-MBS-02 gateway reports a constant `0` (not a sentinel) for the space-heating water circuit (`water_inlet/outlet/2/3/target_temp`, `water_flow`, `pump_speed`, pump 1/2/3), the heating thermal meters (`thermal_power_heating`, `thermal_energy_heating_daily/total`) and the extended compressor sensors (gas `Tg` / liquid `Ti` temperatures, indoor/outdoor expansion valve openings), so those readings could not be filtered by value and surfaced as permanently `unavailable`/`0` entities. These are now gated on two new profile capabilities — `supports_water_circuit` and `supports_extended_compressor_sensors` — both `False` for the Yutampo R32 (confirmed against the anonymized telemetry fleet). The core compressor sensors (frequency, current, discharge `Td`, evaporator `Te`) and the DHW entities are unaffected (#365).
- Compressor timing: `Compressor rest time` (and run/cycle time) could report a negative value. When Recorder-replayed states (local wall-clock) interleaved with live `datetime.now()` readings across a clock/DST shift, an off→on transition could compute a negative duration and average it in. Negative durations are now discarded while the state transition is still recorded (#365).

### Changed
- Yutampo R32 upgrade note (release note action required): existing Yutampo installations already have the now-removed water-circuit and extended-compressor entities registered. Home Assistant does not delete them automatically, so after upgrading they linger in the entity registry as restored `unavailable` entries. Affected users should delete them manually (Settings > Devices & Services > the entity > Delete) to clear dead references in dashboards, the Energy configuration and automations. New installations are unaffected (#365).
- CI/tooling: Dependabot now ignores `zeroconf`, a transitive dependency pinned exactly by Home Assistant (`==0.148.0`); bumping it independently forces the resolver to backtrack HA and can never merge.
- Docs: refreshed the HC-A(8/16/64)MB datasheet to the official PMML0351 rev.6 (04/2026) and corrected the outdoor-unit register addressing in `docs/gateway/hc-a-mb.md`. The outdoor block is keyed on the **outdoor unit refrigerant cycle** (`30000 + (Cycle × 100) + offset`), not the indoor `Modbus_Id` — the previous `5000 + (Modbus_Id × 200)` formula was wrong (groundwork for #353).

## [2.1.5] - 2026-06-30

### Added
- Logging: the gateway now logs an explicit recovery line (with the real not-ready duration) when its `system_state` transitions back from initializing/desynchronized to synchronized. Previously the recovery was silent in the Modbus layer, so the full outage window (and its true length) was not visible in the logs; only the "not ready" detection and the periodic "still not ready" reminders were. This makes it possible to measure the actual desync windows directly from Home Assistant's logs (#356).

## [2.1.4] - 2026-06-03

### Added
- Telemetry backend: `backend/grafana/koppen-zones.geojson`, a simplified Köppen-Geiger climate-zone polygon set (29 classes, polar `EF`/`ET` excluded, keyed by `CODE`/`name`) for a climate-zone choropleth panel on the fleet-inventory Grafana dashboard. Active zones are painted with their canonical Köppen family colours (the install count shows in the tooltip and as a per-zone label); zones with no installs stay a neutral, theme-aware grey. Provenance and the `mapshaper` regeneration command are documented in the dashboard design doc.

### Fixed
- COP: fix electrical power double-counting on S80 units when a whole-unit power meter (`power_entity`) is configured. The derived-metrics calculator was called once per compressor and the results summed; with a power meter each call returns the *total* unit power, so the sum was ~2x the real consumption and COP was roughly halved. Electrical power is now computed with a single calculator call using the summed compressor current, which is correct for both the measured-power path (whole unit returned once) and the I×U estimate (`U×(I1+I2) == U×I1 + U×I2`) (#316).
- COP: fix incorrect COP reconstruction on restart for installations using a whole-unit power meter. During Recorder rehydration every replayed point was stamped with a single live `power_entity` reading captured at startup, instead of each point's own historical value. Rehydration now fetches the historical `power_entity` (and `voltage_entity`) from the Recorder and reconstructs the electrical power per point at its own timestamp (falling back to the per-point I×U estimate when no power meter is configured), matching how historical water temperatures are already replayed (#316).
- Setup: when the first refresh is tolerated through `gateway_not_ready` (#303/#307), the gateway's live `system_config` is unavailable (register data is empty), so live capability flags all read `False`. Setup now keeps using the persisted `system_config` (#308) in that case instead of the empty live data. This fixes two regressions: (1) COP services seeded from the persisted capabilities are no longer destroyed by a spurious live-vs-persisted mismatch re-init, and (2) DHW, Pool and Circuit 1/2 devices are now registered from the persisted capabilities instead of silently disappearing until a later reload hits a successful poll. When the first refresh succeeds, live capabilities remain authoritative and behaviour is unchanged (#317).
- ATW-MBS-02 (Before Line-up 2016): the "Room Thermostat available" flag is a single global register (address 1029), not a per-circuit control as on the 2016 line-up. The pre-2016 map previously defined `circuit2_thermostat` at the same address 1029 as `circuit1_thermostat`, so toggling circuit 2 silently rewrote the global flag (and shadowed circuit 1). The duplicate `circuit2_thermostat` key has been removed; the flag is now modelled once as `circuit1_thermostat` (#318).
- COP: the measurement-interval timer was advanced before sensor inputs were validated. A transient `None` on water inlet/outlet temperature, water flow or compressor current advanced the timer then returned early, so the next complete poll arriving within the measurement interval was rejected by the interval gate. This dropped valid measurements and degraded COP accuracy/quality. The timer now advances only after a complete, valid measurement is attempted (#319).
- Sensors that report a `0xFFFF` sensor-error (e.g. outdoor, water inlet/target temperatures, water flow, compressor temperatures/pressures) now correctly become unavailable instead of retaining their last good value forever. Previously, a register that went to `0xFFFF` with no configured fallback deserialized to `None` and was silently kept in the data cache; the entity kept reporting a frozen reading. A post-deserialization `None` (after any fallback attempt) now clears the stored value, consistent with the existing sentinel-filtered handling (#320).
- Climate: the HVAC action (heating/cooling indicator on the thermostat card) now resolves correctly when the unit operating mode is `auto`. Previously the card showed "unknown" while the heat pump was actively running, because only explicit `heat`/`cool` modes were mapped. The running direction is now derived from the STATUS `operation_state` register (`heat_thermo_on`/`cool_thermo_on`); `off`/`defrosting`/`idle` behaviour is unchanged (#321).
- Switch entities: a failed Modbus write no longer leaves the UI showing the wrong state. The base switch now honours the boolean success flag returned by `set_fn`: on failure it logs a warning and requests a refresh so the entity reverts to the real device state, instead of unconditionally applying an optimistic value. Toggling a switch before the first successful poll (`coordinator.data` is `None`) no longer raises `TypeError`, since state is re-synced via `async_request_refresh()` rather than a subscript-assign into `coordinator.data` (#322).
- Options flow: allow clearing a previously-configured optional external sensor (voltage, power, energy, water inlet/outlet temperature, electricity price). Clearing a selector left the field omitted from the submitted input, and the schema's `default=` re-applied the old value, so a configured sensor could never be unset. The sensors step now pre-fills via `suggested_value` and cleared optional sensor keys are reconciled out of the merged entry data (#323).
- Telemetry backend (Cloudflare Worker): a transient R2 outage no longer consumes the per-instance rate-limit slot. The Worker now performs a read-only rate-limit check before archiving and only commits the 60s marker *after* a successful R2 write. Previously, the marker was set before archiving, so when R2 returned a 502 the client's retry within the next minute was rejected with 429, turning a recoverable outage into guaranteed telemetry loss for that `(instance_hash, type)`. Deploy with `cd backend/worker && npx wrangler deploy` (#324).
- Reconfigure flow: the gateway variant selector now defaults to the variant already stored in the config entry when auto-detection fails, instead of resetting to no selection and forcing the user to re-pick it (#325).

## [2.1.3] - 2026-05-29

### Fixed
- Options/reconfigure flow: fill missing translations in `translations/en.json`, `translations/fr.json`, `translations/nl.json` and `translations/ro.json` so the connection step shows translated error messages and field labels (`name`, `scan_interval`) instead of raw keys like `gateway_not_ready`. Both ATW-MBS-02 and HC-A(16/64)MB connection steps now mirror the initial setup flow (#302).
- Setup: tolerate a transient `gateway_not_ready` (Modbus TCP up, H-LINK still initializing after a gateway power-cycle) during entry setup/reload. Previously a duplicate `async_config_entry_first_refresh()` call re-raised `ConfigEntryNotReady` and produced a "Setup failed, will retry" banner even though the gateway was simply in its H-LINK initialization window. Setup now completes; entities are `unavailable` until the next successful poll. Genuine connection failures (TCP unreachable, other Modbus errors) still raise `ConfigEntryNotReady` so HA's standard retry mechanism applies (#303).

### Changed
- Config flow: preserve user-typed values (host, port, slave, name, scan interval, gateway variant) when a provider step fails validation (`cannot_connect`, `gateway_not_ready`, `invalid_slave`, ...). Applies to both initial setup and reconfigure/options flows, for ATW-MBS-02 and HC-A(16/64)MB providers. Previously, fields were reset to defaults on every retry (#304).
- Persist the gateway `system_config` (capability bitfield) in the config entry data on every successful refresh. At setup time, COP services for cooling, DHW and pool are now initialised from this persisted value *before* the first refresh, so they survive a reload that hits `gateway_not_ready` during the gateway's H-LINK init window. Existing installations get the value populated on their next successful poll; until then the previous (post-refresh) behaviour applies as a fallback (#308).

## [2.1.2] - 2026-05-28

### Fixed
- Config flow: surface a clear `gateway_not_ready` error (with H-LINK troubleshooting hints) instead of crashing with `TypeError` when the gateway reports an unhealthy `system_state` (initializing or desynchronized) during integration setup. Affects both ATW-MBS-02 and HC-A(16/64)MB providers. Regression introduced in 2.1.0-beta.2 (#260): the new short-circuit in `read_values` was not propagated to the config providers (#300, #301).

### Changed
- `ReadResult` enum and `read_values` now document the contract explicitly: callers MUST check the return value before consuming `read_value()` output, since `GATEWAY_NOT_READY` short-circuits before populating internal data.
- `decode_config` defensively coerces a missing/None `system_config` to `0` instead of raising, so an upstream contract violation degrades to "no modules detected" rather than crashing.

## [2.1.1] - 2026-05-25

### Added
- Telemetry backend: fleet-inventory dashboard. The Worker now mirrors each `installation` payload into Cloudflare Workers Analytics Engine (dataset `hitachi_installations`), feeding a Grafana dashboard that shows active integration/HA versions, heat-pump profiles, gateway types, and configuration flags (cooling, DHW, pool, S80, circuits, power supply) plus per-installation drill-down by anonymous hash. R2 remains the single permanent archive. The integration re-sends the (anonymous) installation payload once per day so the dashboard's 90-day window reflects the active fleet.

### Changed
- Telemetry backend: Cloudflare R2 is now the single source of truth. The Worker no longer dual-writes to TimescaleDB / TigerData; the `pg` driver, `db.ts` module, and Hyperdrive binding have been removed. R2 partitioning (`metrics/year=YYYY/month=MM/day=DD/`) is unchanged. Notebooks should consume the JSON archive directly via DuckDB + httpfs.
- Dev tooling: bump `ruff` from 0.15.11 to 0.15.14 (#287, #294, #297)

### Fixed
- ATW-MBS-02: read R/W registers from STATUS addresses instead of CONTROL. The CONTROL range only reflects what was last commanded; STATUS reflects what the unit is actually using. This fixes silent divergences when the unit internally overrides a setpoint (anti-legionella cycle, OTC adjustment, central-control conflict). Affects both Line-up 2016 (29 keys) and Before Line-up 2016 (19 keys) maps. Writes still target CONTROL via the existing `write_address` mechanism, mirroring the HC-A(16/64)MB pattern. Likely root cause of the DHW reference temperature jumping reported in #293 (#295)
- Telemetry backend: parallelize TigerData and R2 writes via `Promise.allSettled` so that an R2 archive is performed even when the TigerData insert fails. Previously the R2 archive was only attempted after a successful database write, which meant payloads received during a TigerData outage were lost. The endpoint now returns `202` when at least one sink succeeds, and `502 Bad Gateway` only when both upstream sinks fail (#284)

## [2.1.0] - 2026-04-24

This release adds support for pre-2016 ATW-MBS-02 gateways (Gen 1 Yutaki S/S Combi), an opt-in anonymous telemetry system to grow realistic test fixtures across all heat pump models, and an electricity cost estimation feature. Internally, derived metrics (COP, thermal/electrical power, compressor timing) are now centralized in a single adapter, fixing COP accuracy for S80 cascade installations.

### Added
- Support for Before Line-up 2016 ATW-MBS-02 gateway — Gen 1 Yutaki S and S Combi units with full read/write support (#248)
- Gateway variant system — config flow asks for hardware generation with auto-detection after connection
- Interactive model decoder tool to identify hardware generation (`docs/tools/model-decoder.html`)
- Scanner auto-detection and annotation for before-2016 units
- Model nomenclature reference documentation (`docs/reference/model-nomenclature.md`)
- Config entry migration v2.4 — adds `gateway_variant` field to existing entries
- Anonymous telemetry system (Off / On) — helps build realistic test fixtures for all heat pump models ([Discussion #200](https://github.com/alepee/hass-hitachi_yutaki/discussions/200))
- Telemetry consent step in config flow (options) and repair flow for existing users
- Telemetry diagnostic sensor (`sensor.telemetry_status`) with send tracking attributes
- Backend: Cloudflare Worker (ingestion proxy), TigerData migrations, R2 cold archive
- DHW demand mode diagnostic sensor (standard/high demand) read from STATUS register — disabled by default (#255)
- Electricity cost estimation sensor — configure an electricity price entity to track cumulative energy costs (#273)
- Repair flow to onboard existing users to the electricity cost feature (#273)
- `electrical_power` sensor (kW) derived from external power entity or Modbus register (#273)
- Currency-aware descriptions in config/options/repair flows using `{currency}` placeholder (#273)

### Changed
- Refactor config flow to provider-based orchestrator — each gateway declares its own configuration steps via `GatewayConfigProvider` protocol, eliminating all gateway-specific conditionals from `config_flow.py`
- **DerivedMetricsAdapter** — COP, thermal power, electrical power, and compressor timing are now computed centrally in `adapters/derived_metrics.py` before entities and telemetry consume the data. COP now uses the external power entity when configured.
- **Dict-based telemetry** — `MetricPoint` dataclass (60+ fields) replaced with plain dicts. Adding a new data key to telemetry requires zero code changes. Client-side daily stats aggregation removed (server-side TimescaleDB continuous aggregate is the source of truth).
- Entities COP, thermal, and timing simplified from complex subclasses (~590 lines) to simple `value_fn` readers
- `power_consumption` sensor now reads from `DerivedMetricsAdapter` like all other derived sensors (#273)
- Entity recategorization: sensors vs diagnostic (#273)
- Reorganize gateway tests to mirror source structure (`tests/api/modbus/`)
- Grafana dashboard queries migrated to JSONB with `time_bucket` sampling for performance

### Fixed
- Cooling OTC compensation method showing "Unknown" and not settable on ATW-MBS-02 (#239)
- Entities depending on missing registers (eco mode, DHW boost/high demand) are now hidden automatically on gateways that lack them
- Gateway sync state sensor showing raw integer instead of translated string during initializing/desynchronized states (#254)
- Entities remaining "available" with stale data when gateway is stuck in initializing state (#254)
- Log spam reduced from ~685 identical warnings to periodic reminders every 5 minutes during extended gateway sync issues (#254)
- Adaptive polling backoff (5s → 10s → ... → 300s max) when gateway is not ready, reducing unnecessary Modbus traffic (#254)
- COP telemetry was wrong for S80 cascade (8.2 avg vs 1.32 in HA) — now uses same calculation path as HA entities
- Gateway sentinel filtering — Modbus sentinel values (-127, -67) for absent sensors are now filtered at the gateway layer instead of propagating to entities and telemetry (#272)
- Module gating — unconfigured modules (DHW, pool, circuit 2) no longer leak default register values into data and telemetry (#272)
- Remove hardcoded `-127` checks from hydraulic entity conditions (#272)
- Restore accumulated electricity cost on restart (#273)

### Removed
- `MetricPoint`, `DailyStats` dataclasses and client-side aggregator
- `HitachiYutakiCOPSensor`, `HitachiYutakiThermalSensor`, `HitachiYutakiTimingSensor` subclasses
- `power_consumption` sensor `source` attribute — energy source selection is now internal to the adapter (#273)

## [2.0.2] - 2026-03-09

### Fixed
- Remove incorrect tenths conversion on pool target temperature (#233)
- Remove phantom secondary compressor pressure registers at non-existent addresses 1150/1151 (#225)
- Scan interval not editable in reconfiguration flow (options flow missing the field)

### Changed
- Migrated runtime data storage from `hass.data[DOMAIN]` to `ConfigEntry.runtime_data` (modern HA pattern)
- Restructured documentation: unified `docs/` directory, all English, centralized architecture docs
- Slimmed `CLAUDE.md` to rules and conventions only (details moved to `docs/`)
- Slimmed `CONTRIBUTING.md` with pointers to `docs/development/`

### Added
- Water Outlet 2 (Two2) and Water Outlet 3 (Two3) temperature sensors for systems with buffer tanks (#161)
- Local brand assets for HA 2026.3+ brand proxy API
- Base entity module (`entity.py`) for common-modules quality standard
- Documentation for `set_room_temperature` service action
- Quality scale tracking file (`quality_scale.yaml`) for Bronze tier
- Config flow test suite: 12 tests covering user, gateway_config, profile, power, validation, options flow
- `docs/architecture.md`: unified architecture reference (merged 5 sources)
- `docs/development/`: getting started, adding entities, Modbus registers, profiles guides
- `docs/reference/`: entity patterns, domain services, quality scale references
- GitHub issue templates (bug report, feature request) and PR template
- MIT LICENSE file
- CI: test against Python 3.13 and 3.14

### Removed
- `documentation/` directory (content migrated to `docs/`)
- In-code READMEs (`domain/`, `adapters/`, `entities/`) absorbed into `docs/`
- Root `TODO-hc-a-mb-registers.md` (content in gateway docs)

## [2.0.1] - 2026-02-23

### Added
- `CONTRIBUTING.md` with contributor workflow documentation

### Changed
- Config flow: removed unused `dev_mode` option from advanced settings
- Config flow: moved Modbus Device ID from advanced step to gateway configuration step
- Config flow: namespaced Modbus connection keys with `modbus_` prefix (`modbus_host`, `modbus_port`, `modbus_device_id`) to prepare for future non-Modbus gateway support
- Automatic config entry migration (v2.1 → v2.2) renames stored connection keys for existing installations
- Dev tooling: bump `ruff` from 0.13.3 to 0.15.2

### Fixed
- HC-A(16/64)MB outdoor compressor registers mapped to wrong address block (5000+offset instead of 30000+offset), causing discharge temp, evaporator temp, current, frequency, and EVO opening to show as unavailable ([#96](https://github.com/alepee/hass-hitachi_yutaki/issues/96))
- DHW/pool COP calculation used circuit outlet register (1094) instead of HP-level outlet register (1201) — when the 3-way valve redirects to the tank, the circuit register becomes stale, causing zero thermal power and no COP during DHW runs ([#205](https://github.com/alepee/hass-hitachi_yutaki/issues/205))
- Electrical power unit conversion now uses HA's `PowerConverter` instead of a naive `> 50` heuristic ([#182](https://github.com/alepee/hass-hitachi_yutaki/issues/182)) — a heat pump in standby consuming < 50 W was incorrectly interpreted as kW, causing wildly inaccurate COP values
- Dutch (nl) translations updated

## [2.0.0] - 2026-02-12

A major rewrite of the integration with hexagonal architecture, multi-gateway support, and significantly improved accuracy for thermal and COP calculations.

### Highlights

- **Multi-gateway support**: HC-A(16/64)MB alongside ATW-MBS-02
- **Hexagonal architecture**: pure domain layer, testable without Home Assistant
- **Accurate thermal energy**: separate heating/cooling tracking, defrost filtering
- **Seamless migration**: automatic entity migration from v1.9.x with preserved history

### Added
- **HC-A(16/64)MB gateway support** — New Modbus gateway type alongside ATW-MBS-02. Both HC-A16MB and HC-A64MB are protocol-identical (same registers, same features — only the capacity differs: 16 vs 64 indoor units). Introduces a register abstraction layer (`HitachiRegisterMap` ABC) enabling polymorphic gateway support with separate read/write address ranges, unit_id-based address computation, and gateway-specific deserialization
- **Outdoor unit registers for HC-A(16/64)MB gateway** ([#96](https://github.com/alepee/hass-hitachi_yutaki/issues/96)) — Compressor frequency, current, discharge/liquid/gas/evaporator temperatures, and expansion valve openings now available on HC-A-MB gateways
- **New heat pump profiles** — YCC and Yutaki SC Lite profiles for models only available via HC-A(16/64)MB gateway
- **External energy sensor (`energy_entity`)** — New optional configuration to replace the Modbus power consumption register with an external lifetime energy sensor (`device_class=energy`, kWh, `TOTAL_INCREASING`). The `power_consumption` entity exposes a `source` attribute for transparency
- **`set_room_temperature` service** — New entity platform service to write measured room temperature to the heat pump via climate entities, enabling automations when the Modbus thermostat is enabled
- **Operation state numeric attribute** ([#187](https://github.com/alepee/hass-hitachi_yutaki/issues/187)) — Raw Modbus numeric value (0-11) exposed as a `code` attribute for simpler automation logic
- **Conditional circuit climate modes** ([#186](https://github.com/alepee/hass-hitachi_yutaki/issues/186)) — Two-circuit setups expose only `off`/`heat_cool` (power toggle); single-circuit retains full `heat`/`cool`/`auto`/`off` control
- **Complete hexagonal architecture** — Domain layer with pure business logic (zero HA dependencies), adapters layer bridging domain with Home Assistant, 100% testable domain layer
- **Domain-driven entity organization** — Business domain structure (circuit, compressor, control_unit, dhw, gateway, hydraulic, performance, pool, power, thermal) with builder pattern for all entity types
- **Robust Modbus connection recovery** — Exponential backoff retry logic with automatic reconnection on network interruptions ([#118](https://github.com/alepee/hass-hitachi_yutaki/issues/118))
- **Enhanced heat pump profile system** — Explicit hardware capabilities per model (`dhw_min_temp`, `dhw_max_temp`, `max_circuits`, `supports_cooling`, `max_water_outlet_temp`, `supports_high_temperature`)
- **Smart profile auto-detection** — Decentralized detection logic with improved Yutampo R32 and S Combi detection
- **Recorder-based data rehydration** — COP and compressor timing sensors automatically reconstruct history from HA Recorder on startup, eliminating data loss after restarts
- **Separate thermal energy sensors for heating and cooling**:
  - `thermal_power_heating` / `thermal_power_cooling`: Real-time power output
  - `thermal_energy_heating_daily` / `thermal_energy_cooling_daily`: Daily energy (resets at midnight)
  - `thermal_energy_heating_total` / `thermal_energy_cooling_total`: Total cumulative energy
- **Post-cycle thermal inertia tracking** — Thermal energy from system inertia correctly counted after compressor stops
- **Automatic entity migration** — Seamless upgrade from v1.9.x to 2.0.0 with preserved entity history and IDs
- **Functional repair flow** — Dedicated `repairs.py` for 1.9.x → 2.0.0 migration with automatic integration reload
- **Hardware-based unique_id** ([#162](https://github.com/alepee/hass-hitachi_yutaki/issues/162)) — Config entries use gateway hardware identifier (Modbus Input Registers 0-2) instead of IP+slave, preventing duplicates and surviving DHCP changes
- **Annotated Modbus register scanner** — New `scripts/scan_gateway.py` tool with `make scan` target for diagnosing register values across all gateway types, with human-readable annotations and scan reference documentation

### Changed
- **Minimum Home Assistant version** raised to 2025.1.0 to align with `WaterHeaterEntityDescription` component signature
- **Minimum Python version** raised to 3.13
- **CI tests against min and latest HA versions** via matrix (HA 2025.1.0 and latest)
- **Complete platform refactoring** to domain-driven architecture — all platform files act as pure orchestrators
- **Entity organization** moved from technical grouping to business domain grouping
- **Modbus register organization** by logical device for improved clarity
- **Alarm sensor** displays descriptions as state with numeric codes as attributes
- **Storage strategy** — COP and compressor data relies on HA Recorder instead of custom storage
- **Thermal service** split into modular package: `calculators.py`, `accumulator.py`, `service.py`, `constants.py`
- **Thermal energy classification uses operation mode** ([#196](https://github.com/alepee/hass-hitachi_yutaki/discussions/196)) — DHW and pool cycles now force heating classification regardless of ΔT sign, preventing transient negative deltas from being incorrectly counted as cooling energy
- **Sensor subclasses extracted into dedicated package** — `entities/base/sensor.py` split into `entities/base/sensor/` package with specialized subclasses (COP, thermal, timing) for better maintainability
- **Register map factory** extracted into `api/__init__.py`, eliminating duplication
- **⚠️ BREAKING: Thermal energy calculation logic** ([#123](https://github.com/alepee/hass-hitachi_yutaki/issues/123)):
  - Correctly separates heating (ΔT > 0) from cooling (ΔT < 0)
  - Defrost cycles are now filtered (not counted as energy production)
  - Post-cycle lock mechanism prevents counting noise after compressor stops
  - Results in accurate COP calculations (previously inflated by defrost)

### Deprecated
- **⚠️ Old thermal energy sensors** (disabled by default, still available for backward compatibility):
  - `thermal_power` → use `thermal_power_heating` instead
  - `daily_thermal_energy` → use `thermal_energy_heating_daily` instead
  - `total_thermal_energy` → use `thermal_energy_heating_total` instead
  - **Migration required**: Update your Energy Dashboard and automations to use the new sensors

### Removed
- Legacy technical modules and monolithic entity files in favor of domain-specific builders
- Direct entity instantiation replaced with builder pattern
- Legacy services directory
- Redundant climate number entities (target_temp, current_temp) — now handled by climate entity

### Fixed
- **Anti-legionella temperature range** ([#178](https://github.com/alepee/hass-hitachi_yutaki/issues/178)) — DHW anti-legionella target temperature now uses profile-based min/max instead of hardcoded values, respecting each model's actual capabilities
- **COP DHW identical to COP Heating** ([#191](https://github.com/alepee/hass-hitachi_yutaki/issues/191)) — COP sensors now use `operation_state` to differentiate heating, DHW, cooling, and pool cycles
- **Anti-legionella binary sensor** ([#178](https://github.com/alepee/hass-hitachi_yutaki/issues/178)) — Read from STATUS registers instead of CONTROL registers
- **Cooling capability detection** ([#177](https://github.com/alepee/hass-hitachi_yutaki/issues/177)) — Fixed system_config bitmask order regression from v1.9.x
- **OTC cooling serialization for HC-A(16/64)MB** — Correct mapping (Disabled=0, Points=1, Fix=2)
- **Recorder database access warning** — Use recorder executor for database operations
- **Pressure sensor error handling** — `0xFFFF` sentinel check in both gateway register maps
- **Config flow translations** — Added missing translations for gateway/profile selection (EN and FR)
- **Profile detection robustness** — Yutampo R32 `detect()` no longer returns `None` when `has_dhw` is missing
- **Temperature deserialization** — Properly differentiates between tenths and signed 16-bit values
- **Sensor reading accuracy** for secondary compressor current and pressure sensors
- **Unit power switch** "Unknown" state due to inconsistent condition checks
- **COP measurement period** — Fixed negative time span values
- **Legacy entities** — Automatic migration with preserved history

## [1.9.3] - 2025-10-06

### Fixed
- Fixed aberrant COP (Coefficient of Performance) values by implementing comprehensive data validation and intelligent unit detection for power sensors
- Added robust validation for all input parameters: temperature ranges (-10°C to 80°C), water flow rates (0.1 to 10.0 m³/h), temperature differences (0.5 to 30 K), power ranges (0.1 to 50.0 kW thermal, 0.1 to 20.0 kW electrical), and final COP values (0.5 to 8.0)
- Implemented automatic power unit detection (W vs kW) using `unit_of_measurement` attribute with intelligent fallback detection based on value ranges
- Added validation for energy accumulation to prevent calculation errors in COP measurements
- Enhanced debug logging for unit detection, validation failures, and COP calculations

### Changed
- Improved COP calculation accuracy by rejecting invalid data instead of producing incorrect values
- Enhanced support for external power and voltage sensors with automatic unit detection
- Updated power unit handling to seamlessly support both W and kW sensors
- Options flow: avoid providing `default=None` to entity selectors to prevent the UI error "Entity None is neither a valid entity ID nor a valid UUID" when opening Options. ([#109](https://github.com/alepee/hass-hitachi_yutaki/issues/109))
- Options flow: stop storing the `config_entry` on the options flow instance to comply with Home Assistant deprecation and silence the warning that will become an error in 2025.12. ([#109](https://github.com/alepee/hass-hitachi_yutaki/issues/109))
 - CI: update GitHub Actions `actions/setup-python` to v6
 - Dev tooling: bump `ruff` to 0.13.3

## [1.9.2] - 2025-09-05

### Fixed
- Fixed pymodbus compatibility issue with Home Assistant 2025.9.0+ by implementing automatic version detection for the device/slave parameter. The integration now works with both pymodbus < 3.10.0 (using `slave` parameter) and pymodbus >= 3.10.0 (using `device_id` parameter), ensuring compatibility across all Home Assistant versions. ([#97](https://github.com/alepee/hass-hitachi_yutaki/issues/97))

## [1.9.1] - 2025-07-22

### Changed
- Improved error handling in the data update coordinator to consistently create a repair issue in Home Assistant for any Modbus or network communication error.

### Fixed
- Resolved an issue where a loss of IP connectivity to the Modbus gateway could cause the integration to crash or behave unexpectedly. The integration now correctly handles network errors (`OSError`), ensuring that all entities become `unavailable` and properly recover once the connection is restored. ([#76](https://github.com/alepee/hass-hitachi_yutaki/issues/76))

## [1.9.0] - 2025-07-07

### Added
- New sensor to monitor the gateway's synchronization state (`Synchronized`, `Desynchronized`, `Initializing`).
- Pre-flight check during setup and updates to verify gateway synchronization status. This creates a persistent notification ("Repair") if the gateway is desynchronized, guiding the user to resolve the issue.

### Changed
- Improved startup resilience. The integration now caches the heat pump's configuration during the first successful setup. This ensures that all devices and entities are registered during subsequent Home Assistant startups, even if the heat pump is temporarily offline.

### Fixed
- Resolved a critical issue where all integration entities would disappear if the heat pump was offline when Home Assistant started. Entities will now appear as `unavailable` until the connection is restored.

## [1.8.2] - 2025-06-26

### Fixed
- Corrected the HACS installation link in `README.md` to ensure it redirects correctly.

### Changed
- Updated development dependencies, including `ruff` to v0.12.0.

## [1.8.1] - 2025-05-12

### Added
- New "Anti-legionella Cycle" button entity to manually start a high temperature anti-legionella treatment cycle.
- New binary sensor entity (`antilegionella_cycle`) indicating if an anti-legionella cycle is currently running.

### Changed
- Removed unused or redundant Domestic Hot Water (DHW) entities: DHW current temperature sensor, DHW target temperature number, DHW power switch, high demand switch, and periodic anti-legionella switch.
- Improved English and French translations for new entities and advanced configuration (water inlet/outlet temperature entities).

## [1.8.0] - 2025-05-11

### Changed
- The integration now allows configuration with central control modes Air (1), Water (2), or Total (3). Only Local (0) is forbidden.
- Error messages and documentation updated to reflect this change.
- The documentation now recommends using Air (1) mode for most installations.
- Support for Hitachi Yutampo R32 machines (requires 'Total' (3) mode).
- Bump ruff from 0.11.2 to 0.11.8 ([#50](https://github.com/alepee/hass-hitachi_yutaki/pull/50))
- Updated development dependencies and minor fixes.

## [1.7.1] - 2025-03-27

### Changed
- Replaced standard DHW preset with heat pump mode
- Migrated from Pylint to Ruff for code linting
- Updated development dependencies (Ruff to 0.11.2, pre-commit to 4.2.0)

### Added
- Added ffmpeg dependency to development environment

## [1.7.0] - 2025-03-19

### Added
- Implemented WaterHeaterEntity for Domestic Hot Water (DHW) control
- Better integration with Home Assistant UI for water heater controls
- Support for standard operation modes: off, standard, and high demand

## [1.6.1] - 2025-03-10

### Fixed
- Fixed issue with multiple heat pumps not generating unique entity IDs
- Added config entry ID to all entity unique IDs to ensure uniqueness across multiple instances

## [1.6.0] - 2025-02-06

### Added
- New thermal energy monitoring sensors:
  - Real-time thermal power output (kW)
  - Daily thermal energy production with midnight auto-reset (kWh)
  - Total cumulative thermal energy production (kWh)
- Detailed monitoring attributes:
  - Temperature differential and water flow tracking
  - Average power calculation over measurement periods
  - Precise measurement timing with compressor state tracking
- Full translations for all new features in French and English

## [1.5.2] - 2025-01-16

### Changed
- Optimized default sensor visibility based on configuration and relevance for standard users

## [1.5.1] - 2025-01-16

### Fixed
- Compatibility with latest pymodbus API

## [1.5.0] - 2025-01-16

### Added
- Improved logging for COP calculation and system state monitoring

### Changed
- Updated pymodbus dependency to match Home Assistant's version
- Optimized COP calculation parameters for better accuracy

## [1.5.0-b7] - 2025-01-12

### Added
- Added quality indicators for COP measurements (no_data, insufficient_data, preliminary, optimal)
- Added translations for COP quality indicators in French and English

### Fixed
- Fixed sample size and interval for more accurate COP calculation

## [1.5.0-b6] - 2025-01-06

### Fixed
- Fixed COP calculation by applying water flow conversion (raw value was used instead of m³/h)

## [1.5.0-b5] - 2025-01-03
### Fixed
- Fixed COP calculation by removing incorrect water flow division
- Added more detailed debug logging for thermal power calculation

## [1.5.0-b4] - 2025-01-02

### Added
- Added runtime and rest time sensors for both compressors
- Added detailed logging for power calculations
- Added debug information for thermal power calculation
- Added comprehensive logging for COP measurements and accumulation

### Changed
- Moved cycle time sensors to compressor devices for better organization
- Optimized COP calculation with more detailed debug information
- Simplified sensor code by moving value validation to conversion methods

### Fixed
- Fixed temperature conversion for special values (0xFFFF)
- Fixed water flow value scaling
- Fixed double conversion issue for temperature and pressure sensors
- Fixed connectivity sensor state calculation

### Added
- Added detailed logging for power calculations
- Added debug information for thermal power calculation
- Added comprehensive logging for COP measurements and accumulation

## [1.5.0-b3] - 2024-12-19

### Added
- Added external temperature entities configuration for more accurate COP calculations
- Added support for two COP calculation methods:
  - Moving median over 10 measurements when using external temperature sensors
  - Energy accumulation over 15 minutes when using internal sensors

### Changed
- Modified configuration flow to include temperature entity selection
- Improved COP calculation accuracy with external temperature sensors
- Refactored sensor code to reduce complexity and improve maintainability

### Documentation
- Updated configuration documentation with new temperature entity options
- Added explanation of COP calculation methods in the documentation

## [1.5.0-b2] - 2024-12-18

### Added
- Added power meter entity configuration option for more accurate COP calculations
- Added support for external power meter in sensor calculations

### Changed
- Modified configuration flow to include power meter entity selection
- Updated COP calculations to use power meter readings when available
- Enhanced power consumption accuracy with direct power meter readings

### Documentation
- Updated README with power meter configuration instructions
- Added power meter entity option in configuration documentation

## [1.5.0-b1] - 2024-12-14

### Added
- Added voltage entity configuration option for more accurate power calculations
- Introduced new configuration schemas for gateway, power supply and advanced settings
- Added support for custom voltage entity in sensor calculations

### Changed
- Modified configuration flow to include voltage entity selection
- Updated power consumption calculations to use voltage entity when available
- Enhanced system configuration flexibility with new voltage setup options

## [1.5.0-b0] - 2024-12-13

### Added
- New COP (Coefficient of Performance) sensor with real-time calculation
- Power supply type configuration (single-phase/three-phase)
- Enhanced power calculations for S80 models with dual compressor support

### Changed
- Improved power consumption calculations with smoothing algorithm
- Updated configuration options to include power supply type
- Enhanced accuracy of energy measurements

## [1.4.2] - 2024-12-11

### Changed
- Improved operation state sensor with more descriptive state values

## [1.4.1] - 2024-12-11

### Changed
- Downgraded pymodbus dependency to 3.6.9 to match Home Assistant's modbus integration

## [1.4.0] - 2024-12-11

### Added
- New diagnostic sensor "Operation State" showing detailed heat pump operation mode
- New diagnostic sensor "Compressor Cycle Time" measuring average time between compressor starts

### Changed
- Updated French and English translations for new sensors

## [1.3.4] - 2024-12-05

### Changed
- Removed unnecessary dependency to Home Assistant's modbus integration since we only use pymodbus library

## [1.3.3] - 2024-12-05

### Fixed
- Changed temperature conversion to use integers instead of floats as documented by Hitachi
- Fixed Pylint warnings by implementing missing abstract methods in ClimateEntity

## [1.3.2] - 2024-11-29

### Fixed
- Fixed unique_id generation in switch and number entities to prevent mismatched entities

## [1.3.1] - 2024-11-29

### Fixed
- Fixed register key double prefixing issue in switch and number entities causing some controls to fail

## [1.3.0] - 2024-11-29

### Removed
- Removed climate entity for DHW control in favor of more appropriate water heater entity type

## [1.2.0] - 2024-11-29

### Added
- Added new compressor diagnostic sensors:
  - Gas Temperature (TG)
  - Liquid Temperature (TI)
  - Discharge Temperature (TD)
  - Evaporator Temperature (TE)
  - Indoor Expansion Valve Opening (EVI)
  - Outdoor Expansion Valve Opening (EVO)

## [1.1.1] - 2024-11-29

### Fixed
- Fixed alarm code descriptions not loading

## [1.1.0] - 2024-11-28

### Added
- Added detailed error descriptions for all alarm codes
- Improved alarm code sensor to display both code and description

## [1.0.0] - 2024-11-05

### Added
- Initial release of the Hitachi Yutaki integration
- Basic configuration flow with connection validation
- Multi-language support (English and French)
- Automatic model detection and feature discovery
- Support for Yutaki S, S Combi, S80, and M models
- Climate control features:
  - Power control per circuit
  - Operation mode selection (Heat/Cool/Auto)
  - Target temperature adjustment
  - Comfort/Eco presets
  - Outdoor Temperature Compensation (OTC)
- DHW (Domestic Hot Water) control:
  - Power control
  - Target temperature adjustment
  - Boost mode
  - Anti-legionella function
  - High demand mode
- Pool heating control (if configured)
- Monitoring features:
  - Temperature sensors (outdoor, water inlet/outlet, circuits, DHW)
  - Component status (compressors, pumps, heaters)
  - Compressor frequencies and currents
  - Power consumption
  - Alarm codes
- Advanced configuration options:
  - Circuit-specific settings
  - Thermostat configuration
  - OTC calculation methods
  - ECO mode offsets
- Special features for S80 model:
  - Secondary compressor monitoring
  - R134a circuit sensors

### Changed
- N/A (Initial release)

### Deprecated
- N/A (Initial release)

### Removed
- N/A (Initial release)

### Fixed
- N/A (Initial release)

### Security
- Validation of Modbus connection parameters
- Proper error handling for Modbus communication
