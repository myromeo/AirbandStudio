<script lang="ts">
  import { onMount } from 'svelte';
  import uPlot from 'uplot';
  import type { PpmPoint } from './api';

  let { points }: { points: PpmPoint[] } = $props();
  let element: HTMLDivElement;
  let plot = $state.raw<uPlot | null>(null);

  onMount(() => {
    const style = getComputedStyle(document.documentElement);
    const colour = (name: string) => style.getPropertyValue(name).trim();
    const axis = { stroke: colour('--muted'), grid: { stroke: colour('--line') } };
    const ppm = (_: uPlot, v: number | null) => (v == null ? '–' : `${v.toFixed(1)} ppm`);

    const created = new uPlot(
      {
        width: element.clientWidth,
        height: 200,
        cursor: { drag: { x: false, y: false } },
        axes: [axis, { ...axis, label: 'ppm' }],
        series: [
          {},
          {
            label: 'Measured',
            stroke: colour('--accent'),
            width: 2,
            points: { show: false },
            value: ppm,
          },
          {
            label: 'Applied',
            stroke: colour('--good'),
            width: 2,
            dash: [4, 4],
            paths: uPlot.paths.stepped!({ align: 1 }),
            points: { show: false },
            value: ppm,
          },
        ],
      },
      [[], [], []],
      element,
    );
    const resize = new ResizeObserver(() =>
      created.setSize({ width: element.clientWidth, height: 200 }),
    );
    resize.observe(element);
    plot = created;
    return () => {
      resize.disconnect();
      created.destroy();
    };
  });

  $effect(() => {
    plot?.setData([
      points.map((p) => p.ts),
      points.map((p) => p.error_ppm),
      points.map((p) => p.correction_ppm),
    ]);
  });
</script>

<div
  bind:this={element}
  role="img"
  aria-label="Measured crystal error and applied correction over time"
></div>
