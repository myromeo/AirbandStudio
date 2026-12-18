import type { Bandwidth, Channel } from './api';

const COLUMNS = [
  'freq_mhz',
  'label',
  'colour',
  'group',
  'squelch_snr_db',
  'mute',
  'bandwidth',
  'notes',
];
const BANDWIDTHS: Bandwidth[] = ['full', 'narrow', 'tight'];

const quote = (value: string) =>
  /[",\r\n]/.test(value) ? `"${value.replaceAll('"', '""')}"` : value;

export function toCsv(channels: Channel[]): string {
  const rows = channels.map((c) => [
    String(c.freq_hz / 1e6),
    c.label,
    c.colour,
    c.group,
    c.squelch_snr_db == null ? '' : String(c.squelch_snr_db),
    String(c.mute),
    c.bandwidth,
    c.notes,
  ]);
  return [COLUMNS, ...rows].map((row) => row.map(quote).join(',')).join('\n') + '\n';
}

function rows(text: string): string[][] {
  const out: string[][] = [[]];
  let field = '';
  let quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c !== '"') field += c;
      else if (text[i + 1] === '"') field += text[++i];
      else quoted = false;
    } else if (c === '"') quoted = true;
    else if (c === ',') {
      out[out.length - 1].push(field);
      field = '';
    } else if (c === '\n') {
      out[out.length - 1].push(field);
      out.push([]);
      field = '';
    } else if (c !== '\r') field += c;
  }
  out[out.length - 1].push(field);
  return out.filter((row) => row.some((value) => value.trim() !== ''));
}

/** Reads channels from CSV with a header row. Only freq_mhz and label are required. */
export function fromCsv(text: string): Channel[] {
  const [head, ...body] = rows(text.replace(/^﻿/, ''));
  const names = (head ?? []).map((name) => name.trim().toLowerCase());
  if (!names.includes('freq_mhz') || !names.includes('label')) {
    throw new Error('The first row must name the columns freq_mhz and label');
  }
  return body.map((row, line) => {
    const get = (name: string) => row[names.indexOf(name)]?.trim() ?? '';
    const mhz = Number(get('freq_mhz'));
    const squelch = get('squelch_snr_db');
    const bandwidth = (get('bandwidth').toLowerCase() || 'full') as Bandwidth;
    if (!BANDWIDTHS.includes(bandwidth)) {
      throw new Error(`Row ${line + 2}: bandwidth must be full, narrow or tight`);
    }
    if (!get('freq_mhz') || !Number.isFinite(mhz) || Number.isNaN(Number(squelch))) {
      throw new Error(`Row ${line + 2} has a number that cannot be read`);
    }
    return {
      freq_hz: Math.round(mhz * 1e6),
      label: get('label'),
      colour: get('colour') || '#0a84ff',
      group: get('group'),
      squelch_snr_db: squelch === '' ? null : Number(squelch),
      mute: get('mute').toLowerCase() === 'true',
      bandwidth,
      notes: get('notes'),
    };
  });
}
