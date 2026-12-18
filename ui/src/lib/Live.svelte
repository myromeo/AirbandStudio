<script lang="ts">
  import type { State } from './api';
  import ChannelRow from './ChannelRow.svelte';
  import NowPanel from './NowPanel.svelte';
  import { callKey, key, type Live } from './telemetry.svelte';

  let {
    config,
    live,
    busy,
    change,
  }: {
    config: State;
    live: Live;
    busy: boolean;
    change: (path: string, body: unknown) => Promise<void>;
  } = $props();

  const readings = $derived(
    new Map(live.latest?.channels.map((c) => [key(c.dev, c.freq), c]) ?? []),
  );
  const device = $derived(live.latest?.devices[0]);
  const names = $derived(
    new Map(
      config.config.devices.flatMap((d, dev) => d.channels.map((c) => [key(dev, c.freq_hz), c])),
    ),
  );
  const windows = $derived(config.plans[0]?.windows.length ?? 0);
  const clipping = $derived((device?.clip_ratio ?? 0) > config.config.devices[0].auto.guard_clip);
  // A muted channel is not being listened to, so its calls are left out as on NOW.
  const recent = $derived(
    live.calls.filter((c) => names.get(key(c.dev, c.freq))?.mute === false).slice(0, 8),
  );
  const hh = (seconds: number) => new Date(seconds * 1000).toLocaleTimeString('en-GB').slice(0, 5);
  const length = (seconds: number) =>
    seconds < 60
      ? `${seconds.toFixed(0)} s`
      : `${Math.floor(seconds / 60)} m ${Math.round(seconds % 60)} s`;
</script>

<div class="columns">
  <div>
    <p class="summary">
      <span>Gain {(device?.tuner_gain_db ?? config.config.devices[0].gain_db).toFixed(1)} dB</span>
      <span>
        Headroom {device?.peak_dbfs != null ? `${(0 - device.peak_dbfs).toFixed(0)} dB` : '–'}
      </span>
      {#if windows > 1}<span>{windows} tuner windows</span>{/if}
      {#if clipping}<span class="warn">⚠ Clipping</span>{/if}
    </p>
    <NowPanel {live} channels={names} {readings} scanning={windows > 1} />

    {#each config.config.devices as d, dev (d.name)}
      <ul class="group">
        {#each d.channels as channel (channel.freq_hz)}
          <ChannelRow
            {channel}
            {busy}
            reading={readings.get(key(dev, channel.freq_hz))}
            onmute={(mute) => change('/api/channel', { dev, freq_hz: channel.freq_hz, mute })}
            onsquelch={(db) =>
              change('/api/channel', { dev, freq_hz: channel.freq_hz, squelch_snr_db: db })}
          />
        {/each}
      </ul>
    {/each}
  </div>
  <div>
    <h2 class="recent">Recent</h2>
    {#if recent.length}
      <ol class="group calls" aria-label="Recent calls">
        {#each recent as call (callKey(call))}
          <li>
            <span class="muted time">{hh(call.ts)}</span>
            <span class="who">{names.get(key(call.dev, call.freq))?.label}</span>
            <span class="muted">{length(call.duration_s)}</span>
            <span class="muted peak">{call.peak_snr_db.toFixed(0)} dB</span>
          </li>
        {/each}
      </ol>
    {:else}
      <p class="muted">No calls yet.</p>
    {/if}
  </div>
</div>

<style>
  ul,
  ol {
    list-style: none;
    margin: 0;
    padding-block: 0;
  }
  ul :global(li) {
    border-bottom: 0.5px solid var(--line);
  }
  ul :global(li:last-child) {
    border-bottom: 0;
  }
  .summary {
    display: flex;
    flex-wrap: wrap;
    gap: 2px 14px;
    margin: 0 0 6px;
    font-size: 13px;
    color: var(--muted);
    font-variant-numeric: tabular-nums;
  }
  .warn {
    color: var(--bad);
    font-weight: 600;
  }
  .calls li {
    display: flex;
    align-items: baseline;
    gap: 10px;
    padding: 8px 0;
    border-bottom: 0.5px solid var(--line);
    font-size: 14px;
    font-variant-numeric: tabular-nums;
  }
  .calls li:last-child {
    border-bottom: 0;
  }
  .who {
    flex: 1;
    font-weight: 600;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  /* One column: a few calls under the channels. Two columns: more beside them. */
  .calls li:nth-child(n + 4) {
    display: none;
  }
  @media (min-width: 1100px) {
    .calls li:nth-child(-n + 8) {
      display: flex;
    }
  }
</style>
