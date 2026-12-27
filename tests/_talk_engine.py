# -*- coding: utf-8 -*-
"""A small speech engine for the talk suites: the WebSocket /v1/realtime with
the messages of the OpenAI Realtime API, and nothing behind it. The suite says
what it answers. It is strict: a message it does not know gets an `error`."""
from __future__ import annotations

import json
import queue
import threading

from websockets.sync.server import serve

SESSION = {"session.update", "input_audio_buffer.append", "input_audio_buffer.commit",
           "conversation.item.create", "response.create", "response.cancel"}
INTERRUPT = {"input_audio_buffer.clear", "conversation.item.truncate"}


class TalkEngine:
    """`listens`: it finds the pauses itself and can be interrupted. Without it
    the engine is like a plain one that wants commit and response.create."""

    def __init__(self, *, listens: bool = True, realtime: bool = True):
        self.listens, self.realtime = listens, realtime
        self.got: queue.Queue = queue.Queue()  # everything but sound
        self.sound: list[str] = []             # base64 pieces
        self.sessions: list[dict] = []         # every session.update
        self.conn = None
        self.gone = threading.Event()
        self.server = serve(self._talk, "127.0.0.1", 0, process_request=self._http, max_size=None)
        self.port = self.server.socket.getsockname()[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def _http(self, conn, request):
        if request.path == "/v1/realtime" and self.realtime:
            assert "Origin" not in request.headers  # a strict engine refuses foreign ones
            return None
        return conn.respond(200 if request.path == "/health" else 404, "{}")

    def _talk(self, conn) -> None:
        self.conn = conn
        self.gone.clear()
        audio = {"input": {"format": {"type": "audio/pcm", "rate": 16000}},
                 "output": {"format": {"type": "audio/pcm", "rate": 24000}}}
        self.send(type="session.created", session={"type": "realtime", "audio": audio})
        for text in conn:
            msg = json.loads(text)
            kind = msg["type"]
            if kind not in SESSION | (INTERRUPT if self.listens else set()):
                self.send(type="error", error={"type": "invalid_request_error", "message": f"unknown {kind}"})
            elif kind == "session.update":
                self.sessions.append(msg["session"])
                wanted = msg["session"].get("audio", {}).get("input", {})
                if self.listens:
                    audio["input"].update(wanted)
                self.send(type="session.updated", session={"type": "realtime", "audio": audio})
            if kind == "input_audio_buffer.append":
                self.sound.append(msg["audio"])
            elif kind != "session.update":
                self.got.put(msg)
        self.gone.set()

    def send(self, **msg) -> None:
        self.conn.send(json.dumps(msg))

    def next(self, timeout: float = 5.0) -> dict:
        """The next message of HiveMind, without the sound."""
        try:
            return self.got.get(timeout=timeout)
        except queue.Empty:
            return {"type": "(nothing)"}

    def close(self) -> None:
        self.server.shutdown()
