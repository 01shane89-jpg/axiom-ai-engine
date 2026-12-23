"use strict";
// Hears when you start and stop talking, from the loudness of the microphone, so
// conversation mode needs no Start and Stop presses. Nothing here leaves this
// computer: it only decides which stretch of audio to hand to the app's own server.
//
// It follows the room's background noise, counts speech as sound clearly above it,
// keeps a short lead-in so the first word isn't clipped, and calls a stretch finished
// after a pause of the chosen length. A fan, music or a television that starts up counts as
// talk only for a moment: talk always dips between words, so sound that never does is the room.

const ROOM_MS = 1500;        // no dip in this long: the sound is the room, not talk

class SpeechDetector {
  constructor(options = {}) {
    this.pauseMs = options.pauseMs ?? 1000;    // this much quiet ends what you said
    this.minSpeechMs = options.minSpeechMs ?? 250;  // shorter is a click; a quick "ya" or "stop" is about 300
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
    this.levels = [];
    this.loudest = 0;
    this.pauseId += 1;
  }

  // Still in the very pause that was reported: nothing said since, and not ended yet.
  stillQuiet(pauseId) { return this.speaking && this.quietMs > 0 && this.pauseId === pauseId; }

  static rms(frame) {
    let sum = 0;
    for (let i = 0; i < frame.length; i += 1) sum += frame[i] * frame[i];
    return Math.sqrt(sum / Math.max(1, frame.length));
  }

  // Is the room louder than thought? The quietest moment of the last seconds of a stretch
  // says so when even that counts as talk. Returns the new noise level, or 0.
  risenFloor(level, ms) {
    this.levels.push(level);
    if (this.levels.length * ms < ROOM_MS) return 0;
    let lowest = Infinity;
    for (let i = 2; i < this.levels.length; i += 1) lowest = Math.min(lowest, (this.levels[i] + this.levels[i - 1] + this.levels[i - 2]) / 3);
    this.levels.shift();
    return lowest > this.offThreshold() ? lowest : 0;
  }

  // How loud talking over her has to be.
  static overHer(floor) { return Math.max(0.05, Math.min(floor * 8, floor + 0.07)); }

  onThreshold() { return Math.max(0.012, Math.min(this.floor * 3.5, this.floor + 0.035)); }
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
    this.loudest = Math.max(this.loudest, level);
    const risen = this.risenFloor(level, ms);
    if (risen) {
      this.floor = risen;
      // Nothing in it stood out from the room: not talk at all.
      if (this.loudest < this.onThreshold()) { this.reset(); return null; }
    }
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
  + "about between into than through without near until since during "
  + "dan atau tapi tetapi karena kalau jika ketika bahwa yang untuk dengan dari di ke pada adalah para seorang sebuah eh anu "
  + "tentang antara seperti sampai tanpa dalam oleh mau ingin akan").split(" "));
// Said while working out the rest.
const THINKING = /(^|\s)(let me (think|see)|give me a (second|moment|minute)|hold on|hang on|one (second|moment)|(okay|ok|well|anyway) so|kalau begitu|coba saya (pikir|lihat)|sebentar|tunggu( sebentar)?)$/;

// The words so far say to wait the full pause, however finished they sounded: figures are
// often read out in groups ("four five, two..."), and one word alone is often just her name.
function soundsUnfinished(text) {
  if (/(,|\u2026|\.\.\.|-)\s*$/.test(text)) return true;
  const words = String(text || "").toLowerCase().replace(/[^\p{L}\p{N}' ]+/gu, " ").trim().split(/\s+/);
  if (words.length < 2 || JOINING_WORDS.has(words[words.length - 1]) || THINKING.test(words.join(" "))) return true;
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
const TALK_SHORT_MS = 800;   // longer than this is no "yeah" or "okay" any more
const TALK_SAID_MS = 2000;   // real words this recently: the next bit of talking is the same interruption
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
// "Wait a second. Wait a second." is "wait a second": people repeat themselves, and whisper does on short sounds.
function saidOnce(words) {
  for (let size = 1; size <= words.length / 2; size += 1) {
    if (words.every((word, at) => word === words[at % size])) return words.slice(0, size);
  }
  return words;
}
function isHoldOn(text) {
  const plain = String(text || "").toLowerCase().replace(/\u2019/g, "'").replace(/[^a-z' ]+/g, " ").replace(/\b(please|sam|hey|okay|ok|no|tolong)\b/g, " ").replace(/\s+/g, " ").trim();
  return HOLD_ON.has(saidOnce(plain.split(" ")).join(" "));
}

// Listening along, not cutting in. Whisper's usual guesses for a hum count too.
const LISTENING = new Set(("yeah yes yep yup ya iya iyaa mm mmm mhm mmhm mmhmm hm hmm hmmm uh huh uhhuh ah aha oh ooh wow okay ok oke right sure really exactly true good great nice cool "
  + "perfect absolutely definitely got it i see of course interesting baik betul benar begitu gitu bagus siap tentu oh he eh heeh").split(" "));
function isListening(text) {
  const words = String(text || "").toLowerCase().replace(/[^a-z ]+/g, " ").trim().split(/\s+/).filter(Boolean);
  return words.length > 0 && saidOnce(words).length <= 5 && words.every((word) => LISTENING.has(word));
}

// While she talks: sends both voices to the talk-over model and stops her when it hears a
// real interruption, or when a short loud sound turns out to be "stop" or "wait". A clear
// "okay" can sound like an interruption, so what the model stops for has to go on for a
// moment, or turn out to be more than a listening word. If the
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
    this.hearing = null;
    this.saidAt = -Infinity;  // when a short sound last turned out to be real words
    this.loudRun = 0;
  }

  push(frame, floor) {
    const ms = (frame.length / this.rate) * 1000;
    this.mic.push(frame);
    this.her.push(this.hers.take(frame.length));
    this.recent.push(frame);
    while (this.recent.length * ms > TALK_KEEP_MS) this.recent.shift();
    this.listenForWord(frame, floor, ms);
    if (this.hearing?.cutting && this.now() - this.hearing.since > TALK_LATE_MS) { this.stop(this.recent.slice()); return; }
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
      if (!result.stop) return;
      const sound = this.word || this.hearing;
      if (this.now() - this.saidAt < TALK_SAID_MS || sound?.ms >= TALK_SHORT_MS) this.stop(this.recent.slice());
      else if (sound) sound.cutting = true;  // wait for more of it, or for the word
      // Nothing louder than the room: a television, or an "okay" already let go.
    } catch (error) { if (turn === this.turn) this.working = false; }
  }

  listenForWord(frame, floor, ms) {
    const level = SpeechDetector.rms(frame), loud = SpeechDetector.overHer(floor);
    if (!this.word) {
      this.loudRun = level > loud ? this.loudRun + 1 : 0;
      if (this.loudRun >= 2 && this.now() - this.startedAt > TALK_SETTLE_MS) this.word = { frames: this.recent.slice(-6), quiet: 0, ms: 2 * ms };
      return;
    }
    const word = this.word;
    word.frames.push(frame);
    word.quiet = level > Math.max(loud / 3, floor * 1.5) ? 0 : word.quiet + ms;
    if (!word.quiet) word.ms += ms;
    if (word.cutting && word.ms >= TALK_SHORT_MS) { this.word = null; this.stop(this.recent.slice()); return; }
    if (word.frames.length * ms > 2000) word.long = true;  // a sentence: the model's to judge
    if (word.long) word.frames = [];
    if (word.quiet < 250) return;
    this.word = null;
    this.loudRun = 0;
    if (word.long || this.hearing) { if (word.cutting) this.stop(this.recent.slice()); return; }
    const turn = this.turn;
    this.hearing = word;
    word.since = this.now();
    this.hear(word.frames).catch(() => null).then((text) => {
      if (turn !== this.turn) return;
      this.hearing = null;
      if (isHoldOn(text)) { this.stop([], text); return; }
      if (text !== null && (isListening(text) || likelyNoise(text, word.ms))) return;
      if (text !== null) this.saidAt = this.now();
      if (word.cutting) this.stop(this.recent.slice());
    });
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

if (typeof module !== "undefined") module.exports = { TURN_CHECK_MS, SpeechDetector, TurnWatch, TalkOver, HerVoice, isHoldOn, isListening, soundsUnfinished, likelyNoise, isStopPhrase, takeSentences };
