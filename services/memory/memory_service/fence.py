"""Отмена RPC запрещает отложенную запись после ожидания пула или PostgreSQL lock."""
import threading
import time


class MutationCancelled(Exception):
    pass


class WriteFence:
    def __init__(self, context=None):
        self.cancelled = threading.Event()
        remaining = context.time_remaining() if context is not None else None
        self.deadline = time.monotonic()+max(0, remaining) if remaining is not None else None
        if context is not None:
            context.add_done_callback(lambda _: self.cancel())

    def cancel(self):
        self.cancelled.set()

    def check(self):
        if self.cancelled.is_set() or (self.deadline is not None and time.monotonic() >= self.deadline):
            raise MutationCancelled('memory_mutation_cancelled')

    def timeout_ms(self):
        self.check()
        return max(1, int((self.deadline-time.monotonic())*1000)) if self.deadline is not None else None
