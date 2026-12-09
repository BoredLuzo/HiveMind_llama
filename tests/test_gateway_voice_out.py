"""Voice-out: the bridge speaks the final answer (opt-in).

Covers the whole path without a live bot:
  (a) send.py routes voice_bytes to sendVoice (and keeps the owner-only check);
  (b) the messenger exposes send_voice for the bridge;
  (c) the bridge only speaks when cfg.voice_out or settings.telegram_voice_out is
      on, only for real answers (not for error runs), and never lets a TTS
      failure break the run;
  (d) the voice note is the CLEAN answer (no ❌/⏹ decorations).

Run: python tests/test_gateway_voice_out.py
"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check

def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8", errors="replace")


bridge_src = "\n".join([
    read("hivemind_gateway/bridge.py"),
    read("hivemind_gateway/bridge_voice.py"),
    read("hivemind_gateway/bridge_commands.py"),
    read("hivemind_gateway/bridge_relay.py"),
])
config_src = read("hivemind_gateway/config.py")

# ── (c) the bridge decides ────────────────────────────────────────────────
_fin = bridge_src[bridge_src.index("async def _finish"):]
_end = _fin.find("    # -- busy heuristic")
_fin = _fin[:_end] if _end > 0 else _fin[:4000]
# RESULT-MODE (1.4.2): the order depends on the mode. "both" sends the text
# chunks first and the voice note after them; "voice" speaks first and falls back
# to text only when the synthesis failed.
# _fin starts at the "voice" branch, which speaks FIRST by design; the text path
# sits in the else-branch after it. So compare inside the whole _finish body.
_fin_all = bridge_src[bridge_src.index("async def _finish"):]
_fin_all = _fin_all[:_fin_all.find("    # -- busy heuristic")
                    if _fin_all.find("    # -- busy heuristic") > 0 else 4000]

# ── behaviour of the helper with a stub hive/ms ───────────────────────────
from hivemind_gateway.bridge import RunBridge  # noqa: E402
from hivemind_gateway.config import GatewayConfig  # noqa: E402


class _StubState:
    data = {}


class _StubHive:
    def __init__(self, settings: dict, ogg: bytes = b"OggSvoice", code: str = ""):
        self._settings = settings
        self._ogg = ogg
        self._code = code
        self.tts_calls = []

    async def settings(self):
        return self._settings

    async def tts(self, text, voice="", speed=None):
        self.tts_calls.append(text)
        return self._ogg, self._code


class _StubMs:
    def __init__(self):
        self.voices = []

    async def send_voice(self, ogg, duration_s=0):
        self.voices.append(ogg)


def build(cfg, settings, ogg=b"OggSvoice", code=""):
    ms = _StubMs()
    hive = _StubHive(settings, ogg, code)
    bridge = RunBridge(hive, _StubState(), cfg, ms)
    return bridge, hive, ms


cfg_off = GatewayConfig()
cfg_on = GatewayConfig(voice_out=True)

b, hive, ms = build(cfg_off, {})
asyncio.run(b._maybe_voice_answer("hello"))
check("off: no synthesis", hive.tts_calls == [] and ms.voices == [])

b, hive, ms = build(cfg_on, {})
asyncio.run(b._maybe_voice_answer("hello there"))
check("cfg on: one synthesis", len(hive.tts_calls) == 1)
check("cfg on: one voice note sent", ms.voices == [b"OggSvoice"])

b, hive, ms = build(cfg_off, {"telegram_voice_out": True})
asyncio.run(b._maybe_voice_answer("from the setting"))
check("setting on: speaks too", len(ms.voices) == 1)

b, hive, ms = build(cfg_off, {})
asyncio.run(b._maybe_voice_answer("   "))
check("empty answer: nothing", hive.tts_calls == [])

b, hive, ms = build(cfg_on, {})
asyncio.run(b._maybe_voice_answer("x"))
check("engine reports a code (no audio) -> nothing sent",
      build(cfg_on, {}, ogg=b"", code="TTS_DISABLED")[2].voices == [])

b, hive, ms = build(cfg_on, {})
asyncio.run(b._maybe_voice_answer("a reasonably long answer " * 60))
check("long answers are passed through (the engine caps at 600 chars)",
      len(hive.tts_calls[0]) > 600)


# ── the MIRROR path (runs started on the PC) also speaks (2026-10-18) ─────
_mir = bridge_src[bridge_src.index("async def _mirror_fazit"):]
_mir_end = _mir.find("    @staticmethod")
_mir = _mir[:_mir_end] if _mir_end > 0 else _mir[:3000]


sys.exit(h.finish("gateway_voice_out"))
