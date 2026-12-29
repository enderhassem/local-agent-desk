"""Ephemeral, local view of visible assistant messages and tool progress for one running chat."""
from collections import deque
from threading import Lock
from time import time


class Activity:
    def __init__(self):
        self.lock = Lock()
        self.events = deque(maxlen=80)
        self.desktop = False
        self.draft = ""

    def snapshot(self):
        with self.lock:
            return dict(events=list(self.events), draft=self.draft, desktop=self.desktop)

    def add(self, label, text=""):
        if not isinstance(text, str):
            return
        with self.lock:
            self.events.append(dict(at=time(), label=label, text=text))
            self.draft = ""

    def append_text(self, delta):
        if isinstance(delta, str):
            with self.lock:
                self.draft += delta

    def claude(self, event, chat):
        if event.get("session_id") != chat or event.get("parent_tool_use_id"):
            return
        if event.get("type") == "stream_event":
            chunk = event.get("event")
            delta = chunk.get("delta") if isinstance(chunk, dict) else None
            if isinstance(delta, dict) and delta.get("type") == "text_delta":
                self.append_text(delta.get("text"))
            return
        message = event.get("message")
        if event.get("type") not in ("assistant", "user") or not isinstance(message, dict):
            return
        blocks = message.get("content")
        if not isinstance(blocks, list):
            return
        for block in blocks:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "tool_use" and event["type"] == "assistant":
                self.add("Herramienta", block.get("name"))
            elif kind == "text" and event["type"] == "assistant":
                self.add("Claude", block.get("text"))
            elif kind == "tool_result" and event["type"] == "user":
                self.add("Error de herramienta" if block.get("is_error") else "Herramienta finalizada")

    def codex(self, method, params):
        if method == "item/agentMessage/delta":
            self.append_text(params.get("delta"))
            return
        if method not in ("item/started", "item/completed"):
            return
        item = params.get("item") or {}
        kind = item.get("type")
        done = method == "item/completed"
        if kind == "agentMessage" and done:
            self.add("Codex", item.get("text"))
            return
        name = {"commandExecution":"Shell", "fileChange":"Cambios en archivos",
                "webSearch":"Búsqueda web", "mcpToolCall":"MCP"}.get(kind)
        if name:
            if kind == "mcpToolCall":
                name = f'{item.get("server", "MCP")} · {item.get("tool", "")}'
            status = "Finalizada" if done else "En curso"
            if done and (item.get("status") in ("failed","declined","cancelled") or item.get("exitCode")):
                status = "Fallida o denegada"
            self.add(status, name)
