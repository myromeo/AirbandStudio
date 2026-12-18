<script lang="ts">
  import type { Channel, ChannelReading } from './api';

  let {
    channel,
    reading,
    busy,
    onmute,
    onsquelch,
  }: {
    channel: Channel;
    reading?: ChannelReading;
    busy: boolean;
    onmute: (mute: boolean) => void;
    onsquelch: (db: number | null) => void;
  } = $props();

  let expanded = $state(false);

  const SCALE_DB = 40;
  const percent = (db: number) => Math.min(100, Math.max(0, (db / SCALE_DB) * 100));
  const snr = $derived(reading?.snr_db ?? null);
  const threshold = $derived(
    reading?.squelch_threshold_dbfs != null && reading.noise_dbfs != null
      ? reading.squelch_threshold_dbfs - reading.noise_dbfs
      : null,
  );
  const open = $derived(reading?.squelch_open ?? false);
  const away = $derived(reading?.active === false);
  // While the tuner is on another window the row dims; a label there would only flicker.

  const LEVELS = [2, 3, 4, 6, 9.5, 12, 15];
  const levels = $derived(
    channel.squelch_snr_db && !LEVELS.includes(channel.squelch_snr_db)
      ? [...LEVELS, channel.squelch_snr_db].sort((a, b) => a - b)
      : LEVELS,
  );
</script>

<li>
  <div class="line">
    <button
      class="plain name"
      aria-expanded={expanded}
      aria-label={`${channel.label} settings`}
      onclick={() => (expanded = !expanded)}
    >
      <span class="dot" class:on={open && !channel.mute && !away} style:background={channel.colour}
      ></span>
      <span class="label">{channel.label}</span>
      <span class="muted freq">{(channel.freq_hz / 1e6).toFixed(3)}</span>
      {#if channel.mute}<span class="muted">Muted</span>{/if}
    </button>
    <div
      class="track"
      role="meter"
      aria-label={`${channel.label} signal to noise ratio`}
      aria-valuemin="0"
      aria-valuemax={SCALE_DB}
      aria-valuenow={Math.min(SCALE_DB, Math.max(0, snr ?? 0))}
      aria-valuetext={snr === null ? 'no reading' : `${snr.toFixed(1)} dB`}
    >
      <div
        class="bar"
        class:stale={away}
        style:width={`${percent(snr ?? 0)}%`}
        style:background={channel.colour}
      ></div>
      {#if threshold !== null}
        <div class="marker" style:left={`${percent(threshold)}%`} title="Squelch threshold"></div>
      {/if}
    </div>
    <span class="value" class:stale={away} class:open={open && !channel.mute && !away}>
      {snr === null ? '–' : Math.max(0, snr).toFixed(0)}
    </span>
  </div>
  {#if expanded}
    <div class="settings">
      <label class="squelch">
        <span>Squelch</span>
        <select
          aria-label={`Squelch for ${channel.label}`}
          disabled={busy}
          value={channel.squelch_snr_db == null ? '' : String(channel.squelch_snr_db)}
          onchange={(e) => {
            const value = e.currentTarget.value;
            onsquelch(value === '' ? null : Number(value));
          }}
        >
          <option value="">Default</option>
          {#each levels as db (db)}
            <option value={String(db)}>{db} dB</option>
          {/each}
          <option value="0">Always open</option>
        </select>
      </label>
      <button
        class="plain"
        disabled={busy}
        aria-pressed={channel.mute}
        aria-label={`Mute ${channel.label}`}
        onclick={() => onmute(!channel.mute)}
      >
        {channel.mute ? 'Unmute' : 'Mute'}
      </button>
    </div>
  {/if}
</li>

<style>
  .line {
    display: flex;
    align-items: center;
    gap: 10px;
    min-height: 44px;
  }
  .name {
    flex: 1 1 0;
    min-width: 0;
    display: flex;
    gap: 8px;
    padding: 0;
    text-align: left;
    color: var(--text);
    min-height: 44px;
    align-items: center;
  }
  .label {
    font-weight: 600;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .dot {
    width: 10px;
    height: 10px;
    border-radius: 50%;
    flex: none;
    opacity: 0.45;
  }
  .dot.on {
    opacity: 1;
    outline: 2px solid var(--good);
    outline-offset: 1px;
  }
  .freq,
  .value {
    font-variant-numeric: tabular-nums;
    font-size: 14px;
  }
  .value {
    min-width: 2em;
    text-align: right;
  }
  .value.open {
    color: var(--good);
    font-weight: 600;
  }
  .stale {
    opacity: 0.4;
  }
  .track {
    position: relative;
    flex: 0 0 34%;
    height: 6px;
    border-radius: 3px;
    background: var(--track);
  }
  .bar {
    height: 100%;
    border-radius: 3px;
    transition: width 0.3s linear;
  }
  .marker {
    position: absolute;
    top: -3px;
    width: 2px;
    height: 12px;
    background: var(--text);
  }
  .settings {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 16px;
    padding: 0 0 10px 20px;
  }
  .squelch {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 13px;
    color: var(--muted);
  }
  .squelch select {
    width: auto;
    margin: 0;
    min-height: 28px;
    padding: 2px 8px;
    font-size: 13px;
  }
  .settings button {
    font-size: 13px;
  }
</style>
