# -*- coding: utf-8 -*-
"""Token-Schaetzung fuer Context-Guards (chars/CHARS_PER_TOKEN, Default 3.0).

2026-09-05 Kalibrierung 3.5 -> 3.0: Live-Messung (est vs. reale prompt_tokens)
ergab ~2.7-2.9 chars/tok; 3.0 haelt die Anzeige nahe am realen Wert und laesst
den UI/Guard-Schaetzer nicht mehr um ~20% unterzaehlen.
"""

CHARS_PER_TOKEN = 3.0  # zentrale Konstante (chars pro Token)

# Flat per-image charge (2026-10-03): image content parts counted as 0
# tokens, so every vision request undercounted the context and a small ctx
# budget could overflow into truncated or rejected prompts server-side.
# Real projector cost varies by model (llava-style ~576, dynamic-patch VL
# up to ~1300 at 1568px); 1024 sits deliberately on the high side - an
# overestimate makes the guards shrink context early, which is cheap,
# while an underestimate breaks runs.
IMAGE_TOKENS_ESTIMATE = 1024

def window_by_budget(messages: list[dict], budget_tokens: int) -> list[dict]:
    """Newest-last window under a token budget (2026-10-03).

    Replaces fixed message-count caps: walk the list newest-first and keep
    messages while the accumulated estimate stays inside the budget. The
    NEWEST message always survives (a giant single turn still reaches the
    prompt, truncated by the caller's char caps), older turns are dropped
    whole - never mid-sentence."""
    if not messages:
        return []
    # HARD FILTER (2026-10-03): this window is for seeded chat text only.
    # A boundary landing inside an assistant(tool_calls)+tool pair would
    # emit an orphaned half that servers reject - drop anything that is
    # not a plain user/assistant turn, whatever the caller passes in.
    messages = [m for m in messages
                if m.get("role") in ("user", "assistant")
                and not m.get("tool_calls")]
    if not messages:
        return []
    kept: list = []
    total = 0
    for m in reversed(messages):
        est = estimate_ctx_tokens([m])
        if kept and total + est > budget_tokens:
            break
        kept.insert(0, m)
        total += est
    return kept


def count_ctx_images(messages: list[dict]) -> int:
    """Count image_url content parts across a chat message list."""
    total = 0
    for m in messages:
        content = m.get("content", "")
        if isinstance(content, list):
            total += sum(
                1 for p in content
                if isinstance(p, dict) and str(p.get("type", "")) == "image_url"
            )
    return total


def estimate_ctx_tokens(messages: list[dict], image_tokens: int = IMAGE_TOKENS_ESTIMATE) -> float:

    total = 0.0
    img_cost = max(0, int(image_tokens))
    for m in messages:
        content = m.get("content", "")
        if isinstance(content, list):
            text = " ".join(
                p.get("text", "") if isinstance(p, dict) else str(p)
                for p in content
            )
            _images = sum(
                1 for p in content
                if isinstance(p, dict) and str(p.get("type", "")) == "image_url"
            )
            total += _images * img_cost
        else:
            text = str(content)
        total += len(text) / CHARS_PER_TOKEN
        for _tc in (m.get("tool_calls") or []):
            total += len(str(_tc.get("function", {}).get("arguments", ""))) / CHARS_PER_TOKEN
    return total


class ImageTokenCalibrator:
    """Tracks per-image token cost from observed ``usage_meta.prompt_tokens`` deltas.

    Starts at ``IMAGE_TOKENS_ESTIMATE`` (1024) and calibrates cleanly to the
    active vision model (e.g. ~280-576 soft tokens vs ~2000+ high-res VLMs) on
    the first round where new images enter the message list.
    """

    def __init__(self, initial: int = IMAGE_TOKENS_ESTIMATE) -> None:
        self.tokens_per_image: int = int(initial)
        self._calibrated: bool = False
        self._prev_imgs: int = 0
        self._prev_text_est: float = 0.0

    def observe(
        self,
        *,
        new_real_prompt: int,
        prev_real_prompt: int,
        prev_est_at_real: float,
        prev_msgs_len: int,
        messages: list[dict],
    ) -> int:
        """Update and return the calibrated per-image token estimate."""
        cur_imgs = count_ctx_images(messages)
        cur_text_est = estimate_ctx_tokens(messages, image_tokens=0)
        if prev_real_prompt > 0 and cur_imgs > self._prev_imgs and len(messages) > prev_msgs_len:
            text_scale = max(0.75, min(1.60, prev_real_prompt / max(1.0, float(prev_est_at_real))))
            delta_text = cur_text_est - self._prev_text_est
            obs_per_img = ((new_real_prompt - prev_real_prompt) - (delta_text * text_scale)) / (cur_imgs - self._prev_imgs)
            if obs_per_img >= 64.0:
                clamped = int(max(128, min(4096, round(obs_per_img))))
                self.tokens_per_image = (self.tokens_per_image + clamped) // 2 if self._calibrated else clamped
                self._calibrated = True
        self._prev_imgs = cur_imgs
        self._prev_text_est = cur_text_est
        return self.tokens_per_image
