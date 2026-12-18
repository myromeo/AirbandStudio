<script lang="ts">
  import { onMount } from 'svelte';
  import uPlot from 'uplot';
  import type { Sample } from './telemetry.svelte';

  const clock = (seconds: number) => new Date(seconds * 1000).toLocaleTimeString('en-GB');
  const HEIGHT = 200;
  let {
    history,
    lines,
  }: { history: Sample[]; lines: { key: string; label: string; colour: string }[] } = $props();
  let element: HTMLDivElement;
  let plot = $state.raw<uPlot | null>(null);

  onMount(() => {
    const style = getComputedStyle(document.documentElement);
    const colour = (name: string) => style.getPropertyValue(name).trim();
    const axis = { stroke: colour('--muted'), grid: { stroke: colour('--line') } };
    const created = new uPlot(
      {
        width: element.clientWidth,
        height: HEIGHT,
        cursor: { drag: { x: false, y: false } },
        legend: { show: false },
        axes: [
          { ...axis, space: 80, values: (_, ticks) => ticks.map(clock) },
          { ...axis, label: 'SNR dB', size: 56 },
        ],
        series: [
          { label: 'Time', value: (_, v) => (v == null ? '–' : clock(v)) },
          ...lines.map((line) => ({ label: line.label, stroke: line.colour, width: 2 })),
        ],
      },
      [[], ...lines.map(() => [])],
      element,
    );
    const resize = new ResizeObserver(() =>
      created.setSize({ width: element.clientWidth, height: HEIGHT }),
    );
    resize.observe(element);
    plot = created;
    return () => {
      resize.disconnect();
      created.destroy();
    };
  });

  /** Signal over noise, so that channels at different levels share one scale. */
  function snr(sample: Sample, key: string) {
    const v = sample.values.get(key);
    return v && v.signal != null && v.noise != null ? v.signal - v.noise : null;
  }

  $effect(() => {
    plot?.setData([
      history.map((s) => s.ts),
      ...lines.map((l) => history.map((s) => snr(s, l.key))),
    ]);
  });
</script>

<div bind:this={element} role="img" aria-label="Signal to noise of every channel over time"></div>
<ul class="legend">
  {#each lines as line (line.key)}
    <li><span style:background={line.colour} aria-hidden="true"></span>{line.label}</li>
  {/each}
</ul>

<style>
  .legend {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 14px;
    margin: 6px 0 0;
    padding: 0;
    list-style: none;
    font-size: 13px;
    color: var(--muted);
  }
  .legend span {
    display: inline-block;
    width: 10px;
    height: 3px;
    margin-right: 6px;
    vertical-align: middle;
    border-radius: 2px;
  }
</style>
