<script lang="ts">
  import type { State } from './api';
  import Chart from './Chart.svelte';
  import { key, type Live } from './telemetry.svelte';
  import Waterfall from './Waterfall.svelte';

  let { config, live }: { config: State; live: Live } = $props();
  const device = $derived(config.config.devices[0]);
  const lines = $derived(
    device.channels.map((c) => ({ key: key(0, c.freq_hz), label: c.label, colour: c.colour })),
  );
</script>

<div class="columns">
  <div>
    <h2>Waterfall</h2>
    <div class="card">
      <Waterfall
        plan={config.plans[0]}
        channels={device.channels}
        sampleRate={device.sample_rate}
      />
    </div>
  </div>
  <div>
    <h2>Signal to noise, last 10 minutes</h2>
    <div class="card">
      {#key JSON.stringify(lines)}
        <Chart history={live.history} {lines} />
      {/key}
    </div>
  </div>
</div>
