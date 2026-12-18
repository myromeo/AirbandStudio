<script lang="ts">
  import { onMount } from 'svelte';
  import { get, getState, post, type ApplyStatus, type State } from './api';
  import Channels from './Channels.svelte';
  import Player from './Player.svelte';
  import Live from './Live.svelte';
  import Logo from './Logo.svelte';
  import Receiver from './Receiver.svelte';
  import Signal from './Signal.svelte';
  import { Live as Connection } from './telemetry.svelte';

  let state_ = $state.raw<State | null>(null);
  let live = $state.raw<Connection | null>(null);
  let screen = $state<'live' | 'signal' | 'receiver' | 'channels'>('live');
  let failure = $state('');
  let busy = $state(false);

  // Icon paths are 24 by 24, stroked.
  const screens = [
    [
      'live',
      'Live',
      'M12 12h.01M8.5 15.5a5 5 0 0 1 0-7M15.5 8.5a5 5 0 0 1 0 7M5.6 18.4a9 9 0 0 1 0-12.8M18.4 5.6a9 9 0 0 1 0 12.8',
    ],
    ['signal', 'Signal', 'M3 17l4-8 4 5 3-9 4 12M3 20h18'],
    ['receiver', 'Receiver', 'M4 7h9M17 7h3M4 17h3M11 17h9M15 4.5v5M9 14.5v5'],
    ['channels', 'Channels', 'M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01'],
  ] as const;

  onMount(() => {
    screen = screens.find(([id]) => location.hash === `#${id}`)?.[0] ?? 'live';
    const connection = new Connection();
    live = connection;
    getState().then((s) => (state_ = s));
    follow(false);
    return () => {
      clearTimeout(timer);
      connection.close();
    };
  });

  const quiet = $derived(screen === 'live');
  let applying = $state.raw<ApplyStatus | null>(null);
  let timer: ReturnType<typeof setTimeout>;
  // Nothing else may change while a restart is being checked.
  const locked = $derived(busy || applying?.state === 'applying');

  /** Follows a change that restarts the receiver until it is kept or undone. */
  async function follow(changed: boolean) {
    clearTimeout(timer);
    const status = await get<ApplyStatus>('/api/apply').catch(() => null);
    const running = status?.state === 'applying';
    const ended = applying?.state === 'applying' && !running;
    if (changed || running || ended) applying = status;
    if (ended) state_ = await getState();
    if (running || (!status && applying?.state === 'applying')) {
      timer = setTimeout(() => follow(false), 1000);
    }
  }

  function show(next: typeof screen) {
    screen = next;
    failure = '';
    history.replaceState(null, '', next === 'live' ? location.pathname : `#${next}`);
  }

  /** Applies a change to the running receiver, then shows what is now stored. */
  async function change(path: string, body: unknown) {
    busy = true;
    failure = '';
    try {
      await post(path, body);
    } catch (error) {
      failure = error instanceof Error ? error.message : 'Request failed';
    }
    // Always reload, so that a refused change does not linger in the controls.
    state_ = await getState();
    if (!failure) await follow(true);
    busy = false;
  }
</script>

<div class="shell">
  <nav aria-label="Screens">
    <span class="brand"><Logo /></span>
    {#each screens as [id, name, icon] (id)}
      <button aria-current={screen === id ? 'page' : undefined} onclick={() => show(id)}>
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d={icon} /></svg>
        <span>{name}</span>
      </button>
    {/each}
  </nav>

  <main>
    <div class="masthead"><Logo /></div>
    <!-- Live shows only the broadcast: the title and the all-is-well status are for screen readers. -->
    <header class:hidden={quiet}>
      <h1>{screens.find(([id]) => id === screen)?.[1]}</h1>
    </header>
    <p
      class="status"
      role="status"
      class:on={live?.connected && live.latest}
      class:hidden={quiet && live?.connected && live.latest}
    >
      {#if !live?.connected}Connecting…
      {:else if !live.latest}Waiting for the receiver…
      {:else}Receiving{/if}
    </p>
    {#if applying && applying.state !== 'idle' && !(quiet && applying.state === 'applied')}
      <p
        class={['banner', ['rolled_back', 'failed'].includes(applying.state) && 'error']}
        aria-live="polite"
      >
        {applying.message}
      </p>
    {/if}
    {#if failure}
      <p class="error" role="alert">{failure}</p>
    {/if}

    {#if state_ && live}
      {#if screen === 'live'}
        <Live config={state_} {live} busy={locked} {change} />
      {:else if screen === 'signal'}
        <Signal config={state_} {live} />
      {:else if screen === 'receiver'}
        <Receiver config={state_} {live} busy={locked} {change} />
      {:else}
        <Channels config={state_} busy={locked} {change} />
      {/if}
    {/if}
  </main>

  {#if state_}
    <!-- Outside the screens, so that sound carries on while you move between them. -->
    <div class="dock">
      <Player mounts={state_.mounts} readings={live?.latest?.channels} />
    </div>
  {/if}
</div>

<style>
  main {
    width: 100%;
    max-width: 1180px;
    margin: 0 auto;
    padding: calc(env(safe-area-inset-top) + 12px) calc(env(safe-area-inset-right) + 16px)
      calc(env(safe-area-inset-bottom) + 150px) calc(env(safe-area-inset-left) + 16px);
  }
  .hidden {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
    white-space: nowrap;
  }
  header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
  }
  .status {
    display: flex;
    align-items: center;
    gap: 6px;
    margin: 2px 0 0;
    font-size: 15px;
    color: var(--muted);
  }
  .status::before {
    content: '';
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--noise);
  }
  .status.on::before {
    background: var(--switch-on);
  }
  nav {
    position: fixed;
    z-index: 10;
    left: 0;
    right: 0;
    bottom: 0;
    display: flex;
    padding: 4px env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left);
    background: var(--bar);
    backdrop-filter: saturate(180%) blur(20px);
    -webkit-backdrop-filter: saturate(180%) blur(20px);
    border-top: 0.5px solid var(--line);
  }
  nav button {
    flex: 1;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 2px;
    min-height: 49px;
    padding: 0;
    background: none;
    color: var(--muted);
    font-size: 11px;
    font-weight: 500;
  }
  nav button[aria-current] {
    color: var(--accent-text);
  }
  svg {
    width: 24px;
    height: 24px;
    fill: none;
    stroke: currentColor;
    stroke-width: 1.8;
    stroke-linecap: round;
  }
  .brand {
    display: none;
  }
  .masthead {
    padding: 0 0 4px;
  }
  .dock {
    position: fixed;
    z-index: 9;
    left: calc(env(safe-area-inset-left) + 8px);
    right: calc(env(safe-area-inset-right) + 8px);
    bottom: calc(env(safe-area-inset-bottom) + 62px);
    max-width: 720px;
    margin: 0 auto;
  }
  @media (min-width: 900px) {
    .shell {
      display: grid;
      grid-template-columns: 240px minmax(0, 1fr);
      min-height: 100vh;
    }
    nav {
      position: sticky;
      top: 0;
      height: 100vh;
      flex-direction: column;
      gap: 2px;
      padding: 20px 10px;
      border-top: 0;
      border-right: 0.5px solid var(--line);
    }
    nav button {
      flex: none;
      flex-direction: row;
      justify-content: flex-start;
      gap: 10px;
      min-height: 36px;
      padding: 0 10px;
      border-radius: 8px;
      color: var(--text);
      font-size: 15px;
      font-weight: 400;
    }
    nav button[aria-current] {
      background: var(--track);
      color: var(--text);
      font-weight: 600;
    }
    nav svg {
      width: 20px;
      height: 20px;
      color: var(--accent-text);
    }
    .brand {
      display: block;
      padding: 0 10px 16px;
    }
    .masthead {
      display: none;
    }
    main {
      padding: 24px 32px 110px;
    }
    .dock {
      left: 256px;
      right: 16px;
      bottom: 16px;
    }
  }
</style>
