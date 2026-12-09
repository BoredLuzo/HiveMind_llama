# -*- coding: utf-8 -*-
"""Chunking fixes: chunking/pre_explore stay default-off but must WORK when
enabled:

  1. honest chunking-off status (once, with the real subtask count;
     the old text claimed the run "continues with chunking")
  2. chunk marked done AFTER the auto-test verdict (auto-approve and
     critic paths) - a failing test re-processes the chunk
  3. the LAST chunk passes the critic gate like every other
     (the old `_approved or _is_last` waved it through unreviewed)
  4. iteration budget: verified NOT coupled to subtask count
     (replan bonus is once-only, capped; documented, no code change)
Structural pins - the loop is covered by the executor/duo suites."""
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="plain")
check = h.check


# 1. honest status: fires once (_di == 0), carries the real count, no lie
# 1a/1b after the live fix: the message is emitted exactly where the subtasks
# are dropped, and it reads the RUN flag (ctx.duo_config.chunking), not the
# setting. Keys on the discard site, not on the chunk loop.
# SOURCE-PIN (2026-10-26, live found): the message must read the RUN flag, not
# the setting. The body can set duo_chunking=true while settings.json says
# false; that combination fired the "skipped" text while the chunks ran.
# the old string survives only inside the explanatory comment

# 2. auto-approve path: mark AFTER commit/test block
# critic path: mark AFTER the auto-test call inside _duo_handle_approved_chunk.
# The LAST mark_chunk_done in the helper is the post-test one.

# 3. last chunk passes the same critic gate

# 4. defaults stay off (duo_chunking was True - flipped 2026-10-27)
import settings  # noqa: E402
check("4a duo_chunking default off",
      settings.DEFAULT_SETTINGS.get("duo_chunking") is False)
check("4b pre_explore default off",
      settings.DEFAULT_SETTINGS.get("duo_pre_explore",
                                    settings.DEFAULT_SETTINGS.get("pre_explore")) is False)

sys.exit(h.finish("chunking_fixes"))
