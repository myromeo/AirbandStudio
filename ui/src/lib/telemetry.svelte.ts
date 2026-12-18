import { get, type Telemetry } from './api';

const HISTORY_SECONDS = 600;

export interface Sample {
  ts: number;
  values: Map<string, { signal: number | null; noise: number | null }>;
}

export interface Call {
  ts: number;
  dev: number;
  freq: number;
  duration_s: number;
  peak_snr_db: number;
}

const callId = (c: Call) => `${c.ts}:${c.dev}:${c.freq}`;

/** Newest first, each call once: the list and the socket can both carry the same call. */
function merge(a: Call[], b: Call[]): Call[] {
  const all = new Map([...a, ...b].map((c) => [callId(c), c]));
  return [...all.values()].sort((x, y) => y.ts - x.ts).slice(0, 50);
}

export const callKey = callId;

export const key = (dev: number, freq: number) => `${dev}:${freq}`;

/** Live telemetry over a WebSocket that reconnects by itself. */
export class Live {
  latest = $state.raw<Telemetry | null>(null);
  history = $state.raw<Sample[]>([]);
  connected = $state(false);
  /** Calls that have ended, newest first. */
  calls = $state.raw<Call[]>([]);
  /** When each open channel started, by key. */
  openedAt = $state.raw<Map<string, number>>(new Map());
  private socket: WebSocket | null = null;
  private stopped = false;
  private delay = 500;

  constructor() {
    this.open();
  }

  private open() {
    const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
    const socket = new WebSocket(`${scheme}://${location.host}/ws/live`);
    this.socket = socket;
    socket.onopen = () => {
      this.connected = true;
      this.delay = 500;
      // Calls that were open before this connection have no known start.
      this.openedAt = new Map();
      get<Call[]>('/api/calls')
        .then((calls) => (this.calls = merge(this.calls, calls)))
        .catch(() => {});
    };
    socket.onmessage = (event) => {
      const message = JSON.parse(event.data);
      if (message.type === 'telemetry') this.add(message);
      else if (message.type === 'tx') this.transmission(message);
    };
    socket.onclose = (event) => {
      this.connected = false;
      if (this.stopped) return;
      setTimeout(() => !this.stopped && this.open(), this.delay);
      this.delay = Math.min(this.delay * 2, 10_000);
    };
  }

  private transmission(message: {
    event: string;
    ts: number;
    dev: number;
    freq: number;
    duration_s?: number;
    peak_snr_db?: number;
  }) {
    const id = key(message.dev, message.freq);
    const opened = new Map(this.openedAt);
    if (message.event === 'open') {
      opened.set(id, message.ts);
    } else if (message.event === 'close') {
      opened.delete(id);
      const call = {
        ts: message.ts,
        dev: message.dev,
        freq: message.freq,
        duration_s: message.duration_s ?? 0,
        peak_snr_db: message.peak_snr_db ?? 0,
      };
      this.calls = merge(this.calls, [call]);
    }
    this.openedAt = opened;
  }

  private add(message: Telemetry) {
    this.latest = message;
    const values = new Map(
      message.channels.map((c) => [
        key(c.dev, c.freq),
        { signal: c.signal_dbfs, noise: c.noise_dbfs },
      ]),
    );
    const cutoff = message.ts - HISTORY_SECONDS;
    this.history = [...this.history.filter((s) => s.ts >= cutoff), { ts: message.ts, values }];
  }

  close() {
    this.stopped = true;
    this.socket?.close();
  }
}
