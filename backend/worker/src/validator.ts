/**
 * JSON schema validation for telemetry payloads.
 * Validates structure and strips unknown fields (final anonymization).
 */

import type {
  DailyStatsPayload,
  InstallationPayload,
  MetricPoint,
  MetricsPayload,
  SnapshotPayload,
  TelemetryPayload,
} from "./types";

const INSTANCE_HASH_RE = /^[a-f0-9]{64}$/;
/** Decompressed body limit. Exported so the request reader enforces it too. */
export const MAX_PAYLOAD_SIZE = 256 * 1024; // 256 KB uncompressed
const MAX_METRICS_POINTS = 500;

/**
 * Allowed installation data fields, with the type each one must have.
 *
 * The whitelist used to copy values verbatim, so a field of the wrong type was
 * archived as-is and then threw inside the Analytics Engine write, whose catch
 * is deliberately silent: the installation existed in R2 but never reached the
 * fleet dashboard, with nothing to show for it (#414). A field of the wrong
 * type is now dropped rather than rejected, so a client sending one keeps
 * having the rest of its payload accepted.
 */
const INSTALLATION_FIELDS = new Map<string, "string" | "number" | "boolean">([
  ["profile", "string"],
  ["gateway_type", "string"],
  ["ha_version", "string"],
  ["integration_version", "string"],
  ["power_supply", "string"],
  ["has_dhw", "boolean"],
  ["has_pool", "boolean"],
  ["has_cooling", "boolean"],
  ["max_circuits", "number"],
  ["has_secondary_compressor", "boolean"],
  ["latitude", "number"],
  ["longitude", "number"],
  ["climate_zone", "string"],
  // Preventive-maintenance detectors: consent, baseline resets per source,
  // and whether the user ignored the repair issue. The verdicts themselves
  // travel in the metrics points.
  ["refrigerant_detection", "string"],
  ["cycling_detection", "string"],
  ["refrigerant_resets_button", "number"],
  ["refrigerant_resets_serviced", "number"],
  ["refrigerant_days_since_reset", "number"],
  ["refrigerant_issue_dismissed", "boolean"],
  ["cycling_issue_dismissed", "boolean"],
  // Optional external entities: whether each one is configured, so a fleet
  // analysis can tell measured values from estimated ones. Booleans only: an
  // entity_id is user-chosen, and the typed whitelist drops any string here.
  ["power_entity_configured", "boolean"],
  ["voltage_entity_configured", "boolean"],
  ["energy_entity_configured", "boolean"],
  ["electricity_price_entity_configured", "boolean"],
  ["water_inlet_temp_entity_configured", "boolean"],
  ["water_outlet_temp_entity_configured", "boolean"],
]);

/** Allowed daily stats data fields (whitelist). */
const DAILY_STATS_FIELDS = new Set([
  "outdoor_temp_min",
  "outdoor_temp_max",
  "outdoor_temp_avg",
  "cop_avg",
  "cop_min",
  "cop_max",
  "cop_quality_best",
  "compressor_starts",
  "compressor_hours",
  "defrost_count",
  "defrost_total_minutes",
  "thermal_energy_kwh",
  "electrical_energy_kwh",
  "heating_hours",
  "cooling_hours",
  "dhw_hours",
]);

export class ValidationError extends Error {
  constructor(
    message: string,
    public statusCode: number = 400,
  ) {
    super(message);
  }
}

/** A validated payload plus the protocol facts the caller needs. */
export interface ValidationResult {
  payload: TelemetryPayload;
  /** True when the client sent device_hash itself (selects the key layout). */
  hasExplicitDeviceHash: boolean;
}

/** Strip object to only whitelisted keys. */
function whitelist(
  obj: Record<string, unknown>,
  allowed: Set<string>,
): Record<string, unknown> {
  const result: Record<string, unknown> = {};
  for (const key of allowed) {
    if (key in obj) {
      result[key] = obj[key];
    }
  }
  return result;
}

/** Whitelist that also drops any field whose value is not of the given type. */
function typedWhitelist(
  obj: Record<string, unknown>,
  allowed: Map<string, "string" | "number" | "boolean">,
): Record<string, unknown> {
  const result: Record<string, unknown> = {};
  for (const [key, expected] of allowed) {
    if (!(key in obj)) {
      continue;
    }
    const value = obj[key];
    if (typeof value !== expected) {
      console.warn(`dropped ${key}: expected ${expected}, got ${typeof value}`);
      continue;
    }
    if (expected === "number" && !Number.isFinite(value)) {
      console.warn(`dropped ${key}: not a finite number`);
      continue;
    }
    result[key] = value;
  }
  return result;
}

/** Validate and sanitize a telemetry payload. */
export function validate(
  raw: string,
  instanceHashHeader: string | null,
): ValidationResult {
  if (raw.length > MAX_PAYLOAD_SIZE) {
    throw new ValidationError("Payload too large", 413);
  }

  let payload: Record<string, unknown>;
  try {
    payload = JSON.parse(raw);
  } catch {
    throw new ValidationError("Invalid JSON");
  }

  if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
    throw new ValidationError("Payload must be a JSON object");
  }

  // Validate instance_hash
  const instanceHash = String(payload.instance_hash ?? "");
  if (!INSTANCE_HASH_RE.test(instanceHash)) {
    throw new ValidationError("Invalid instance_hash (expected SHA-256 hex)");
  }

  // Cross-check with header
  if (instanceHashHeader && instanceHashHeader !== instanceHash) {
    throw new ValidationError("instance_hash mismatch with X-Instance-Hash header");
  }

  // Per-unit identity (#395). Optional: legacy clients never send it, and
  // fall back to the instance identity so their behaviour is unchanged.
  //
  // `!= null`, not `!== undefined`: a client that serializes the field as an
  // explicit `null` means the same thing as omitting it, and turning that into
  // a permanent 400 would reject every payload it ever sends. A field of the
  // wrong *shape* is still rejected; only absence is forgiven (#414).
  let deviceHash = instanceHash;
  let hasExplicitDeviceHash = false;
  if (payload.device_hash != null) {
    const dh = String(payload.device_hash);
    if (!INSTANCE_HASH_RE.test(dh)) {
      throw new ValidationError("Invalid device_hash (expected SHA-256 hex)");
    }
    deviceHash = dh;
    hasExplicitDeviceHash = true;
  }

  const type = payload.type;
  if (typeof type !== "string") {
    throw new ValidationError('Missing or invalid "type" field');
  }

  switch (type) {
    case "installation":
      return { payload: validateInstallation(payload, instanceHash, deviceHash), hasExplicitDeviceHash };
    case "metrics":
      return { payload: validateMetrics(payload, instanceHash, deviceHash), hasExplicitDeviceHash };
    case "daily_stats":
      return { payload: validateDailyStats(payload, instanceHash, deviceHash), hasExplicitDeviceHash };
    case "snapshot":
      return { payload: validateSnapshot(payload, instanceHash, deviceHash), hasExplicitDeviceHash };
    default:
      throw new ValidationError(`Unknown payload type: ${type}`);
  }
}

function validateInstallation(
  payload: Record<string, unknown>,
  instanceHash: string,
  deviceHash: string,
): InstallationPayload {
  const data = payload.data;
  if (typeof data !== "object" || data === null || Array.isArray(data)) {
    throw new ValidationError("installation: missing data object");
  }
  const d = data as Record<string, unknown>;
  if (typeof d.profile !== "string" || typeof d.gateway_type !== "string") {
    throw new ValidationError("installation: profile and gateway_type are required strings");
  }
  return {
    type: "installation",
    instance_hash: instanceHash,
    device_hash: deviceHash,
    data: typedWhitelist(d, INSTALLATION_FIELDS) as InstallationPayload["data"],
  };
}

function validateMetrics(
  payload: Record<string, unknown>,
  instanceHash: string,
  deviceHash: string,
): MetricsPayload {
  const points = payload.points;
  if (!Array.isArray(points) || points.length === 0) {
    throw new ValidationError("metrics: points must be a non-empty array");
  }
  if (points.length > MAX_METRICS_POINTS) {
    throw new ValidationError(`metrics: too many points (max ${MAX_METRICS_POINTS})`);
  }

  const sanitized: MetricPoint[] = points.map((p: unknown, i: number) => {
    if (typeof p !== "object" || p === null) {
      throw new ValidationError(`metrics: point[${i}] must be an object`);
    }
    const point = p as Record<string, unknown>;
    if (typeof point.time !== "string") {
      throw new ValidationError(`metrics: point[${i}].time is required`);
    }

    // Type validation: only allow primitive values (no nested objects/arrays)
    const clean: MetricPoint = { time: point.time as string };
    for (const [key, value] of Object.entries(point)) {
      if (key === "time") continue;
      if (
        typeof value === "number" ||
        typeof value === "boolean" ||
        typeof value === "string" ||
        value === null
      ) {
        clean[key] = value;
      }
      // Silently drop non-primitive values (arrays, objects)
    }
    return clean;
  });

  return {
    type: "metrics",
    instance_hash: instanceHash,
    device_hash: deviceHash,
    points: sanitized,
  };
}

function validateDailyStats(
  payload: Record<string, unknown>,
  instanceHash: string,
  deviceHash: string,
): DailyStatsPayload {
  if (typeof payload.date !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(payload.date)) {
    throw new ValidationError("daily_stats: date must be YYYY-MM-DD");
  }
  const data = payload.data;
  if (typeof data !== "object" || data === null || Array.isArray(data)) {
    throw new ValidationError("daily_stats: missing data object");
  }
  return {
    type: "daily_stats",
    instance_hash: instanceHash,
    device_hash: deviceHash,
    date: payload.date,
    data: whitelist(data as Record<string, unknown>, DAILY_STATS_FIELDS) as DailyStatsPayload["data"],
  };
}

function validateSnapshot(
  payload: Record<string, unknown>,
  instanceHash: string,
  deviceHash: string,
): SnapshotPayload {
  if (typeof payload.profile !== "string" || typeof payload.gateway_type !== "string") {
    throw new ValidationError("snapshot: profile and gateway_type are required");
  }
  const registers = payload.registers;
  if (typeof registers !== "object" || registers === null || Array.isArray(registers)) {
    throw new ValidationError("snapshot: registers must be an object");
  }
  // Whitelist: only string keys with numeric values
  const sanitized: Record<string, number> = {};
  for (const [key, value] of Object.entries(registers as Record<string, unknown>)) {
    if (typeof value === "number" && isFinite(value)) {
      sanitized[key] = value;
    }
  }
  return {
    type: "snapshot",
    instance_hash: instanceHash,
    device_hash: deviceHash,
    time: snapshotTime(payload.time),
    profile: payload.profile as string,
    gateway_type: payload.gateway_type as string,
    registers: sanitized,
  };
}

/**
 * The snapshot's own timestamp, or the ingestion time when the client sent
 * none or an unparseable one.
 *
 * The client has always sent `time`, but this whitelist never copied it, so
 * every archived snapshot was undated in its body and "latest snapshot per
 * unit" had to be parsed out of the object name (#442). A bad value is not
 * worth a 400: the registers are still usable data, and the snapshot is sent
 * right after the first poll, so ingestion time is within seconds of the
 * truth (same reasoning as the partition fallback, #414).
 */
function snapshotTime(value: unknown): string {
  if (typeof value === "string" && !Number.isNaN(new Date(value).getTime())) {
    return value;
  }
  return new Date().toISOString();
}
