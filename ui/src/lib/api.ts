export type Bandwidth = 'full' | 'narrow' | 'tight';
export interface Channel {
  freq_hz: number;
  label: string;
  colour: string;
  mute: boolean;
  squelch_snr_db: number | null;
  bandwidth: Bandwidth;
  group: string;
  notes: string;
}
export interface AutoGain {
  sweep_min_db: number;
  sweep_max_db: number;
  settle_s: number;
  measure_s: number;
  knee_slope: number;
  margin_db: number;
  max_peak_dbfs: number;
  max_clip: number;
  guard_peak_dbfs: number;
  peak_hold_s: number;
  guard_clip: number;
  clip_hold_s: number;
  cooldown_s: number;
  recover_s: number;
  nightly_hour_utc: number | null;
  reference_hz: number | null;
  snr_margin_db: number;
}
export interface Device {
  name: string;
  gain_mode: 'manual' | 'auto';
  gain_db: number;
  auto: AutoGain;
  sample_rate: number;
  fft_size: number;
  correction_ppm: number;
  auto_correction: boolean;
  ppm_reference_hz: number | null;
  window_dwell_s: number;
  carrier_normalise: boolean;
  tuner_agc: boolean;
  rtl_agc: boolean;
  channels: Channel[];
}
export interface Mount {
  name: string;
  label: string;
  device: string;
  freq_hz: number | null;
}
export interface Plan {
  windows: { centre_hz: number; freqs: number[] }[];
  warnings: string[];
}
export interface ApplyStatus {
  state: 'idle' | 'applying' | 'applied' | 'rolled_back' | 'failed';
  message: string;
  ts: number;
}
export interface Version {
  version: string;
  ts: number;
  channels: number;
  labels: string[];
}
export interface State {
  config: { devices: Device[] };
  plans: Plan[];
  gains_db: number[];
  mounts: Mount[];
}
export interface DeviceReading {
  dev: number;
  tuner_gain_db: number | null;
  clip_ratio: number | null;
  peak_dbfs: number | null;
  buffer_overflows: number;
  ppm: number;
  gain_mode: string;
}
export interface ChannelReading {
  dev: number;
  freq: number;
  active: boolean;
  noise_dbfs: number | null;
  signal_dbfs: number | null;
  snr_db: number | null;
  squelch_open: boolean;
  squelch_threshold_dbfs: number | null;
  /** How far the carrier sits above the channel, and how steady it is (0 to 1). */
  offset_hz?: number | null;
  offset_coh?: number | null;
}
export interface Telemetry {
  type: 'telemetry';
  ts: number;
  devices: DeviceReading[];
  channels: ChannelReading[];
}

export interface SweepPoint {
  gain_db: number;
  noise_dbfs: number;
  peak_dbfs: number;
  clip_ratio: number;
  snr_db: number | null;
}
export interface SweepResult {
  finished: number;
  points: SweepPoint[];
  fit: number[];
  knee_db: number | null;
  candidate_db: number;
  chosen_db: number;
  method: 'snr' | 'fit' | 'slope' | 'none';
  limited: boolean;
  summary: string;
}
export interface Event {
  ts: number;
  kind: string;
  reason: string;
  gain_db?: number | null;
}
export interface PpmState {
  auto: boolean;
  correction_ppm: number;
  error_ppm: number | null;
  remaining_ppm: number | null;
  reference_hz: number | null;
  source: 'reference' | 'transmissions' | null;
  channels: number;
  readings: number;
  needed: number;
  best_coherence: number | null;
  needs_coherence: number;
  spread_ppm: number | null;
  measuring: number[];
  last_reading: number | null;
  last_change: number | null;
  note: string | null;
}
export interface PpmPoint {
  ts: number;
  error_ppm: number;
  correction_ppm: number;
  source: string;
  channels: number;
}
export interface ReceiverState {
  ppm: PpmState;
  sweep: { total: number; points: SweepPoint[] } | null;
  result: SweepResult | null;
  error: string | null;
  events: Event[];
}

export async function get<T>(path: string): Promise<T> {
  const reply = await fetch(path);
  if (!reply.ok) throw new Error(reply.statusText);
  return reply.json();
}

export async function getState(): Promise<State> {
  const reply = await fetch('/api/state');
  if (!reply.ok) throw new Error(reply.statusText);
  return reply.json();
}

async function request(path: string, body: unknown): Promise<Response> {
  const reply = await fetch(path, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (reply.ok) return reply;
  const detail = (await reply.json().catch(() => null))?.detail;
  throw new Error(typeof detail === 'string' ? detail : 'Request failed');
}

export async function post(path: string, body: unknown): Promise<void> {
  await request(path, body);
}

/** Like post, for requests that answer with data. */
export async function send<T>(path: string, body: unknown): Promise<T> {
  return (await request(path, body)).json();
}
