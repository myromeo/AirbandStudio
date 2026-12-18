<script lang="ts">
  import type { Channel, ChannelReading } from './api';
  import { key, type Live } from './telemetry.svelte';

  const SPAN_S = 60;
  const W = 600;
  const H = 72;
  let {
    live,
    channels,
    readings,
    scanning,
  }: {
    live: Live;
    channels: Map<string, Channel>;
    readings: Map<string, ChannelReading>;
    scanning: boolean;
  } = $props();
  const listened = $derived([...channels.values()].filter((c) => !c.mute).length);
  const hh = (s: number) => new Date(s * 1000).toLocaleTimeString('en-GB').slice(0, 5);

  /** Who is talking now, or else who spoke last, or else the first channel listened to. */
  const focus = $derived.by(() => {
    let best: { id: string; snr: number } | null = null;
    for (const [id, r] of readings) {
      const c = channels.get(id);
      if (!c || c.mute || !r.squelch_open || !r.active) continue;
      const snr = r.snr_db ?? 0;
      if (!best || snr > best.snr) best = { id, snr };
    }
    if (best) return { id: best.id, talking: true };
    const last = live.calls.find((c) => channels.get(key(c.dev, c.freq))?.mute === false);
    if (last) return { id: key(last.dev, last.freq), talking: false };
    const first = [...channels].find(([, c]) => !c.mute);
    return first ? { id: first[0], talking: false } : null;
  });
  const channel = $derived(focus ? channels.get(focus.id) : undefined);
  const reading = $derived(focus ? readings.get(focus.id) : undefined);
  const since = $derived(focus?.talking ? live.openedAt.get(focus.id) : undefined);
  const seconds = $derived(
    since != null && live.latest ? Math.max(0, live.latest.ts - since) : null,
  );
  const lastCall = $derived(
    focus && !focus.talking ? live.calls.find((c) => key(c.dev, c.freq) === focus.id) : undefined,
  );

  // The last minute of this channel, as signal and noise floor in dBFS.
  const points = $derived.by(() => {
    if (!focus || !live.latest) return [];
    const end = live.latest.ts;
    return live.history
      .filter((s) => s.ts >= end - SPAN_S)
      .map((s) => ({
        age: end - s.ts,
        ...(s.values.get(focus.id) ?? { signal: null, noise: null }),
      }));
  });
  const threshold = $derived(reading?.squelch_threshold_dbfs ?? null);
  const range = $derived.by(() => {
    const values = points.flatMap((p) => [p.signal, p.noise]).filter((v) => v != null);
    if (threshold != null) values.push(threshold);
    if (!values.length) return { lo: -60, hi: 0 };
    let lo = Math.floor(Math.min(...values) - 3);
    let hi = Math.ceil(Math.max(...values) + 3);
    if (hi - lo < 24) [lo, hi] = [lo - (24 - (hi - lo)) / 2, hi + (24 - (hi - lo)) / 2];
    return { lo, hi };
  });
  const x = (age: number) => W - (age / SPAN_S) * W;
  const y = (db: number) => H - ((db - range.lo) / (range.hi - range.lo)) * H;
  function path(pick: 'signal' | 'noise') {
    let d = '';
    let pen = false;
    for (const p of points) {
      const v = p[pick];
      if (v == null) {
        pen = false;
        continue;
      }
      d += `${pen ? 'L' : 'M'}${x(p.age).toFixed(1)},${y(v).toFixed(1)}`;
      pen = true;
    }
    return d;
  }
  const signalPath = $derived(path('signal'));
  const noisePath = $derived(path('noise'));

  let hover = $state<number | null>(null);
  const hovered = $derived(hover == null ? null : points[hover]);
  function move(event: PointerEvent) {
    const box = (event.currentTarget as SVGElement).getBoundingClientRect();
    const age = (1 - (event.clientX - box.left) / box.width) * SPAN_S;
    let best = -1;
    points.forEach((p, i) => {
      if (best < 0 || Math.abs(p.age - age) < Math.abs(points[best].age - age)) best = i;
    });
    hover = best < 0 ? null : best;
  }

  const db = (v: number | null | undefined, digits = 0) => (v == null ? '–' : v.toFixed(digits));
  const length = (s: number) =>
    s < 60 ? `${s.toFixed(0)} s` : `${Math.floor(s / 60)} m ${Math.round(s % 60)} s`;
  const offset = $derived(
    reading?.offset_hz != null && (reading.offset_coh ?? 0) >= 0.6 ? reading.offset_hz : null,
  );
</script>

<section class="card now" aria-label="Now" class:talking={focus?.talking}>
  <div class="head">
    {#if channel && focus?.talking}
      <span class="tag">NOW</span>
      <strong>{channel.label}</strong>
      <span class="muted">{(channel.freq_hz / 1e6).toFixed(3)}</span>
      <span class="when">{seconds !== null ? length(seconds) : ''}</span>
    {:else}
      <span class="tag">{scanning ? 'SCANNING' : 'LISTENING'}</span>
      <strong class="idle">{listened} {listened === 1 ? 'channel' : 'channels'}</strong>
      {#if channel}
        <!-- Between calls the trace keeps showing the channel heard most recently. -->
        <span class="when">
          {channel.label}{lastCall ? ` at ${hh(lastCall.ts)}` : ''}
        </span>
      {/if}
    {/if}
  </div>

  {#if channel}
    <div class="plot">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        preserveAspectRatio="none"
        role="img"
        aria-label={`${channel.label}: signal and noise floor over the last minute`}
        onpointermove={move}
        onpointerleave={() => (hover = null)}
      >
        {#if threshold != null}
          <line class="squelch" x1="0" x2={W} y1={y(threshold)} y2={y(threshold)} />
        {/if}
        <path class="noise" d={noisePath} />
        <path class="signal" d={signalPath} style:stroke={channel.colour} />
        {#if hovered}
          <line class="cursor" x1={x(hovered.age)} x2={x(hovered.age)} y1="0" y2={H} />
        {/if}
      </svg>
      <span class="axis top">{range.hi.toFixed(0)}</span>
      <span class="axis bottom">{range.lo.toFixed(0)} dBFS</span>
      <span class="axis middle">60 s</span>
    </div>
    <dl class="figures">
      {#if hovered}
        <div>
          <dt>{hovered.age.toFixed(0)} s ago</dt>
          <dd></dd>
        </div>
        <div>
          <dt>Signal</dt>
          <dd>{db(hovered.signal, 1)}</dd>
        </div>
        <div>
          <dt>Noise</dt>
          <dd>{db(hovered.noise, 1)}</dd>
        </div>
        <div>
          <dt>SNR</dt>
          <dd>
            {hovered.signal != null && hovered.noise != null
              ? (hovered.signal - hovered.noise).toFixed(1)
              : '–'}
          </dd>
        </div>
      {:else}
        <div>
          <dt>SNR</dt>
          <dd class="big">{db(reading?.snr_db != null ? Math.max(0, reading.snr_db) : null)} dB</dd>
        </div>
        <div>
          <dt><span class="key" style:background={channel.colour}></span>Signal</dt>
          <dd>{db(reading?.signal_dbfs, 1)}</dd>
        </div>
        <div>
          <dt><span class="key noise-key"></span>Noise</dt>
          <dd>{db(reading?.noise_dbfs, 1)}</dd>
        </div>
        <div>
          <dt>Offset</dt>
          <dd title="How far the carrier sits from the channel">
            {offset == null ? '–' : `${offset > 0 ? '+' : ''}${offset.toFixed(0)} Hz`}
          </dd>
        </div>
      {/if}
    </dl>
  {/if}
</section>

<style>
  .now {
    margin: 0 0 10px;
  }
  .head {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 2px 10px;
  }
  .head strong {
    font-size: 20px;
  }
  .head .idle {
    font-weight: 500;
    color: var(--muted);
  }
  .tag {
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.08em;
    color: var(--muted);
  }
  .talking .tag {
    color: var(--good);
  }
  .when {
    margin-left: auto;
    font-size: 14px;
    color: var(--muted);
    font-variant-numeric: tabular-nums;
  }
  /* The scale sits in a gutter to the right, clear of the trace. */
  .plot {
    position: relative;
    margin: 10px 0 4px;
    padding: 0 52px 0 0;
  }
  svg {
    display: block;
    width: 100%;
    height: 72px;
    border-bottom: 0.5px solid var(--line);
    touch-action: pan-y;
  }
  path,
  line {
    fill: none;
    vector-effect: non-scaling-stroke;
  }
  .signal {
    stroke-width: 2;
    stroke-linejoin: round;
  }
  .noise {
    stroke: var(--muted);
    stroke-width: 1.5;
    stroke-dasharray: 4 3;
  }
  .squelch {
    stroke: var(--line);
    stroke-width: 1;
  }
  .cursor {
    stroke: var(--text);
    stroke-width: 1;
    opacity: 0.5;
  }
  .axis {
    position: absolute;
    font-size: 11px;
    color: var(--muted);
    font-variant-numeric: tabular-nums;
    pointer-events: none;
  }
  .top {
    top: -2px;
    right: 0;
  }
  .bottom {
    top: 58px;
    right: 0;
  }
  .middle {
    top: 28px;
    right: 0;
  }
  .figures {
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 8px;
    margin: 6px 0 0;
  }
  dt {
    font-size: 12px;
    color: var(--muted);
  }
  dd {
    margin: 1px 0 0;
    font-size: 16px;
    font-variant-numeric: tabular-nums;
  }
  dd.big {
    font-weight: 600;
  }
  .key {
    display: inline-block;
    width: 10px;
    height: 3px;
    margin-right: 5px;
    vertical-align: middle;
    border-radius: 2px;
  }
  .noise-key {
    background: var(--muted);
  }
</style>
