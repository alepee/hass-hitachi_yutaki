"""Telemetry data models for anonymous data collection."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class TelemetryLevel(Enum):
    """User consent level for telemetry data collection."""

    OFF = "off"
    ON = "on"


class SendResult(Enum):
    """Outcome of one telemetry send, as the caller needs to see it.

    A plain bool cannot say *why* a send failed, and the difference matters for
    buffered metrics: a transient failure should be retried, but a batch the
    endpoint refused for being too large must be dropped. Retrying it would
    re-queue points that grow the next batch, so every following flush is
    rejected too and telemetry never recovers (#395).

    The same reasoning applies to a batch the endpoint has almost certainly
    already stored: re-queueing it archives the points twice (#395), and to a
    payload withheld because the user withdrew consent: it must be dropped,
    not retried, and it is not a failure of the endpoint.

    Truthiness follows success, so callers that only care whether the payload
    landed can keep testing the result directly. PROBABLY_DELIVERED is
    deliberately falsy: the evidence is strong but the 2xx was never seen.
    """

    SUCCESS = "success"
    FAILED = "failed"
    PAYLOAD_TOO_LARGE = "payload_too_large"
    PROBABLY_DELIVERED = "probably_delivered"
    NOT_CONSENTED = "not_consented"

    def __bool__(self) -> bool:
        """Return True only for SUCCESS."""
        return self is SendResult.SUCCESS


@dataclass(frozen=True)
class InstallationInfo:
    """Anonymous installation snapshot sent daily.

    Identifies the heat pump model and capabilities without any
    personal data. Instance is identified only by a SHA-256 hash.
    """

    instance_hash: str
    device_hash: str
    profile: str
    gateway_type: str
    ha_version: str
    integration_version: str
    power_supply: str  # "single" or "three"
    has_dhw: bool
    has_pool: bool
    has_cooling: bool
    max_circuits: int
    has_secondary_compressor: bool
    latitude: float | None = None
    longitude: float | None = None
    climate_zone: str | None = None
    # Preventive-maintenance detectors. Consent is always set by the
    # integration; the rest only while the detector runs.
    refrigerant_detection: str | None = None
    cycling_detection: str | None = None
    refrigerant_resets_button: int | None = None
    refrigerant_resets_serviced: int | None = None
    refrigerant_days_since_reset: int | None = None
    refrigerant_issue_dismissed: bool | None = None
    cycling_issue_dismissed: bool | None = None
    # Optional external entities: whether each one is configured, never which
    # entity (the user-chosen entity_id stays on the instance).
    power_entity_configured: bool | None = None
    voltage_entity_configured: bool | None = None
    energy_entity_configured: bool | None = None
    electricity_price_entity_configured: bool | None = None
    water_inlet_temp_entity_configured: bool | None = None
    water_outlet_temp_entity_configured: bool | None = None

    def to_dict(self) -> dict:
        """Serialize to dict for JSON payload."""
        data: dict = {
            "profile": self.profile,
            "gateway_type": self.gateway_type,
            "ha_version": self.ha_version,
            "integration_version": self.integration_version,
            "power_supply": self.power_supply,
            "has_dhw": self.has_dhw,
            "has_pool": self.has_pool,
            "has_cooling": self.has_cooling,
            "max_circuits": self.max_circuits,
            "has_secondary_compressor": self.has_secondary_compressor,
        }
        if self.latitude is not None:
            data["latitude"] = self.latitude
        if self.longitude is not None:
            data["longitude"] = self.longitude
        if self.climate_zone is not None:
            data["climate_zone"] = self.climate_zone
        for key in (*_MAINTENANCE_FIELDS, *EXTERNAL_ENTITY_FIELDS):
            value = getattr(self, key)
            if value is not None:
                data[key] = value
        return {
            "type": "installation",
            "instance_hash": self.instance_hash,
            "device_hash": self.device_hash,
            "data": data,
        }


_MAINTENANCE_FIELDS = (
    "refrigerant_detection",
    "cycling_detection",
    "refrigerant_resets_button",
    "refrigerant_resets_serviced",
    "refrigerant_days_since_reset",
    "refrigerant_issue_dismissed",
    "cycling_issue_dismissed",
)

EXTERNAL_ENTITY_FIELDS = (
    "power_entity_configured",
    "voltage_entity_configured",
    "energy_entity_configured",
    "electricity_price_entity_configured",
    "water_inlet_temp_entity_configured",
    "water_outlet_temp_entity_configured",
)


@dataclass(frozen=True)
class MetricsBatch:
    """A batch of metric data points for a single instance."""

    instance_hash: str
    device_hash: str
    points: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        """Serialize to dict for JSON payload."""
        serialized_points = []
        for point in self.points:
            p = dict(point)
            if isinstance(p.get("time"), datetime):
                p["time"] = p["time"].isoformat()
            serialized_points.append(p)
        return {
            "type": "metrics",
            "instance_hash": self.instance_hash,
            "device_hash": self.device_hash,
            "points": serialized_points,
        }


@dataclass(frozen=True)
class RegisterSnapshot:
    """Raw Modbus register snapshot for test fixture generation (ON level)."""

    instance_hash: str
    device_hash: str
    time: datetime
    profile: str
    gateway_type: str
    registers: dict[str, float]

    def to_dict(self) -> dict:
        """Serialize to dict for JSON payload."""
        return {
            "type": "snapshot",
            "instance_hash": self.instance_hash,
            "device_hash": self.device_hash,
            "time": self.time.isoformat(),
            "profile": self.profile,
            "gateway_type": self.gateway_type,
            "registers": self.registers,
        }


@dataclass(frozen=True)
class FleetPingUnit:
    """Capabilities of one heat pump unit, as listed in a fleet ping."""

    profile: str
    gateway_type: str
    power_supply: str  # "single" or "three"
    has_dhw: bool
    has_pool: bool
    has_cooling: bool
    max_circuits: int
    has_secondary_compressor: bool

    def to_dict(self) -> dict:
        """Serialize to dict for JSON payload."""
        return {
            "profile": self.profile,
            "gateway_type": self.gateway_type,
            "power_supply": self.power_supply,
            "has_dhw": self.has_dhw,
            "has_pool": self.has_pool,
            "has_cooling": self.has_cooling,
            "max_circuits": self.max_circuits,
            "has_secondary_compressor": self.has_secondary_compressor,
        }


@dataclass(frozen=True)
class FleetPing:
    """Anonymous daily fleet ping, one per Home Assistant instance (#468).

    Deliberately carries no identifier of any kind (no instance or device
    hash), so two pings from the same installation cannot be linked. The
    location is reduced to a Köppen climate zone before it leaves the instance.
    Separate from telemetry: its consent is its own, opt-out.
    """

    integration_version: str
    ha_version: str
    climate_zone: str | None
    units: tuple[FleetPingUnit, ...]

    def to_dict(self) -> dict:
        """Serialize to dict for JSON payload."""
        return {
            "type": "ping",
            "integration_version": self.integration_version,
            "ha_version": self.ha_version,
            "climate_zone": self.climate_zone,
            "units": [unit.to_dict() for unit in self.units],
        }
