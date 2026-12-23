"""Translate static profile validation errors for the command line."""
from .model import DevtoolError
from .profile_data import combine, resolve


def merge(base, entry, prefix=""):
    try:
        combine(base, entry, prefix)
    except ValueError as exc:
        raise DevtoolError(str(exc)) from exc


def load_entry(path):
    try:
        return resolve(path, with_baseline=True)
    except ValueError as exc:
        raise DevtoolError(str(exc)) from exc
