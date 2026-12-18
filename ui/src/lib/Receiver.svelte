<script lang="ts">
  import { onMount } from 'svelte';
  import { get, type AutoGain, type PpmPoint, type ReceiverState, type State } from './api';
  import type { Live } from './telemetry.svelte';
  import SweepChart from './SweepChart.svelte';
  import PpmChart from './PpmChart.svelte';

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

  const RATES = [1_024_000, 1_536_000, 2_048_000, 2_400_000, 2_560_000];
  const SIZES = [256, 512, 1024, 2048, 4096, 8192];
  const FIELDS: [Exclude<keyof AutoGain, 'nightly_hour_utc' | 'reference_hz'>, string, number][] = [
    ['settle_s', 'Settle time per step (s)', 0.5],
    ['measure_s', 'Measure time per step (s)', 1],
    ['margin_db', 'Margin past the knee (dB)', 0.5],
    ['snr_margin_db', 'Accept this much below the best SNR (dB)', 0.1],
    ['knee_slope', 'Knee slope (dB per dB)', 0.05],
    ['max_peak_dbfs', 'Sweep peak limit (dBFS)', 0.5],
    ['max_clip', 'Sweep clip limit (fraction)', 0.0001],
    ['guard_peak_dbfs', 'Guard peak limit (dBFS)', 0.5],
    ['peak_hold_s', 'Peak must last (s)', 0.5],
    ['guard_clip', 'Guard clip limit (fraction)', 0.0001],
    ['clip_hold_s', 'Clipping must last (s)', 0.5],
    ['cooldown_s', 'Wait between steps (s)', 1],
    ['recover_s', 'Quiet time before raising (s)', 10],
  ];

  const device = $derived(config.config.devices[0]);
  const filters = $derived(new Set(device.channels.map((c) => c.bandwidth)));
  const reading = $derived(live.latest?.devices[0]);
  const mode = $derived(device.gain_mode);
  const tunerGain = $derived(reading?.tuner_gain_db ?? device.gain_db);
  const nearestStep = $derived(
    config.gains_db.reduce((a, b) => (Math.abs(b - tunerGain) < Math.abs(a - tunerGain) ? b : a)),
  );
  const headroom = $derived(reading?.peak_dbfs == null ? null : Math.max(0, -reading.peak_dbfs));

  let receiver = $state.raw<ReceiverState | null>(null);
  const sweeping = $derived(receiver?.sweep != null);
  const locked = $derived(busy || sweeping);
  const points = $derived(receiver?.sweep?.points ?? receiver?.result?.points ?? []);
  const result = $derived(sweeping ? null : (receiver?.result ?? null));

  async function refresh() {
    try {
      receiver = await get<ReceiverState>('/api/receiver');
    } catch {
      // The connection status above already says so.
    }
  }

  let history = $state.raw<PpmPoint[]>([]);
  async function refreshHistory() {
    try {
      history = await get<PpmPoint[]>('/api/ppm?hours=24');
    } catch {
      // As above.
    }
  }

  onMount(() => {
    refresh();
    refreshHistory();
    // Quick while a sweep reports its steps, otherwise slow: nothing else here moves fast.
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      if (!document.hidden) await refresh();
      timer = setTimeout(poll, sweeping ? 1000 : 3000);
    };
    timer = setTimeout(poll, 3000);
    const slow = setInterval(refreshHistory, 30_000);
    return () => {
      clearTimeout(timer);
      clearInterval(slow);
    };
  });

  const ppm = $derived(receiver?.ppm ?? null);
  const signed = (value: number, digits = 1) =>
    `${value > 0 ? '+' : ''}${value.toFixed(digits)} ppm`;
  const ppmReference = $derived(
    device.channels.find((c) => c.freq_hz === device.ppm_reference_hz) ?? null,
  );
  // A frequency typed in, used when it is not one of the channels.
  let otherMhz = $state('');
  let typing = $state(false);

  function measureOn(value: string) {
    if (value === 'other') {
      typing = true;
      return;
    }
    typing = false;
    act('/api/ppm/reference', { freq_hz: value === '' ? null : Number(value) });
  }

  function useOther(event: SubmitEvent) {
    event.preventDefault();
    const hz = Math.round(Number(otherMhz) * 1e6);
    if (!Number.isFinite(hz) || hz < 24_000_000) return;
    typing = false;
    otherMhz = '';
    act('/api/ppm/reference', { freq_hz: hz });
  }

  async function act(path: string, body: unknown) {
    await change(path, body);
    await refresh();
  }

  // Restart settings are edited first and applied together.
  let rate = $state<number | null>(null);
  let size = $state<number | null>(null);
  let windows = $state<number | null>(null);
  const newRate = $derived(rate ?? device.sample_rate);
  const newSize = $derived(size ?? device.fft_size);
  const pending = $derived(newRate !== device.sample_rate || newSize !== device.fft_size);

  async function chooseRate(value: number) {
    rate = value;
    windows = null;
    const plan = await get<{ windows: unknown[] }>(`/api/plan?sample_rate=${value}`);
    windows = plan.windows.length;
  }

  function revert() {
    rate = size = windows = null;
  }

  async function applyRestart() {
    await act('/api/receiver/restart', { sample_rate: newRate, fft_size: newSize });
    revert();
  }

  function saveSettings(event: SubmitEvent) {
    event.preventDefault();
    const data = new FormData(event.currentTarget as HTMLFormElement);
    const settings: Record<string, number | null> = { ...device.auto };
    for (const [name, value] of data) settings[name] = value === '' ? null : Number(value);
    act('/api/autogain', { settings });
  }

  // A station that never stops (such as an ATIS) makes the best reference.
  let referenceMhz = $state('');
  const referenceHz = $derived(Math.round(Number(referenceMhz) * 1e6));
  const referenceOk = $derived(
    referenceHz >= 108e6 &&
      referenceHz <= 137e6 &&
      !device.channels.some((c) => c.freq_hz === referenceHz),
  );
  const addReference = () =>
    act('/api/channels', {
      window_dwell_s: device.window_dwell_s,
      channels: [
        ...device.channels,
        {
          freq_hz: referenceHz,
          label: 'Reference',
          colour: '#8e8e93',
          group: 'Reference',
          squelch_snr_db: null,
          mute: true,
          bandwidth: 'full',
          notes: 'Constant broadcast, muted. Used by the gain sweep.',
        },
      ],
    });

  const mhz = (hz: number) => `${(hz / 1e6).toFixed(3)} MHz`;
  const clock = (ts: number) => new Date(ts * 1000).toLocaleTimeString('en-GB');
</script>

<div class="columns">
  <div>
    <h2>Gain</h2>
    <div class="group">
      <div class="row">
        <span>Gain control</span>
        <span class="segmented" role="group" aria-label="Gain control">
          <button
            aria-pressed={mode === 'manual'}
            disabled={locked || device.tuner_agc}
            onclick={() => act('/api/receiver', { gain_mode: 'manual' })}>Manual</button
          >
          <button
            aria-pressed={mode === 'auto'}
            disabled={locked || !receiver?.result}
            onclick={() => act('/api/receiver', { gain_mode: 'auto' })}>Automatic</button
          >
        </span>
      </div>
      <label class="row">
        Tuner gain
        <select
          disabled={locked || mode !== 'manual' || device.tuner_agc}
          value={nearestStep}
          onchange={(e) => act('/api/receiver', { gain_db: Number(e.currentTarget.value) })}
        >
          {#each config.gains_db as gain (gain)}
            <option value={gain}>{gain.toFixed(1)} dB</option>
          {/each}
        </select>
      </label>
      <label class="row">
        Tuner AGC
        <input
          type="checkbox"
          role="switch"
          disabled={locked}
          checked={device.tuner_agc}
          onchange={(e) => act('/api/receiver', { tuner_agc: e.currentTarget.checked })}
        />
      </label>
      <label class="row">
        RTL AGC
        <input
          type="checkbox"
          role="switch"
          disabled={locked}
          checked={device.rtl_agc}
          onchange={(e) => act('/api/receiver', { rtl_agc: e.currentTarget.checked })}
        />
      </label>
    </div>
    <p class="footnote">
      The two AGCs are separate hardware switches, both experimental. With Tuner AGC on, the tuner
      picks its own gain.
    </p>

    <h2>Frequency</h2>
    <div class="group">
      <div class="row">
        <span>Correction</span>
        <span class="segmented" role="group" aria-label="Correction">
          <button
            aria-pressed={!device.auto_correction}
            disabled={locked}
            onclick={() => act('/api/receiver', { auto_correction: false })}>Manual</button
          >
          <button
            aria-pressed={device.auto_correction}
            disabled={locked}
            onclick={() => act('/api/receiver', { auto_correction: true })}>Automatic</button
          >
        </span>
      </div>
      <label class="row">
        Applied (ppm)
        <input
          type="number"
          min="-200"
          max="200"
          step="1"
          disabled={locked || device.auto_correction}
          value={device.correction_ppm}
          onchange={(e) => {
            const value = e.currentTarget.valueAsNumber;
            if (Number.isInteger(value)) act('/api/receiver', { correction_ppm: value });
          }}
        />
      </label>
      <label class="row">
        Measure on
        <select
          disabled={locked}
          value={typing ? 'other' : String(device.ppm_reference_hz ?? '')}
          onchange={(e) => measureOn(e.currentTarget.value)}
        >
          <option value="">Every transmission</option>
          {#each device.channels as c (c.freq_hz)}
            <option value={String(c.freq_hz)}>{c.label} ({mhz(c.freq_hz)})</option>
          {/each}
          <option value="other">Another frequency…</option>
        </select>
      </label>
      {#if typing}
        <form class="row" onsubmit={useOther}>
          <label for="ppm-other">Frequency (MHz)</label>
          <span>
            <input
              id="ppm-other"
              type="number"
              min="24"
              max="1766"
              step="0.001"
              required
              bind:value={otherMhz}
            />
            <button type="submit" class="plain" disabled={locked}>Use</button>
          </span>
        </form>
      {/if}
      <div class="row">
        <span>Measured</span>
        <span>{ppm?.error_ppm == null ? 'Measuring' : signed(ppm.error_ppm)}</span>
      </div>
      <div class="row">
        <span>Left over</span>
        <span>{ppm?.remaining_ppm == null ? '–' : signed(ppm.remaining_ppm)}</span>
      </div>
    </div>
    <p class="footnote">
      {#if ppm?.source === 'reference'}
        Measured on {ppmReference?.label ?? 'the reference'} ({ppm.readings} readings).
      {:else if ppm?.source === 'transmissions'}
        The median of {ppm.readings} transmissions on {ppm.channels}
        {ppm.channels === 1 ? 'channel' : 'channels'}, typically within ±{ppm.spread_ppm?.toFixed(
          1,
        )}
        ppm of it. Each transmitter is a little off, so a station that never stops, such as an ATIS, is
        steadier.
      {:else if ppmReference}
        Waiting for {ppmReference.label}: {ppm?.readings ?? 0} of {ppm?.needed ?? 3} readings.
        {#if ppmReference.mute}It is muted, so the receiver tunes to it for a few seconds every
          couple of minutes.{/if}
      {:else}
        Every clear transmission counts: {ppm?.readings ?? 0} of {ppm?.needed ?? 5} heard so far.
      {/if}
      {#if ppm && ppm.error_ppm === null}
        {#if ppm.best_coherence === null}
          Nothing has been heard in the last two minutes.
        {:else}
          The clearest carrier lately scored {ppm.best_coherence.toFixed(2)}; it needs {ppm.needs_coherence}
          to count.
        {/if}
      {/if}
      {#if ppm?.note}<strong>{ppm.note}.</strong>{/if}
    </p>
    {#if history.length > 1}
      <div class="card"><PpmChart points={history} /></div>
    {/if}

    <h2>Level</h2>
    <div class="card">
      <div class="meter-label">
        <span>Headroom</span>
        <span>{headroom === null ? '–' : `${headroom.toFixed(1)} dB`}</span>
      </div>
      <div
        class="track"
        role="meter"
        aria-label="Headroom below full scale"
        aria-valuemin="0"
        aria-valuemax="30"
        aria-valuenow={Math.min(30, headroom ?? 0)}
        aria-valuetext={headroom === null ? 'no reading' : `${headroom.toFixed(1)} dB`}
      >
        <div
          class="bar"
          class:low={headroom !== null && headroom < -device.auto.max_peak_dbfs}
          style:width={`${(Math.min(30, headroom ?? 0) / 30) * 100}%`}
        ></div>
      </div>
      {#if headroom !== null && headroom < -device.auto.max_peak_dbfs}
        <p class="error">⚠ Little headroom: strong signals may distort.</p>
      {/if}
      <p class="muted clipping">
        Clipping: {reading?.clip_ratio == null ? '–' : `${(reading.clip_ratio * 100).toFixed(3)} %`}
      </p>
    </div>

    <h2>Audio filter</h2>
    <div class="group">
      <label class="row">
        Filter
        <select
          disabled={locked}
          value={filters.size === 1 ? [...filters][0] : 'mixed'}
          onchange={(e) => act('/api/receiver', { bandwidth: e.currentTarget.value })}
        >
          {#if filters.size !== 1}<option value="mixed" disabled>Mixed</option>{/if}
          <option value="full">Full</option>
          <option value="narrow">Narrow</option>
          <option value="tight">Tight</option>
        </select>
      </label>
    </div>
    <p class="footnote">
      Applies to every channel; a channel can differ on the Channels page. Narrower cuts more hiss,
      but a carrier well off its channel can be cut too.
    </p>

    <h2>Audio level</h2>
    <div class="group">
      <label class="row">
        Carrier-referenced audio (experimental)
        <input
          type="checkbox"
          role="switch"
          disabled={locked}
          checked={device.carrier_normalise}
          onchange={(e) => act('/api/receiver', { carrier_normalise: e.currentTarget.checked })}
        />
      </label>
    </div>
    <p class="footnote">
      Sets loudness from how strongly a voice modulates the carrier. Switch it while listening and
      keep whichever sounds better.
    </p>
  </div>

  <div>
    <h2>Auto gain sweep</h2>
    <div class="card">
      <p class="muted intro">
        Tries each gain step. With a constant broadcast to measure against, it picks the lowest gain
        that hears it about as well as any. Without one it looks for where the noise floor starts to
        rise.
      </p>
      <label>
        Measure against
        <select
          disabled={locked}
          value={device.auto.reference_hz ?? ''}
          onchange={(e) => {
            const value = e.currentTarget.value;
            act('/api/autogain', {
              settings: { ...device.auto, reference_hz: value === '' ? null : Number(value) },
            });
          }}
        >
          <option value="">Noise floor only</option>
          {#each device.channels as c (c.freq_hz)}
            <option value={c.freq_hz}>{c.label} ({mhz(c.freq_hz)})</option>
          {/each}
        </select>
      </label>
      <div class="pair">
        <label>
          Add a reference (MHz)
          <input
            type="number"
            inputmode="decimal"
            step="0.005"
            min="108"
            max="137"
            placeholder="e.g. a local ATIS"
            disabled={locked}
            bind:value={referenceMhz}
          />
        </label>
        <button class="plain" disabled={locked || !referenceOk} onclick={addReference}>
          Add as a muted channel
        </button>
      </div>
      <div class="pair">
        {#each [['sweep_min_db', 'Sweep from'], ['sweep_max_db', 'Sweep to']] as const as [field, name] (field)}
          <label>
            {name}
            <select
              disabled={locked}
              value={device.auto[field]}
              onchange={(e) =>
                act('/api/autogain', {
                  settings: { ...device.auto, [field]: Number(e.currentTarget.value) },
                })}
            >
              {#each config.gains_db as gain (gain)}
                <option value={gain}>{gain.toFixed(1)} dB</option>
              {/each}
              {#if !config.gains_db.includes(device.auto[field])}
                <option value={device.auto[field]}>{device.auto[field]} dB</option>
              {/if}
            </select>
          </label>
        {/each}
      </div>

      {#if receiver?.sweep}
        <p>
          <progress max={receiver.sweep.total} value={receiver.sweep.points.length}></progress>
          Step {receiver.sweep.points.length + 1} of {receiver.sweep.total}
        </p>
        <button disabled={busy} onclick={() => act('/api/sweep/stop', {})}>Stop sweep</button>
      {:else}
        <button
          class="wide"
          disabled={busy || !live.latest || device.tuner_agc || device.rtl_agc}
          onclick={() => act('/api/sweep', {})}
        >
          Start sweep
        </button>
      {/if}
      {#if receiver?.error}<p class="error" role="alert">{receiver.error}</p>{/if}

      {#if points.length}
        {#key points[0].snr_db == null}
          <SweepChart
            {points}
            fit={result?.fit ?? []}
            knee={result?.knee_db ?? null}
            chosen={result?.chosen_db ?? null}
          />
        {/key}
      {/if}
      {#if result}
        <p><strong>{result.chosen_db.toFixed(1)} dB.</strong> {result.summary}</p>
        <p class="muted">
          {#if result.method === 'snr'}
            Chosen from the reference.
          {:else}
            {result.knee_db === null ? 'No knee' : `Knee ${result.knee_db.toFixed(1)} dB`},
            {result.method === 'fit' ? 'from a fitted curve' : 'from the slope between steps'}.
          {/if}
          Measured at {clock(result.finished)}.
        </p>
        {#if device.gain_mode !== 'auto'}
          <button disabled={busy} onclick={() => act('/api/receiver', { gain_mode: 'auto' })}>
            Use automatic gain
          </button>
        {/if}
        <details>
          <summary>Measurements</summary>
          <table>
            <thead>
              <tr
                ><th>Gain</th><th>SNR</th><th>Floor</th><th>Slope</th><th>Peak</th><th>Clipped</th
                ></tr
              >
            </thead>
            <tbody>
              {#each result.points as p, i (p.gain_db)}
                {@const before = result.points[i - 1]}
                <tr>
                  <td>{p.gain_db.toFixed(1)}</td>
                  <td>{p.snr_db == null ? '–' : p.snr_db.toFixed(1)}</td>
                  <td>{p.noise_dbfs.toFixed(1)}</td>
                  <td>
                    {before
                      ? ((p.noise_dbfs - before.noise_dbfs) / (p.gain_db - before.gain_db)).toFixed(
                          2,
                        )
                      : '–'}
                  </td>
                  <td>{p.peak_dbfs.toFixed(1)}</td>
                  <td>{(p.clip_ratio * 100).toFixed(2)} %</td>
                </tr>
              {/each}
            </tbody>
          </table>
        </details>
      {/if}

      <details>
        <summary>Auto gain settings</summary>
        <form onsubmit={saveSettings}>
          {#each FIELDS as [name, label, step] (name)}
            <label>
              {label}
              <input type="number" {name} {step} value={device.auto[name]} required />
            </label>
          {/each}
          <label>
            Nightly sweep in automatic mode (UTC hour, empty for never)
            <input
              type="number"
              name="nightly_hour_utc"
              min="0"
              max="23"
              value={device.auto.nightly_hour_utc}
            />
          </label>
          <button disabled={locked}>Save settings</button>
        </form>
      </details>
    </div>

    <h2>Tuning</h2>
    <div class="card">
      <p class="badge">Restarts the receiver</p>
      <label>
        Sample rate
        <select
          disabled={locked}
          value={newRate}
          onchange={(e) => chooseRate(Number(e.currentTarget.value))}
        >
          {#each RATES as value (value)}
            <option {value}>{(value / 1e6).toFixed(3)} MS/s</option>
          {/each}
        </select>
      </label>
      <label>
        FFT size
        <select
          disabled={locked}
          value={newSize}
          onchange={(e) => (size = Number(e.currentTarget.value))}
        >
          {#each SIZES as value (value)}
            <option {value}>{value} ({(newRate / value / 1000).toFixed(2)} kHz bins)</option>
          {/each}
        </select>
      </label>
      {#if pending}
        <ul>
          {#if newRate !== device.sample_rate}
            <li>
              Sample rate {mhz(device.sample_rate)} → {mhz(newRate)}{windows === null
                ? ''
                : `; tuner windows ${config.plans[0].windows.length} → ${windows}`}
            </li>
          {/if}
          {#if newSize !== device.fft_size}
            <li>FFT size {device.fft_size} → {newSize}</li>
          {/if}
        </ul>
        <p class="muted">Audio stops while the receiver restarts.</p>
        <button disabled={locked} onclick={applyRestart}>Apply and restart</button>
        <button class="plain" onclick={revert}>Revert</button>
      {/if}
    </div>

    <h2>Recent changes</h2>
    <div class="card">
      {#each receiver?.events ?? [] as event (event)}
        <p class="event">
          <span class="muted">{clock(event.ts)}</span>
          {event.reason}{event.gain_db == null ? '' : ` (${event.gain_db.toFixed(1)} dB)`}
        </p>
      {:else}
        <p class="muted">Nothing yet.</p>
      {/each}
    </div>
  </div>
</div>

<style>
  .intro,
  .clipping {
    margin-top: 0;
    font-size: 15px;
  }
  .clipping {
    margin: 10px 0 0;
  }
  .segmented {
    display: flex;
    gap: 2px;
    padding: 2px;
    border-radius: 9px;
    background: var(--track);
  }
  .segmented button {
    min-height: 30px;
    padding: 0 14px;
    border-radius: 7px;
    background: none;
    color: var(--text);
    font-size: 13px;
    font-weight: 500;
  }
  .segmented button[aria-pressed='true'] {
    background: var(--card);
    box-shadow: 0 1px 4px rgb(0 0 0 / 0.2);
    font-weight: 600;
  }
  .pair {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 12px;
  }
  .meter-label {
    display: flex;
    justify-content: space-between;
    font-size: 15px;
    margin-bottom: 4px;
  }
  .track {
    height: 8px;
    border-radius: 4px;
    background: var(--track);
  }
  .bar {
    height: 100%;
    border-radius: 4px;
    background: var(--good);
  }
  .bar.low {
    background: var(--bad);
  }
  .badge {
    display: inline-block;
    margin: 0 0 12px;
    padding: 2px 8px;
    border: 1px solid var(--bad);
    border-radius: 6px;
    color: var(--bad);
    font-size: 13px;
  }
  progress {
    width: 100%;
  }
  details {
    margin-top: 12px;
  }
  summary {
    min-height: 44px;
    line-height: 44px;
    cursor: pointer;
  }
  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 13px;
    font-variant-numeric: tabular-nums;
    text-align: right;
  }
  th,
  td {
    padding: 4px;
    border-bottom: 1px solid var(--line);
  }
  .event {
    margin: 4px 0;
    font-size: 15px;
  }
</style>
