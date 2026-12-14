// HiveMind UI module: Quick-Start onboarding & basic setup modal.

var _qsStep = 1;
var _QS_MAX_STEP = 5;
var _qsFirstRun = false;
var _qsInitial = {};

var _QS_MODE_DESCS = {
  auto: 'Auto (Recommended): routes simple prompts to Direct Chat and coding or workspace tasks to Code Duo.',
  simple: 'Direct Chat: fast single-model conversation with optional read, research, Python, and MCP tools.',
  code_duo: 'Code Duo (Agentic): autonomous Coder agent (with optional Planner and Critic) that edits files, runs tests, and verifies changes.',
  pipeline: 'Pipeline: multi-stage Analyst \u2192 Refiner \u2192 Critic \u2192 Synthesizer workflow for deep reasoning.'
};

function _qsEl(id) {
  return document.getElementById(id);
}

function _qsPopulateModelSelect(sel, models, currentVal, allowAuto) {
  if (!sel) return;
  sel.innerHTML = '';
  if (allowAuto) {
    var autoOpt = document.createElement('option');
    autoOpt.value = '';
    autoOpt.textContent = '(Auto / keep current)';
    sel.appendChild(autoOpt);
  }
  var list = Array.isArray(models) ? models : [];
  var seen = {};
  for (var i = 0; i < list.length; i++) {
    var m = list[i];
    var name = (typeof m === 'string') ? m : (m && (m.name || m.id || m.model) || '');
    if (!name || seen[name]) continue;
    seen[name] = 1;
    var opt = document.createElement('option');
    opt.value = name;
    opt.textContent = name;
    sel.appendChild(opt);
  }
  if (currentVal && !seen[currentVal]) {
    var curOpt = document.createElement('option');
    curOpt.value = currentVal;
    curOpt.textContent = currentVal + ' (configured)';
    sel.appendChild(curOpt);
  }
  sel.value = currentVal || '';
}

function _qsUpdateModeDesc() {
  var sel = _qsEl('qs-mode');
  var note = _qsEl('qs-mode-desc');
  if (!sel || !note) return;
  note.textContent = _QS_MODE_DESCS[sel.value] || _QS_MODE_DESCS.auto;
}

function _qsRenderEnvSummary() {
  var el = _qsEl('qs-env-summary');
  if (!el) return;
  var s = S._lastSettings || {};
  var nModels = Array.isArray(S.models) ? S.models.length : 0;
  var vram = parseFloat(s.vram_budget_gb || 0);
  var vramTxt = vram > 0 ? vram.toFixed(1) + ' GB' : 'auto';
  el.textContent = '';
  var items = [
    ['Models', String(nModels) + ' detected'],
    ['VRAM Budget', vramTxt]
  ];
  for (var i = 0; i < items.length; i++) {
    var pill = document.createElement('span');
    pill.className = 'qs-env-pill';
    var lbl = document.createElement('b');
    lbl.textContent = items[i][0] + ': ';
    pill.appendChild(lbl);
    pill.appendChild(document.createTextNode(items[i][1]));
    el.appendChild(pill);
  }
}

function qsSetStep(stepNum) {
  var n = Math.max(1, Math.min(_QS_MAX_STEP, parseInt(stepNum, 10) || 1));
  _qsStep = n;
  var panes = document.querySelectorAll('#quickstart-modal .qs-step-pane');
  for (var i = 0; i < panes.length; i++) {
    var pStep = parseInt(panes[i].getAttribute('data-qs-step'), 10);
    panes[i].style.display = (pStep === n) ? 'block' : 'none';
  }
  var tabs = document.querySelectorAll('#quickstart-modal .qs-step-tab');
  for (var j = 0; j < tabs.length; j++) {
    var tStep = parseInt(tabs[j].getAttribute('data-qs-step'), 10);
    tabs[j].classList.toggle('active', tStep === n);
    tabs[j].classList.toggle('done', tStep < n);
  }
  var backBtn = _qsEl('qs-back-btn');
  var nextBtn = _qsEl('qs-next-btn');
  if (backBtn) backBtn.style.visibility = (n > 1) ? 'visible' : 'hidden';
  if (nextBtn) nextBtn.textContent = (n >= _QS_MAX_STEP) ? 'Save & Start' : 'Next \u2192';
}

function qsStepBack() {
  if (_qsStep > 1) qsSetStep(_qsStep - 1);
}

function qsStepNext() {
  if (_qsStep < _QS_MAX_STEP) {
    qsSetStep(_qsStep + 1);
    return;
  }
  saveQuickStartSettings();
}

// Says before the first run whether the picked models can start on this PC.
function _qsCheckModels() {
  var names = ['qs-direct-model', 'qs-coder-model'].map(function(id) {
    return (_qsEl(id) && _qsEl(id).value) || '';
  });
  if (!(S.models || []).length) names = [];  // the box above says what to do
  if (typeof showModelProblems === 'function') showModelProblems(_qsEl('qs-model-problem'), names);
}

async function qsRescanModels() {
  var status = _qsEl('qs-status');
  try {
    var r = await (await fetch('/models/rescan', {method: 'POST'})).json();
    S.models = r.models || [];
  } catch (e) { S.models = S.models || []; }
  var found = S.models.length;
  if (status) status.textContent = found ? found + ' model(s) found.' : 'Still no models found.';
  if (!found) return;
  _qsEl('qs-no-models-hint').style.display = 'none';
  _qsPopulateModelSelect(_qsEl('qs-direct-model'), S.models, _qsInitial.direct_model, true);
  _qsPopulateModelSelect(_qsEl('qs-coder-model'), S.models, _qsInitial.coder_model, true);
  _qsRenderEnvSummary();
  _qsCheckModels();
}

function qsPickVram(gb) {
  var inp = _qsEl('qs-vram-gb');
  if (inp) inp.value = Number(gb).toFixed(1);
}

function qsPickBrowserMode(mode) {
  var isLow = (mode === 'low_vram');
  var rNorm = _qsEl('qs-browser-normal');
  var rLow = _qsEl('qs-browser-lowvram');
  if (rNorm) rNorm.checked = !isLow;
  if (rLow) rLow.checked = isLow;
  var cNorm = _qsEl('qs-browser-card-normal');
  var cLow = _qsEl('qs-browser-card-lowvram');
  if (cNorm) cNorm.classList.toggle('selected', !isLow);
  if (cLow) cLow.classList.toggle('selected', isLow);
}

function qsPickAfterRun(mode) {
  var keep = (mode === 'keep');
  var rEvict = _qsEl('qs-after-run-evict');
  var rKeep = _qsEl('qs-after-run-keep');
  if (rEvict) rEvict.checked = !keep;
  if (rKeep) rKeep.checked = keep;
  var cEvict = _qsEl('qs-after-run-card-evict');
  var cKeep = _qsEl('qs-after-run-card-keep');
  if (cEvict) cEvict.classList.toggle('selected', !keep);
  if (cKeep) cKeep.classList.toggle('selected', keep);
}

// git tools and checkpoints need a git name + email (typed here or saved in Configs)
function _qsUpdateGitHint() {
  var box = _qsEl('qs-git-checkpoints');
  var tools = _qsEl('qs-git-tools');
  var hint = _qsEl('qs-git-hint');
  if (!hint) return;
  var s = S._lastSettings || {};
  var uEl = _qsEl('qs-git-username');
  var eEl = _qsEl('qs-git-email');
  var u = uEl ? String(uEl.value || '').trim() : String(s.git_username || '').trim();
  var e = eEl ? String(eEl.value || '').trim() : String(s.git_email || '').trim();
  var hasIdentity = !!(u && e);
  var wantsGit = (box && box.checked) || (tools && tools.checked);
  hint.style.display = (wantsGit && !hasIdentity) ? 'block' : 'none';
}

function openQuickStartModal(isFirstRun) {
  var modal = _qsEl('quickstart-modal');
  if (!modal) return;
  _qsFirstRun = !!isFirstRun;
  var s = S._lastSettings || {};
  var curVram = parseFloat(s.vram_budget_gb || 8.0);
  if (!isFinite(curVram) || curVram <= 0) curVram = 8.0;
  var curDirect = (s.agents && s.agents.direct && s.agents.direct.model)
    || (S.currentAssignments && S.currentAssignments.direct && S.currentAssignments.direct.model) || '';
  var curCoder = s.duo_coder_model
    || (s.agents && s.agents.duo_coder && s.agents.duo_coder.model) || '';
  var curMode = s.mode || S.mode || 'auto';
  if (curMode === 'chat') curMode = 'simple';
  if (_qsFirstRun && curMode === 'simple') curMode = 'auto';  // the recommended start
  var curWs = (s.workspace || S.workspace || '').toString().trim();
  var curDirectWs = s.direct_workspace_mode || 'temp';
  var curCoderTier = s.duo_coder_tool_tier || 'core';
  // One select: "Off" stands for direct_tools_enabled = false.
  var curDirectToolsTier = (s.direct_tools_enabled === false) ? 'off' : (s.direct_tools_tier || 'readonly');
  var curGitTools = String(s.git_tools_enabled === undefined ? 'auto' : s.git_tools_enabled).toLowerCase();
  var gitToolsOff = ['false', '0', 'off', 'no', 'never'].indexOf(curGitTools) >= 0;
  // "auto" (the default) means on as soon as any git credential is saved.
  var gitHasCreds = ['git_repo_url', 'git_username', 'git_email'].some(function(k) {
    return String(s[k] || '').trim();
  }) || !!s.git_token_saved;
  var curLowVram = (s.ui_low_vram_app_window === true);
  var curStt = (s.stt_enabled === true);
  var curTts = (s.tts_enabled === true);
  var curKeepAwake = (s.keep_awake_during_run !== false);
  var curAutosave = (s.chat_autosave_enabled !== false);
  var curAfterRun = (String(s.duo_coder_after_run || 'evict').toLowerCase() === 'keep') ? 'keep' : 'evict';
  var curGitCp = (s.duo_git_checkpoints === true);
  var curNotify = (s.desktop_notifications !== false);
  var curThinkBlocks = ['auto', 'open', 'closed'].indexOf(s.ui_thinking_blocks) >= 0 ? s.ui_thinking_blocks : 'auto';

  _qsInitial = {
    git_tools_off: gitToolsOff,
    direct_tools_tier: curDirectToolsTier,
    vram_budget_gb: curVram,
    direct_model: curDirect,
    coder_model: curCoder,
    workspace: curWs,
    git_username: String(s.git_username || '').trim(),
    git_email: String(s.git_email || '').trim()
  };

  var vramEl = _qsEl('qs-vram-gb');
  if (vramEl) vramEl.value = curVram.toFixed(1);
  _qsPopulateModelSelect(_qsEl('qs-direct-model'), S.models, curDirect, true);
  _qsPopulateModelSelect(_qsEl('qs-coder-model'), S.models, curCoder, true);

  var noModelsHint = _qsEl('qs-no-models-hint');
  if (noModelsHint) {
    var hasModels = Array.isArray(S.models) && S.models.length > 0;
    noModelsHint.style.display = hasModels ? 'none' : 'block';
  }

  _qsCheckModels();
  var apprEl = _qsEl('qs-approval');
  if (apprEl) apprEl.checked = (s.duo_action_approval_enabled === true);

  qsPickBrowserMode(curLowVram ? 'low_vram' : 'normal');
  var sttEl = _qsEl('qs-stt-enabled');
  if (sttEl) sttEl.checked = curStt;
  var ttsEl = _qsEl('qs-tts-enabled');
  if (ttsEl) ttsEl.checked = curTts;
  var awakeEl = _qsEl('qs-keep-awake');
  if (awakeEl) awakeEl.checked = curKeepAwake;
  var autosaveEl = _qsEl('qs-chat-autosave');
  if (autosaveEl) autosaveEl.checked = curAutosave;
  var notifyEl = _qsEl('qs-desktop-notify');
  if (notifyEl) notifyEl.checked = curNotify;
  qsPickAfterRun(curAfterRun);
  var gitCpEl = _qsEl('qs-git-checkpoints');
  if (gitCpEl) gitCpEl.checked = curGitCp;
  var gitToolsEl = _qsEl('qs-git-tools');
  if (gitToolsEl) gitToolsEl.checked = !gitToolsOff && (gitHasCreds || curGitTools === 'true');
  var gitUserEl = _qsEl('qs-git-username');
  if (gitUserEl) gitUserEl.value = String(s.git_username || '').trim();
  var gitEmailEl = _qsEl('qs-git-email');
  if (gitEmailEl) gitEmailEl.value = String(s.git_email || '').trim();
  var gitPolEl = _qsEl('qs-git-push-policy');
  if (gitPolEl) gitPolEl.value = s.git_model_push_policy || 'ask';
  var gitTokEl = _qsEl('qs-git-token');
  if (gitTokEl) {
    gitTokEl.value = '';
    gitTokEl.placeholder = s.git_token_saved
      ? '•••••••• (saved - paste to replace)'
      : 'Optional - only to push/create on GitHub';
  }
  _qsUpdateGitHint();
  var thinkBlocksEl = _qsEl('qs-thinking-blocks');
  if (thinkBlocksEl) thinkBlocksEl.value = curThinkBlocks;

  var modeEl = _qsEl('qs-mode');
  if (modeEl) modeEl.value = curMode;
  _qsUpdateModeDesc();

  var wsEl = _qsEl('qs-workspace');
  if (wsEl) wsEl.value = curWs;

  var dwsEl = _qsEl('qs-direct-ws-mode');
  if (dwsEl) dwsEl.value = curDirectWs;

  var ctierEl = _qsEl('qs-coder-tier');
  if (ctierEl) ctierEl.value = curCoderTier;

  var dtTierEl = _qsEl('qs-direct-tools-tier');
  if (dtTierEl) dtTierEl.value = curDirectToolsTier;

  var statusEl = _qsEl('qs-status');
  if (statusEl) {
    statusEl.textContent = '';
    statusEl.style.color = '';
  }

  _qsRenderEnvSummary();
  qsSetStep(1);
  modal.style.display = 'flex';
}

function closeQuickStartModal(markDone) {
  var modal = _qsEl('quickstart-modal');
  if (modal) modal.style.display = 'none';
  if (markDone || _qsFirstRun) {
    _qsFirstRun = false;
    if (S._lastSettings) S._lastSettings.ui_quickstart_done = true;
    if (typeof postSettings === 'function') {
      postSettings({ui_quickstart_done: true});
    }
  }
}

async function saveQuickStartSettings() {
  var statusEl = _qsEl('qs-status');
  var nextBtn = _qsEl('qs-next-btn');
  if (statusEl) {
    statusEl.style.color = 'var(--tx2, #7a8fa8)';
    statusEl.textContent = 'Saving...';
  }
  if (nextBtn) nextBtn.disabled = true;

  try {
    var modeVal = (_qsEl('qs-mode') && _qsEl('qs-mode').value) || 'auto';
    if (modeVal === 'chat') modeVal = 'simple';
    var wsVal = ((_qsEl('qs-workspace') && _qsEl('qs-workspace').value) || '').trim();
    var directWsVal = (_qsEl('qs-direct-ws-mode') && _qsEl('qs-direct-ws-mode').value) || 'temp';
    var coderTierVal = (_qsEl('qs-coder-tier') && _qsEl('qs-coder-tier').value) || 'core';
    var directToolsTier = (_qsEl('qs-direct-tools-tier') && _qsEl('qs-direct-tools-tier').value) || 'readonly';
    var gitToolsOn = !!(_qsEl('qs-git-tools') && _qsEl('qs-git-tools').checked);
    var lowVramApp = !!(_qsEl('qs-browser-lowvram') && _qsEl('qs-browser-lowvram').checked);
    var sttOn = !!(_qsEl('qs-stt-enabled') && _qsEl('qs-stt-enabled').checked);
    var ttsOn = !!(_qsEl('qs-tts-enabled') && _qsEl('qs-tts-enabled').checked);
    var keepAwake = !!(_qsEl('qs-keep-awake') && _qsEl('qs-keep-awake').checked);
    var chatAutosave = !!(_qsEl('qs-chat-autosave') && _qsEl('qs-chat-autosave').checked);
    var thinkBlocks = (_qsEl('qs-thinking-blocks') && _qsEl('qs-thinking-blocks').value) || 'auto';
    var afterRun = (_qsEl('qs-after-run-keep') && _qsEl('qs-after-run-keep').checked) ? 'keep' : 'evict';
    var directModel = (_qsEl('qs-direct-model') && _qsEl('qs-direct-model').value) || '';
    var coderModel = (_qsEl('qs-coder-model') && _qsEl('qs-coder-model').value) || '';
    var vramRaw = parseFloat((_qsEl('qs-vram-gb') && _qsEl('qs-vram-gb').value) || '');

    var gitUserVal = ((_qsEl('qs-git-username') && _qsEl('qs-git-username').value) || '').trim();
    var gitEmailVal = ((_qsEl('qs-git-email') && _qsEl('qs-git-email').value) || '').trim();
    var gitPushPol = (_qsEl('qs-git-push-policy') && _qsEl('qs-git-push-policy').value) || 'ask';
    var gitTokVal = ((_qsEl('qs-git-token') && _qsEl('qs-git-token').value) || '').trim();

    var patch = {
      mode: modeVal,
      direct_workspace_mode: directWsVal,
      duo_coder_tool_tier: coderTierVal,
      duo_action_approval_enabled: !!(_qsEl('qs-approval') && _qsEl('qs-approval').checked),
      direct_tools_enabled: directToolsTier !== 'off',
      ui_low_vram_app_window: lowVramApp,
      stt_enabled: sttOn,
      tts_enabled: ttsOn,
      keep_awake_during_run: keepAwake,
      chat_autosave_enabled: chatAutosave,
      ui_thinking_blocks: thinkBlocks,
      duo_coder_after_run: afterRun,
      duo_git_checkpoints: !!(_qsEl('qs-git-checkpoints') && _qsEl('qs-git-checkpoints').checked),
      git_model_push_policy: gitPushPol,
      desktop_notifications: !!(_qsEl('qs-desktop-notify') && _qsEl('qs-desktop-notify').checked),
      ui_quickstart_done: true
    };
    if (gitUserVal || gitUserVal !== (_qsInitial.git_username || '')) {
      patch.git_username = gitUserVal;
    }
    if (gitEmailVal || gitEmailVal !== (_qsInitial.git_email || '')) {
      patch.git_email = gitEmailVal;
    }
    if (gitTokVal) {
      patch.git_token = gitTokVal;
    }
    // "Off" keeps the last tier, so switching tools on again restores it.
    if (directToolsTier !== 'off') {
      patch.direct_tools_tier = directToolsTier;
    }
    // "auto" turns git on once a credential exists, so only an explicit
    // choice is saved: on after "off", or off where auto would switch it on.
    var gitCredsAfter = !!(gitUserVal || gitEmailVal || gitTokVal || (S._lastSettings || {}).git_token_saved
      || String((S._lastSettings || {}).git_repo_url || '').trim());
    if (gitToolsOn && _qsInitial.git_tools_off) {
      patch.git_tools_enabled = 'true';
    } else if (!gitToolsOn && !_qsInitial.git_tools_off && gitCredsAfter) {
      patch.git_tools_enabled = 'false';
    }
    if (S.settingsRev !== undefined && S.settingsRev !== null) {
      patch.ui_rev = S.settingsRev;
    }

    var wsChanged = (wsVal !== (_qsInitial.workspace || ''));
    if (wsChanged) {
      patch.workspace = wsVal;
    }

    var agentsPatch = {};
    if (directModel && directModel !== (_qsInitial.direct_model || '')) {
      agentsPatch.direct = {model: directModel};
    }
    if (coderModel && coderModel !== (_qsInitial.coder_model || '')) {
      patch.duo_coder_model = coderModel;
      patch.duo_pair = 'free';
      agentsPatch.duo_coder = {model: coderModel};
    }
    if (Object.keys(agentsPatch).length) {
      patch.agents = agentsPatch;
    }

    var vramChanged = (isFinite(vramRaw) && vramRaw >= 1.0 && vramRaw <= 256.0
      && Math.abs(vramRaw - (_qsInitial.vram_budget_gb || 0)) >= 0.05);
    if (vramChanged) {
      patch.vram_budget_gb = Math.round(vramRaw * 10) / 10;
    }

    var resp = await fetch('/settings', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(patch)
    });
    if (!resp.ok) {
      if (resp.status === 400 && wsChanged && wsVal) {
        qsSetStep(3);
        if (statusEl) {
          statusEl.style.color = '#e89b3c';
          statusEl.textContent = 'Workspace path does not exist on disk. Fix it or leave blank.';
        }
        return;
      }
      throw new Error('HTTP ' + resp.status);
    }
    try {
      var _qsPostData = await resp.json();
      if (_qsPostData && _qsPostData.settings_rev !== undefined && _qsPostData.settings_rev !== null) {
        var _qsRev = parseInt(_qsPostData.settings_rev, 10);
        if (!isNaN(_qsRev) && _qsRev >= 0) S.settingsRev = _qsRev;
      }
    } catch (_qje) {}

    if (vramChanged) {
      try {
        await fetch('/vram/budget', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({vram_budget_gb: patch.vram_budget_gb})
        });
      } catch (e) { /* settings patch already saved vram_budget_gb */ }
    }

    if (wsChanged && wsVal) {
      var verifyResp = await fetch('/settings');
      if (verifyResp.ok) {
        var stored = await verifyResp.json();
        var storedWs = (stored.workspace || '').toString().trim();
        if (!storedWs) {
          qsSetStep(3);
          if (statusEl) {
            statusEl.style.color = '#e89b3c';
            statusEl.textContent = 'Workspace path does not exist on disk. Fix it or leave blank.';
          }
          return;
        }
      }
    }

    _qsFirstRun = false;
    if (S._lastSettings) S._lastSettings.ui_quickstart_done = true;
    if (typeof loadSettings === 'function') {
      await loadSettings();
    }
    if (typeof refreshVoiceFlags === 'function') refreshVoiceFlags();
    if (typeof _voiceCardRefresh === 'function') _voiceCardRefresh();
    if (typeof _syncTtsCard === 'function') _syncTtsCard();
    closeQuickStartModal(false);
    if (typeof showInfo === 'function') {
      showInfo('\u2705 Quick Start settings applied.');
    }
  } catch (e) {
    if (statusEl) {
      statusEl.style.color = '#e05555';
      statusEl.textContent = 'Failed to save: ' + (e && e.message || e);
    }
  } finally {
    if (nextBtn) nextBtn.disabled = false;
  }
}

function _initQuickStartModal() {
  var modal = _qsEl('quickstart-modal');
  if (!modal || modal._qsWired) return;
  modal._qsWired = true;
  modal.addEventListener('click', function(e) {
    if (e.target === modal) closeQuickStartModal(true);
  });
  document.addEventListener('keydown', function(e) {
    if (e.key === 'Escape' && modal.style.display !== 'none') {
      closeQuickStartModal(true);
    }
  });
}
