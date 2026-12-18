<script lang="ts">
  import { onMount, tick } from 'svelte';
  import type { ChannelReading, Mount } from './api';
  import { playLowDelay } from './lowDelay';

  let { mounts, readings = [] }: { mounts: Mount[]; readings?: ChannelReading[] } = $props();

  const RETRY_MS = 2000;
  let chosen = $state('');
  let playing = $state(false);
  let error = $state('');
  let lowDelay = $state(false);
  let audio: HTMLAudioElement;
  let airplay = $state(false);
  let stopLow: (() => void) | null = null;
  let retry: ReturnType<typeof setTimeout> | undefined;

  const index = $derived(
    Math.max(
      0,
      mounts.findIndex((m) => m.name === chosen),
    ),
  );
  const mount = $derived(mounts[index]);
  // For the follow stream, say who is talking.
  const talking = $derived(
    mount && mount.freq_hz === null
      ? mounts
          .filter((m) => readings.some((r) => r.squelch_open && r.freq === m.freq_hz))
          .map((m) => m.label)
          .join(', ')
      : '',
  );

  interface Extras {
    audioSession?: { type: string };
  }
  interface AirPlayAudio extends HTMLAudioElement {
    webkitShowPlaybackTargetPicker?: () => void;
  }

  function session() {
    return 'mediaSession' in navigator ? navigator.mediaSession : null;
  }

  function describe() {
    const media = session();
    if (!media || !mount) return;
    media.metadata = new MediaMetadata({
      title: mount.label,
      artist: 'AirbandStudio',
      album: 'Live',
      artwork: [{ src: '/icon-180.png', sizes: '180x180', type: 'image/png' }],
    });
    media.playbackState = playing ? 'playing' : 'paused';
  }

  async function play() {
    if (!mount) return;
    halt();
    error = '';
    playing = true;
    // Tells iOS this is music-like: it plays with the ringer switch off and when locked.
    const extras = navigator as Navigator & Extras;
    if (extras.audioSession) extras.audioSession.type = 'playback';
    describe();
    if (lowDelay) {
      stopLow = playLowDelay(mount.name, () => reconnect());
      return;
    }
    // A fresh URL each time, so playback starts at the live edge.
    audio.src = `/audio/${mount.name}?t=${Date.now()}`;
    try {
      await audio.play();
    } catch (e) {
      const name = e instanceof Error ? e.name : 'error';
      if (name === 'AbortError') return; // replaced by another stream
      stop();
      // The simulator has no audio, so this is expected there.
      error = `No audio from this stream (${name}).`;
    }
  }

  /** A live stream that ends or breaks is opened again, for example after a restart. */
  function reconnect() {
    if (!playing) return;
    error = 'Reconnecting…';
    clearTimeout(retry);
    retry = setTimeout(() => playing && play(), RETRY_MS);
  }

  function halt() {
    clearTimeout(retry);
    stopLow?.();
    stopLow = null;
    audio.removeAttribute('src');
    audio.load();
  }

  function stop() {
    playing = false;
    error = '';
    halt();
    const media = session();
    if (media) media.playbackState = 'paused';
  }

  async function select(name: string) {
    chosen = name;
    await tick();
    if (playing) play();
    else describe();
  }

  function skip(by: number) {
    select(mounts[(index + by + mounts.length) % mounts.length].name);
  }

  onMount(() => {
    airplay = 'webkitShowPlaybackTargetPicker' in audio;
    const media = session();
    const handlers: [MediaSessionAction, () => void][] = [
      ['play', play],
      ['pause', stop],
      ['stop', stop],
      ['previoustrack', () => skip(-1)],
      ['nexttrack', () => skip(1)],
    ];
    for (const [action, handler] of handlers) media?.setActionHandler(action, handler);
    return () => {
      stop();
      for (const [action] of handlers) media?.setActionHandler(action, null);
    };
  });
</script>

<section class="player" aria-label="Player">
  <button
    class="round"
    aria-label={playing ? 'Stop' : 'Listen'}
    disabled={!mount}
    onclick={playing ? stop : play}
  >
    <svg viewBox="0 0 24 24" aria-hidden="true">
      {#if playing}
        <rect x="6" y="6" width="12" height="12" rx="2" />
      {:else}
        <path d="M8 5.5v13l11-6.5z" />
      {/if}
    </svg>
  </button>
  <div class="what">
    <select aria-label="Stream" value={mount?.name} onchange={(e) => select(e.currentTarget.value)}>
      {#each mounts as m (m.name)}
        <option value={m.name}>{m.label}</option>
      {/each}
    </select>
    <span class="detail" class:error={!!error} aria-live="polite">
      {error || (talking ? `● ${talking}` : playing ? 'Live' : 'Not playing')}
    </span>
  </div>
  <button
    class="toggle"
    aria-pressed={lowDelay}
    title="Less delay, but may stop when the screen locks"
    onclick={() => {
      lowDelay = !lowDelay;
      if (playing) play();
    }}
  >
    Low delay
  </button>
  {#if airplay && !lowDelay}
    <button
      class="icon"
      aria-label="AirPlay"
      onclick={() => (audio as AirPlayAudio).webkitShowPlaybackTargetPicker?.()}
    >
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path
          class="line"
          d="M5 17H4a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h16a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1h-1"
        />
        <path d="M12 14l6 7H6z" />
      </svg>
    </button>
  {/if}
  <audio
    bind:this={audio}
    preload="none"
    playsinline
    {...{ 'x-webkit-airplay': 'allow' }}
    onerror={() => audio.getAttribute('src') && reconnect()}
    onended={reconnect}
    onplaying={() => (error = '')}
    onpause={() => {
      // Paused from outside, for example by a phone call or unplugged headphones.
      if (playing && audio.getAttribute('src') && !audio.ended && !audio.error) stop();
    }}
  ></audio>
</section>

<style>
  .player {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 8px 12px;
    background: var(--bar);
    backdrop-filter: saturate(180%) blur(20px);
    -webkit-backdrop-filter: saturate(180%) blur(20px);
    border: 0.5px solid var(--line);
    border-radius: 16px;
    box-shadow: 0 6px 24px rgb(0 0 0 / 0.18);
  }
  .round {
    flex: none;
    width: 44px;
    height: 44px;
    padding: 0;
    border-radius: 50%;
    display: grid;
    place-items: center;
  }
  svg {
    width: 22px;
    height: 22px;
    fill: currentColor;
  }
  .line {
    fill: none;
    stroke: currentColor;
    stroke-width: 1.8;
    stroke-linejoin: round;
  }
  .what {
    flex: 1;
    min-width: 0;
  }
  select {
    width: 100%;
    margin: 0;
    min-height: 24px;
    padding: 0;
    background: none;
    font-weight: 600;
    text-overflow: ellipsis;
  }
  .detail {
    display: block;
    font-size: 13px;
    color: var(--muted);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .detail.error {
    color: var(--bad);
  }
  .toggle {
    flex: none;
    min-height: 30px;
    padding: 0 10px;
    border-radius: 15px;
    background: var(--track);
    color: var(--text);
    font-size: 12px;
  }
  .toggle[aria-pressed='true'] {
    background: var(--accent);
    color: var(--on-accent);
  }
  .icon {
    flex: none;
    width: 36px;
    padding: 0;
    background: none;
    color: var(--accent-text);
    display: grid;
    place-items: center;
  }
</style>
