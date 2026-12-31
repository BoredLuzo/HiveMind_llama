// HiveMind UI module: Voice STT, Push-to-Talk, TTS & Read-Aloud queue.
// ── VOICE CARD (1.4) ─────────────────────────────────────────────────────────
// Opt-in by design (owner decision): while stt_enabled is off this module only
// renders nothing - no download, no microphone, no process. When it is on, the
// card shows one honest status line (engine / model / ready / error) and a
// Download button for whatever is missing, plus a 3 s microphone test that
// posts to /stt and shows the transcript in place (never starts a run).
var _voicePollTimer = null;

function _voiceStatusText(st) {
  if (!st) return 'status unavailable';
  if (st.error) return 'status error: ' + st.error;
  if (st.model === 'audio_slot' || st.model === 'omni_slot') {
    if (!st.audio_slot_ready) {
      return 'no audio-capable model slot loaded - load an audio-capable model';
    }
    return 'ready \u00b7 ' + (st.audio_slot_model || 'audio slot') + ' (/v1/audio/transcriptions)';
  }
  if (st.model === 'custom_http') {
    if (!st.custom_configured) {
      return 'enter a custom OpenAI-compatible STT URL below';
    }
    return 'ready \u00b7 ' + (st.custom_url || 'custom STT') + (st.custom_model ? ' (' + st.custom_model + ')' : '');
  }
  if (!st.engine_installed) {
    return 'engine not installed - use Download here, deploy\\setup_voice.bat, '
           + 'or the installer';
  }
  if (!st.model_installed) {
    return 'model missing: ' + (st.model_label || st.model)
           + ' - use Download here or deploy\\setup_voice.bat';
  }
  var bits = ['ready', st.model_label || st.model];
  if (st.threads) bits.push(st.threads + ' threads');
  if (st.warm) bits.push('warm');
  return bits.join(' \u00b7 ');
}

function _voiceErrorText(j) {
  if (!j) return 'no answer from the engine';
  var map = {
    STT_DISABLED: 'speech to text is off in the settings',
    STT_NO_ENGINE: 'engine not installed - use Download',
    STT_NO_MODEL: 'model not installed - use Download',
    STT_NO_AUDIO_SLOT: 'no running audio-capable model slot - load an audio-capable model first',
    STT_NO_CUSTOM_URL: 'custom STT URL is not configured in settings',
    STT_BAD_URL: 'custom STT URL must start with http:// or https://',
    STT_NO_AUDIO_LIB: 'audio support missing: pip install -r requirements-voice.txt',
    STT_DECODE_FAILED: 'the audio could not be decoded',
    STT_TIMEOUT: 'the engine took too long',
    STT_EMPTY: 'no speech detected',
    STT_FAILED: 'the engine failed - see logs/',
    STT_TRANSLATE_UNSUPPORTED: 'this model cannot translate'
  };
  var code = (j && j.code) || '';
  return map[code] || (j.error || code || 'unknown error');
}

// A change in the card: save it, then show what the server makes of it.
function _voiceSave(patch) {
  return postSettings(patch).then(_voiceCardRefresh);
}

function _voiceGroup(sel, own) {
  var label = own ? 'Your own engine' : 'Built in', last = sel.lastElementChild;
  if (last && last.label === label) return last;
  var group = document.createElement('optgroup');
  group.label = label;
  return sel.appendChild(group);
}

async function _voiceCardRefresh() {
  var box = document.getElementById('stt-options');
  var on = !!(S && S.sttEnabled);
  if (typeof _syncMicBtn === 'function') _syncMicBtn();
  if (box) box.style.display = on ? 'block' : 'none';
  if (!on) {
    if (_voicePollTimer) { clearInterval(_voicePollTimer); _voicePollTimer = null; }
    return;
  }
  if (_voicePollTimer && typeof document !== 'undefined' && document.hidden) return;
  var line = document.getElementById('stt-status-line');
  var dlRow = document.getElementById('stt-download-row');
  var btn = document.getElementById('stt-download-btn');
  var prog = document.getElementById('stt-progress');
  var modelSel = document.getElementById('stt-model-sel');
  var langSel = document.getElementById('stt-language-sel');
  var thrSel = document.getElementById('stt-threads-sel');
  var maxEl = document.getElementById('stt-max-seconds');
  try {
    var r = await fetch('/stt/status', {cache: 'no-store'});
    var st = await r.json();
    if (modelSel && st.available_models) {
      var want = S.sttModel || st.model;
      st.available_models.forEach(function (m, i) {  // in place: the list may be open
        var o = modelSel.options[i] || _voiceGroup(modelSel, m.downloadable === false).appendChild(document.createElement('option'));
        var text = m.downloadable === false
          ? m.label + (m.installed ? ' (ready)' : '')
          : m.label + ' - ' + Math.round(m.size_mb) + ' MB' + (m.installed ? '' : ' (not installed)');
        o.value = m.key;
        if (o.textContent !== text) o.textContent = text;
      });
      if (want) modelSel.value = want;
      // MODEL-HINT (2026-10-18): the dropdown lists the whole tier table, which
      // reads as "why are these not downloaded?". Say it: one default is picked
      // by RAM, the rest are optional and only fetched when you press Download.
      var _mh = document.getElementById('stt-model-hint');
      if (_mh) {
        var _def = st.available_models.filter(function (m) { return m.key === st.default_model; })[0] || {};
        var _miss = st.available_models.filter(function (m) { return m.downloadable !== false && !m.installed; }).length;
        _mh.textContent = 'Default for this machine' + (st.ram_gb ? ' (' + Math.round(st.ram_gb) + ' GB RAM)' : '') + ': '
          + _def.label + ', ' + Math.round(_def.size_mb) + ' MB, ' + (_def.wer * 100).toFixed(1) + ' % word errors in English.' + (_miss ? ' The others are optional: pick one and press Download.' : '');
      }
    }
    if (langSel) langSel.value = st.language || 'en';
    var own = S._lastSettings || {};  // the status has the threads in use, not "auto"
    if (thrSel) thrSel.value = String(own.stt_threads || 0);
    if (maxEl && maxEl !== document.activeElement) maxEl.value = own.stt_max_seconds || 300;
    var isExternalStt = (st.model === 'audio_slot' || st.model === 'omni_slot' || st.model === 'custom_http');
    var sttCustomRow = document.getElementById('stt-custom-row');
    if (sttCustomRow) sttCustomRow.style.display = (st.model === 'custom_http') ? 'block' : 'none';
    var ready = (st.model === 'audio_slot' || st.model === 'omni_slot')
      ? !!st.audio_slot_ready
      : (st.model === 'custom_http' ? !!st.custom_configured : !!(st.engine_installed && st.model_installed));
    var fetching = !!(st.fetch && st.fetch.state === 'running');
    if (line) {
      line.textContent = fetching
        ? ('downloading ' + Math.round(st.fetch.percent || 0) + ' %')
        : _voiceStatusText(st);
      line.style.color = ready ? '#6ee7a8' : '#f5c451';
    }
    if (dlRow) dlRow.style.display = (isExternalStt || ready || fetching) ? 'none' : 'block';
    if (btn) btn.textContent = st.engine_installed ? 'Download model' : 'Download engine + model';
    if (prog) prog.textContent = '';
    if (fetching && !_voicePollTimer) {
      _voicePollTimer = setInterval(function () { _voiceCardRefresh(); }, 1500);
    }
    if (!fetching && _voicePollTimer) {
      clearInterval(_voicePollTimer);
      _voicePollTimer = null;
    }
  } catch (e) {
    if (line) {
      line.textContent = 'status unavailable (' + e.message + ')';
      line.style.color = '#f5c451';
    }
  }
}

async function voiceFetchModel() {
  var sel = document.getElementById('stt-model-sel');
  var prog = document.getElementById('stt-progress');
  var key = (sel && sel.value) || (S && S.sttModel) || '';
  if (prog) prog.textContent = 'starting...';
  try {
    var r = await fetch('/stt/fetch', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({model: key})
    });
    var j = await r.json();
    if (j && j.code) {
      if (prog) prog.textContent = _voiceErrorText(j);
    }
  } catch (e) {
    if (prog) prog.textContent = 'download failed: ' + e.message;
  }
  _voiceCardRefresh();
}

// The browser records webm/opus (Chromium) or ogg/opus (Firefox); neither is
// readable by the STT binaries, so decode + resample to 16 kHz mono WAV here.
// That keeps python-multipart, ffmpeg and a webm decoder out of the stack.
async function _voiceBlobToWav16k(blob) {
  var buf = await blob.arrayBuffer();
  var AC = window.AudioContext || window.webkitAudioContext;
  var ctx = new AC();
  var decoded;
  try {
    decoded = await ctx.decodeAudioData(buf.slice(0));
  } finally {
    try { ctx.close(); } catch (e) { /* older browsers */ }
  }
  var frames = Math.max(1, Math.round(decoded.duration * 16000));
  var OffCtx = window.OfflineAudioContext || window.webkitOfflineAudioContext;
  var off = new OffCtx(1, frames, 16000);
  var src = off.createBufferSource();
  src.buffer = decoded;
  src.connect(off.destination);
  src.start(0);
  var rendered = await off.startRendering();
  var rawPcm = rendered.getChannelData(0);
  // Trim leading/trailing silence (keeping 0.20 s padding, min 0.35 s total)
  // so long silent pauses do not waste audio encoder tokens or cause ASR drift.
  var startIdx = 0;
  var endIdx = rawPcm.length;
  var silThr = 0.012;
  var firstLoud = -1;
  var lastLoud = -1;
  var peak = 0.0;
  for (var si = 0; si < rawPcm.length; si++) {
    var av = Math.abs(rawPcm[si]);
    if (av > peak) peak = av;
    if (av >= silThr) {
      if (firstLoud === -1) firstLoud = si;
      lastLoud = si;
    }
  }
  if (firstLoud !== -1 && lastLoud >= firstLoud) {
    startIdx = Math.max(0, firstLoud - 3200);
    endIdx = Math.min(rawPcm.length, lastLoud + 3200);
    if (endIdx - startIdx < 5600 && rawPcm.length >= 5600) {
      var mid = Math.floor((firstLoud + lastLoud) / 2);
      startIdx = Math.max(0, mid - 2800);
      endIdx = Math.min(rawPcm.length, startIdx + 5600);
    }
  }
  var pcm = rawPcm.subarray(startIdx, endIdx);
  // Gentle peak normalization for quiet microphones (never amplify pure silence).
  var gain = (peak > 0.005 && peak < 0.5) ? (0.85 / peak) : 1.0;
  var out = new ArrayBuffer(44 + pcm.length * 2);
  var v = new DataView(out);
  function wstr(off0, s) { for (var i = 0; i < s.length; i++) v.setUint8(off0 + i, s.charCodeAt(i)); }
  wstr(0, 'RIFF');
  v.setUint32(4, 36 + pcm.length * 2, true);
  wstr(8, 'WAVE');
  wstr(12, 'fmt ');
  v.setUint32(16, 16, true);
  v.setUint16(20, 1, true);
  v.setUint16(22, 1, true);
  v.setUint32(24, 16000, true);
  v.setUint32(28, 32000, true);
  v.setUint16(32, 2, true);
  v.setUint16(34, 16, true);
  wstr(36, 'data');
  v.setUint32(40, pcm.length * 2, true);
  for (var i = 0; i < pcm.length; i++) {
    var s = Math.max(-1, Math.min(1, pcm[i] * gain));
    v.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7FFF, true);
  }
  return new Blob([out], {type: 'audio/wav'});
}

async function voiceTestMic() {
  var out = document.getElementById('stt-test-out');
  if (!out) return;
  out.style.color = '#8f9bb3';
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    out.textContent = 'this browser has no microphone API';
    return;
  }
  var stream = null;
  try {
    out.textContent = 'requesting microphone...';
    stream = await navigator.mediaDevices.getUserMedia({audio: true});
    var rec = new MediaRecorder(stream);
    var chunks = [];
    rec.ondataavailable = function (e) { if (e.data && e.data.size) chunks.push(e.data); };
    var stopped = new Promise(function (res) { rec.onstop = function () { res(); }; });
    rec.start();
    out.textContent = 'recording 3 s - speak now...';
    await new Promise(function (res) { setTimeout(res, 3000); });
    rec.stop();
    await stopped;
    var blob = new Blob(chunks, {type: (chunks[0] && chunks[0].type) || 'audio/webm'});
    out.textContent = 'transcribing...';
    var wav = await _voiceBlobToWav16k(blob);
    var r = await fetch('/stt', {
      method: 'POST',
      headers: {'Content-Type': 'audio/wav'},
      body: wav
    });
    var j = await r.json();
    if (j && j.text) {
      out.textContent = '\u201c' + j.text + '\u201d';
      out.style.color = '#6ee7a8';
    } else {
      out.textContent = _voiceErrorText(j);
      out.style.color = '#f5c451';
    }
  } catch (e) {
    out.textContent = 'microphone test failed: ' + (e && e.message ? e.message : e);
    out.style.color = '#f5c451';
  } finally {
    if (stream) stream.getTracks().forEach(function (t) { try { t.stop(); } catch (e) { /* gone */ } });
  }
}


// ── V2: push-to-talk in the chat (1.4) ──────────────────────────────────────
// The mic button lives left of send and only exists while Speech to text is on
// or Duplex is (_micMode).
// Click once to record, click again to stop: the transcript is APPENDED to the
// message box (never sent automatically), so the user can still edit it.
var _micRec = null;
var _micStream = null;
var _micChunks = [];


// ── V4: text to speech (1.4) ────────────────────────────────────────────────
// Opt-in like STT: the speaker button and the TTS card only act while
// tts_enabled is on. Audio is fetched as WAV, converted to speed 1.08 by the
// engine (WSOLA), and played once - never autoplayed.
var _ttsAudio = null;
var _ttsTurn = 0;  // counts the stops: a voice that arrives after one is not played
var _ttsPending = false;

function _revokeAudioUrl(el) {
  if (el && el._blobUrl) {
    try { URL.revokeObjectURL(el._blobUrl); } catch (e) {}
    el._blobUrl = null;
  }
}

function _voiceStopAudio() {
  if (_ttsAudio) {
    _ttsAudio.onended = null;
    _ttsAudio.onerror = null;
    try { _ttsAudio.pause(); } catch (e) { /* already stopped */ }
    _revokeAudioUrl(_ttsAudio);
    _ttsAudio = null;
  }
  try {
    document.querySelectorAll('.msg-speak.playing').forEach(function (el) {
      el.classList.remove('playing');
    });
  } catch (e) { /* non-DOM test env */ }
}

async function _ttsFetchBlob(text, opts) {
  var body = {text: text};
  if (opts && opts.voice) body.voice = opts.voice;
  if (opts && opts.speed) body.speed = opts.speed;
  var r = await fetch('/tts', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body)
  });
  if (!r.ok) {
    var j = null;
    try { j = await r.json(); } catch (e) { j = null; }
    var err = new Error(_ttsErrorText(j));
    err.code = (j && j.code) || '';
    throw err;
  }
  return r.blob();
}

function _ttsErrorText(j) {
  if (!j) return 'the TTS engine did not answer';
  var map = {
    TTS_DISABLED: 'text to speech is off in the settings',
    TTS_NO_UV: 'uv is not installed - Pocket TTS needs uvx',
    TTS_NO_NUMPY: 'numpy is missing in the Python venv',
    TTS_NO_AUDIO_SLOT: 'no running audio-capable model slot - load an audio-capable model first',
    TTS_NO_CUSTOM_URL: 'custom TTS URL is not configured in settings',
    TTS_BAD_URL: 'custom TTS URL must start with http:// or https://',
    TTS_BUSY: 'voice model download is already running',
    TTS_EMPTY: 'nothing to speak',
    TTS_TIMEOUT: 'the engine took too long',
    TTS_ENGINE_BROKEN: 'the voice engine produced no audio (voice config or sidecar log)',
    TTS_FAILED: 'the engine failed - see logs/'
  };
  var code = (j && j.code) || '';
  // TTS_ENGINE_BROKEN carries a precise reason from the server (log hint
  // included), so show that instead of the generic mapping.
  if (code === 'TTS_ENGINE_BROKEN' && j && j.error) return j.error;
  return map[code] || (j.error || code || 'unknown TTS error');
}

async function voiceSpeakText(text, btn) {
  // manual playback takes over the audio element: stop the read-aloud pump,
  // otherwise its current clip is killed without an 'ended' event and the queue
  // stops forever. On the answer that is being spoken the click means stop.
  var wasPlaying = !!(btn && btn.classList && btn.classList.contains('playing'));
  _readAloudStop();
  if (wasPlaying) return;
  text = String(text || '').trim();
  if (!text) { showStatus('Nothing to speak'); return; }
  if (!(S && S.ttsEnabled)) { showStatus('Text to speech is off in the settings'); return; }
  if (btn && btn.classList) btn.classList.add('playing');
  showStatus('Speaking...');
  var turn = _ttsTurn;
  _ttsPending = true;
  try {
    var speakCap = Math.max(3600, (S && S.ttsMaxChars) || 600);
    var blob = await _ttsFetchBlob(text.slice(0, speakCap), {});
    if (turn !== _ttsTurn) return;  // stopped while the voice was still being made
    _voiceStopAudio();
    if (btn && btn.classList) btn.classList.add('playing');
    var el = _ttsAudio = _ttsAudioFromBlob(blob);
    el.onended = function () { if (_ttsAudio === el) { _ttsAudio = null; if (btn && btn.classList) btn.classList.remove('playing'); } };
    el.onerror = function () { if (_ttsAudio === el) { _ttsAudio = null; if (btn && btn.classList) btn.classList.remove('playing'); } };
    await el.play();
  } catch (e) {
    if (turn !== _ttsTurn) return;
    _voiceStopAudio();
    if (btn && btn.classList) btn.classList.remove('playing');
    showStatus('TTS failed: ' + (e && e.message ? e.message : e));
  } finally {
    if (turn === _ttsTurn) _ttsPending = false;
  }
}

async function voicePlaySample() {
  if (typeof _readAloudStop === 'function') _readAloudStop();
  var sel = document.getElementById('tts-voice-sel');
  var out = document.getElementById('tts-sample-out');
  var voice = (sel && sel.value) || (S && S.ttsVoice) || '';
  if (!(S && S.ttsEnabled)) {
    if (out) out.textContent = 'Enable "Text to speech" first.';
    return;
  }
  if (out) out.textContent = 'Rendering sample...';
  var turn = _ttsTurn;
  _ttsPending = true;
  try {
    var blob = await _ttsFetchBlob(
      'Hi, I am the HiveMind voice. This is how I sound when I read your results out loud.',
      {voice: voice});
    if (turn !== _ttsTurn) return;
    _voiceStopAudio();
    var el = _ttsAudio = _ttsAudioFromBlob(blob);
    el.onended = el.onerror = function () { if (_ttsAudio === el) _ttsAudio = null; };
    await el.play();
    if (out) out.textContent = 'Playing ' + voice + ' at speed ' + _clampTtsSpeed(S.ttsSpeed) + 'x';
  } catch (e) {
    if (turn !== _ttsTurn) return;
    _voiceStopAudio();
    if (out) out.textContent = 'Sample failed: ' + (e && e.message ? e.message : e);
  } finally {
    if (turn === _ttsTurn) _ttsPending = false;
  }
}


// ── Telegram voice switches (1.4) ───────────────────────────────────────────
// The switches live in the Gateway card but depend on the Voice card: a voice
// note needs STT, a voice answer needs TTS. Both are greyed out while their
// feature is off, and the hint says why.

// ── READ ALOUD (1.4) ────────────────────────────────────────────────────────
// The UI can speak things on its own: the whole answer in direct mode, the plan
// and then the coder's answer in agentic runs, ask-user questions and the
// approval/defensive-gate cards. Every surface has its own switch; nothing is
// spoken while TTS is off, and speech never queues up behind older speech.
var _readAloudQueue = [];
var _readAloudBusy = false;

// VOICE-FLAG-SYNC (2026-11-02): the read-aloud switches are client state, and
// it drifted from the engine - a preset load, a second tab or a reload during a
// run left S.ttsRead* true while the card showed them off, so answers were
// still spoken. Re-read them from the server and repaint the switches.
async function refreshVoiceFlags() {
  try {
    var s = await (await fetch('/settings')).json();
    S.ttsEnabled = s.tts_enabled === true;
    S.ttsReadDirect = s.tts_read_direct === true;
    S.ttsReadAgentic = s.tts_read_agentic === true;
    S.ttsReadAsk = s.tts_read_ask === true;
    S.ttsReadGate = s.tts_read_gate === true;
    [['tts-enabled-toggle', S.ttsEnabled],
     ['tts-read-direct-toggle', S.ttsReadDirect],
     ['tts-read-agentic-toggle', S.ttsReadAgentic],
     ['tts-read-ask-toggle', S.ttsReadAsk],
     ['tts-read-gate-toggle', S.ttsReadGate]].forEach(function (pair) {
      var el = document.getElementById(pair[0]);
      if (el) el.checked = pair[1];
    });
    return S.ttsEnabled;
  } catch (e) { return S.ttsEnabled; }
}

function _readAloudWanted(kind) {
  if (!(S && S.ttsEnabled)) return false;
  if (S.talk) return false;
  if (kind === 'direct') return !!S.ttsReadDirect;
  if (kind === 'plan' || kind === 'fazit') return !!S.ttsReadAgentic;
  if (kind === 'ask') return !!S.ttsReadAsk;
  if (kind === 'gate') return !!S.ttsReadGate;
  return false;
}

function _readAloud(kind, text) {
  if (!_readAloudWanted(kind)) return;
  text = String(text || '').replace(/\s+/g, ' ').trim();
  if (!text) return;
  // Cap at backend MAX_TOTAL_CHARS (3600) rather than per-chunk 600 so full
  // answers are read aloud without silent truncation, cutting at sentence edges.
  var _cap = Math.max(3600, (S && S.ttsMaxChars) || 600);
  if (text.length > _cap) {
    var cut = text.slice(0, _cap);
    var lastStop = Math.max(cut.lastIndexOf('. '), cut.lastIndexOf('! '), cut.lastIndexOf('? '));
    text = (lastStop > _cap * 0.4 ? cut.slice(0, lastStop + 1)
                                  : cut.slice(0, cut.lastIndexOf(' ') || _cap)).trim();
  }
  // Split strictly on sentence boundaries (never commas/semicolons) so neural
  // TTS keeps natural prosody without jarring mid-sentence pauses.
  var _parts = text.match(/[^.!?\n]+[.!?\n]+|[^.!?\n]+$/g) || [text];
  var _chunks = [];
  var _buf = '';
  var _isFastTts = !!(S && (S.ttsBackend === 'audio_slot' || S.ttsBackend === 'custom_http' || S.ttsBackend === 'woof'));
  var _limit = 60;                     // Pocket CPU prefix-first floor
  if (_isFastTts) _limit = 120;        // fast GPU/custom backends: full first sentence
  _parts.forEach(function (p) {
    if ((_buf + p).length > _limit && _buf.trim()) {
      _chunks.push(_buf.trim());
      _buf = p;
      _limit = 240;                    // subsequent chunks prefetch while previous plays
      if (_isFastTts) _limit = 280;
    } else {
      _buf += p;
    }
  });
  if (_buf.trim()) _chunks.push(_buf.trim());
  // If the very first sentence has no punctuation and is overly long, split at a word boundary.
  if (_chunks.length && _chunks[0].length > 180) {
    var _long = _chunks.shift();
    var _cut = _long.lastIndexOf(' ', 150);
    if (_cut < 50) _cut = 150;
    _chunks.unshift(_long.slice(0, _cut).trim());
    var _rest = _long.slice(_cut).trim();
    if (_rest) _chunks.splice(1, 0, _rest);
  }
  _chunks.forEach(function (c) { _readAloudQueue.push({kind: kind, text: c}); });
  if (!_readAloudBusy && !_raPending) {
    _voiceStopAudio();
    _ttsTurn++;
    _ttsPending = false;
    var _first = _raTakeNext();
    if (_first) { _raPending = _raFetch(_first); _readAloudNext(); }
  }
}

var _raPending = null;          // {kind, text, promise} already being fetched

function _raFetch(item) {
  var p = _ttsFetchBlob(item.text, {});
  // A prefetch that is superseded (stop, new message, queue reset) is never
  // consumed by _readAloudNext. Without this no-op catch its rejection
  // surfaced as "Uncaught (in promise)" in the console.
  p.catch(function () {});
  return {kind: item.kind, text: item.text, promise: p};
}

function _raTakeNext() {
  while (_readAloudQueue.length) {
    var it = _readAloudQueue.shift();
    if (_readAloudWanted(it.kind)) return it;
  }
  return null;
}

// The bubble body also carries tool chips, websearch result blocks, tool call
// rows, the think block and code panels. Reading innerText of the whole body made
// the assistant announce every search result before the answer (owner report,
// direct mode). Clone, strip the chrome, read what is left - that is exactly the
// model's final text.
var _ANSWER_CHROME_SEL = [
  '.tool-call-chip', '.tool-call-row', '.tool-result-block', '.tool-result-pre',
  '.tool-act', '.tc-extra', '.tc-extra-pre', '.tc-pruned-notice',
  '.think-block', '.think-body', '.planner-think-block',
  '.amsg-foot', '.msg-speak', '.duo-verdict', '.critic-box', '.img-desc-box',
  '.budget-bar', '.ctx-cut', '.files-summary', '.status-txt', '.pload',
  '.steer-note', '.fc-preview', '.repair-badge', '.coder-code-head', '.msg-copy-btn', '.umsg-foot',
  'details', 'pre', 'code', '.pre-call-reasoning'
].join(',');

function _answerTextOnly(bodyEl) {
  if (!bodyEl) return '';
  var clone = bodyEl.cloneNode(true);
  try {
    clone.querySelectorAll(_ANSWER_CHROME_SEL).forEach(function (n) { n.remove(); });
  } catch (e) { /* older builds: fall back to the plain text below */ }
  // innerText needs layout, and a detached clone has none (Chrome/Firefox fall
  // back to textContent, which loses paragraph breaks). Mount it off-screen for
  // the read, then throw it away - no reflow the user can see.
  var host = document.createElement('div');
  host.style.cssText = 'position:absolute;left:-99999px;top:0;width:1px;' +
                       'height:1px;overflow:hidden;visibility:hidden';
  host.appendChild(clone);
  document.body.appendChild(host);
  var txt = '';
  try {
    txt = clone.innerText || clone.textContent || '';
  } finally {
    host.remove();
  }
  return String(txt).replace(/\n{3,}/g, '\n\n').trim();
}

// Non-answer UI chrome living inside .abody (tool chips, tool results, inline
// reasoning, steer cards, status/pruned notices). Excluded from persisted
// chat history (`content`) so follow-up turns never feed DOM chrome back into
// the LLM as few-shot assistant text. Code blocks (<pre>/<code>) stay intact
// here (unlike TTS _ANSWER_CHROME_SEL) because code is real answer content.
var _HISTORY_CHROME_SEL = [
  '.tool-call-chip', '.tool-call-row', '.tool-result-block', '.tool-result-pre',
  '.tool-act', '.tc-extra', '.tc-extra-pre', '.tc-pruned-notice', '.tg-card',
  '.think-block', '.think-body', '.planner-think-block', '.pre-call-reasoning',
  '.amsg-foot', '.msg-speak', '.duo-verdict', '.critic-box', '.img-desc-box',
  '.budget-bar', '.ctx-cut', '.files-summary', '.status-txt', '.pload',
  '.steer-note', '.fc-preview', '.repair-badge', '.coder-code-head', '.msg-copy-btn', '.umsg-foot', 'details'
].join(',');

function _historyTextOnly(bodyEl) {
  if (!bodyEl) return '';
  var clone = bodyEl.cloneNode(true);
  try {
    clone.querySelectorAll(_HISTORY_CHROME_SEL).forEach(function (n) { n.remove(); });
  } catch (e) { /* fall through with untouched clone */ }
  var out = [];
  var BLOCK = {
    P: 1, DIV: 1, LI: 1, BLOCKQUOTE: 1,
    H1: 1, H2: 1, H3: 1, H4: 1, H5: 1, H6: 1,
    UL: 1, OL: 1, TABLE: 1, SECTION: 1, ARTICLE: 1
  };
  function pushNl() {
    if (!out.length) return;
    var last = out[out.length - 1];
    if (last && last.charAt(last.length - 1) !== '\n') out.push('\n');
  }
  function walk(node) {
    if (!node) return;
    if (node.nodeType === 3) {
      out.push(node.nodeValue || '');
      return;
    }
    if (node.nodeType !== 1) return;
    var tag = String(node.tagName || '').toUpperCase();
    if (tag === 'BR') { out.push('\n'); return; }
    if (tag === 'HR') { pushNl(); out.push('---\n'); return; }
    if (tag === 'PRE') {
      var cls = String(node.className || '');
      var m = cls.match(/\blang-([a-zA-Z0-9_+#.-]+)\b/);
      var lang = m ? m[1] : '';
      var code = String(node.textContent || '').replace(/\r\n/g, '\n').replace(/\n$/, '');
      pushNl();
      out.push('```' + lang + '\n' + code + '\n```\n');
      return;
    }
    if (tag === 'TR') {
      var cells = [];
      for (var c = 0; c < node.childNodes.length; c++) {
        var ch = node.childNodes[c];
        if (ch.nodeType === 1) {
          var ct = String(ch.tagName || '').toUpperCase();
          if (ct === 'TD' || ct === 'TH') {
            cells.push(String(ch.textContent || '').replace(/\s+/g, ' ').trim());
          }
        }
      }
      if (cells.length) { pushNl(); out.push(cells.join(' | ') + '\n'); }
      return;
    }
    var isBlock = !!BLOCK[tag];
    if (isBlock) pushNl();
    for (var i = 0; i < node.childNodes.length; i++) {
      walk(node.childNodes[i]);
    }
    if (isBlock) pushNl();
  }
  walk(clone);
  var cleaned = out.join('')
    .replace(/\r\n/g, '\n')
    .replace(/[ \t]+\n/g, '\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
  if (cleaned) return cleaned;
  // Agentic Duo runs finish via `task_complete` inside a `.tool-result-block`
  // with no plain text outside tool chrome. Keep that summary in saved chat
  // history so follow-up turns retain continuous conversation context, while
  // other tool-only bubbles (e.g. web_search) still return ''.
  try {
    var blocks = bodyEl.querySelectorAll('.tool-result-block');
    for (var bi = blocks.length - 1; bi >= 0; bi--) {
      var blk = blocks[bi];
      var sums = blk.querySelectorAll('summary');
      var sumTxt = sums.length ? String(sums[0].textContent || '') : '';
      if (sumTxt.indexOf('task_complete') === -1) continue;
      var pres = blk.querySelectorAll('.tool-result-pre');
      var tcTxt = pres.length ? String(pres[0].textContent || '') : '';
      tcTxt = tcTxt
        .replace(/\[UNTRUSTED CONTENT - source:[^\]]*\][\s\S]*?\[END UNTRUSTED CONTENT\]/g, '')
        .replace(/\r\n/g, '\n')
        .trim();
      if (tcTxt && tcTxt.indexOf('[task_complete: CHECKPOINT') !== 0) return tcTxt.slice(0, 4000);
    }
  } catch (e) {}
  return '';
}


// Clamp TTS speed to backend bounds [0.8, 1.5] (1.08 default).
function _clampTtsSpeed(raw) {
  var v = parseFloat(raw);
  if (isNaN(v) || v <= 0) return 1.08;
  return Math.round(Math.max(0.8, Math.min(1.5, v)) * 100) / 100;
}

// Update UI volume state, label, and active audio element live (preserves 0%).
function _ttsApplyVolume(raw) {
  var parsed = parseFloat(raw);
  var v = isNaN(parsed) ? 1.0 : Math.max(0, Math.min(1, parsed));
  S.ttsVolume = v;
  var out = document.getElementById('tts-volume-out');
  if (out) out.textContent = Math.round(v * 100) + ' %';
  if (_ttsAudio) _ttsAudio.volume = v;
  return v;
}

// One place that creates the audio element, so the volume setting applies to
// every path (read aloud, the per-answer speaker, the sample button).
function _ttsAudioFromBlob(blob) {
  var el = new Audio(URL.createObjectURL(blob));
  el._blobUrl = el.src;
  if (typeof el.addEventListener === 'function') {
    el.addEventListener('ended', function () { _revokeAudioUrl(el); });
    el.addEventListener('error', function () { _revokeAudioUrl(el); });
  }
  var v = (S && typeof S.ttsVolume === 'number') ? S.ttsVolume : 1.0;
  el.volume = Math.max(0, Math.min(1, v));
  return el;
}


function _readAloudNext() {
  var cur = _raPending;
  _raPending = null;
  if (!cur) {
    var _next = _raTakeNext();
    if (!_next) { _readAloudBusy = false; _voiceStopAudio(); return; }
    cur = _raFetch(_next);
  }
  _readAloudBusy = true;
  var turn = _ttsTurn;
  // PREFETCH: start the following chunk now, so playback continues without a
  // synthesis pause. It runs while this one is audible.
  var follow = _raTakeNext();
  if (follow) _raPending = _raFetch(follow);
  var settled = false;
  cur.promise.then(function (blob) {
    if (settled || turn !== _ttsTurn) return;
    _voiceStopAudio();
    // the speaker of the answer shows that it is read out, and stops it
    var speakers = document.querySelectorAll('#chat .amsg-foot .msg-speak');
    if (speakers.length && (cur.kind === 'direct' || cur.kind === 'fazit')) speakers[speakers.length - 1].classList.add('playing');
    var el = _ttsAudio = _ttsAudioFromBlob(blob);
    el.onended = function () { if (settled || turn !== _ttsTurn || _ttsAudio !== el) return; settled = true; _readAloudNext(); };
    el.onerror = function () { if (settled || turn !== _ttsTurn || _ttsAudio !== el) return; settled = true; _readAloudNext(); };
    return el.play();
  }).catch(function (e) {
    if (settled || turn !== _ttsTurn) return;
    settled = true;
    var msg = (e && e.message ? e.message : String(e));
    var code = (e && e.code) || '';
    showStatus('Read aloud failed: ' + msg);
    // A broken engine fails for every sentence; retrying the rest of the queue
    // just burns a synthesis round trip each time, so drop the queue and say so.
    if (/^(TTS_ENGINE_BROKEN|TTS_DISABLED|TTS_NO_UV|TTS_NO_NUMPY|TTS_NO_AUDIO_SLOT|TTS_NO_CUSTOM_URL|TTS_BAD_URL)$/.test(code) || /voice engine|no audio|translate table/i.test(msg)) {
      _readAloudStop();
      return;
    }
    _readAloudNext();
  });
}

function _readAloudStop() {
  _ttsTurn++;
  _ttsPending = false;
  _readAloudQueue.length = 0;
  _raPending = null;
  _readAloudBusy = false;
  _voiceStopAudio();
}


// Starting the sidecar takes 20-30 s on the first request. Doing that while the
// owner is still setting up means the first real answer is already warm; this
// runs in the background and its audio is thrown away.
function voiceWarmup() {
  if (!(S && S.ttsEnabled)) return;
  // Audio slots and custom HTTP engines do not need a throwaway "Ready."
  // synthesis (for single-slot audio models it would clear the LLM KV cache).
  if (S.ttsBackend === 'audio_slot' || S.ttsBackend === 'omni_slot' || S.ttsBackend === 'custom_http') {
    return;
  }
  fetch('/tts', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({text: 'Ready.'})
  }).then(function (r) {
    if (r.ok) showStatus('Voice engine warm');
  }).catch(function () { /* the next request reports the real error */ });
}


// The speak button appears with the first text token (not on an empty bubble)
// and only while TTS is enabled.

// Turning the TTS master on should make the next answer audible without a second
// visit to the card: if none of the read-aloud switches is set, enable the two
// answer paths (direct + agentic). The switches are visible, so this is not a
// hidden mode - and turning them off again is one click.
// Reveal the speaker button as soon as a bubble has text. Called from the token
// flush (throttled to 4/s) and at run end - before this it only ran inside
// loadSettings, so the button never appeared during a live run.
var _speakSyncAt = 0;
function _speakSyncSoon() {
  var now = Date.now();
  if (now - _speakSyncAt < 250) return;
  _speakSyncAt = now;
  // PERF (2026-10-23): sync only the ACTIVE bubble from the token flush —
  // the full-document scan deep-cloned every bubble in the chat 4x per
  // second, with cost growing with conversation length.
  var act = (S.curAgent && S.curAgent.tid) ? document.getElementById('ab-' + S.curAgent.tid) : null;
  _syncSpeakButtons(act ? act.closest('.ablock') : null);
}

// Cheap has-answer check for the reveal decision: strip the chrome in a
// DETACHED clone and count textContent — no mount, no layout (the innerText
// read in _answerTextOnly forces layout per bubble per sync tick).
function _answerLenOnly(bodyEl) {
  if (!bodyEl) return 0;
  var clone = bodyEl.cloneNode(true);
  try { clone.querySelectorAll(_ANSWER_CHROME_SEL).forEach(function (n) { n.remove(); }); } catch (e) {}
  return (clone.textContent || '').trim().length;
}

function _syncSpeakButtons(scope) {
  var blocks = scope ? [scope]
                     : Array.prototype.slice.call(document.querySelectorAll('#chat .ablock'));
  blocks.forEach(function (wrap) {
    var btn = wrap.querySelector('.amsg-foot .msg-speak');
    if (!btn) return;
    var body = wrap.querySelector('.abody');
    // Keep the speaker button hidden while the bubble is still streaming (.live):
    // pre-call text before a tool_call gets collapsed into .pre-call-reasoning,
    // which otherwise flashed the button in and left it stuck under tool chips
    // with nothing to read aloud.
    var isLive = !!(body && body.classList && body.classList.contains('live'));
    var hasText = !isLive && _answerLenOnly(body) > 8;
    btn.style.display = (hasText && S && S.ttsEnabled) ? '' : 'none';
  });
}

function _syncTgVoice() {
  var inEl = document.getElementById('tg-voice-in-toggle');
  var outEl = document.getElementById('tg-voice-out-toggle');
  var sttOn = !!(S && S.sttEnabled);
  var ttsOn = !!(S && S.ttsEnabled);
  function _paint(el, on, checked) {
    if (!el) return;
    el.checked = !!checked;
    el.disabled = !on;
    var lab = el.closest('label');
    if (lab) {
      lab.style.opacity = on ? '' : '.4';
      lab.style.pointerEvents = on ? '' : 'none';
    }
  }
  _paint(inEl, sttOn, S && S.tgVoiceIn);
  _paint(outEl, ttsOn, S && S.tgVoiceOut);
  // RESULT-MODE (2026-10-18, owner): the result format belongs to the voice
  // feature - with TTS off it must be greyed like the toggles, not sit there
  // looking active. Same for the two hint lines.
  var sel = document.getElementById('tg-result-mode-sel');
  if (sel) {
    sel.disabled = !ttsOn;
    var fld = sel.closest('.fld') || sel.parentElement;
    if (fld) {
      fld.style.opacity = ttsOn ? '' : '.4';
      fld.style.pointerEvents = ttsOn ? '' : 'none';
    }
  }
  ['tg-voice-in-hint', 'tg-voice-out-hint', 'tg-result-hint'].forEach(function (id) {
    var el = document.getElementById(id);
    if (!el) return;
    var on = (id === 'tg-voice-in-hint') ? sttOn : ttsOn;
    el.style.opacity = on ? '' : '.45';
  });
  var prog = document.getElementById('tg-progress-toggle');
  if (prog) {
    // progress messages are independent of voice, but the row only makes sense
    // once the phone channel exists at all - keep it usable, just dim the label
    var row = prog.closest('.tgl-row');
    if (row) row.style.opacity = '';
  }
}


// The voice list comes from GET /tts/voices (core/tts_engine.VOICES / tts_woof) -
// one source, so adding a voice never means editing HTML as well.
var _ttsVoicesBackend = '';

function _ttsFillVoices(sel, force, backendOverride) {
  var backend = backendOverride || (S && S.ttsBackend) || 'pocket';
  if (!sel || (!force && _ttsVoicesBackend === backend)) return;
  fetch('/tts/voices?backend=' + encodeURIComponent(backend), {cache: 'no-store'}).then(function (r) {
    return r.json();
  }).then(function (d) {
    if (!d || !d.voices || !d.voices.length) return;
    _ttsVoicesBackend = d.backend || backend;
    if (d.max_chars) S.ttsMaxChars = d.max_chars;
    var attrEl = document.getElementById('tts-attribution');
    if (attrEl && d.attribution) {
      var woofLink = '<a href="https://underdog.ai" target="_blank" rel="noopener noreferrer" style="color:#8ab4f8">Underdog Woof</a>';
      var woofLic = '<a href="https://huggingface.co/ConwayResearch/Underdog-Woof/blob/main/LICENSE" target="_blank" rel="noopener noreferrer" style="color:#8ab4f8">Underdog Non-Commercial License 1.0</a>';
      if ((_ttsVoicesBackend === 'woof') || (String(d.attribution).indexOf('underdog.ai') >= 0)) {
        attrEl.innerHTML = 'Voice by ' + woofLink + ' (<a href="https://underdog.ai" target="_blank" rel="noopener noreferrer" style="color:#8ab4f8">underdog.ai</a>) &middot; ' + woofLic + ' (non-commercial use only) &middot; <code>docs\\voice_licenses.md</code>';
      } else {
        attrEl.innerHTML = esc(d.attribution) + ' &middot; Optional: Voice by ' + woofLink + ' (non-commercial) &middot; <code>docs\\voice_licenses.md</code>';
      }
    }
    var keep = (S && S.ttsVoice) || sel.value || '';
    sel.textContent = '';
    var validKeys = [];
    d.voices.forEach(function (v) {
      validKeys.push(v.key);
      var o = document.createElement('option');
      o.value = v.key;
      o.textContent = v.label + (v.note ? ' - ' + v.note : '');
      sel.appendChild(o);
    });
    var nextVoice = validKeys.indexOf(keep) >= 0 ? keep : (d.default || validKeys[0] || '');
    sel.value = nextVoice;
    if (S && nextVoice && S.ttsVoice !== nextVoice) {
      S.ttsVoice = nextVoice;
      postSettings({tts_voice: nextVoice});
    }
  }).catch(function () { /* keep the placeholder, the card still works */ });
}

function onTtsBackendChange(backend) {
  if (backend === 'omni_slot') backend = 'audio_slot';
  backend = (backend === 'woof' || backend === 'audio_slot' || backend === 'custom_http') ? backend : 'pocket';
  if (S) S.ttsBackend = backend;
  _ttsVoicesBackend = '';
  postSettings({tts_backend: backend});
  var sel = document.getElementById('tts-voice-sel');
  _ttsFillVoices(sel, true, backend);
  _ttsStatusRefresh();
}

async function ttsFetchWoof() {
  var prog = document.getElementById('tts-progress');
  var btn = document.getElementById('tts-download-btn');
  if (btn) btn.disabled = true;
  if (prog) prog.textContent = 'starting...';
  try {
    var r = await fetch('/tts/fetch', {method: 'POST'});
    var j = await r.json();
    if (j && j.code && prog) prog.textContent = _ttsErrorText(j);
  } catch (e) {
    if (prog) prog.textContent = 'download failed: ' + e.message;
  }
  _ttsStatusRefresh();
}

function _syncTtsCard() {
  var on = !!(S && S.ttsEnabled);
  var box = document.getElementById('tts-options');
  if (box) box.style.display = on ? 'block' : 'none';
  if (!on) {
    // a mid-speech switch-off stops the clip, the queue AND the prefetched
    // request. Leaving _raPending behind used to wedge the pump: after turning
    // TTS back on, nothing ever started because the guard saw a pending fetch.
    if (typeof _readAloudStop === 'function') _readAloudStop();
    else { _voiceStopAudio(); _readAloudQueue = []; _readAloudBusy = false; }
  }
  var bSel = document.getElementById('tts-backend-sel');
  if (bSel && S && S.ttsBackend) bSel.value = (S.ttsBackend === 'omni_slot') ? 'audio_slot' : S.ttsBackend;
  var customRow = document.getElementById('tts-custom-row');
  if (customRow) customRow.style.display = (S && S.ttsBackend === 'custom_http') ? 'block' : 'none';
  var btn = document.getElementById('tts-speak-all');
  if (btn) btn.style.display = on ? '' : 'none';
  var sel = document.getElementById('tts-voice-sel');
  if (sel) {
    _ttsFillVoices(sel, false);
    if (S.ttsVoice && !sel.value) {
      var matches = Array.prototype.filter.call(sel.options, function (o) {
        return o.value === S.ttsVoice;
      });
      if (matches.length) sel.value = S.ttsVoice;
    }
  }
  var spd = document.getElementById('tts-speed-inp');
  if (spd && document.activeElement !== spd) spd.value = String(_clampTtsSpeed(S.ttsSpeed));
}

var _ttsFetchPoll = null;
async function _ttsStatusRefresh() {
  if (!(S && S.ttsEnabled)) { _syncTtsCard(); return; }
  var line = document.getElementById('tts-status-line');
  var dlRow = document.getElementById('tts-download-row');
  var dlBtn = document.getElementById('tts-download-btn');
  var prog = document.getElementById('tts-progress');
  try {
    var r = await fetch('/tts/status', {cache: 'no-store'});
    var st = await r.json();
    if (st.max_chars) S.ttsMaxChars = st.max_chars;
    var backend = st.backend || (S && S.ttsBackend) || 'pocket';
    if (backend === 'woof') {
      var wf = st.woof_fetch || {};
      var runningFetch = wf.state === 'running';
      if (dlRow) dlRow.style.display = (!st.woof_installed || runningFetch) ? 'block' : 'none';
      if (dlBtn) dlBtn.disabled = runningFetch;
      if (prog) prog.textContent = runningFetch ? (Math.round(wf.percent || 0) + ' %') : (wf.state === 'error' ? (wf.message || 'error') : '');
      if (line) {
        if (runningFetch) {
          line.textContent = 'downloading Underdog Woof (~41 MB)...';
          line.style.color = '#f5c451';
          if (!_ttsFetchPoll) _ttsFetchPoll = setTimeout(function () { _ttsFetchPoll = null; _ttsStatusRefresh(); }, 800);
        } else if (st.woof_installed) {
          line.textContent = (st.running ? 'ready' : 'installed') + ' (Underdog Woof CPU) \u00b7 ' + st.voice + ' \u00b7 ' + st.speed + 'x';
          line.style.color = '#6ee7a8';
        } else {
          line.textContent = 'not downloaded yet (~41 MB, no HF token needed) - click Download or Play sample';
          line.style.color = '#f5c451';
        }
      }
    } else if (backend === 'audio_slot' || backend === 'omni_slot') {
      if (dlRow) dlRow.style.display = 'none';
      if (line) {
        if (st.audio_slot_ready) {
          line.textContent = 'ready (audio model slot) \u00b7 ' + (st.audio_slot_model || 'audio slot') + ' \u00b7 ' + st.voice + ' \u00b7 ' + st.speed + 'x';
          line.style.color = '#6ee7a8';
        } else {
          line.textContent = 'no audio-capable model slot loaded - load an audio-capable model first';
          line.style.color = '#f5c451';
        }
      }
    } else if (backend === 'custom_http') {
      if (dlRow) dlRow.style.display = 'none';
      if (line) {
        if (st.custom_configured) {
          line.textContent = 'ready (custom HTTP) \u00b7 ' + (st.custom_url || '') + ' \u00b7 ' + st.voice + ' \u00b7 ' + st.speed + 'x';
          line.style.color = '#6ee7a8';
        } else {
          line.textContent = 'enter a custom OpenAI-compatible TTS URL below';
          line.style.color = '#f5c451';
        }
      }
    } else {
      if (dlRow) dlRow.style.display = 'none';
      if (line) {
        if (!st.uv) {
          line.textContent = 'uv is missing - install it, then Pocket TTS works';
          line.style.color = '#f5c451';
        } else if (st.running) {
          line.textContent = 'ready \u00b7 ' + st.voice + ' \u00b7 ' + st.speed + 'x';
          line.style.color = '#6ee7a8';
        } else {
          line.textContent = 'engine idle - warm start ~2 s, cold start installs dependencies (can take up to ~1 min, later requests succeed)';
          line.style.color = '#f5c451';
        }
      }
    }
  } catch (e) {
    if (line) { line.textContent = 'status unavailable (' + e.message + ')'; }
  }
  _syncTtsCard();
}

// What the button does now: 'talk' holds a conversation (Duplex, talk.js), a
// right click swaps it for dictation in this browser. 'clip' sends the
// recording ("Direct audio to model"), 'dictate' writes text.
function _micMode() {
  // a running talk keeps its button, whatever is switched meanwhile
  if (S.talk || (talkCapable() && !(S.sttEnabled && _hmStorageGet('hm_mic_dictate')))) return 'talk';
  return S.sttDirectAudio ? 'clip' : 'dictate';
}

function _syncMicBtn() {
  var btn = document.getElementById('mic-btn');
  if (!btn) return;
  var mode = _micMode(), direct = mode !== 'dictate';
  btn.style.display = (S.sttEnabled || mode === 'talk') ? 'flex' : 'none';
  if (btn.classList) btn.classList.toggle('mic-direct', direct);
  btn.style.borderColor = direct ? '#6ee7a8' : '';
  var other = mode === 'talk' ? (S.sttDirectAudio ? 'send a recording instead' : 'dictate instead')
    : talkCapable() ? 'talk with the model' : mode === 'clip' ? 'switch to STT' : 'switch to Direct Audio';
  btn.title = {
    talk: 'Talk with the model - click to start, click again to end',
    clip: 'Direct voice to model (input_audio) - click to record, click again to send',
    dictate: 'Dictate a message (STT) - click to record, click again to stop'
  }[mode] + (S.sttEnabled ? '; right-click to ' + other : '');
}

function voiceToggleMicMode(ev) {
  if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
  if (!S || S.talk) return false;
  if (talkCapable()) {
    if (!S.sttEnabled) { showStatus('To dictate, turn on "Speech to text" in the Voice card (Configs)'); return false; }
    _hmStorageSet('hm_mic_dictate', _micMode() === 'talk' ? '1' : '');
    _syncMicBtn();
    showStatus('Microphone: ' + {talk: 'talk with the model', clip: 'send a recording to the model',
                                 dictate: 'dictate a message'}[_micMode()]);
    return false;
  }
  S.sttDirectAudio = !S.sttDirectAudio;
  postSettings({stt_direct_audio: S.sttDirectAudio});
  if (typeof _syncFlagCheck === 'function') _syncFlagCheck('stt-direct-audio-toggle', S.sttDirectAudio);
  _syncMicBtn();
  showStatus(S.sttDirectAudio
    ? 'Mic mode: Direct audio to model (input_audio, auto-send)'
    : 'Mic mode: Speech-to-text (/stt)');
  return false;
}

function _micInsertTranscript(text) {
  var inp = document.getElementById('input');
  if (!inp) return;
  var cur = (inp.value || '').replace(/\s+$/, '');
  inp.value = (cur ? cur + ' ' : '') + String(text || '').trim();
  inp.focus();
  try {
    inp.dispatchEvent(new Event('input', {bubbles: true}));
  } catch (e) { /* older browsers */ }
}

async function voiceToggleMic() {
  var btn = document.getElementById('mic-btn');
  if (!btn) return;
  if (S && S.talk) { talkClick(); return; }
  if (_micRec && _micRec.state === 'recording') {
    try { _micRec.stop(); } catch (e) { showStatus('Could not stop the recording'); }
    return;
  }
  var mode = _micMode();
  if (mode !== 'talk' && !S.sttEnabled) {
    showStatus('Voice is off - enable "Speech to text" in the settings first');
    return;
  }
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    showStatus('This browser has no microphone API');
    return;
  }
  if (mode === 'talk') { talkStart(); return; }
  try {
    try {
      _micStream = await navigator.mediaDevices.getUserMedia({
        audio: {echoCancellation: true, noiseSuppression: true, autoGainControl: true}
      });
    } catch (_mcErr) {
      _micStream = await navigator.mediaDevices.getUserMedia({audio: true});
    }
    _micChunks = [];
    _micRec = new MediaRecorder(_micStream);
    _micRec.ondataavailable = function (e) {
      if (e.data && e.data.size) _micChunks.push(e.data);
    };
    _micRec.onstop = async function () {
      btn.classList.remove('rec');
      try {
        _micStream.getTracks().forEach(function (tr) { tr.stop(); });
      } catch (e) { /* tracks already gone */ }
      var blob = new Blob(_micChunks,
        {type: (_micChunks[0] && _micChunks[0].type) || 'audio/webm'});
      if (!blob.size) { showStatus('Nothing was recorded'); return; }
      showStatus(mode === 'clip' ? 'Preparing audio clip...' : 'Transcribing...');
      try {
        var wav = await _voiceBlobToWav16k(blob);
        if (mode === 'clip') {
          var ab = await wav.arrayBuffer();
          var bytes = new Uint8Array(ab);
          var bin = '';
          for (var bi = 0; bi < bytes.length; bi += 0x8000) {
            bin += String.fromCharCode.apply(null, bytes.subarray(bi, bi + 0x8000));
          }
          var b64 = btoa(bin);
          if (!Array.isArray(S.pendingAudio)) S.pendingAudio = [];
          if (S.pendingAudio.length >= 2) S.pendingAudio.shift();
          S.pendingAudio.push({data: b64, format: 'wav', bytes: wav.size});
          if (typeof renderImgPreview === 'function') renderImgPreview();
          if (typeof _updateSendState === 'function') _updateSendState();
          var inpEl = document.getElementById('input');
          var hasTyped = !!(inpEl && inpEl.value && inpEl.value.trim());
          if (!hasTyped && !S.streaming && typeof sendMsg === 'function') {
            showStatus('Sending direct audio to model...');
            sendMsg();
          } else {
            showStatus('Audio clip attached (will be sent directly as input_audio)');
          }
          return;
        }
        await _micTranscribeWav(wav);
      } catch (e) {
        showStatus('Transcription failed: ' + (e && e.message ? e.message : e));
      }
    };
    _micLastFailedWav = null;
    _micRec.start();
    btn.classList.add('rec');
    showStatus('Recording - click the mic again to stop');
  } catch (e) {
    showStatus('Microphone unavailable: ' + (e && e.message ? e.message : e));
  }
}

var _micLastFailedWav = null;

function _micShowRetryStatus(msg) {
  showStatus(msg);
  if (!_micLastFailedWav) return;
  var el = document.getElementById('status-el');
  if (!el) return;
  var btn = document.createElement('button');
  btn.type = 'button';
  btn.textContent = '\u21BA Retry transcription';
  btn.style.cssText = 'margin-left:10px;background:none;border:1px solid var(--b2);border-radius:4px;color:var(--acc);font:inherit;font-size:10px;padding:2px 8px;cursor:pointer';
  btn.onclick = function () { _micRetryLastStt(); };
  el.appendChild(btn);
}

async function _micTranscribeWav(wav) {
  try {
    var r = await fetch('/stt', {
      method: 'POST',
      headers: {'Content-Type': 'audio/wav'},
      body: wav
    });
    var j = await r.json();
    if (j && j.text) {
      _micLastFailedWav = null;
      _micInsertTranscript(j.text);
      showStatus('Transcript added to the message');
    } else {
      _micLastFailedWav = wav;
      _micShowRetryStatus(_voiceErrorText(j));
    }
  } catch (e) {
    _micLastFailedWav = wav;
    _micShowRetryStatus('Transcription failed: ' + (e && e.message ? e.message : e));
  }
}

async function _micRetryLastStt() {
  if (!_micLastFailedWav) return;
  var wav = _micLastFailedWav;
  showStatus('Retrying transcription...');
  await _micTranscribeWav(wav);
}

// Escape cancels a running recording without transcribing, or stops the voice.
if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
  document.addEventListener('keydown', function (ev) {
    if (ev.key !== 'Escape') return;
    if (_micRec && _micRec.state === 'recording') {
      try {
        _micRec.onstop = null;
        _micRec.stop();
      } catch (e) { /* nothing to stop */ }
      var btn = document.getElementById('mic-btn');
      if (btn) btn.classList.remove('rec');
      try {
        if (_micStream) _micStream.getTracks().forEach(function (tr) { tr.stop(); });
      } catch (e) { /* already stopped */ }
      showStatus('Recording cancelled');
    } else if (_ttsAudio || _readAloudBusy || _ttsPending) {
      _readAloudStop();
    }
  });
}
