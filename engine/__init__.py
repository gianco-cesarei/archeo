"""Archeo download engine: the Drops web engine, copied verbatim (see WEB_SOURCE.md).

The web serialises every yt-dlp call behind ``media_core.YTDLP_LOCK`` because
it runs on a small server. Archeo runs on the user's Mac, so before the engine
is imported the lock is swapped for a semaphore with ``ARCHEO_PARALLEL`` slots
(default 3). The engine uses ``acquire(timeout=...)`` / ``release()``, which a
semaphore supports the same way. ``ARCHEO_PARALLEL=1`` behaves exactly like
the web.
"""

from __future__ import annotations

import os
import threading

from engine import media_core

PARALLEL = max(1, int(os.environ.get("ARCHEO_PARALLEL", "3") or "3"))

media_core.YTDLP_LOCK = threading.BoundedSemaphore(PARALLEL)
media_core.FFMPEG_SEMAPHORE = threading.BoundedSemaphore(PARALLEL)

# yt-dlp loads its plugins (bgutil PO token provider) on the first YoutubeDL().
# With parallel downloads several threads did that at once and the plugins
# registered twice ("already registered" errors). Load them once, here.
import yt_dlp  # noqa: E402

yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}).close()
