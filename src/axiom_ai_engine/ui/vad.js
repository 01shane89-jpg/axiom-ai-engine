"use strict";
// Hears when you start and stop talking, from the loudness of the microphone, so
// conversation mode needs no Start and Stop presses. Nothing here leaves this
// computer: it only decides which stretch of audio to hand to the app's own server.
//
// It follows the room's background noise, counts speech as sound clearly above it,
// keeps a short lead-in so the first word isn't clipped, and calls a stretch finished
// after a pause of the chosen length.

class SpeechDetector {
  constructor(options = {}) {
    this.pauseMs = options.pauseMs ?? 1000;    // this much quiet ends what you said
    this.minSpeechMs = options.minSpeechMs ?? 350;  // shorter sounds are a cough or a click
    this.maxMs = options.maxMs ?? 30000;        // a very long stretch is sent anyway
    this.leadInMs = options.leadInMs ?? 300;
    this.reset();
  }

  reset() {
    this.floor = this.floor ?? 0.004;  // background noise level, kept between stretches
    this.speaking = false;
    this.loudRun = 0;
    this.leadIn = [];
    this.frames = [];
    this.speechMs = 0;
    this.quietMs = 0;
    this.totalMs = 0;
  }

  static rms(frame) {
    let sum = 0;
    for (let i = 0; i < frame.length; i += 1) sum += frame[i] * frame[i];
    return Math.sqrt(sum / Math.max(1, frame.length));
  }

  onThreshold() { return Math.max(0.012, this.floor * 3.5); }
  offThreshold() { return Math.max(0.008, this.floor * 2); }

  // Feed one frame of samples. Returns null, {event: "start"}, or
  // {event: "end", frames, speechMs} when a finished stretch of speech is ready.
  push(frame, rate) {
    const ms = (frame.length / rate) * 1000;
    const level = SpeechDetector.rms(frame);
    this.level = level;
    if (!this.speaking) {
      // Follow the background noise only while nobody is talking.
      if (level < this.onThreshold()) this.floor = this.floor * 0.95 + level * 0.05;
      this.leadIn.push(frame);
      let kept = this.leadIn.length * ms;
      while (kept > this.leadInMs + ms && this.leadIn.length > 1) { this.leadIn.shift(); kept -= ms; }
      this.loudRun = level > this.onThreshold() ? this.loudRun + 1 : 0;
      // Two loud frames in a row (about 80 ms) counts as the start of speech.
      if (this.loudRun >= 2) {
        this.speaking = true;
        this.frames = this.leadIn.slice();
        this.leadIn = [];
        this.speechMs = this.loudRun * ms;
        this.quietMs = 0;
        this.totalMs = this.frames.length * ms;
        return { event: "start" };
      }
      return null;
    }
    this.frames.push(frame);
    this.totalMs += ms;
    if (level > this.offThreshold()) { this.speechMs += ms + this.quietMs; this.quietMs = 0; }
    else this.quietMs += ms;
    if (this.quietMs >= this.pauseMs || this.totalMs >= this.maxMs) {
      const frames = this.frames;
      const speechMs = this.speechMs;
      // Drop most of the trailing quiet; keep a little so the last word isn't cut.
      const dropFrames = Math.max(0, Math.floor((this.quietMs - 200) / ms));
      const kept = frames.slice(0, Math.max(1, frames.length - dropFrames));
      this.reset();
      if (speechMs < this.minSpeechMs) return null;
      return { event: "end", frames: kept, speechMs };
    }
    return null;
  }
}

// Whisper sometimes "hears" these in a short noise. Only dropped when the sound was short.
const HEARD_IN_NOISE = new Set(["thank you", "thanks for watching", "thank you for watching", "you", "bye", "okay", "so", "uh", "um", "hmm"]);
function likelyNoise(text, speechMs) {
  const plain = String(text || "").toLowerCase().replace(/[^a-z' ]+/g, " ").replace(/\s+/g, " ").trim();
  if (!plain) return true;
  return speechMs < 1500 && HEARD_IN_NOISE.has(plain);
}

// Words that end conversation mode when said on their own.
function isStopPhrase(text) {
  const plain = String(text || "").toLowerCase().replace(/[^a-z ]+/g, " ").replace(/\s+/g, " ").trim();
  return ["stop listening", "end conversation", "end the conversation", "stop conversation mode", "goodbye", "good bye"].includes(plain);
}

// Pull finished sentences out of text that is still being written, so speaking can
// start before the whole answer exists. Returns [sentences, rest].
function takeSentences(text) {
  const out = [];
  const pattern = /[^.!?\n]*?(?:[.!?]+["')\]]*(?=\s)|\n+)/g;
  let used = 0;
  let match;
  while ((match = pattern.exec(text)) !== null) {
    if (!match[0]) { pattern.lastIndex += 1; continue; }
    const sentence = match[0].trim();
    used = pattern.lastIndex;
    if (sentence) out.push(sentence);
  }
  return [out, text.slice(used)];
}

if (typeof module !== "undefined") module.exports = { SpeechDetector, likelyNoise, isStopPhrase, takeSentences };
