/** 16-bit mono WAV from samples between -1 and 1. */
export function encodeWav(samples: Float32Array, rate: number): ArrayBuffer {
  const out = new ArrayBuffer(44 + samples.length * 2);
  const v = new DataView(out);
  const text = (at: number, s: string) => { for (let i = 0; i < s.length; i += 1) v.setUint8(at + i, s.charCodeAt(i)); };
  text(0, "RIFF"); v.setUint32(4, 36 + samples.length * 2, true); text(8, "WAVEfmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, rate, true); v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  text(36, "data"); v.setUint32(40, samples.length * 2, true);
  samples.forEach((s, i) => v.setInt16(44 + i * 2, Math.round(Math.max(-1, Math.min(1, s)) * 32767), true));
  return out;
}

/** What the browser recorded (WebM, MP4…) as a WAV, which every speech service reads. */
export async function toWav(recording: Blob, rate = 24_000): Promise<Blob> {
  const decoder = new OfflineAudioContext(1, 1, rate); // decoding also changes the sample rate to this one
  const sound = await decoder.decodeAudioData(await recording.arrayBuffer());
  const mono = new Float32Array(sound.length);
  for (let c = 0; c < sound.numberOfChannels; c += 1) sound.getChannelData(c).forEach((s, i) => { mono[i] = (mono[i] ?? 0) + s / sound.numberOfChannels; });
  return new Blob([encodeWav(mono, rate)], { type: "audio/wav" });
}
