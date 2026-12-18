/** Plays raw 16-bit audio from a WebSocket with a fraction of a second of delay.
 * Nothing arrives while the squelch is shut, so silence is simply a gap. */
const CUSHION_S = 0.15; // absorbs uneven arrival
const MAX_AHEAD_S = 0.8; // further behind than this and blocks are dropped

export function playLowDelay(mount: string, onfail: () => void): () => void {
  // Created here, inside the click, so that the browser lets it make sound.
  const context = new AudioContext();
  context.resume();
  const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
  const socket = new WebSocket(`${scheme}://${location.host}/ws/audio/${mount}`);
  socket.binaryType = 'arraybuffer';
  let rate = 8000;
  let next = 0;
  let stopped = false;

  socket.onmessage = (event) => {
    if (typeof event.data === 'string') {
      rate = JSON.parse(event.data).rate;
      return;
    }
    const samples = new Int16Array(event.data);
    if (!samples.length || next - context.currentTime > MAX_AHEAD_S) return;
    const buffer = context.createBuffer(1, samples.length, rate);
    const out = buffer.getChannelData(0);
    for (let i = 0; i < samples.length; i++) out[i] = samples[i] / 32768;
    const source = context.createBufferSource();
    source.buffer = buffer;
    source.connect(context.destination);
    next = Math.max(next, context.currentTime + CUSHION_S);
    source.start(next);
    next += buffer.duration;
  };

  const stop = () => {
    if (stopped) return;
    stopped = true;
    socket.close();
    context.close();
  };
  socket.onclose = () => {
    if (stopped) return;
    stop();
    onfail();
  };
  return stop;
}
