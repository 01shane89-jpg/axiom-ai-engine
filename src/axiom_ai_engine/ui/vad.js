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
    this.checkMs = options.checkMs ?? 0;        // report a pause this long too (0: don't)
    this.pauseId = 0;                           // which pause this is; changes when talk resumes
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
    this.reported = false;
    this.pauseId += 1;
  }

  // Still in the very pause that was reported: nothing said since, and not ended yet.
  stillQuiet(pauseId) { return this.speaking && this.quietMs > 0 && this.pauseId === pauseId; }

  static rms(frame) {
    let sum = 0;
    for (let i = 0; i < frame.length; i += 1) sum += frame[i] * frame[i];
    return Math.sqrt(sum / Math.max(1, frame.length));
  }

  onThreshold() { return Math.max(0.012, this.floor * 3.5); }
  offThreshold() { return Math.max(0.008, this.floor * 2); }

  // Feed one frame of samples. Returns null, {event: "start"}, or
  // {event: "end", frames, speechMs, pauseId} when a finished stretch of speech is ready.
  // With checkMs set, also {event: "pause", frames, speechMs, pauseId} once in each
  // shorter pause, so something smarter than a stopwatch can say if that was the end.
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
    if (level > this.offThreshold()) {
      this.speechMs += ms + this.quietMs;
      if (this.quietMs) { this.pauseId += 1; this.reported = false; }
      this.quietMs = 0;
    }
    else this.quietMs += ms;
    if (this.quietMs >= this.pauseMs || this.totalMs >= this.maxMs) {
      const frames = this.frames;
      const speechMs = this.speechMs;
      const pauseId = this.pauseId;
      // Drop most of the trailing quiet; keep a little so the last word isn't cut.
      const dropFrames = Math.max(0, Math.floor((this.quietMs - 200) / ms));
      const kept = frames.slice(0, Math.max(1, frames.length - dropFrames));
      this.reset();
      if (speechMs < this.minSpeechMs) return null;
      return { event: "end", frames: kept, speechMs, pauseId };
    }
    if (this.checkMs && !this.reported && this.quietMs >= this.checkMs && this.speechMs >= this.minSpeechMs) {
      this.reported = true;
      return { event: "pause", frames: this.frames.slice(), speechMs: this.speechMs, pauseId: this.pauseId };
    }
    return null;
  }
}

// Words that promise more. English and Indonesian, the two languages Sam talks.
const NUMBER_WORDS = new Set(("zero oh one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
  + "seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand million billion point decimal niner "
  + "nol kosong satu dua tiga empat lima enam tujuh delapan sembilan sepuluh sebelas belas puluh ratus seratus ribu seribu juta miliar koma titik").split(" "));
const JOINING_WORDS = new Set(("and or but so because if when while that which the a an to of for with from in on at by my your is are was um uh er "
  + "dan atau tapi tetapi karena kalau jika ketika bahwa yang untuk dengan dari di ke pada adalah para seorang sebuah eh anu").split(" "));

// The words so far say to wait the full pause, however finished they sounded: figures are
// often read out in groups ("four five, two..."), and one word alone is often just her name.
function soundsUnfinished(text) {
  if (/(,|\u2026|\.\.\.|-)\s*$/.test(text)) return true;
  const words = String(text || "").toLowerCase().replace(/[^\p{L}\p{N}' ]+/gu, " ").trim().split(/\s+/);
  if (words.length < 2 || JOINING_WORDS.has(words[words.length - 1])) return true;
  return words.slice(-4).some((word) => /\p{N}/u.test(word) || NUMBER_WORDS.has(word));
}

// How long a pause is before Smart Turn is asked (milliseconds).
const TURN_CHECK_MS = 300;

// Ends what you said early when it is clearly finished. In each short pause it asks the
// Smart Turn model (judge); if that says "done" it gets the words (hear) and looks at them
// too. Talking again at any moment before that cancels it. In every other case, errors
// included, nothing happens and the ordinary pause decides, as without it.
class TurnWatch {
  constructor({ detector, judge, hear, finished, live = () => true }) {
    Object.assign(this, { detector, judge, hear, finished, live });
    this.early = null;
  }

  async paused({ frames, speechMs, pauseId }) {
    const current = () => this.live() && this.detector.stillQuiet(pauseId);
    try {
      if (!(await this.judge(frames)).done || !current()) return;
      const words = this.hear(frames);
      words.catch(() => {});
      this.early = { pauseId, words };
      const text = await words;
      if (!current() || soundsUnfinished(text)) return;
      this.detector.reset();
      this.finished(text, speechMs);
    } catch (error) { /* the ordinary pause decides */ }
  }

  // The words for a stretch that ended the ordinary way: already on their way if this
  // same pause was looked at, so they are not worked out twice.
  words(pauseId) {
    const early = this.early;
    this.early = null;
    return early && early.pauseId === pauseId ? early.words : null;
  }
}

const TALK_CHUNK_MS = 120;   // sound is sent to the talk-over model in pieces this long
const TALK_KEEP_MS = 1600;   // what you said while it was deciding, handed on when she stops
const TALK_SETTLE_MS = 600;  // her first moments: often the end of your own sentence
const TALK_LATE_MS = 1000;   // an answer this slow is no use: go by loudness instead

// Her own voice as samples, so the model can tell it from yours in the microphone.
class HerVoice {
  constructor() { this.samples = null; this.at = 0; }

  // From one piece of speech and the player saying it. Until it is ready she counts as silent.
  async follow(blob, player, ctx) {
    this.samples = null;
    this.player = player;
    try {
      const sound = await ctx.decodeAudioData(await blob.arrayBuffer());
      if (this.player !== player) return;
      this.rate = sound.sampleRate;
      this.samples = sound.getChannelData(0);
      this.at = 0;
    } catch (error) { /* the microphone alone still says something */ }
  }

  // The next stretch, the same length as a microphone frame at the same rate.
  take(count) {
    const out = new Float32Array(count);
    if (!this.samples || this.player.paused) return out;
    const now = Math.floor(this.player.currentTime * this.rate) - count;
    // Go on where the last frame ended, unless the player has drifted or jumped.
    if (Math.abs(now - this.at) > this.rate * 0.1) this.at = Math.max(0, now);
    out.set(this.samples.subarray(this.at, this.at + count));
    this.at += count;
    return out;
  }
}

// Said on its own, one of these stops her: too short for the model to be sure of.
const HOLD_ON = new Set(["stop", "stop it", "stop talking", "wait", "wait a minute", "wait a second", "hold on", "hang on", "pause", "enough", "that's enough", "quiet", "be quiet",
  "berhenti", "stop dulu", "tunggu", "tunggu dulu", "tunggu sebentar", "sebentar", "cukup", "sudah cukup", "diam"]);
function isHoldOn(text) {
  const plain = String(text || "").toLowerCase().replace(/\u2019/g, "'").replace(/[^a-z' ]+/g, " ").replace(/\b(please|sam|hey|okay|ok|no|tolong)\b/g, " ").replace(/\s+/g, " ").trim();
  const words = plain.split(" ");
  // "Stop, stop, stop" and "wait wait" too.
  return HOLD_ON.has(plain) || (words.length > 1 && words.every((word) => word === words[0]) && HOLD_ON.has(words[0]));
}

// While she talks: sends both voices to the talk-over model and stops her when it hears a
// real interruption, or when a short loud sound turns out to be "stop" or "wait". If the
// model fails or is slow, working turns false and the ordinary loudness rule takes over
// until her next answer.
class TalkOver {
  constructor({ rate, downsample, ask, hear, stop, now = () => Date.now() }) {
    Object.assign(this, { rate, downsample, ask, hear, stop, now });
    this.hers = new HerVoice();
    this.turn = 0;
    this.end();
  }

  begin() { this.end(); this.working = true; this.startedAt = this.now(); }

  end() {
    this.turn += 1;
    this.working = false;
    this.fresh = true;
    this.asking = false;
    this.mic = []; this.her = []; this.recent = [];
    this.word = null;
    this.loudRun = 0;
  }

  push(frame, floor) {
    const ms = (frame.length / this.rate) * 1000;
    this.mic.push(frame);
    this.her.push(this.hers.take(frame.length));
    this.recent.push(frame);
    while (this.recent.length * ms > TALK_KEEP_MS) this.recent.shift();
    this.listenForWord(frame, floor, ms);
    if (this.asking) { if (this.now() - this.askedAt > TALK_LATE_MS) this.working = false; return; }
    if (this.mic.length * ms >= TALK_CHUNK_MS) this.send(this.turn);
  }

  async send(turn) {
    const mic = this.downsample(this.mic, this.rate), her = this.downsample(this.her, this.rate);
    const pair = new Int16Array(mic.length * 2);
    const whole = (value) => Math.round(Math.max(-1, Math.min(1, value)) * 32767);
    for (let i = 0; i < mic.length; i += 1) { pair[2 * i] = whole(mic[i]); pair[2 * i + 1] = whole(her[i]); }
    this.mic = []; this.her = [];
    this.asking = true;
    this.askedAt = this.now();
    const start = this.fresh;
    this.fresh = false;
    try {
      const result = await this.ask(new Blob([pair]), start);
      if (turn !== this.turn || !this.working) return;
      this.asking = false;
      if (result.stop) this.stop(this.recent.slice());
    } catch (error) { if (turn === this.turn) this.working = false; }
  }

  listenForWord(frame, floor, ms) {
    const level = SpeechDetector.rms(frame), loud = Math.max(0.05, floor * 8);
    if (!this.word) {
      this.loudRun = level > loud ? this.loudRun + 1 : 0;
      if (this.loudRun >= 2 && this.now() - this.startedAt > TALK_SETTLE_MS) this.word = { frames: this.recent.slice(-6), quiet: 0 };
      return;
    }
    const word = this.word;
    word.frames.push(frame);
    word.quiet = level > loud / 3 ? 0 : word.quiet + ms;
    if (word.frames.length * ms > 2000) word.long = true;  // a sentence: the model's to judge
    if (word.long) word.frames = [];
    if (word.quiet < 250) return;
    this.word = null;
    this.loudRun = 0;
    if (word.long || this.hearing) return;
    const turn = this.turn;
    this.hearing = true;
    this.hear(word.frames).then((text) => { if (turn === this.turn && isHoldOn(text)) this.stop([], text); }).catch(() => {}).finally(() => { this.hearing = false; });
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

if (typeof module !== "undefined") module.exports = { TURN_CHECK_MS, SpeechDetector, TurnWatch, TalkOver, HerVoice, isHoldOn, soundsUnfinished, likelyNoise, isStopPhrase, takeSentences };
