// app.js — HiveMind Web UI bootstrap (all subsystems live in static/js/*.js)

// -- Init -------------------------------------------------------
// FIX: init is now sequential and more robust.
// loadModels must complete before renderAgentCards.
// BOOT-HARDENING (2026-09-15): every step wrapped individually — one failed
// fetch (backend momentarily down) used to abort the WHOLE boot chain
// silently, leaving a broken UI with no explanation.
async function init() {
  const cardsEl = document.getElementById('agent-cards');
  if (cardsEl) cardsEl.innerHTML = '<div class="loading-msg">&#9679; Loading models...</div>';

  async function _step(name, fn) {
    try { await fn(); }
    catch (e) {
      console.error('[boot] ' + name + ' failed:', e);
      window._showErrorToast && window._showErrorToast('Boot step "' + name + '" failed: ' + (e && e.message || e));
    }
  }

  _step('loadChatHistory', loadChatHistory);  // non-blocking: populate Saved Chats immediately alongside model/settings boot
  await Promise.all([
    _step('loadModels', loadModels),
    _step('clear_session', () => fetch('/memory/clear_session', {method:'POST'}).then(r => { if (!r.ok) throw new Error('HTTP ' + r.status); })),  // page reload = new chat
    _step('loadAgentMap', loadAgentMap)
  ]);
  await _step('loadSettings', loadSettings);    // renderAgentCards now uses S.currentAssignments
  if (S.duoWebsearch || S.pipelineWebsearch || S.automapPipelineWebsearch) checkWebsearchStatus();
  await Promise.all([
    _step('loadPresets', loadPresets),
    _step('loadMemory', loadMemory),
    _step('loadVisionConfig', loadVisionConfig),
    _step('loadSpecialAgentsConfig', () => loadSpecialAgentsConfig(S._lastSettings))
  ]);
  _step('loadSoulStatus', loadSoulStatus);
  _step('buildAgentForceButtons', buildAgentForceButtons);
  try {
    document.getElementById('h-dot').className = 'on';
  } catch (e) { /* cosmetic */ }
  if (S._lastSettings && S._lastSettings.ui_quickstart_done === false && typeof openQuickStartModal === 'function') {
    openQuickStartModal(true);
  }
}


function _wireAppEvents() {
  // -- Input Events -----------------------------------------------
  document.getElementById('input').addEventListener('keydown', function(e) {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendMsg(); }
  });
  document.getElementById('input').addEventListener('input', function() {
    this.style.height = 'auto';
    this.style.height = Math.min(this.scrollHeight, 140) + 'px';
    _updateSendState();
  });
  _updateSendState();
  function _attachImageFile(file, label, failPrefix) {
    if (!file) return;
    const r = new FileReader();
    r.onload = function(ev) {
      // PASTE-DOWNSCALE (2026-10-03): shared 1568px path for paste + drag&drop.
      _downscaleImage(ev.target.result, function(_url, _meta) {
        if (!_url) { showStatus('\u26A0 ' + failPrefix + ' could not be converted to JPEG \u2014 image dropped.'); return; }
        _imgConvertNotice(_meta, label);
        S.pendingImgs.push({b64: _url.split(',')[1], preview: _url});
        renderImgPreview();
      });
    };
    r.readAsDataURL(file);
  }
  document.getElementById('input').addEventListener('paste', function(e) {
    Array.from(e.clipboardData.items).forEach(function(item) {
      if (!item.type.startsWith('image/')) return;
      _attachImageFile(item.getAsFile(), '', 'Pasted GIF/WebP');
    });
  });
  const chatCol = document.querySelector('.chat-col');
  chatCol.addEventListener('dragover', function(e) { e.preventDefault(); });
  chatCol.addEventListener('drop', function(e) {
    e.preventDefault();
    Array.from(e.dataTransfer.files).forEach(function(file) {
      if (!file.type.startsWith('image/')) return;
      _attachImageFile(file, file.name, file.name + ': this GIF/WebP');
    });
  });

  // -- Tabs -------------------------------------------------------
  document.querySelectorAll('.tab').forEach(function(btn) {
    btn.addEventListener('click', function() {
      document.querySelectorAll('.tab').forEach(function(b) { b.classList.remove('on'); });
      document.querySelectorAll('.panel').forEach(function(p) { p.classList.remove('on'); });
      btn.classList.add('on');
      document.getElementById('p-' + btn.dataset.p).classList.add('on');
      if (btn.dataset.p === 'models') { _vramOpen = true; refreshVram(); refreshModelsAutomap(); loadModels(); refreshAvailableModels(); }
      if (btn.dataset.p === 'agents') { loadModels(); }
      if (btn.dataset.p === 'memory') loadMemory();
      if (btn.dataset.p === 'presets') loadPresets();
      if (btn.dataset.p === 'configs') initConfigsPanel();
      if (btn.dataset.p === 'soul')   loadSoulStatus();
      if (btn.dataset.p === 'chats')  loadChatHistory();
      if (btn.dataset.p === 'automations') loadAutomations();
    });
  });

  // tab/window closes → the run stops. The browser cannot tell a reload from
  // that, so the server waits some seconds for this tab to come back.
  window.addEventListener('beforeunload', function() {
    if (_isPhoneRun()) return;  // only watched here, the phone steers it
    var left = S.currentRunId && S.streaming
      ? {run: S.currentRunId, chat: S.currentChatId || '', questions: document.querySelectorAll('#chat .msg-user').length}
      : S._leftRun;  // reloaded again before its chat was back
    if (left) _rememberLeftRun(left);
    // a pause waits for its user, and a requested stop comes by itself
    if (S._pauseBtnState === 'paused_manual' || S._pauseBtnState === 'paused_by_throttle'
        || S._stopBtnState === 'graceful_pending') return;
    if (left) {
      navigator.sendBeacon('/abort?left_run=' + left.run);
    } else if (S.currentChatId && S.streaming) {
      navigator.sendBeacon('/abort?chat_id=' + S.currentChatId + '&silent=true');
    }
  });

  // tab/window closes → persist chat (possibly partial) if auto-save is active
  window.addEventListener('pagehide', function() {
    if (!S.chatAutosave || _isPhoneRun()) return;
    _autosaveChatMessage();
    if (!S.currentChatMessages || !S.currentChatMessages.length) return;
    const firstUser = S.currentChatMessages.find(function(m){return m.role==='user';});
    const title = (S.currentChatTitle && S.currentChatTitle.trim())
      || (firstUser ? firstUser.content.slice(0, 48) : 'Chat ' + new Date().toLocaleTimeString());
    const payload = _fitBeacon({
      chat_id: S.currentChatId || undefined,
      messages: S.currentChatMessages,
      // an old tab must not overwrite what the phone or another tab added since
      base_rev: S.currentChatId ? (S.currentRev || 0) : undefined,
      workspace: S.currentChatWorkspace || S.workspace || '',
      title: S.currentChatId ? undefined : title   // don't overwrite existing titles
    });
    if (!payload) return;
    try {
      navigator.sendBeacon('/chats/persist', new Blob([JSON.stringify(payload)], {type: 'application/json'}));
    } catch(e) {}
  });

  // Reattach shortly after page load (script sits at end of body, #chat exists).
  // After a reload in the middle of a run its chat opens again, which docks on.
  S._leftRun = _takeLeftRun();
  setTimeout(function() {
    if (S._leftRun && S._leftRun.chat && !S.currentChatId && !S.streaming) loadChat(S._leftRun.chat);
    else _journalInitAttach();
  }, 1500);
  // LIVE MIRROR (2026-10-06, owner): a run started on the PHONE (or another
  // tab) while this UI sits idle now appears here too - poll the journal
  // every 10 s and attach to any new active run.
  setInterval(function() { if (!document.hidden) _journalInitAttach(); }, 10000);
}

// -- Start ------------------------------------------------------
if (typeof document !== 'undefined') {
  _wireAppEvents();
  init();
  _initAdvancedSettingsDrawer();
  _initModelProfilesModal();
  if (typeof _initQuickStartModal === 'function') _initQuickStartModal();
}
