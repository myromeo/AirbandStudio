<script lang="ts">
  import { onMount } from 'svelte';
  import type { Channel, Plan } from './api';

  let {
    plan,
    channels,
    sampleRate,
    dev = 0,
  }: { plan: Plan; channels: Channel[]; sampleRate: number; dev?: number } = $props();

  interface Frame {
    type: string;
    dev: number;
    centre_hz: number;
    sample_rate: number;
    bins: number[];
  }

  // One chart for every window. Columns are spread evenly over the frequencies covered.
  const WIDTH = 1024;
  const HEIGHT = 180;
  const ROW_MS = 200; // the engine sends five frames a second
  const STALE_MS = 1500; // a window not heard from for this long is drawn dimmed
  // Dark to light in one direction, so it reads without colour vision.
  const RAMP = [
    [8, 8, 30],
    [40, 40, 120],
    [30, 130, 150],
    [130, 210, 90],
    [255, 240, 120],
  ];
  const BACKGROUND = RAMP[0];

  let measured = $state<number | null>(null);
  const rate = $derived(measured ?? sampleRate);
  let seen = $state(false);
  let width = $state(0);
  let hover = $state<number | null>(null);
  let canvas: HTMLCanvasElement;

  const low = $derived(Math.min(...plan.windows.map((w) => w.centre_hz)) - rate / 2);
  const high = $derived(Math.max(...plan.windows.map((w) => w.centre_hz)) + rate / 2);
  const x = (hz: number) => (hz - low) / (high - low);

  // The newest level of each column, 0 to 1, NaN where no window reaches.
  let level = new Float32Array(WIDTH).fill(NaN);
  let heard = new Float64Array(WIDTH);

  function colour(value: number): number[] {
    const at = Math.min(0.999, Math.max(0, value)) * (RAMP.length - 1);
    const i = Math.floor(at);
    return RAMP[i].map((from, c) => from + (RAMP[i + 1][c] - from) * (at - i));
  }

  function take(frame: Frame) {
    const bins = frame.bins;
    const floor = Float32Array.from(bins).sort()[bins.length >> 1];
    const start = Math.round(x(frame.centre_hz - frame.sample_rate / 2) * WIDTH);
    const end = Math.round(x(frame.centre_hz + frame.sample_rate / 2) * WIDTH);
    const now = performance.now();
    for (let column = Math.max(0, start); column < Math.min(WIDTH, end); column++) {
      // The strongest bin under each column, so a narrow carrier is not lost.
      const from = Math.floor(((column - start) / (end - start)) * bins.length);
      const to = Math.max(
        from + 1,
        Math.floor(((column + 1 - start) / (end - start)) * bins.length),
      );
      let strongest = -Infinity;
      for (let b = from; b < Math.min(to, bins.length); b++)
        strongest = Math.max(strongest, bins[b]);
      level[column] = (strongest - floor + 6) / 40;
      heard[column] = now;
    }
  }

  function scroll(context: CanvasRenderingContext2D, row: ImageData) {
    const now = performance.now();
    for (let column = 0; column < WIDTH; column++) {
      const value = level[column];
      let rgb = BACKGROUND;
      if (!Number.isNaN(value)) {
        rgb = colour(now - heard[column] > STALE_MS ? value * 0.35 : value);
      }
      row.data[column * 4] = rgb[0];
      row.data[column * 4 + 1] = rgb[1];
      row.data[column * 4 + 2] = rgb[2];
      row.data[column * 4 + 3] = 255;
    }
    context.drawImage(canvas, 0, 1);
    context.putImageData(row, 0, 0);
  }

  onMount(() => {
    const context = canvas.getContext('2d');
    if (!context) return;
    const row = context.createImageData(WIDTH, 1);
    const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
    let socket: WebSocket;
    let stopped = false;
    let fresh = false;
    function open() {
      socket = new WebSocket(`${scheme}://${location.host}/ws/spectrum`);
      socket.onmessage = (event) => {
        const frame: Frame = JSON.parse(event.data);
        if (frame.dev !== dev) return;
        if (frame.sample_rate !== rate) {
          measured = frame.sample_rate;
          level = new Float32Array(WIDTH).fill(NaN);
          heard = new Float64Array(WIDTH);
        }
        seen = true;
        fresh = true;
        take(frame);
      };
      socket.onclose = () => !stopped && setTimeout(open, 2000);
    }
    open();
    // Rows move at a steady pace whichever window is tuned, and stop when nothing arrives.
    const timer = setInterval(() => {
      if (!fresh || document.hidden) return;
      fresh = false;
      scroll(context, row);
    }, ROW_MS);
    return () => {
      stopped = true;
      clearInterval(timer);
      socket.close();
    };
  });

  const mhz = (hz: number, places = 3) => (hz / 1e6).toFixed(places);

  // Labels stand on end above their channel, reading upwards. Channels closer than a
  // label's height are spread apart, and a leader line goes back to the true frequency.
  const GAP = 16;
  const placed = $derived.by(() => {
    const found = plan.windows
      .flatMap((w) => w.freqs)
      .map((freq) => channels.find((c) => c.freq_hz === freq))
      .filter((c): c is Channel => c !== undefined)
      .sort((a, b) => a.freq_hz - b.freq_hz)
      .map((c) => ({ channel: c, true_x: x(c.freq_hz) * width, at: 0 }));
    found.forEach((p, i) => {
      p.at = Math.max(p.true_x, GAP / 2, i ? found[i - 1].at + GAP : -Infinity);
    });
    for (let i = found.length - 1; i >= 0; i--) {
      const limit = i === found.length - 1 ? width - GAP / 2 : found[i + 1].at - GAP;
      found[i].at = Math.min(found[i].at, limit);
    }
    return found.map((p) => ({ ...p, mark: x(p.channel.freq_hz) * 100 }));
  });
  // Tall enough for the longest label (about 7 px a character at 12 px).
  const STRIP = $derived(
    28 +
      7 * Math.max(6, ...placed.map((p) => `${p.channel.label} ${mhz(p.channel.freq_hz)}`.length)),
  );

  // Scale marks a round number of MHz apart, about every 90 pixels.
  const ticks = $derived.by(() => {
    const span = (high - low) / 1e6;
    const want = Math.max(2, Math.floor(width / 90));
    const step = [0.1, 0.2, 0.25, 0.5, 1, 2, 5, 10].find((s) => span / s <= want) ?? 10;
    const places = step >= 1 ? 0 : step === 0.25 ? 2 : 1;
    const first = Math.ceil(low / 1e6 / step);
    const marks = [];
    for (let i = first; i * step <= high / 1e6; i++) {
      const at = x(i * step * 1e6) * 100;
      // Not so near an edge that the number would be cut off.
      if (at > 3 && at < 97) marks.push({ at, text: (i * step).toFixed(places) });
    }
    return marks;
  });

  function point(event: PointerEvent) {
    const box = (event.currentTarget as HTMLElement).getBoundingClientRect();
    hover = low + ((event.clientX - box.left) / box.width) * (high - low);
  }
</script>

<div class="waterfall" bind:clientWidth={width}>
  <svg class="labels" width="100%" height={STRIP} aria-hidden="true">
    {#each placed as p (p.channel.freq_hz)}
      <path
        d={`M${p.true_x},${STRIP} V${STRIP - 6} L${p.at},${STRIP - 16} V${STRIP - 20}`}
        stroke={p.channel.colour}
      />
      <text transform={`translate(${p.at + 4}, ${STRIP - 24}) rotate(-90)`}>
        {p.channel.label}<tspan class="freq" dx="5">{mhz(p.channel.freq_hz)}</tspan>
      </text>
    {/each}
  </svg>
  <div class="plot" onpointermove={point} onpointerleave={() => (hover = null)} role="presentation">
    <div
      role="img"
      aria-label={`Waterfall from ${mhz(low)} to ${mhz(high)} MHz, newest at the top`}
    >
      <canvas bind:this={canvas} width={WIDTH} height={HEIGHT}></canvas>
    </div>
    {#each placed as p (p.channel.freq_hz)}
      <span class="mark" style:left={`${p.mark}%`} style:background={p.channel.colour}></span>
    {/each}
    {#if hover !== null}
      <span class="readout">{mhz(hover)} MHz</span>
    {/if}
  </div>
  <div class="scale muted" aria-hidden="true">
    {#each ticks as t (t.text)}
      <span style:left={`${t.at}%`}>{t.text}</span>
    {/each}
  </div>
  <p class="muted footnote">
    {seen ? 'MHz. Dimmed parts are not being listened to right now.' : 'Waiting for the spectrum…'}
  </p>
</div>

<style>
  .waterfall {
    position: relative;
    font-size: 12px;
  }
  .labels {
    display: block;
    overflow: visible;
  }
  .labels path {
    fill: none;
    stroke-width: 2;
    stroke-linejoin: round;
  }
  .labels text {
    fill: var(--text);
    font-size: 12px;
  }
  .labels .freq {
    fill: var(--muted);
    font-variant-numeric: tabular-nums;
  }
  .plot {
    position: relative;
  }
  canvas {
    display: block;
    width: 100%;
    height: 180px;
    background: rgb(8, 8, 30);
    border-radius: 6px;
  }
  .mark {
    position: absolute;
    top: 0;
    width: 2px;
    height: 8px;
    margin-left: -1px;
    pointer-events: none;
  }
  .readout {
    position: absolute;
    top: 6px;
    right: 6px;
    padding: 2px 6px;
    border-radius: 4px;
    background: rgb(0 0 0 / 0.6);
    color: #fff;
    font-variant-numeric: tabular-nums;
    pointer-events: none;
  }
  .scale {
    position: relative;
    height: 16px;
  }
  .scale span {
    position: absolute;
    transform: translateX(-50%);
    font-variant-numeric: tabular-nums;
  }
  .footnote {
    margin: 4px 0 0;
  }
</style>
