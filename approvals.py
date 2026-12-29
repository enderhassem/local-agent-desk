"""A live permission request is valid only while its provider is waiting for the reply."""
import secrets
import threading
import time

from snapshots import require, valid_uuid

WAIT_SECONDS = 15 * 60


class Inbox:
    def __init__(self):
        self.lock = threading.Lock()
        self.pending = {}

    def ask(self, store, job, chat, stop, tool, arguments, partial=""):
        if not job.get("repo") or not valid_uuid(chat) or stop.is_set() or not store.still_current(job):
            return False
        token = secrets.token_hex(16)
        item = dict(token=token, id=job["problem"], attempt=job["id"], chat=chat,
                    provider=job["assignment"]["provider"], tool=tool, arguments=arguments,
                    partial=partial, expires=time.time()+WAIT_SECONDS)
        ready = threading.Event()
        end = time.monotonic() + WAIT_SECONDS
        with self.lock:
            self.pending[token] = (item, ready, stop, job)
        try:
            check = time.monotonic() + 2
            while not ready.wait(.25):
                if stop.is_set() or time.monotonic() >= end:
                    return False
                if time.monotonic() >= check:
                    if not store.still_current(job):
                        return False
                    check = time.monotonic() + 2
            return (item["allow"] and not stop.is_set() and time.monotonic() < end
                    and store.still_current(job))
        finally:
            with self.lock:
                self.pending.pop(token, None)

    def snapshot(self):
        with self.lock:
            return {item["id"]:dict(item) for item, ready, stop, _ in self.pending.values()
                    if not ready.is_set() and not stop.is_set() and item["expires"] > time.time()}

    def answer(self, store, body):
        require(isinstance(body,dict) and set(body)=={"id","attempt","chat","token","allow"})
        require(type(body["allow"]) is bool and type(body["attempt"]) is int and isinstance(body["token"],str))
        with self.lock:
            entry = self.pending.get(body["token"])
            if not entry:
                return False
            item, ready, stop, job = entry
            if (ready.is_set() or stop.is_set() or time.time() >= item["expires"]
                    or any(body[k] != item[k] for k in ("id","attempt","chat"))
                    or not store.still_current(job)):
                return False
            item["allow"] = body["allow"]
            ready.set()
            return True
