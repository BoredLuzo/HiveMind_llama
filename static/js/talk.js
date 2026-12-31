// talk.js — Duplex: a spoken conversation with a model. The microphone stays
// open, the voice plays as it comes, and talking into it silences it at once.
// The engine hears, thinks and speaks; core/talk.py passes its messages on
// (OpenAI Realtime API) and runs the tools. This file records, plays and writes
// the chat. An engine that does not listen for pauses gets a button to hold.
//
// S.talk is the running conversation:
//   items    item id -> its text in the chat
//   tools    the answer each open tool call belongs to
//   cur      the answer being played: {item, chunks: [[start, seconds]], done}
//   sources  sounds that are planned or playing

function talkCapable() {
  return !!(S.duplexEnabled && S.duplexModel) && S.mode === 'simple';
}

function _talkShow(state) {
  S.talk.state = state;
  document.getElementById('input').placeholder = {
    load:   'Getting the model ready to talk\u2026',
    listen: S.talk.handsFree ? 'Listening. Just talk, or type here'
                             : 'Hold the microphone button to talk, tap it to end, or type here',
    hear:   'Hearing you\u2026',
    think:  'Thinking\u2026',
    speak:  S.talk.handsFree ? 'Speaking. Just talk to interrupt' : 'Speaking. Press Esc to interrupt'
  }[state];
}

function _talkSend(msg) {
  var ws = S.talk && S.talk.ws;
  if (ws && ws.readyState === 1) ws.send(JSON.stringify(msg));
}

// -- start and end ----------------------------------------------
async function talkStart() {
  if (S.streaming) { showStatus('A run is still working. Start the conversation when it is done.'); return; }
  if (typeof _readAloudStop === 'function') _readAloudStop();
  var t = S.talk = {items: {}, tools: [], sources: [], cur: null, playAt: 0};
  document.querySelectorAll('.rewind-card').forEach(function(c) { c.remove(); });
  S.streaming = true;  // a run like any other: nothing else starts or changes the chat
  S._runIsDuo = false;
  S._lastRunStats = null;
  _perfResetRuntimeState();
  _talkShow('load');
  _talkLive(false);
  t.since = Date.now();
  _talkWait(t);
  t.wait = setInterval(_talkWait, 1000, t);
  try {
    var mic = await navigator.mediaDevices.getUserMedia(
      {audio: {echoCancellation: true, noiseSuppression: true, autoGainControl: true}});
    t.mic = mic;
    // the engine gets the end of the chat and the tools as they are now
    await _flushQueuedSettings();
    if (S.chatAutosave) await persistCurrentChat(true);
  } catch (e) {
    if (S.talk === t) talkStop('Microphone unavailable: ' + (e && e.message || e));
  }
  if (S.talk !== t) { _talkRelease(t); return; }  // ended meanwhile
  t.ws = new WebSocket(location.origin.replace(/^http/, 'ws') + '/talk?chat_id='
    + encodeURIComponent(S.currentChatId || ''));
  t.ws.onmessage = function(e) {
    if (S.talk !== t) return;
    var m = JSON.parse(e.data);
    if (_TALK_ON[m.type]) _TALK_ON[m.type](m, t);
    else if (m.type.indexOf('.') < 0) handleEvent(m);  // approval cards and status, like in a typed run
    if (m.type === 'agent_resumed') { setPauseBtnState('idle'); _talkShow(t.state); }
  };
  t.ws.onclose = function() {
    if (S.talk === t) talkStop(t.why || (t.ready ? 'The conversation ended.'
      : 'HiveMind could not open the conversation. If this stays, install the Python package "websockets".'));
  };
}

// Until the microphone is on, the Stop button stands for it.
function _talkLive(on) {
  _syncMicBtn();
  document.getElementById('mic-btn').classList.toggle('rec', on);
  document.getElementById('stop-btn').classList.toggle('visible', !on && !!S.talk);
}

function _talkWait(t) {
  showStatus('Loading the model\u2026 ' + Math.round((Date.now() - t.since) / 1000)
    + ' s. Talk once the microphone button pulses. Esc or Stop cancels.');
}

function _talkRelease(t) {
  clearInterval(t.wait);
  if (t.ws) t.ws.close();
  if (t.mic) t.mic.getTracks().forEach(function(tr) { tr.stop(); });
  [t.inCtx, t.outCtx].forEach(function(c) { if (c && c.state !== 'closed') c.close(); });
}

async function talkStop(why) {
  var t = S.talk;
  if (!t) return;
  _talkHush();
  _talkCloseAnswer();
  clearTimeout(t.saveTimer);
  S.talk = null;
  _talkRelease(t);
  S.streaming = S.agentPaused = false;
  S.currentRunId = S.agentQuestion = null;
  try { sessionStorage.removeItem('hm_run_id'); } catch (e) {}
  ['approval-request-card', 'ask-user-card', 'status-el'].forEach(rmEl);
  setPauseBtnState('idle');
  _talkLive(false);
  document.getElementById('input').placeholder = 'Message...';
  _updateSendState();
  if (why) showStatus(why);
  if (S.chatAutosave) {
    await persistCurrentChat(true);
    loadChatHistory();
  }
}

// -- the voice --------------------------------------------------
function _talkPlay(id, b64) {
  var t = S.talk;
  var bytes = Uint8Array.from(atob(b64), function(c) { return c.charCodeAt(0); });
  var pcm = new Int16Array(bytes.buffer, 0, bytes.length >> 1);
  if (!pcm.length) return;
  var buf = t.outCtx.createBuffer(1, pcm.length, t.outCtx.sampleRate), f = buf.getChannelData(0);
  for (var i = 0; i < pcm.length; i++) f[i] = pcm[i] / 32768;
  if (!t.cur || t.cur.item !== id) {
    t.cur = {item: id, chunks: [], done: false};
    _talkShow('speak');
  }
  var src = t.outCtx.createBufferSource();
  src.buffer = buf;
  src.connect(t.outCtx.destination);
  t.playAt = Math.max(t.playAt, t.outCtx.currentTime + 0.02);
  src.start(t.playAt);
  t.cur.chunks.push([t.playAt, buf.duration]);
  t.playAt += buf.duration;
  t.sources.push(src);
  src.onended = function() {
    t.sources.splice(t.sources.indexOf(src), 1);
    _talkPlayed(t);
  };
}

function _talkPlayed(t) {
  if (S.talk !== t || !t.cur || !t.cur.done || t.sources.length) return;
  t.cur = null;
  _talkShow('listen');
}

// Silent at once, and the engine learns how much of the answer was heard.
function _talkHush() {
  var t = S.talk;
  if (t.cur) {
    var now = t.outCtx.currentTime - (t.outCtx.outputLatency || 0);
    var heard = t.cur.chunks.reduce(function(sum, c) {
      return sum + Math.max(0, Math.min(c[1], now - c[0]));
    }, 0);
    _talkSend({type: 'conversation.item.truncate', item_id: t.cur.item, content_index: 0,
               audio_end_ms: Math.round(heard * 1000)});
  }
  t.cut = t.last;  // pieces of it may still be on their way
  t.cur = null;
  t.playAt = 0;
  t.sources.splice(0).forEach(function(s) { s.onended = null; s.stop(); });
}

function _talkInterrupt() {
  _talkSend({type: 'response.cancel'});
  _talkHush();
}

// -- the chat ---------------------------------------------------
function _talkOpenAnswer() {
  if (S.curAgent) return;
  startAgent('Answer', S.talk.model);
  clearTimeout(S.curAgent.lt);  // no "model is loading" line
  S.curAgent.lt = null;
  S.curAgent.since = Date.now();
}

function _talkCloseAnswer() {
  if (S.curAgent) doneAgent(((Date.now() - S.curAgent.since) / 1000).toFixed(1));
}

function _talkUser(id, text) {
  var t = S.talk, el = t.items[id] || t.held;  // held: sent by the button, the engine names it later
  if (!el) {
    _talkCloseAnswer();
    addUserMsg('\uD83C\uDFA4 Audio clip', []);  // stays when the engine writes no transcript
    el = document.getElementById('chat').lastElementChild.querySelector('.bubble');
  }
  t.held = id || text ? null : el;
  if (id) t.items[id] = el;
  if (text) el.textContent = text;
  _talkSave();
}

function _talkText(m, t) {
  var id = t.last = m.item_id || m.response_id;
  var el = t.items[id];
  if (!el) {
    _talkOpenAnswer();
    el = t.items[id] = document.createElement('div');
    el.className = 'coder-md-text';
    S.curAgent.body.appendChild(el);
  }
  el.textContent += m.delta;
  scrollBtmIfNearBottom(120);
}

// A tool can still work when the talk has moved on: its lines go to the answer that called it.
function _talkTool(m, agent) {
  var now = S.curAgent;
  S.curAgent = agent;
  handleEvent(m);
  S.curAgent = now;
}

function _talkSave() {
  var t = S.talk;
  clearTimeout(t.saveTimer);
  if (S.chatAutosave) t.saveTimer = setTimeout(function() { persistCurrentChat(true); }, 400);
}

// Typed during the conversation. False: not taken, keep the text.
function talkType(text) {
  if (!S.talk.ready) { showStatus('The conversation is not ready yet.'); return false; }
  _talkInterrupt();
  _talkCloseAnswer();
  addUserMsg(text, []);
  _talkSend({type: 'conversation.item.create',
             item: {type: 'message', role: 'user', content: [{type: 'input_text', text: text}]}});
  _talkSend({type: 'response.create'});
  _talkShow('think');
  _talkSave();
  return true;
}

// -- messages ---------------------------------------------------
var _TALK_ON = {
  'talk.ready': function(m, t) {
    t.model = m.model;
    t.handsFree = m.hands_free;
    S.currentRunId = m.run_id;
    t.outCtx = new AudioContext({sampleRate: m.out_rate});  // the rate of the voice: pieces join without a seam
    t.inCtx = new AudioContext();
    // the click was before the model loaded: a strict browser may start them paused
    [t.outCtx, t.inCtx].forEach(function(c) { c.resume().catch(function() {}); });
    t.inCtx.audioWorklet.addModule('/static/talk_mic.js').then(function() {
      if (S.talk !== t) return;
      var node = new AudioWorkletNode(t.inCtx, 'talk-mic', {processorOptions: {rate: m.in_rate}});
      node.port.onmessage = function(e) {
        if (S.talk === t && (t.handsFree || t.holding)) {
          _talkSend({type: 'input_audio_buffer.append',
                     audio: btoa(String.fromCharCode.apply(null, new Uint8Array(e.data.buffer)))});
        }
      };
      // connected, or the browser would not run it; it plays silence
      t.inCtx.createMediaStreamSource(t.mic).connect(node).connect(t.inCtx.destination);
      t.ready = true;
      clearInterval(t.wait);
      _talkLive(true);
      rmEl('status-el');
      _talkShow('listen');
    }).catch(function(e) { if (S.talk === t) talkStop('Microphone unavailable: ' + e.message); });
  },
  'talk.error': function(m, t) { t.why = m.message; },  // the connection closes next

  'input_audio_buffer.speech_started': function() { _talkHush(); _talkShow('hear'); },
  'input_audio_buffer.speech_stopped': function(m, t) {
    if (m.item_id) { _talkUser(m.item_id); _talkShow('think'); }
    else _talkShow(t.cur ? 'speak' : 'listen');  // it was only a noise
  },
  'input_audio_buffer.committed': function(m) { if (m.item_id) _talkUser(m.item_id); },
  // may come again for the same item: the user went on talking
  'conversation.item.input_audio_transcription.completed': function(m) { _talkUser(m.item_id, m.transcript); },

  'response.created': function(m, t) { if (!t.cur) _talkShow('think'); },
  'response.output_text.delta': _talkText,
  'response.output_audio_transcript.delta': _talkText,
  'response.output_audio.delta': function(m, t) {
    var id = m.item_id || m.response_id;
    if (id !== t.cut) { t.last = id; _talkPlay(id, m.delta); }
  },
  'response.function_call_arguments.done': function(m, t) { _talkOpenAnswer(); t.tools.push(S.curAgent); t.called = true; },
  'tool_call': function(m, t) { _talkTool(m, t.tools[0]); },
  'tool_result': function(m, t) { _talkTool(m, t.tools.shift()); _talkSave(); },
  'talk.show': function(m, t) {  // code and the like: to read, not to hear
    var agent = t.tools.shift();
    if (!agent || !m.text) return;
    var el = document.createElement('div');
    el.className = 'coder-md-text';
    el.innerHTML = _mdRender(m.text);
    agent.body.appendChild(el);
    scrollBtmIfNearBottom(120);
    _talkSave();
  },
  'response.done': function(m, t) {
    if ((m.response || {}).status === 'failed') showStatus('The engine could not answer.');
    var goesOn = t.called || t.tools.indexOf(S.curAgent) >= 0;  // with the result of its tool, which may be there already
    t.called = false;
    if (!goesOn) _talkCloseAnswer();
    if (t.cur) { t.cur.done = true; _talkPlayed(t); }
    else if (t.state === 'think' && !goesOn) _talkShow('listen');
    _talkSave();
  },

  'conversation.item.truncated': function(m, t) {
    if (t.items[m.item_id] && m.text != null) { t.items[m.item_id].textContent = m.text; _talkSave(); }
  },
  'conversation.item.deleted': function(m, t) {
    var el = t.items[m.item_id];
    if (t.cur && t.cur.item === m.item_id) _talkHush();
    if (!el) return;
    delete t.items[m.item_id];
    var body = el.closest('.abody'), msg = el.closest('.msg');
    el.remove();
    if ((!body || !body.children.length) && !t.tools.some(function(a) { return a && a.body === body; })) {
      if (S.curAgent && S.curAgent.body === body) S.curAgent = null;
      msg.remove();
    }
    _talkSave();
  },
  // most are about a message this engine does not know, and harmless
  'error': function(m) {
    var err = m.error || {};
    if (err.type === 'server_error') showStatus('The engine reported an error: ' + err.message);
    else console.warn('[talk]', err.message);
  }
};

// -- the card: Configs, Voice, Duplex ----------------------------
async function duplexRefresh(rescan) {
  _syncMicBtn();
  document.getElementById('duplex-options').style.display = S.duplexEnabled ? 'block' : 'none';
  if (!S.duplexEnabled) return;
  var line = document.getElementById('duplex-status'), sel = document.getElementById('duplex-model-sel');
  try {
    if (rescan) {
      await fetch('/models/rescan', {method: 'POST'});
      await loadModels();
    }
    var st = await (await fetch('/talk/status', {cache: 'no-store'})).json();
    if (st.error) throw new Error(st.error);
    var own = st.engines.filter(function(e) { return e.name === S.duplexModel; })[0];
    if (!S.duplexModel && st.engines.length) {  // the first one needs no choosing
      S.duplexModel = st.engines[0].name;
      await postSettings({duplex_model: S.duplexModel});
      return duplexRefresh();
    }
    sel.textContent = '';
    if (!own) sel.add(new Option(S.duplexModel ? S.duplexModel + ' (gone)' : 'none yet', S.duplexModel));
    st.engines.forEach(function(e) { sel.add(new Option(e.name, e.name)); });
    sel.value = S.duplexModel;
    var ready = own && !st.problem, typed = ((S.currentAssignments || {}).direct || {}).model;
    line.style.color = ready ? '#6ee7a8' : '#f5c451';
    line.textContent = ready ? 'Ready. Choose the mode Chat and click the microphone.'
        + (typed && typed !== S.duplexModel ? ' What you type afterwards goes to ' + typed
          + '. If your graphics card has room for one model only, choose the engine as the Direct model too.' : '')
      : own ? st.problem
      : S.duplexModel ? 'This engine is gone. Choose another one or add it again.'
      : 'No engine yet. Add one below.';
    if (!st.engines.length) document.getElementById('duplex-setup').open = true;
    document.getElementById('duplex-remove-btn').style.display = own && own.file ? '' : 'none';
    _duplexNote(!rescan ? '' : st.files.join('\n') || 'All files are fine.', st.files.length > 0);
  } catch (e) {
    line.style.color = '#f5c451';
    line.textContent = 'Status unavailable (' + e.message + ')';
  }
}

function _duplexNote(text, bad) {
  var el = document.getElementById('duplex-note');
  el.style.color = bad ? '#f5c451' : '#6ee7a8';
  el.style.whiteSpace = 'pre-line';
  el.textContent = text;
}

async function duplexAdd() {
  var name = document.getElementById('duplex-name'), port = document.getElementById('duplex-port');
  var r = await fetch('/talk/engine', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                       body: JSON.stringify({name: name.value, port: port.value})});
  var j = await r.json();
  if (!j.ok) { _duplexNote(j.error, true); return; }
  name.value = port.value = '';
  S.duplexModel = j.model;
  await postSettings({duplex_model: j.model});
  await duplexRefresh(true);
  _duplexNote('Added ' + j.model + '.');
}

async function duplexRemove() {
  if (!confirm('Remove ' + S.duplexModel + '? Its file in model_configs/user is deleted, the program and the model stay on your disk.')) return;
  var r = await fetch('/models/profile/' + encodeURIComponent(S.duplexModel), {method: 'DELETE'});
  if (!r.ok) { _duplexNote('Not removed: ' + ((await r.json().catch(function() { return {}; })).error || 'HTTP ' + r.status), true); return; }
  S.duplexModel = '';
  await postSettings({duplex_model: ''});
  await duplexRefresh(true);
}

function duplexCopy(btn) {
  navigator.clipboard.writeText(document.getElementById('duplex-example').textContent).then(
    function() { btn.textContent = 'Copied'; setTimeout(function() { btn.textContent = 'Copy example'; }, 1500); },
    function() { _duplexNote('The browser did not allow copying. Select the text instead.', true); });
}

// -- the button and the keys ------------------------------------
function _talkHold(ev) {
  var t = S.talk;
  if (!t || !t.ready || t.handsFree || ev.button) return;
  t.heldSince = Date.now();
  t.holding = true;
  _talkInterrupt();
  _talkSend({type: 'input_audio_buffer.clear'});
  _talkShow('hear');
}

function _talkLetGo() {
  var t = S.talk;
  if (!t || !t.holding) return;
  t.holding = false;
  t.spoke = Date.now() - t.heldSince >= 300;  // shorter is a tap, and a tap ends the conversation
  if (!t.spoke) { _talkShow('listen'); return; }
  _talkSend({type: 'input_audio_buffer.commit'});
  _talkSend({type: 'response.create'});
  t.held = null;  // a new question, also when the engine never named the last one
  _talkUser('');
  _talkShow('think');
}

function talkClick() {
  if (!S.talk.ready) return;  // a second click out of impatience: the status says how to cancel
  var spoke = S.talk.spoke;
  S.talk.spoke = false;
  if (!spoke) talkStop();
}

if (typeof document !== 'undefined' && document.getElementById('mic-btn')) {
  document.getElementById('mic-btn').addEventListener('pointerdown', _talkHold);
  ['pointerup', 'pointercancel'].forEach(function(e) { window.addEventListener(e, _talkLetGo); });
  document.addEventListener('keydown', function(ev) {
    if (ev.key !== 'Escape' || !S.talk) return;
    if (!S.talk.ready) { talkStop('Cancelled.'); return; }
    if (!S.talk.cur && S.talk.state !== 'think') return;
    _talkInterrupt();
    _talkShow('listen');
  });
}
