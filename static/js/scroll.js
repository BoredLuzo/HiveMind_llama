// HiveMind UI module: Sticky chat follow & batched scroll helpers.
// ── Batched scroll: coalesce multiple scrollBtm() calls per frame ─────────
// STICKY-FIX (2026-08-10): double rAF — rAF callbacks run BEFORE the layout pass,
// freshly appended content (token flush, tool chips) was not yet in the
// scrollHeight when measuring → you did not stick to the bottom.
var _scrollRafId = null;
function _pinChatToBottom(c) {
  if (!c) return;
  c._progScrollGuard = true;
  c.scrollTop = c.scrollHeight;
  c._progScrollTarget = c.scrollTop;
  c._lastScrollTop = c.scrollTop;
}

function scrollBtm() {
  // Batch: instead of forcing layout per call, schedule a single rAF
  if (!_scrollRafId) {
    _scrollRafId = requestAnimationFrame(function() {
      _scrollRafId = null;
      const c = document.getElementById('chat');
      _pinChatToBottom(c);
      _updateJumpBtmBtn();
    });
  }
}

// STICKY-FOLLOW (2026-09-18): chat intent is tracked by a scroll listener —
// while the user sits at the bottom, every append pins the view (no matter
// how much ONE render grew); scrolling up pauses the follow, returning to
// the bottom resumes it. The old per-call delta guess (delta <= threshold)
// died permanently the first time a single render grew past the threshold.

var _chatFollow = true;

function _updateJumpBtmBtn() {
  var btn = document.getElementById('chat-jump-btm');
  if (!btn) return;
  var c = document.getElementById('chat');
  var show = !_chatFollow && !!c && (c.scrollHeight - (c.scrollTop + c.clientHeight) > 80);
  // Sit just above the chat's bottom edge: the bars and input below it grow.
  var col = show && c.parentElement;
  if (col && col.getBoundingClientRect && c.getBoundingClientRect) {
    var gap = col.getBoundingClientRect().bottom - c.getBoundingClientRect().bottom;
    if (gap >= 0) btn.style.bottom = Math.round(gap + 12) + 'px';
  }
  btn.classList.toggle('show', show);
}

function jumpChatToBottom() {
  var c = document.getElementById('chat');
  _chatFollow = true;
  _updateJumpBtmBtn();
  _pinChatToBottom(c);
}

function _chatEnsureFollowListener() {
  var c = document.getElementById('chat');
  if (!c || c._followWired) return;
  c._followWired = true;
  c._userUpTs = 0;
  c._userInteractTs = 0;
  c._lastScrollTop = c.scrollTop;
  c.addEventListener('pointerdown', function() { c._userInteractTs = Date.now(); }, { passive: true });
  c.addEventListener('touchstart', function() { c._userInteractTs = Date.now(); }, { passive: true });
  c.addEventListener('scroll', function() {
    var prevTop = (typeof c._lastScrollTop === 'number') ? c._lastScrollTop : c.scrollTop;
    var dist = c.scrollHeight - (c.scrollTop + c.clientHeight);
    c._lastScrollTop = c.scrollTop;
    if (c._progScrollGuard && c.scrollTop >= (c._progScrollTarget || 0) - 2) {
      c._progScrollGuard = false;
      return;
    }
    c._progScrollGuard = false;
    if (!_chatFollow) {
      if (dist <= 24 && (Date.now() - (c._userUpTs || 0)) > 180) _chatFollow = true;
    } else if (dist > 60) {
      var movedUp = c.scrollTop < prevTop - 2;
      var now = Date.now();
      var recentUser = (now - (c._userInteractTs || 0)) < 500 || (now - (c._userUpTs || 0)) < 500;
      if (movedUp || recentUser) {
        _chatFollow = false;
      } else {
        scrollBtmIfNearBottom();
      }
    }
    _updateJumpBtmBtn();
  }, { passive: true });
  c.addEventListener('wheel', function(e) {
    if (!e || e.deltaY >= 0) return;
    var _inner = e.target && e.target.closest ? e.target.closest('.think-body, #planner-think-content') : null;
    if (_inner && _inner.scrollTop > 0) return;
    _chatFollow = false;
    c._userUpTs = Date.now();
    _updateJumpBtmBtn();
  }, { passive: true });
  // SCROLL-LATCH (2026-12-12): scrolling up through the chat, an open
  // thinking block (or a long tool output) slid under the still pointer and
  // the next wheel turn scrolled that box instead of the chat. A box inside
  // the chat now gets the wheel only when the pointer was moved onto it; one
  // that the chat's own scrolling brought under the pointer leaves the wheel
  // to the chat. Moving the pointer deliberately (>= 18 px since the last
  // wheel turn) hands the wheel to the box under it immediately.
  c._ptrTravel = 0;
  c._ptrOn = null;
  c._chatWheelTs = 0;
  c.addEventListener('pointermove', function(e) {
    var d = Math.abs(e.movementX || 0) + Math.abs(e.movementY || 0);
    if (!d) return;  // the content moved, not the pointer
    c._ptrTravel += d;
    if (c._ptrTravel >= _POINTER_MOVE_PX) {
      var movedTo = c._ptrOn !== e.target;
      c._ptrOn = e.target;
      // A deliberate move is a handoff: release the chat's wheel latch so the
      // box under the pointer gets the very next turn without waiting 400 ms.
      if (movedTo) {
        c._wheelRedirTs = 0;
        c._chatWheelTs = 0;
      }
    }
  }, { passive: true });
  c.addEventListener('wheel', function(e) {
    if (!e || e.ctrlKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) return;
    var now = Date.now();
    var inner = _innerScrollBox(e.target, c);
    c._ptrTravel = 0;
    // once a gesture is redirected, all of it is: under the still pointer
    // text and boxes take turns, and mixing native and redirected scrolling
    // made the chat jump back to an old target
    var midGesture = now - (c._wheelRedirTs || 0) < 400;
    if (!inner) {
      if (!midGesture) { c._chatWheelTs = now; return; }
    } else {
      var inChatScroll = midGesture || (now - (c._chatWheelTs || 0) < 400);
      var atEdge = (e.deltaY < 0 && inner.scrollTop <= 0)
        || (e.deltaY > 0 && inner.scrollTop + inner.clientHeight >= inner.scrollHeight - 1);
      if (!inChatScroll && !atEdge && c._ptrOn && inner.contains(c._ptrOn)) return;
    }
    e.preventDefault();
    e.stopPropagation();  // the box under the pointer must not see it (its own follow would stop)
    var step = e.deltaMode === 1 ? 16 : (e.deltaMode === 2 ? c.clientHeight : 1);
    var from = midGesture ? c._wheelRedirTo : c.scrollTop;
    var to = Math.max(0, Math.min(c.scrollHeight - c.clientHeight, from + e.deltaY * step));
    c._wheelRedirTs = now;
    c._wheelRedirTo = to;
    if (e.deltaY < 0) { _chatFollow = false; c._userUpTs = now; _updateJumpBtmBtn(); }
    c.scrollTo({ top: to, behavior: 'smooth' });
  }, { passive: false, capture: true });
  if (typeof ResizeObserver === 'function') {
    try {
      var _ro = new ResizeObserver(function() {
        if (_chatFollow) _pinChatToBottom(c);
        else _updateJumpBtmBtn();
      });
      _ro.observe(c);
    } catch (e) {}
  }
}

var _POINTER_MOVE_PX = 18;

// the nearest box between el and the chat that scrolls up and down itself
function _innerScrollBox(el, chat) {
  for (; el && el !== chat && el.nodeType === 1; el = el.parentElement) {
    if (el.scrollHeight > el.clientHeight + 1) {
      var oy = getComputedStyle(el).overflowY;
      if (oy === 'auto' || oy === 'scroll') return el;
    }
  }
  return null;
}

// The latch must work in a chat that was only loaded, not streamed.
if (typeof document !== 'undefined' && document.addEventListener) {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', _chatEnsureFollowListener);
  } else {
    _chatEnsureFollowListener();
  }
}

function scrollBtmIfNearBottom(thresholdPx) {
  // thresholdPx kept for the 50+ call sites; intent now lives in _chatFollow.
  _chatEnsureFollowListener();
  if (!_chatFollow) return;
  if (!window._scrollNearRaf) {
    window._scrollNearRaf = requestAnimationFrame(function() {
      window._scrollNearRaf = null;
      if (!_chatFollow) return;
      const c = document.getElementById('chat');
      if (!c) return;
      _pinChatToBottom(c);
      _updateJumpBtmBtn();
    });
  }
}

function _elEnsureFollowListener(el) {
  if (!el || el._followWired) return;
  el._followWired = true;
  el._followBottom = true;
  el._userUpTs = 0;
  if (typeof el.addEventListener !== 'function') return;
  el.addEventListener('scroll', function() {
    var dist = el.scrollHeight - (el.scrollTop + el.clientHeight);
    if (el._progScrollGuard && el.scrollTop >= (el._progScrollTarget || 0) - 2) {
      el._progScrollGuard = false;
      return;
    }
    el._progScrollGuard = false;
    if (el._followBottom === false) {
      if (dist <= 12 && (Date.now() - (el._userUpTs || 0)) > 180) el._followBottom = true;
    } else if (dist > 24) {
      el._followBottom = false;
    }
  }, { passive: true });
  el.addEventListener('wheel', function(e) {
    if (e && e.deltaY < 0) {
      el._followBottom = false;
      el._userUpTs = Date.now();
    }
  }, { passive: true });
  el.addEventListener('pointerdown', function() {
    el._userUpTs = Date.now();
  }, { passive: true });
  el.addEventListener('touchstart', function() {
    el._userUpTs = Date.now();
  }, { passive: true });
}

function _scrollElToBottomSoon(el) {
  if (!el) return;
  _elEnsureFollowListener(el);
  if (el._followBottom === false || el._scrollRaf) return;
  el._scrollRaf = requestAnimationFrame(function() {
    el._scrollRaf = null;
    if (_chatFollow && el._followBottom !== false && el.isConnected) {
      el._progScrollGuard = true;
      el.scrollTop = el.scrollHeight;
      el._progScrollTarget = el.scrollTop;
    }
  });
}
// END_SCROLL_HELPERS
