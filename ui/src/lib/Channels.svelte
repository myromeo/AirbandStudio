<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import { get, send, type Channel, type Plan, type State, type Version } from './api';
  import { fromCsv, toCsv } from './csv';
  import AirportPicker from './AirportPicker.svelte';
  import PlanView from './PlanView.svelte';

  let {
    config,
    busy,
    change,
  }: {
    config: State;
    busy: boolean;
    change: (path: string, body: unknown) => Promise<void>;
  } = $props();

  interface Row extends Channel {
    id: number;
  }

  let next = 0;
  const copy = (channels: Channel[]): Row[] => channels.map((c) => ({ ...c, id: next++ }));
  const strip = (rows: Channel[]): Channel[] =>
    rows.map((row) => ({
      freq_hz: row.freq_hz,
      label: row.label,
      colour: row.colour,
      group: row.group,
      squelch_snr_db: row.squelch_snr_db,
      mute: row.mute,
      bandwidth: row.bandwidth,
      notes: row.notes,
    }));

  const device = $derived(config.config.devices[0]);
  let rows = $state<Row[]>([]);
  let dwell = $state(2);
  let preview = $state.raw<{ plan: Plan; restart: boolean } | null>(null);
  let problem = $state('');
  let versions = $state.raw<Version[]>([]);

  function reset() {
    rows = copy(device.channels);
    dwell = device.window_dwell_s;
  }

  async function loadVersions() {
    versions = await get<Version[]>('/api/versions').catch(() => []);
  }

  // Start again from what is stored only when that changes, so a refused save keeps the edits.
  const stored = $derived(
    JSON.stringify({ channels: strip(device.channels), dwell: device.window_dwell_s }),
  );
  $effect(() => {
    void stored;
    untrack(reset);
  });
  $effect(() => {
    void config;
    loadVersions();
  });

  const dirty = $derived(JSON.stringify({ channels: strip(rows), dwell }) !== stored);
  const body = $derived({ channels: strip(rows), window_dwell_s: dwell });

  let timer: ReturnType<typeof setTimeout>;
  let latest = 0;
  $effect(() => {
    const draft = body;
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const mine = ++latest;
      try {
        const reply = await send<{ plan: Plan; restart: boolean }>('/api/channels/preview', draft);
        if (mine !== latest) return;
        preview = reply;
        problem = '';
      } catch (error) {
        if (mine !== latest) return;
        preview = null;
        problem = error instanceof Error ? error.message : 'Cannot check the channels';
      }
    }, 300);
  });
  onMount(() => () => clearTimeout(timer));

  async function save() {
    if (preview?.restart && !confirm('The receiver will restart and audio will stop. Continue?')) {
      return;
    }
    await change('/api/channels', body);
  }

  async function restore(version: Version) {
    if (!confirm('Restore these settings? The receiver may restart.')) return;
    await change('/api/versions/restore', { version: version.version });
  }

  function move(index: number, by: number) {
    const [row] = rows.splice(index, 1);
    rows.splice(index + by, 0, row);
  }

  function add() {
    const top = Math.max(118_000_000, ...rows.map((r) => r.freq_hz));
    rows.push({
      id: next++,
      freq_hz: top + 25_000,
      label: 'New channel',
      colour: '#0a84ff',
      group: '',
      squelch_snr_db: null,
      mute: false,
      bandwidth: 'full',
      notes: '',
    });
  }

  /** Channels from an airport, after the list or in place of it. A frequency already
   *  in the list is not added twice. Nothing is saved until Save changes. */
  function fromAirport(channels: Channel[], replace: boolean) {
    const kept = replace ? [] : rows;
    const fresh = channels.filter((c) => !kept.some((r) => r.freq_hz === c.freq_hz));
    rows = [...kept, ...copy(fresh)];
  }

  async function preset() {
    rows = copy(await get<Channel[]>('/api/preset'));
  }

  async function importCsv(input: HTMLInputElement) {
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;
    try {
      rows = copy(fromCsv(await file.text()));
    } catch (error) {
      alert(error instanceof Error ? error.message : 'Cannot read that file');
    }
  }

  const exportUrl = $derived(`data:text/csv;charset=utf-8,${encodeURIComponent(toCsv(rows))}`);
  const when = (ts: number) => new Date(ts * 1000).toLocaleString('en-GB');
</script>

<div class="columns">
  <div>
    <h2>Add from an airport</h2>
    <AirportPicker {busy} onadd={fromAirport} />

    <h2>Channels</h2>
    {#each rows as row, i (row.id)}
      <details class="group channel">
        <summary>
          <span class="dot" style:background={row.colour}></span>
          <span class="title">{row.label || 'Unnamed'}</span>
          <span class="muted">{(row.freq_hz / 1e6).toFixed(3)} MHz{row.mute ? ', muted' : ''}</span>
        </summary>
        <label class="row">Name <input bind:value={row.label} maxlength="40" required /></label>
        <label class="row">
          Frequency (MHz)
          <input
            type="number"
            step="any"
            min="24"
            max="1766"
            value={row.freq_hz / 1e6}
            onchange={(e) => {
              const mhz = e.currentTarget.valueAsNumber;
              if (Number.isFinite(mhz)) row.freq_hz = Math.round(mhz * 1e6);
            }}
          />
        </label>
        <label class="row">Group <input bind:value={row.group} maxlength="40" /></label>
        <label class="row">Colour <input type="color" bind:value={row.colour} /></label>
        <label class="row">
          Squelch dB (empty: default, 0: open)
          <input
            type="number"
            step="any"
            min="0"
            max="60"
            value={row.squelch_snr_db}
            onchange={(e) => {
              const db = e.currentTarget.valueAsNumber;
              row.squelch_snr_db = Number.isFinite(db) ? db : null;
            }}
          />
        </label>
        <label class="row">
          Filter
          <select bind:value={row.bandwidth}>
            <option value="full">Full</option>
            <option value="narrow">Narrow</option>
            <option value="tight">Tight</option>
          </select>
        </label>
        <label class="row"
          >Muted <input type="checkbox" role="switch" bind:checked={row.mute} /></label
        >
        <label class="row">Notes <input bind:value={row.notes} maxlength="500" /></label>
        <div class="buttons">
          <button class="plain" disabled={i === 0} onclick={() => move(i, -1)}>Move up</button>
          <button class="plain" disabled={i === rows.length - 1} onclick={() => move(i, 1)}>
            Move down
          </button>
          <button class="plain" disabled={rows.length === 1} onclick={() => rows.splice(i, 1)}>
            Remove
          </button>
        </div>
      </details>
    {/each}

    <div class="buttons">
      <button class="plain" onclick={add}>Add channel</button>
      <button class="plain" onclick={preset}>Load example channels</button>
      <a class="action" href={exportUrl} download="channels.csv">Export CSV</a>
      <label class="action">
        Import CSV
        <input type="file" accept=".csv,text/csv" onchange={(e) => importCsv(e.currentTarget)} />
      </label>
    </div>
  </div>
  <div>
    <h2>Tuner windows</h2>
    <div class="card">
      <label>
        Time on each window (s)
        <input
          type="number"
          step="0.5"
          min="0.5"
          max="30"
          value={dwell}
          onchange={(e) => {
            const s = e.currentTarget.valueAsNumber;
            if (s >= 0.5 && s <= 30) dwell = s;
          }}
        />
      </label>
      {#if preview}
        <PlanView plan={preview.plan} channels={rows} rate={device.sample_rate} />
        {#each preview.plan.warnings as warning (warning)}
          <p class="muted">⚠ {warning}</p>
        {/each}
      {/if}
    </div>

    {#if problem}<p class="error" role="alert">{problem}</p>{/if}
    {#if dirty}
      <div class="card save">
        {#if preview}
          <p class="badge">{preview.restart ? 'Restarts the receiver' : 'Applies live'}</p>
        {/if}
        <button disabled={busy || !preview} onclick={save}>Save changes</button>
        <button class="plain" onclick={reset}>Revert</button>
      </div>
    {/if}

    <h2>Earlier versions</h2>
    <div class="card">
      {#each versions as version (version.version)}
        <div class="version">
          <span>
            {when(version.ts)}
            <span class="muted">{version.channels} channels: {version.labels.join(', ')}</span>
          </span>
          <button class="plain" disabled={busy} onclick={() => restore(version)}>Restore</button>
        </div>
      {:else}
        <p class="muted">None yet.</p>
      {/each}
    </div>
  </div>
</div>

<style>
  .channel {
    margin-bottom: 8px;
  }
  summary {
    display: flex;
    align-items: center;
    gap: 8px;
    min-height: 44px;
    cursor: pointer;
  }
  .dot {
    width: 12px;
    height: 12px;
    border-radius: 6px;
    flex: none;
  }
  .title {
    flex: 1;
    font-weight: 600;
  }
  .buttons {
    display: flex;
    flex-wrap: wrap;
    gap: 16px;
    align-items: center;
  }
  .action {
    display: inline-flex;
    align-items: center;
    min-height: 44px;
    margin: 0;
    color: var(--accent);
    font-weight: 600;
    text-decoration: none;
    cursor: pointer;
  }
  .action input {
    position: absolute;
    width: 1px;
    height: 1px;
    opacity: 0;
  }
  .action:focus-within {
    outline: 3px solid var(--accent);
  }
  .save {
    position: sticky;
    bottom: 8px;
    margin-top: 16px;
    border: 1px solid var(--line);
  }
  .badge {
    margin: 0 0 8px;
    font-size: 13px;
    color: var(--muted);
  }
  .version {
    display: flex;
    justify-content: space-between;
    gap: 12px;
    font-size: 15px;
    margin: 8px 0;
  }
  .version .muted {
    display: block;
    font-size: 13px;
  }
</style>
