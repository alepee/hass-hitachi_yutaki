"""Compressor short-cycling detection service.

Detects a compressor that starts and stops too often in space heating, which
wears the machine, costs seasonal efficiency, and points at an oversized unit,
a missing buffer volume, or a heating curve set too high.

Pure business logic, isolated from Home Assistant. Mirrors the refrigerant
service in shape (per-day aggregates, persisted state, an ENUM verdict), but
**not** in method: short cycling is a *stable state*, not a slow drift, so
there is no learned baseline here. A baseline would learn the fault and never
report it (fleet evidence: inter-unit over intra-unit dispersion ratio of 3.3
in heating, so the between-installation spread dominates by far).

Thresholds are absolute and were calibrated by replaying the telemetry archive
rather than taken from the literature. The usual "3 starts per hour" rule of
thumb flags a third of real installations, because these machines genuinely run
short cycles: the fleet median run is 6.7 min against a 10-15 min target. Only
the conjunction of a high start count *and* a short cycle period separates the
tail of the distribution from the bulk of it.

See ``docs/reference/cycling-monitoring.md`` for the full rationale.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from statistics import median
from typing import Any

from ..models.clock import Timeline, civil_time
from ..models.cycling import (
    CyclingDailyAggregate,
    CyclingDiagnosis,
    CyclingInput,
    CyclingStatus,
)
from ..models.operation import MODE_HEATING
from ..ports.clock import Clock
from ..ports.storage import Storage
from .cycling_diagnosis import (
    DIAGNOSIS_DAYS,
    CycleSample,
    DailyCycleLog,
    combine_diagnoses,
    diagnosis_from_dict,
    diagnosis_to_dict,
    measure_cycle,
)

# Transition detection
DEBOUNCE_S = 30.0  # a state change must hold this long to count as a transition
GAP_FACTOR = 4  # a poll gap beyond this many median intervals is a data hole
GAP_FLOOR_S = 90.0  # ...but never treat anything under this as a hole
_INTERVAL_SAMPLES = 50  # rolling window used to estimate the poll interval

# Daily aggregation
MIN_CYCLES_PER_DAY = 4  # fewer cycles than this cannot characterise a day
HISTORY_DAYS = 45  # rolling window of daily aggregates
PEAK_WINDOW = timedelta(minutes=60)

# Fault criteria (absolute, calibrated on fleet data). Both must hold.
PEAK_STARTS_THRESHOLD = 6  # starts within any 60-minute window
PERIOD_THRESHOLD_MIN = 15.0  # median cycle period, minutes

# Consecutive faulted days before a repair issue is raised
ALERT_PERSIST_DAYS = 3

# Calendar days without a valid heating day after which the verdict expires.
# Unlike a refrigerant leak, a cycling verdict has no actionable meaning out of
# the heating season: nobody retunes a heating curve in August. Rather than
# freeze an alert for months, the streak expires and the detector re-earns its
# verdict when heating resumes.
STALE_AFTER_DAYS = 14

# Status values (also the ENUM options of the diagnostic sensor)
STATUS_LEARNING = "learning"
STATUS_OK = "ok"
STATUS_WATCH = "watch"
STATUS_ALERT = "alert"


class CyclingMonitor:
    """Counts space-heating compressor cycles and flags sustained short cycling.

    The service is independent of Home Assistant and infrastructure concerns.
    Daily aggregates live in the injected ``Storage``; the intra-day transition
    buffers are transient and deliberately not persisted, because a restart
    mid-day cannot reconstruct the transitions it did not see.
    """

    def __init__(
        self, storage: Storage[CyclingDailyAggregate], *, clock: Clock | None = None
    ) -> None:
        """Initialize the monitor with a bounded daily-aggregate storage."""
        self._clock = clock
        self._timeline = Timeline(clock)
        self._storage = storage
        self._alert_streak = 0

        # Transition state machine (transient).
        self._current_day: date | None = None
        self._state: bool | None = None
        self._pending_state: bool | None = None
        self._pending_since: datetime | None = None
        self._last_seen: datetime | None = None
        self._intervals: list[float] = []

        # Intra-day measurements (transient).
        self._starts: list[datetime] = []
        self._periods: list[float] = []
        self._runs: list[float] = []
        self._last_start: datetime | None = None
        self._run_started: datetime | None = None
        self._regime_broken = True

        # Per-cycle heat balance (#512, transient). Samples are buffered per
        # phase: those of the committed state, and those of a pending state
        # that the debounce has not confirmed yet, so each half of a cycle
        # gets exactly the polls that belong to it.
        self._phase_samples: list[CycleSample] = []
        self._pending_samples: list[CycleSample] = []
        self._run_valid = False
        self._last_run: list[CycleSample] | None = None
        self._last_run_s = 0.0
        self._stop_at: datetime | None = None
        self._stop_sample: CycleSample | None = None
        self._day_log = DailyCycleLog()

    def update(self, data: CyclingInput, *, timestamp: datetime | None = None) -> bool:
        """Feed one poll of signals.

        Returns ``True`` when a daily aggregate was just flushed (a cue for the
        adapter to persist the serialized state).
        """
        now = self._timeline.at(timestamp)

        flushed = False
        today = civil_time(self._clock, timestamp).date()
        if self._current_day is None:
            # First poll after start-up, restore or re-enable: the persisted
            # streak may have gone stale while nothing was polling.
            self._current_day = today
            self._expire_stale_alert(today)
        elif today != self._current_day:
            flushed = self._flush_day()
            self._current_day = today
            self._expire_stale_alert(today)

        if self._note_gap(now):
            # A hole in the data looks exactly like a long off period. Drop the
            # state machine rather than invent a transition across the gap.
            self._reset_transition_state()

        if data.compressor_running is None:
            return flushed

        # A defrost stops and restarts the compressor for reasons unrelated to
        # cycling, and so does any regime other than space heating. Both break
        # the current cycle chain instead of contributing to it.
        if not data.data_reliable or data.operation_mode != MODE_HEATING:
            self._regime_broken = True
            self._discard_cycle()
            self._state = data.compressor_running
            self._pending_state = None
            self._pending_since = None
            return flushed

        self._observe_state(data.compressor_running, now, _sample(data))
        return flushed

    def get_status(self) -> CyclingStatus:
        """Return the current detector verdict."""
        return self._evaluate()

    def serialize(self) -> dict[str, Any]:
        """Return a JSON-serializable snapshot of the persistent state."""
        return {
            "alert_streak": self._alert_streak,
            "aggregates": [
                {
                    "day": aggregate.day.isoformat(),
                    "cycles": aggregate.cycles,
                    "median_period": aggregate.median_period,
                    "peak_starts": aggregate.peak_starts,
                    "median_run": aggregate.median_run,
                    "faulted": aggregate.faulted,
                    "diagnosis": (
                        diagnosis_to_dict(aggregate.diagnosis)
                        if aggregate.diagnosis is not None
                        else None
                    ),
                }
                for aggregate in self._storage.get_all()
            ],
        }

    def restore(self, state: dict[str, Any] | None) -> None:
        """Restore persistent state from a serialized snapshot.

        The snapshot is validated in full *before* any state is mutated, so a
        malformed payload raises ``ValueError`` and leaves the monitor
        untouched rather than half-loading. Restoring a well-formed snapshot
        onto any monitor is idempotent.
        """
        if not state:
            return

        try:
            new_alert_streak = int(state.get("alert_streak", 0))
            new_aggregates = [
                CyclingDailyAggregate(
                    day=date.fromisoformat(item["day"]),
                    cycles=int(item["cycles"]),
                    median_period=float(item["median_period"]),
                    peak_starts=int(item["peak_starts"]),
                    median_run=float(item["median_run"]),
                    faulted=bool(item["faulted"]),
                    diagnosis=(
                        diagnosis_from_dict(item["diagnosis"])
                        if item.get("diagnosis")
                        else None
                    ),
                )
                for item in state.get("aggregates", [])
            ]
        except (AttributeError, KeyError, TypeError, ValueError) as err:
            raise ValueError("Malformed cycling snapshot") from err

        self._current_day = None
        self._reset_transition_state()
        self._reset_day_buffers()
        while len(self._storage):
            self._storage.popleft()

        self._alert_streak = new_alert_streak
        for aggregate in new_aggregates:
            self._storage.append(aggregate)

    def reset(self) -> None:
        """Clear all state (used after the installation has been serviced)."""
        self._alert_streak = 0
        self._current_day = None
        self._reset_transition_state()
        self._reset_day_buffers()
        while len(self._storage):
            self._storage.popleft()

    def _note_gap(self, now: datetime) -> bool:
        """Track the poll interval and report whether this poll follows a hole."""
        last = self._last_seen
        self._last_seen = now
        if last is None:
            return False

        delta = (now - last).total_seconds()
        if delta < 0:
            # Clock went backwards (DST, NTP step). Not a hole, but the
            # interval estimate must not absorb a negative value.
            return True

        threshold = max(GAP_FLOOR_S, GAP_FACTOR * self._median_interval())
        self._intervals.append(delta)
        if len(self._intervals) > _INTERVAL_SAMPLES:
            self._intervals.pop(0)
        return delta > threshold

    def _median_interval(self) -> float:
        """Return the median poll interval seen so far, in seconds."""
        if not self._intervals:
            return 0.0
        return median(self._intervals)

    def _observe_state(self, running: bool, now: datetime, sample: CycleSample) -> None:
        """Advance the debounced transition state machine."""
        if self._state is None:
            self._state = running
            return

        if running == self._state:
            # A flicker shorter than the debounce belongs to the current phase.
            self._phase_samples.extend(self._pending_samples)
            self._phase_samples.append(sample)
            self._pending_samples = []
            self._pending_state = None
            self._pending_since = None
            return

        if self._pending_state != running:
            self._phase_samples.extend(self._pending_samples)
            self._pending_samples = [sample]
            self._pending_state = running
            self._pending_since = now
            return

        self._pending_samples.append(sample)
        assert self._pending_since is not None
        if (now - self._pending_since).total_seconds() < DEBOUNCE_S:
            return

        # The change held long enough: commit it, dated at the moment it was
        # first seen rather than when it was confirmed.
        changed_at = self._pending_since
        closing = self._phase_samples
        self._phase_samples = self._pending_samples
        self._pending_samples = []
        self._state = running
        self._pending_state = None
        self._pending_since = None

        if running:
            self._record_start(changed_at, rest=closing)
        else:
            self._record_stop(changed_at, run=closing)

    def _record_start(
        self, when: datetime, *, rest: list[CycleSample] | None = None
    ) -> None:
        """Record a compressor start and the period since the previous one."""
        if self._last_start is not None and not self._regime_broken:
            period = (when - self._last_start).total_seconds() / 60
            if period > 0:
                self._periods.append(period)
            self._close_cycle(when, rest or [])
        self._last_run = None
        self._stop_at = None
        self._stop_sample = None
        self._run_valid = True
        self._starts.append(when)
        self._last_start = when
        self._run_started = when
        self._regime_broken = False

    def _record_stop(
        self, when: datetime, *, run: list[CycleSample] | None = None
    ) -> None:
        """Record the duration of the run that just ended."""
        started = self._run_started
        if started is not None:
            duration = (when - started).total_seconds() / 60
            if duration > 0:
                self._runs.append(duration)
            if self._run_valid and run:
                self._day_log.add_run(run)
                self._last_run = run
                self._last_run_s = (when - started).total_seconds()
                self._stop_at = when
                # The first poll of the rest: what the unit reported as it stopped.
                self._stop_sample = (
                    self._phase_samples[0] if self._phase_samples else None
                )
        self._run_started = None
        self._run_valid = False

    def _close_cycle(self, when: datetime, rest: list[CycleSample]) -> None:
        """Measure the heat balance of the cycle that this start completes."""
        run, stop_at, stop = self._last_run, self._stop_at, self._stop_sample
        if run is None or stop_at is None or stop is None:
            return
        # Only a stop the unit decided itself (water target reached) saturates
        # the loop; a room thermostat ending the demand does not.
        if stop.thermo_off is not True:
            return
        measurement = measure_cycle(
            run,
            rest,
            run_s=self._last_run_s,
            rest_s=(when - stop_at).total_seconds(),
            stop=stop,
        )
        if measurement is not None:
            self._day_log.cycles.append(measurement)

    def _discard_cycle(self) -> None:
        """Drop the cycle in progress: its heat balance no longer holds."""
        self._phase_samples = []
        self._pending_samples = []
        self._run_valid = False
        self._last_run = None
        self._stop_at = None
        self._stop_sample = None

    def _peak_starts(self) -> int:
        """Return the highest number of starts within any 60-minute window."""
        if not self._starts:
            return 0
        peak = 0
        left = 0
        for right, start in enumerate(self._starts):
            while start - self._starts[left] > PEAK_WINDOW:
                left += 1
            peak = max(peak, right - left + 1)
        return peak

    def _flush_day(self) -> bool:
        """Aggregate the finished day and update the alert streak."""
        cycles = len(self._periods)
        added = False
        if cycles >= MIN_CYCLES_PER_DAY and self._current_day is not None:
            period = median(self._periods)
            peak = self._peak_starts()
            faulted = period <= PERIOD_THRESHOLD_MIN and peak >= PEAK_STARTS_THRESHOLD
            self._storage.append(
                CyclingDailyAggregate(
                    day=self._current_day,
                    cycles=cycles,
                    median_period=period,
                    peak_starts=peak,
                    median_run=median(self._runs) if self._runs else 0.0,
                    faulted=faulted,
                    diagnosis=self._day_log.diagnose(),
                )
            )
            added = True
            self._alert_streak = self._alert_streak + 1 if faulted else 0

        self._reset_day_buffers()
        return added

    def _days_since_valid_day(self, today: date | None = None) -> int | None:
        """Return the calendar days since the last valid heating day."""
        aggregates = self._storage.get_all()
        if not aggregates:
            return None
        reference = today or self._current_day
        if reference is None:
            return None
        return (reference - aggregates[-1].day).days

    def _is_stale(self, today: date | None = None) -> bool:
        """Return whether heating has been idle too long for the streak to count."""
        days_since = self._days_since_valid_day(today)
        return days_since is not None and days_since > STALE_AFTER_DAYS

    def _effective_streak(self) -> int:
        """Return the alert streak as it stands on the current day.

        The verdict is a function of the state *and* of the day it is read on,
        so an expired streak never reaches the verdict, whichever event last
        advanced the stored one.
        """
        return 0 if self._is_stale() else self._alert_streak

    def _expire_stale_alert(self, today: date) -> None:
        """Drop the stored alert streak once heating has been idle for too long."""
        if self._alert_streak and self._is_stale(today):
            self._alert_streak = 0

    def _reset_day_buffers(self) -> None:
        """Clear the transient intra-day measurements."""
        self._starts = []
        self._periods = []
        self._runs = []
        self._last_start = None
        self._run_started = None
        self._regime_broken = True
        self._day_log = DailyCycleLog()
        self._discard_cycle()

    def _reset_transition_state(self) -> None:
        """Drop the debounced state machine without inventing a transition."""
        self._state = None
        self._pending_state = None
        self._pending_since = None
        self._regime_broken = True
        self._discard_cycle()

    def _diagnosis(self) -> tuple[CyclingDiagnosis | None, int]:
        """Return the installation-level heat balance and the days behind it.

        Drawn from the most recent stored days that carry one, preferring the
        faulted days among them: the advice is about the days that cycled.
        Days older than ``STALE_AFTER_DAYS`` are left out, so the explanation
        expires with the verdict instead of quoting last winter all summer.
        """
        reference = self._current_day
        recent = [
            a
            for a in self._storage.get_all()
            if a.diagnosis is not None
            and (reference is None or (reference - a.day).days <= STALE_AFTER_DAYS)
        ]
        recent = recent[-DIAGNOSIS_DAYS:]
        chosen = [a for a in recent if a.faulted] or recent
        days = [a.diagnosis for a in chosen if a.diagnosis is not None]
        return combine_diagnoses(days), len(days)

    def _evaluate(self) -> CyclingStatus:
        """Derive the current verdict from stored days and the running day."""
        aggregates = self._storage.get_all()
        valid_days = len(aggregates)
        cycles_today = len(self._periods)
        period_today = median(self._periods) if self._periods else None
        run_today = median(self._runs) if self._runs else None
        peak_today = self._peak_starts() if self._starts else None
        last_valid_day = aggregates[-1].day if aggregates else None
        days_since = self._days_since_valid_day()
        alert_streak = self._effective_streak()
        diagnosis, diagnosis_days = self._diagnosis()

        if valid_days == 0:
            return CyclingStatus(
                status=STATUS_LEARNING,
                cycles_today=cycles_today,
                peak_starts_today=peak_today,
                median_period_today=period_today,
                median_run_today=run_today,
                valid_days=valid_days,
                alert_streak=alert_streak,
                last_valid_day=last_valid_day,
                days_since_valid_day=days_since,
                diagnosis=diagnosis,
                diagnosis_days=diagnosis_days,
            )

        if alert_streak >= ALERT_PERSIST_DAYS:
            status = STATUS_ALERT
        elif alert_streak > 0 or self._today_faulted(period_today, peak_today):
            status = STATUS_WATCH
        else:
            status = STATUS_OK

        return CyclingStatus(
            status=status,
            cycles_today=cycles_today,
            peak_starts_today=peak_today,
            median_period_today=period_today,
            median_run_today=run_today,
            valid_days=valid_days,
            alert_streak=alert_streak,
            last_valid_day=last_valid_day,
            days_since_valid_day=days_since,
            diagnosis=diagnosis,
            diagnosis_days=diagnosis_days,
        )

    def _today_faulted(self, period: float | None, peak: int | None) -> bool:
        """Return whether the running day already meets both fault criteria."""
        if period is None or peak is None:
            return False
        if len(self._periods) < MIN_CYCLES_PER_DAY:
            return False
        return period <= PERIOD_THRESHOLD_MIN and peak >= PEAK_STARTS_THRESHOLD


def _sample(data: CyclingInput) -> CycleSample:
    """Extract the heat-balance signals of one poll."""
    return CycleSample(
        inlet=data.water_inlet_temp,
        outlet=data.water_outlet_temp,
        target=data.water_target_temp,
        flow=data.water_flow,
        frequency=data.compressor_frequency,
        secondary_running=data.secondary_compressor_running,
        thermo_off=data.thermo_off,
    )
