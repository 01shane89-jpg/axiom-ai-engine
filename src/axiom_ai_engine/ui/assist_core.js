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

  // ---- speaking while the answer is still being written ------------------------------
  // The next words to say from the text so far: whole sentences only, and never a bare list
  // number or a scrap that would be followed by a gap. Returns [words, how far it has got].
  function nextWords(draft, said, takeSentences, shortest = 25) {
    const fresh = draft.slice(said);
    const [sentences, rest] = takeSentences(fresh);
    let end = fresh.length - rest.length;
    if (/^\d+[.)]$/.test(sentences[sentences.length - 1] || "")) end = fresh.lastIndexOf(sentences.pop(), end - 1);
    const words = sentences.join(" ");
    return words.length < shortest ? ["", said] : [words, said + end];
  }

  // Short pieces join a neighbour, so her voice doesn't stop and start.
  function joinShort(pieces, shortest = 40) {
    const out = [];
    for (const piece of pieces) {
      if (out.length && (out[out.length - 1].length < shortest || piece.length < shortest)) out[out.length - 1] += ` ${piece}`;
      else out.push(piece);
    }
    return out;
  }

  // A long first piece takes long to turn into sound, so it is cut: after a sentence or
  // clause, else at a word.
  function splitFirst(text, longest = 90) {
    if (text.length <= longest) return [text];
    const cut = /^(.{20,120}?[.!?:;,])\s+(\S.*)$/s.exec(text);
    if (cut) return [cut[1], cut[2]];
    const space = text.lastIndexOf(" ", longest);
    return space > 20 ? [text.slice(0, space), text.slice(space + 1)] : [text];
  }

  // One answer being spoken: text goes in as it is written, sound is made one piece at a
  // time in the background, and pieces play in order without waiting for each other.
  //   chunk(text) -> pieces, make(piece) -> sound, play(sound) -> when it has played
  class Talk {
    constructor({ chunk, make, play, live }) {
      Object.assign(this, { chunk, make, play, live });
      this.first = true;
      this.ended = false;
      this.wake = null;
      this.texts = Promise.resolve();  // pieces stay in the order they were written
      this.making = Promise.resolve();
      this.sounds = [];
      this.waiting = 0;
      this.done = this.run();
    }

    add(text) {
      if (this.ended || !String(text || "").trim()) return;
      this.waiting += 1;
      const pieces = Promise.resolve(this.chunk(text));
      pieces.catch(() => {});
      this.texts = this.texts.then(async () => {
        let error = null, ready = [];
        try { ready = joinShort(await pieces); } catch (problem) { error = problem; }
        if (this.first && ready.length) { this.first = false; ready.splice(0, 1, ...splitFirst(ready[0])); }
        for (const piece of ready) {
          const sound = this.making.then(() => (this.live() ? this.make(piece) : null));
          sound.catch(() => {});
          this.making = sound.catch(() => {});
          this.sounds.push(sound);
        }
        if (error) this.sounds.push(Promise.reject(error)), this.sounds[this.sounds.length - 1].catch(() => {});
        this.waiting -= 1;
        this.nudge();
      });
    }

    end() { this.ended = true; this.nudge(); return this.done; }
    nudge() { const wake = this.wake; this.wake = null; wake?.(); }

    async run() {
      while (this.live()) {
        if (this.sounds.length) {
          const sound = await this.sounds.shift();
          if (this.live() && sound) await this.play(sound);
        } else if (this.ended && !this.waiting) return;
        else await new Promise((resolve) => { this.wake = resolve; });
      }
    }
  }

  return { addressed, isStop, downsample, encodeWav, nextWords, joinShort, splitFirst, Talk };
})();

if (typeof module !== "undefined") module.exports = AssistCore;
