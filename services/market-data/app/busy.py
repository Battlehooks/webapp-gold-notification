"""Raised when a request waited too long for a shared resource; main.py turns
it into a 503 with Retry-After instead of an unexplained 500."""


class ServiceBusy(Exception):
    pass
