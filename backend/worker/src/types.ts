/** Cloudflare Worker environment bindings. */
export interface Env {
  ARCHIVE: R2Bucket;
  AE: AnalyticsEngineDataset;
  /** Fleet ping datapoints, one per unit (#468). */
  PING: AnalyticsEngineDataset;
  /** Account and token for the Analytics Engine SQL API (stats cron). */
  CF_ACCOUNT_ID?: string;
  AE_API_TOKEN?: string;
}

/** Base payload with type discriminator. */
export interface BasePayload {
  type: string;
  instance_hash: string;
  /** Per-unit identity (#395). Equals instance_hash for legacy clients. */
  device_hash: string;
}

/** Installation info payload. */
export interface InstallationPayload extends BasePayload {
  type: "installation";
  data: {
    profile: string;
    gateway_type: string;
    ha_version?: string;
    integration_version?: string;
    power_supply?: string;
    has_dhw?: boolean;
    has_pool?: boolean;
    has_cooling?: boolean;
    max_circuits?: number;
    has_secondary_compressor?: boolean;
    latitude?: number | null;
    longitude?: number | null;
    climate_zone?: string | null;
    refrigerant_detection?: string;
    cycling_detection?: string;
    refrigerant_resets_button?: number;
    refrigerant_resets_serviced?: number;
    refrigerant_days_since_reset?: number;
    refrigerant_issue_dismissed?: boolean;
    cycling_issue_dismissed?: boolean;
    power_entity_configured?: boolean;
    voltage_entity_configured?: boolean;
    energy_entity_configured?: boolean;
    electricity_price_entity_configured?: boolean;
    water_inlet_temp_entity_configured?: boolean;
    water_outlet_temp_entity_configured?: boolean;
  };
}

/** Single metric data point — dynamic keys from integration data keys. */
export interface MetricPoint {
  time: string;
  [key: string]: unknown;
}

/** Metrics batch payload. */
export interface MetricsPayload extends BasePayload {
  type: "metrics";
  points: MetricPoint[];
}

/** Daily stats payload. */
export interface DailyStatsPayload extends BasePayload {
  type: "daily_stats";
  date: string;
  data: {
    outdoor_temp_min?: number | null;
    outdoor_temp_max?: number | null;
    outdoor_temp_avg?: number | null;
    cop_avg?: number | null;
    cop_min?: number | null;
    cop_max?: number | null;
    cop_quality_best?: string | null;
    compressor_starts?: number;
    compressor_hours?: number;
    defrost_count?: number;
    defrost_total_minutes?: number;
    thermal_energy_kwh?: number;
    electrical_energy_kwh?: number;
    heating_hours?: number;
    cooling_hours?: number;
    dhw_hours?: number;
  };
}

/** Register snapshot payload. */
export interface SnapshotPayload extends BasePayload {
  type: "snapshot";
  /**
   * When the client took the snapshot (ISO-8601). Falls back to the ingestion
   * time when the client sends none or an unparseable one (#442).
   */
  time: string;
  profile: string;
  gateway_type: string;
  registers: Record<string, number>;
}

export type TelemetryPayload =
  | InstallationPayload
  | MetricsPayload
  | DailyStatsPayload
  | SnapshotPayload;

/** One heat pump unit listed in a fleet ping (#468). */
export interface PingUnit {
  profile: string;
  gateway_type: string;
  power_supply: "single" | "three";
  has_dhw: boolean;
  has_pool: boolean;
  has_cooling: boolean;
  max_circuits: number;
  has_secondary_compressor: boolean;
}

/**
 * Anonymous daily fleet ping (#468). Carries no identifier: not a
 * TelemetryPayload, and never archived per installation.
 */
export interface PingPayload {
  type: "ping";
  integration_version: string;
  ha_version: string;
  climate_zone: string | null;
  units: PingUnit[];
}
