/* Feature search core — pure helpers (2026-10-05).
 *
 * Extracted from the feature-search palette in app.js so the alias
 * expansion and dedupe rules are unit-testable without a browser
 * (tests/js/test_feature_search_core.mjs runs them under node; the pytest
 * wrapper tests/test_feature_search_core.py skips when node is absent).
 *
 * Exposed as (window||globalThis).FSCore = { expandTerms, dedupe }.
 */
(function(root) {
  'use strict';

  // Abbreviations people type are not substrings of the label text:
  // "ctx" never matches "Context". Expanding the query with aliases fixes
  // that without renaming the UI.
  var ALIASES = {
    ctx: 'context',
    kontext: 'context',
    temp: 'temperature',
    token: 'tok',
    tokens: 'tok',
    bild: 'image',
    foto: 'image',
    vram: 'vram',
    bot: 'telegram',
    // Voice: the panel is called "Voice", the controls say "Read aloud" -
    // nobody types that, everybody types the acronym.
    // lists of single terms: the matcher is a substring test per term, a whole
    // phrase in one string would never hit a label
    tts: ['voice', 'read aloud', 'speak'],
    stt: ['voice', 'transcribe', 'dictation'],
    sprache: ['voice'],
    stimme: ['voice'],
    routing: ['decider', 'judge', 'plan step', 'route'],
    auto: ['mode', 'routing'],
    modus: ['mode'],
    // 2026-11-01: the German words people actually type, plus the acronyms
    // that never appear in a label ("mlock" is "Lock in RAM", "lsp" is
    // "Language servers", "keep alive" is "VRAM TTL").
    kompression: 'compression',
    komprimieren: 'compression',
    zusammenfassen: 'compression',
    zeit: 'timeout',
    zeitlimit: 'timeout',
    speicher: ['ram', 'vram'],
    mlock: ['lock in ram', 'mmap'],
    'keep alive': ['ttl', 'vram ttl'],
    keepalive: ['ttl', 'vram ttl'],
    ttl: ['vram ttl', 'keep alive'],
    lsp: ['language server', 'language servers', 'pyright', 'rust-analyzer'],
    pyright: ['language server', 'lsp'],
    'language server': ['lsp'],
    gegencheck: ['critic', 'review'],
    pruefung: ['critic', 'review', 'test'],
    suche: ['websearch', 'search'],
    internet: ['websearch'],
    sandbox: ['sandbox tool spawns'],
    linter: ['auto-lint', 'lint'],
    lint: ['auto-lint', 'linting'],
    automations: ['cron', 'schedule', 'recurring', 'timer'],
    cron: ['automations', 'schedule', 'recurring'],
    zeitplan: ['automations', 'schedule'],
    woof: ['underdog', 'voice', 'tts'],
    underdog: ['woof', 'voice', 'tts'],
    parakeet: ['stt', 'voice', 'transcribe'],
    gliner: ['decider', 'routing'],
    mcp: ['mcp', 'tools'],
    moe: ['experts', 'cpu experts'],
    experten: ['moe', 'experts'],
    mmproj: ['vision', 'projector', 'image'],
    skills: ['skill', 'skills', 'import'],
    lernen: ['learn', 'insights', 'skills'],
    notizen: ['insights', 'notes', 'learn'],
    insights: ['insights', 'notes', 'learn'],
    verlauf: ['history', 'chats'],
    denkblock: ['thinking blocks'],
    geladen: ['keep loaded', 'pin direct', 'preload'],
    rewind: ['go back', 'rewind', 'restore'],
    zurueck: ['rewind', 'go back'],
    'zurück': ['rewind', 'go back'],
    duplex: ['duplex', 'voice', 'talk', 'realtime'],
    ordner: ['workspace', 'folder'],
    projektordner: ['workspace', 'folder'],
    rescan: ['rescan', 'gguf', 'models'],
    gguf: ['gguf', 'models', 'profiles', 'rescan'],
    profiles: ['model profiles', 'presets'],
    effort: ['thinking effort', 'reasoning'],
    chunking: ['chunk', 'subtask', 'plan'],
    stats: ['soul', 'tokens', 'statistics']
  };

  function expandTerms(q, aliases) {
    q = String(q || '').toLowerCase().trim();
    if (!q) return [];
    var terms = [q];
    var map = aliases || ALIASES;
    Object.keys(map).forEach(function(a) {
      if (q !== a && q.indexOf(a) < 0) return;
      var val = map[a];
      var list = Array.isArray(val) ? val : [val];
      list.forEach(function(t) {
        t = String(t || '').toLowerCase().trim();
        if (t && terms.indexOf(t) < 0) terms.push(t);
      });
    });
    return terms;
  }

  // Keep the FIRST occurrence per panel+label; later duplicates (the same
  // button rendered twice) drop out. Returns a new array, input untouched.
  function dedupe(idx) {
    var seen = {};
    var out = [];
    (idx || []).forEach(function(item) {
      var key = (item.panel || '') + '|' + String(item.label || '').toLowerCase();
      if (seen[key]) return;
      seen[key] = 1;
      out.push(item);
    });
    return out;
  }

  var api = { expandTerms: expandTerms, dedupe: dedupe, ALIASES: ALIASES };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.FSCore = api;
})(typeof window !== 'undefined' ? window : globalThis);
