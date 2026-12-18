import { expect, test, type Page } from '@playwright/test';

const SHOTS = '../docs/screenshots';

test.describe.configure({ mode: 'serial' });

async function open(page: Page) {
  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Live' })).toBeVisible();
}

test('opens straight to Live, with no sign-in', async ({ page }) => {
  await open(page);
  await expect(page.getByRole('button', { name: 'Sign out' })).toHaveCount(0);
});

test('live meters and chart update from the simulator', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('console', (m) => m.type() === 'error' && errors.push(m.text()));
  await open(page);
  await expect(page.getByRole('status')).toHaveText('Receiving');
  await expect(page.getByRole('meter')).toHaveCount(7);
  const emergency = page.getByRole('meter', { name: /Emergency/ });
  await expect(emergency).toHaveAttribute('aria-valuetext', /dB/);
  await expect(page.getByRole('region', { name: 'Now' })).toBeVisible();
  const trace = page.getByRole('img', { name: /signal and noise floor over the last minute/ });
  await expect(trace).toBeVisible();
  await expect(page.getByRole('region', { name: 'Now' }).getByText('Offset')).toBeVisible();
  await page.getByRole('button', { name: 'Signal' }).click();
  await expect(page.locator('.uplot canvas')).toBeVisible();
  expect(errors).toEqual([]);
});

test('frequency correction can follow the measurements', async ({ page }) => {
  await open(page);
  await page.getByRole('button', { name: 'Receiver' }).click();
  const group = page.getByRole('group', { name: 'Correction' });
  await expect(group.getByRole('button', { name: 'Manual' })).toHaveAttribute(
    'aria-pressed',
    'true',
  );
  await expect(page.getByText('Measuring')).toBeVisible();
  const saved = page.waitForResponse(
    (r) => r.url().endsWith('/api/receiver') && r.request().method() === 'POST' && r.ok(),
  );
  await group.getByRole('button', { name: 'Automatic' }).click();
  await saved;
  await expect(group.getByRole('button', { name: 'Automatic' })).toHaveAttribute(
    'aria-pressed',
    'true',
  );
  // A hand-set value takes the automatic mode off again.
  await expect(page.getByLabel('Applied (ppm)')).toBeDisabled();
  await group.getByRole('button', { name: 'Manual' }).click();
  await expect(page.getByLabel('Applied (ppm)')).toBeEnabled();
});

test('the correction can be measured on one channel or a typed frequency', async ({ page }) => {
  await open(page);
  await page.getByRole('button', { name: 'Receiver' }).click();
  const measureOn = page.getByLabel('Measure on');
  await expect(page.getByText(/Every clear transmission counts/)).toBeVisible();
  await measureOn.selectOption({ label: 'Tower (119.700 MHz)' });
  await expect(page.getByText(/Waiting for Tower|Measured on Tower/)).toBeVisible();

  await measureOn.selectOption({ label: 'Another frequency…' });
  await page.getByLabel('Frequency (MHz)').fill('136.000');
  await page.getByRole('button', { name: 'Use' }).click();
  await expect(page.getByText('Restarting the receiver')).toBeVisible();
  await expect(page.getByText('Applied. The receiver is running again.')).toBeVisible({
    timeout: 60_000,
  });
  await expect(measureOn).toHaveValue('136000000');
  await expect(page.getByText(/tunes to it for a few seconds/)).toBeVisible();

  // Put things back: measure on every transmission and remove the added channel.
  await measureOn.selectOption({ label: 'Every transmission' });
  await expect(measureOn).toHaveValue('');
  await page.getByRole('button', { name: 'Channels' }).click();
  const added = page.locator('details.channel', { hasText: 'Frequency reference' });
  await added.locator('summary').click();
  await added.getByRole('button', { name: 'Remove' }).click();
  page.once('dialog', (dialog) => dialog.accept()); // "The receiver will restart"
  const saved = page.waitForResponse(
    (r) => r.url().endsWith('/api/channels') && r.request().method() === 'POST' && r.ok(),
  );
  await page.getByRole('button', { name: 'Save changes' }).click();
  await saved;
  await expect(page.locator('details.channel')).toHaveCount(7);
  // The restart can be over before the message is looked for, so ask the server.
  await expect
    .poll(async () => (await (await page.request.get('/api/apply')).json()).state, {
      timeout: 60_000,
    })
    .toBe('applied');
});

test('gain and mute change the running receiver', async ({ page }) => {
  await open(page);
  await expect(page.getByRole('status')).toHaveText('Receiving');
  await page.getByRole('button', { name: 'Tower settings' }).click();
  const mute = page.getByRole('button', { name: 'Mute Tower' });
  await mute.click();
  await expect(mute).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('button', { name: 'Receiver' }).click();
  const gain = page.getByLabel('Tuner gain');
  await gain.selectOption('40.2');
  await page.getByRole('button', { name: 'Live' }).click();
  await expect(page.locator('.summary')).toContainText('Gain 40.2 dB');
  await page.reload();
  await page.getByRole('button', { name: 'Tower settings' }).click();
  await expect(mute).toHaveAttribute('aria-pressed', 'true');
  // Put things back for the screenshots.
  await mute.click();
  await expect(mute).toHaveAttribute('aria-pressed', 'false');
  await page.getByRole('button', { name: 'Receiver' }).click();
  await expect(gain).toHaveValue('40.2');
  await gain.selectOption('29.7');
  await expect(gain).toHaveValue('29.7');
});

test('a sweep finds a gain near the optimum and switches to automatic', async ({ page }) => {
  test.setTimeout(120_000);
  await open(page);
  await page.getByRole('button', { name: 'Receiver' }).click();
  // Short steps keep the test quick. The simulator has no settling to wait for.
  await page.getByText('Auto gain settings').click();
  await page.getByLabel('Settle time per step (s)').fill('0.5');
  await page.getByLabel('Measure time per step (s)').fill('2');
  await page.getByRole('button', { name: 'Save settings' }).click();
  await page.getByLabel('Sweep from').selectOption('12.5');
  await page.getByLabel('Sweep to').selectOption('37.2');
  await page.getByRole('button', { name: 'Start sweep' }).click();
  await expect(page.getByRole('button', { name: 'Stop sweep' })).toBeVisible();
  await expect(page.getByLabel('Tuner gain')).toBeDisabled();
  // The model's optimum is 25.4 dB; one step either side is accepted.
  await expect(page.getByText(/^(22\.9|25\.4|28\.0) dB\./)).toBeVisible({ timeout: 90_000 });
  await page.getByRole('button', { name: 'Use automatic gain' }).click();
  await expect(
    page.getByRole('group', { name: 'Gain control' }).getByRole('button', { name: 'Automatic' }),
  ).toHaveAttribute('aria-pressed', 'true');
});

test('restart settings are shown as a difference before they are applied', async ({ page }) => {
  await open(page);
  await page.getByRole('button', { name: 'Receiver' }).click();
  await page.getByLabel('Sample rate').selectOption('2048000');
  await expect(page.getByText(/tuner windows 4 → \d/)).toBeVisible();
  await page.getByRole('button', { name: 'Revert' }).click();
  await expect(page.getByLabel('Sample rate')).toHaveValue('2560000');
});

test('a channel is added, applied and removed again', async ({ page }) => {
  test.setTimeout(120_000);
  page.on('dialog', (dialog) => dialog.accept());
  await open(page);
  await page.getByRole('button', { name: 'Channels' }).click();
  await expect(page.getByText('Window 4')).toBeVisible();
  await page.getByRole('button', { name: 'Add channel' }).click();
  const added = page.locator('details.channel').last();
  await added.locator('summary').click();
  await added.getByLabel('Name').fill('Extra');
  await added.getByLabel('Frequency (MHz)').fill('118.5');
  await added.getByLabel('Frequency (MHz)').blur();
  await expect(page.getByText('Restarts the receiver')).toBeVisible();
  await page.getByRole('button', { name: 'Save changes' }).click();
  await expect(page.getByText('Applied. The receiver is running again.')).toBeVisible({
    timeout: 60_000,
  });
  await page.getByRole('button', { name: 'Live' }).click();
  await expect(page.getByRole('meter')).toHaveCount(8);
  await page.getByRole('button', { name: 'Channels' }).click();
  const extra = page.locator('details.channel', { hasText: 'Extra' });
  await extra.locator('summary').click();
  await extra.getByRole('button', { name: 'Remove' }).click();
  await page.getByRole('button', { name: 'Save changes' }).click();
  await expect(page.locator('details.channel')).toHaveCount(7);
  await expect(page.getByText('Restarting the receiver')).toBeVisible();
  await expect(page.getByText('Applied. The receiver is running again.')).toBeVisible({
    timeout: 60_000,
  });
});

test('the waterfall draws and the carrier switch is kept', async ({ page }) => {
  await open(page);
  await page.getByRole('button', { name: 'Signal' }).click();
  await expect(page.getByRole('img', { name: /Waterfall from/ })).toHaveCount(1);
  await expect(page.locator('.waterfall .labels text', { hasText: 'Tower' })).toBeVisible();
  await expect(page.getByText('Waiting for the spectrum…')).toBeHidden();
  await page.waitForTimeout(6000); // let the rows fill in
  await page.locator('.waterfall').screenshot({
    path: `${SHOTS}/waterfall.png`,
    style: '.player { visibility: hidden }',
  });
  await page.getByRole('button', { name: 'Receiver' }).click();
  const carrier = page.getByLabel('Carrier-referenced audio (experimental)');
  // The screen also polls this address, so wait for the POST in particular.
  const saved = page.waitForResponse(
    (r) => r.url().endsWith('/api/receiver') && r.request().method() === 'POST' && r.ok(),
  );
  await carrier.click();
  await saved;
  await page.reload();
  await expect(carrier).toBeChecked();
  await carrier.click();
  await expect(carrier).not.toBeChecked();
});

test('the channel filter changes live', async ({ page }) => {
  await open(page);
  await expect(page.getByRole('status')).toHaveText('Receiving');
  await page.getByRole('button', { name: 'Receiver' }).click();
  const filter = page.getByRole('combobox', { name: /^Filter/ });
  await filter.selectOption('narrow');
  await page.reload();
  await page.getByRole('button', { name: 'Receiver' }).click();
  await expect(filter).toHaveValue('narrow');
  await filter.selectOption('full');
  await expect(filter).toHaveValue('full');
});

test('AGC switches are separate, and squelch changes on the channel row', async ({ page }) => {
  await open(page);
  await expect(page.getByRole('status')).toHaveText('Receiving');
  await page.getByRole('button', { name: 'Tower settings' }).click();
  const squelch = page.getByLabel('Squelch for Tower');
  await squelch.selectOption('3');
  await page.reload();
  await page.getByRole('button', { name: 'Tower settings' }).click();
  await expect(squelch).toHaveValue('3');
  await squelch.selectOption('');
  await expect(squelch).toHaveValue('');
  await page.getByRole('button', { name: 'Receiver' }).click();
  const tuner = page.getByRole('switch', { name: 'Tuner AGC' });
  const rtl = page.getByRole('switch', { name: 'RTL AGC' });
  await rtl.click();
  await expect(rtl).toBeChecked();
  await tuner.click();
  await expect(tuner).toBeChecked();
  await expect(rtl).toBeChecked();
  await expect(page.getByRole('combobox', { name: /^Tuner gain/ })).toBeDisabled();
  await tuner.click();
  await expect(tuner).not.toBeChecked();
  await rtl.click();
  await expect(rtl).not.toBeChecked();
});

test('the player keeps playing across screens and changes stream', async ({ page }) => {
  // The simulator has no audio, so half a minute of silence stands in for the stream.
  const samples = 8000 * 30;
  const wav = Buffer.alloc(44 + samples * 2);
  wav.write('RIFF', 0);
  wav.writeUInt32LE(36 + samples * 2, 4);
  wav.write('WAVEfmt ', 8);
  wav.writeUInt32LE(16, 16);
  wav.writeUInt16LE(1, 20);
  wav.writeUInt16LE(1, 22);
  wav.writeUInt32LE(8000, 24);
  wav.writeUInt32LE(16000, 28);
  wav.writeUInt16LE(2, 32);
  wav.writeUInt16LE(16, 34);
  wav.write('data', 36);
  wav.writeUInt32LE(samples * 2, 40);
  await page.route('**/audio/**', (route) =>
    route.fulfill({ contentType: 'audio/wav', body: wav }),
  );
  await open(page);
  const player = page.getByRole('region', { name: 'Player' });
  await player.getByRole('button', { name: 'Listen' }).click();
  await expect(player.getByRole('button', { name: 'Stop' })).toBeVisible();
  await player.getByLabel('Stream').selectOption({ label: 'Tower' });
  await page.getByRole('button', { name: 'Receiver' }).click();
  await expect(player.getByRole('button', { name: 'Stop' })).toBeVisible();
  const playing = () => page.evaluate(() => !document.querySelector('audio')?.paused);
  await expect.poll(playing).toBe(true);
  expect(await page.evaluate(() => navigator.mediaSession.metadata?.title)).toBe('Tower');
  await player.getByRole('button', { name: 'Stop' }).click();
  await expect.poll(playing).toBe(false);
});

test('channels can be added from an airport', async ({ page }) => {
  await open(page);
  await page.getByRole('button', { name: 'Channels' }).click();
  await expect(page.getByText(/airports from/)).toBeVisible();
  await page.getByLabel('Airport').fill('LHR');
  await page
    .getByRole('list', { name: 'Airports found' })
    .getByText('London Heathrow Airport')
    .click();
  const found = page.getByRole('list', { name: /Frequencies at London Heathrow/ });
  await expect(found.getByText('Heathrow Tower', { exact: true })).toBeVisible();
  // ATIS comes muted, and 8.33 kHz channel names are tuned on their real frequency.
  await expect(found.locator('li', { hasText: 'ATIS (Departure)' })).toContainText('121.933');
  await expect(found.locator('li', { hasText: 'ATIS (Departure)' })).toContainText('muted');
  await page.locator('.picker').screenshot({ path: `${SHOTS}/airport-picker.png` });
  const before = await page.locator('details.channel').count();
  await page.getByRole('button', { name: /^Add \d+$/ }).click();
  await expect.poll(() => page.locator('details.channel').count()).toBeGreaterThan(before);
  await expect(page.getByText('Restarts the receiver')).toBeVisible();
  await page.getByRole('button', { name: 'Revert' }).click();
  await expect(page.locator('details.channel')).toHaveCount(before);
});

for (const [name, scheme, width] of [
  ['live-light', 'light', 1000],
  ['live-dark', 'dark', 1000],
  ['live-mobile', 'dark', 390],
  ['live-desktop', 'light', 1440],
] as const) {
  test(`screenshot ${name}`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: scheme, reducedMotion: 'reduce' });
    await page.setViewportSize({ width, height: 844 });
    await open(page);
    await page.waitForTimeout(8000);
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(overflow).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: true });
    // Everything needed during a broadcast fits one screen.
    const height = await page.evaluate(() => document.documentElement.scrollHeight);
    expect(height).toBeLessThanOrEqual(900);
    await page.getByRole('button', { name: 'Signal' }).click();
    await expect(page.locator('.uplot canvas').first()).toBeVisible();
    await page.waitForTimeout(3000);
    const signal = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(signal).toBeLessThanOrEqual(0);
    await page.screenshot({
      path: `${SHOTS}/${name.replace('live', 'signal')}.png`,
      fullPage: true,
    });
    await page.getByRole('button', { name: 'Receiver' }).click();
    await expect(page.locator('.uplot canvas').first()).toBeVisible();
    const wide = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(wide).toBeLessThanOrEqual(0);
    const receiver = name.replace('live', 'receiver');
    await page.screenshot({ path: `${SHOTS}/${receiver}.png`, fullPage: true });
    await page.getByRole('button', { name: 'Channels' }).click();
    await expect(page.getByText('Window 4')).toBeVisible();
    const channels = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(channels).toBeLessThanOrEqual(0);
    await page.screenshot({
      path: `${SHOTS}/${name.replace('live', 'channels')}.png`,
      fullPage: true,
    });
  });
}
