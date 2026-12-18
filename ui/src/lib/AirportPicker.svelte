<script lang="ts">
  import { onMount } from 'svelte';
  import { get, send, type Channel } from './api';

  interface Airport {
    ident: string;
    name: string;
    city: string;
    country: string;
    iata: string;
    icao: string;
    frequencies: number;
  }
  interface Found extends Omit<Channel, 'squelch_snr_db' | 'bandwidth' | 'notes'> {
    type: string;
  }
  interface Status {
    airports: number;
    built: number | null;
    refreshed: boolean;
  }

  let { busy, onadd }: { busy: boolean; onadd: (channels: Channel[], replace: boolean) => void } =
    $props();

  let query = $state('');
  let results = $state.raw<Airport[]>([]);
  let airport = $state.raw<Airport | null>(null);
  let found = $state.raw<Found[]>([]);
  let chosen = $state<Record<number, boolean>>({});
  let status = $state.raw<Status | null>(null);
  let refreshing = $state(false);
  let problem = $state('');

  onMount(async () => {
    status = await get<Status>('/api/airports').catch(() => null);
  });

  let timer: ReturnType<typeof setTimeout>;
  let latest = 0;
  function search(text: string) {
    query = text;
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const mine = ++latest;
      const list =
        text.trim().length < 2
          ? []
          : await get<Airport[]>(`/api/airports/search?q=${encodeURIComponent(text)}`).catch(
              () => [],
            );
      if (mine === latest) results = list;
    }, 250);
  }
  onMount(() => () => clearTimeout(timer));

  async function pick(a: Airport) {
    airport = a;
    results = [];
    found = await get<Found[]>(`/api/airports/${encodeURIComponent(a.ident)}`).catch(() => []);
    chosen = Object.fromEntries(found.map((f) => [f.freq_hz, true]));
  }

  function add(replace: boolean) {
    const picked = found.filter((f) => chosen[f.freq_hz]);
    onadd(
      picked.map((f) => ({
        freq_hz: f.freq_hz,
        label: f.label,
        colour: f.colour,
        group: f.group,
        squelch_snr_db: null,
        mute: f.mute,
        bandwidth: 'full',
        notes: `From OurAirports (${f.type})`,
      })),
      replace,
    );
    airport = null;
    found = [];
    query = '';
  }

  async function refresh() {
    refreshing = true;
    problem = '';
    try {
      status = await send<Status>('/api/airports/refresh', {});
    } catch (error) {
      problem = error instanceof Error ? error.message : 'Could not update the airport list';
    }
    refreshing = false;
  }

  const count = $derived(found.filter((f) => chosen[f.freq_hz]).length);
  const place = (a: Airport) => [a.city, a.country].filter(Boolean).join(', ');
  const day = (ts: number) =>
    new Date(ts * 1000).toLocaleDateString('en-GB', {
      day: 'numeric',
      month: 'short',
      year: 'numeric',
    });
</script>

<div class="card picker">
  <label>
    Airport
    <input
      type="search"
      placeholder="Code, name or city, e.g. LHR"
      autocomplete="off"
      value={query}
      oninput={(e) => search(e.currentTarget.value)}
      disabled={!status?.airports}
    />
  </label>

  {#if results.length}
    <ul class="results" aria-label="Airports found">
      {#each results as a (a.ident)}
        <li>
          <button class="plain" onclick={() => pick(a)}>
            <span class="code">{a.iata || a.ident}</span>
            <span class="name">{a.name}</span>
            <span class="muted">{place(a)} · {a.frequencies}</span>
          </button>
        </li>
      {/each}
    </ul>
  {:else if query.trim().length >= 2 && !airport}
    <p class="muted">No airports with airband frequencies match.</p>
  {/if}

  {#if airport}
    <h3>{airport.name} <span class="muted">{airport.ident}</span></h3>
    <ul class="frequencies" aria-label={`Frequencies at ${airport.name}`}>
      {#each found as f (f.freq_hz)}
        <li>
          <label class="choice">
            <input
              type="checkbox"
              aria-label={`Include ${f.label}`}
              bind:checked={chosen[f.freq_hz]}
            />
            <span class="dot" style:background={f.colour} aria-hidden="true"></span>
            <span class="name">{f.label}</span>
            <span class="muted freq">{(f.freq_hz / 1e6).toFixed(3)}</span>
            {#if f.mute}<span class="muted">muted</span>{/if}
          </label>
        </li>
      {/each}
    </ul>
    <div class="buttons">
      <button disabled={busy || !count} onclick={() => add(false)}>Add {count}</button>
      <button class="plain" disabled={busy || !count} onclick={() => add(true)}>
        Replace all channels
      </button>
      <button
        class="plain"
        onclick={() => {
          airport = null;
          found = [];
        }}>Cancel</button
      >
    </div>
    <p class="footnote">
      Broadcasts that never stop, such as an ATIS, are added muted so they do not hold the scan.
      They make a good reference for frequency correction.
    </p>
  {/if}

  <p class="footnote">
    {#if status?.airports}
      {status.airports.toLocaleString('en-GB')} airports from
      <a href="https://ourairports.com/data/" target="_blank" rel="noreferrer">OurAirports</a>
      (community data, so check what you add){#if status.built}, {status.refreshed
          ? 'updated'
          : 'from'}
        {day(status.built)}{/if}.
    {:else}
      No airport list yet.
    {/if}
    <button class="plain" disabled={refreshing} onclick={refresh}>
      {refreshing ? 'Downloading…' : 'Refresh'}
    </button>
  </p>
  {#if problem}<p class="error" role="alert">{problem}</p>{/if}
</div>

<style>
  .picker input[type='search'] {
    width: 100%;
  }
  ul {
    list-style: none;
    margin: 8px 0 0;
    padding: 0;
  }
  li {
    border-bottom: 0.5px solid var(--line);
  }
  li:last-child {
    border-bottom: 0;
  }
  .results button {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 2px 8px;
    width: 100%;
    min-height: 44px;
    padding: 6px 0;
    text-align: left;
    color: var(--text);
  }
  .code {
    font-weight: 700;
    min-width: 3.2em;
    font-variant-numeric: tabular-nums;
  }
  .name {
    font-weight: 600;
  }
  h3 {
    margin: 14px 0 0;
    font-size: 17px;
  }
  .choice {
    display: flex;
    align-items: center;
    gap: 8px;
    min-height: 40px;
    margin: 0;
  }
  .dot {
    width: 10px;
    height: 10px;
    border-radius: 50%;
    flex: none;
  }
  .choice .name {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .freq {
    font-variant-numeric: tabular-nums;
  }
  .buttons {
    display: flex;
    flex-wrap: wrap;
    gap: 8px 16px;
    align-items: center;
    margin-top: 10px;
  }
  .footnote button {
    display: inline;
    padding: 0;
    min-height: 0;
  }
</style>
