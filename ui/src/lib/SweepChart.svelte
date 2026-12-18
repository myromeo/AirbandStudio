<script lang="ts">
  import { onMount } from 'svelte';
  import uPlot from 'uplot';
  import type { SweepPoint } from './api';

  let {
    points,
    fit,
    knee,
    chosen,
  }: { points: SweepPoint[]; fit: number[]; knee: number | null; chosen: number | null } = $props();
  let element: HTMLDivElement;
  // With a reference broadcast the curve that matters is how well it is heard.
  const bySnr = $derived(points.length > 0 && points[0].snr_db != null);
  let plot = $state.raw<uPlot | null>(null);

  onMount(() => {
    const style = getComputedStyle(document.documentElement);
    const colour = (name: string) => style.getPropertyValue(name).trim();
    const axis = { stroke: colour('--muted'), grid: { stroke: colour('--line') } };

    function markers(u: uPlot) {
      const context = u.ctx;
      const lines = [
        { at: knee, name: 'Knee', colour: colour('--muted'), row: 0 },
        { at: chosen, name: 'Chosen', colour: colour('--good'), row: 1 },
      ];
      context.save();
      context.font = `${12 * devicePixelRatio}px sans-serif`;
      for (const line of lines) {
        if (line.at === null) continue;
        const x = u.valToPos(line.at, 'x', true);
        if (x < u.bbox.left || x > u.bbox.left + u.bbox.width) continue;
        context.fillStyle = context.strokeStyle = line.colour;
        context.lineWidth = 2 * devicePixelRatio;
        context.beginPath();
        context.moveTo(x, u.bbox.top);
        context.lineTo(x, u.bbox.top + u.bbox.height);
        context.stroke();
        context.textAlign = 'right';
        context.fillText(
          line.name,
          x - 4 * devicePixelRatio,
          u.bbox.top + (14 + 16 * line.row) * devicePixelRatio,
        );
      }
      context.restore();
    }

    const created = new uPlot(
      {
        width: element.clientWidth,
        height: 240,
        scales: { x: { time: false } },
        cursor: { drag: { x: false, y: false } },
        hooks: { draw: [markers] },
        axes: [
          { ...axis, label: 'Tuner gain (dB)' },
          { ...axis, label: bySnr ? 'Signal to noise (dB)' : 'Noise floor (dBFS)' },
        ],
        series: [
          { label: 'Gain', value: (_, v) => (v == null ? '–' : `${v.toFixed(1)} dB`) },
          {
            label: 'Measured',
            stroke: colour('--accent'),
            width: 2,
            points: { show: true, size: 8 },
          },
          {
            label: 'Fitted',
            stroke: colour('--noise'),
            width: 2,
            dash: [4, 4],
            points: { show: false },
          },
        ],
      },
      [[], [], []],
      element,
    );
    const resize = new ResizeObserver(() =>
      created.setSize({ width: element.clientWidth, height: 240 }),
    );
    resize.observe(element);
    plot = created;
    return () => {
      resize.disconnect();
      created.destroy();
    };
  });

  $effect(() => {
    // Read here so that a new result redraws the markers.
    void [knee, chosen];
    plot?.setData([
      points.map((p) => p.gain_db),
      points.map((p) => p.snr_db ?? p.noise_dbfs),
      points.map((_, i) => fit[i] ?? null),
    ]);
  });
</script>

<div
  bind:this={element}
  role="img"
  aria-label={bySnr ? 'Signal to noise against tuner gain' : 'Noise floor against tuner gain'}
></div>
