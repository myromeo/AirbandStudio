<script lang="ts">
  import type { Channel, Plan } from './api';

  let { plan, channels, rate }: { plan: Plan; channels: Channel[]; rate: number } = $props();

  // The part of each window the planner uses.
  const half = $derived((rate * 0.9) / 2);
  const low = $derived(Math.min(...plan.windows.map((w) => w.centre_hz - half)));
  const high = $derived(Math.max(...plan.windows.map((w) => w.centre_hz + half)));
  const at = $derived((hz: number) => ((hz - low) / (high - low)) * 100);
  const channel = (hz: number) => channels.find((c) => c.freq_hz === hz);
  const mhz = (hz: number) => (hz / 1e6).toFixed(3);
</script>

<ol>
  {#each plan.windows as window, i (window.centre_hz)}
    <li>
      <span class="name">Window {i + 1}</span>
      <div class="axis" aria-hidden="true">
        <div
          class="span"
          style:left={`${at(window.centre_hz - half)}%`}
          style:width={`${at(window.centre_hz + half) - at(window.centre_hz - half)}%`}
        ></div>
        {#each window.freqs as freq (freq)}
          <div
            class="tick"
            style:left={`${at(freq)}%`}
            style:background={channel(freq)?.colour}
          ></div>
        {/each}
      </div>
      <span class="muted">
        {window.freqs.map((f) => `${channel(f)?.label} ${mhz(f)}`).join(', ')}
      </span>
    </li>
  {/each}
</ol>
<p class="muted scale"><span>{mhz(low)} MHz</span><span>{mhz(high)} MHz</span></p>

<style>
  ol {
    list-style: none;
    margin: 0;
    padding: 0;
  }
  li {
    margin-bottom: 12px;
    font-size: 13px;
  }
  .name {
    font-weight: 600;
    font-size: 15px;
  }
  .axis {
    position: relative;
    height: 20px;
    margin: 4px 0;
    background: var(--track);
    border-radius: 4px;
  }
  .span {
    position: absolute;
    top: 0;
    bottom: 0;
    background: var(--line);
    border-radius: 4px;
  }
  .tick {
    position: absolute;
    top: 0;
    bottom: 0;
    width: 4px;
    margin-left: -2px;
  }
  .scale {
    display: flex;
    justify-content: space-between;
    font-size: 13px;
    margin: 0;
  }
</style>
