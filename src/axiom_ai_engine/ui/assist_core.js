"use strict";
// The parts of assist mode that decide things, kept apart from the page so they can be tested.

const AssistCore = (() => {
  const plain = (text) => String(text || "").toLowerCase().replace(/[^\p{L}\p{N}' ]+/gu, " ").replace(/\s+/g, " ").trim();
  const escape = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

  // Was this said to her? Yes when her name is in it, or right after she answered.
  // People and videos in the room must not set off work on the computer.
  function addressed(text, { name = "Sam", needName = true, followUntil = 0, now = Date.now() } = {}) {
    const words = plain(text);
    if (!words) return false;
    if (!needName || !name || now < followUntil) return true;
    return new RegExp(`(^| )${escape(plain(name))}('s)?( |$)`, "u").test(words);
  }

  // "Stop", with or without her name. Always obeyed, whoever says it: stopping is safe.
  function isStop(text, name = "Sam") {
    const called = escape(plain(name) || "sam");
    return new RegExp(`^(${called} )?(please )?(stop|stop it|stop that|stop now|cancel|cancel that|wait|hold on|never mind|abort)( please)?( ${called})?$`, "u").test(plain(text));
  }

  function downsample(buffers, fromRate, toRate = 16000) {
    const total = buffers.reduce((sum, part) => sum + part.length, 0);
    const merged = new Float32Array(total);
    let offset = 0;
    for (const part of buffers) { merged.set(part, offset); offset += part.length; }
    if (fromRate === toRate) return merged;
    const ratio = fromRate / toRate;
    const out = new Float32Array(Math.floor(total / ratio));
    for (let i = 0; i < out.length; i += 1) {
      const start = Math.floor(i * ratio), end = Math.min(total, Math.floor((i + 1) * ratio));
      let sum = 0;
      for (let j = start; j < end; j += 1) sum += merged[j];
      out[i] = end > start ? sum / (end - start) : 0;
    }
    return out;
  }

  function encodeWav(samples, rate = 16000) {
    const buffer = new ArrayBuffer(44 + samples.length * 2);
    const view = new DataView(buffer);
    const text = (at, value) => { for (let i = 0; i < value.length; i += 1) view.setUint8(at + i, value.charCodeAt(i)); };
    text(0, "RIFF"); view.setUint32(4, 36 + samples.length * 2, true); text(8, "WAVE");
    text(12, "fmt "); view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
    view.setUint32(24, rate, true); view.setUint32(28, rate * 2, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true);
    text(36, "data"); view.setUint32(40, samples.length * 2, true);
    for (let i = 0; i < samples.length; i += 1) {
      const value = Math.max(-1, Math.min(1, samples[i]));
      view.setInt16(44 + i * 2, value < 0 ? value * 0x8000 : value * 0x7fff, true);
    }
    return buffer;
  }

  return { addressed, isStop, downsample, encodeWav };
})();

if (typeof module !== "undefined") module.exports = AssistCore;
