"""Первый этап L1: нормализация и ограничение длины без сети."""
import os
import unicodedata


def normalize(text):
    normalized = unicodedata.normalize("NFKC", text)
    return "".join(c for c in normalized if unicodedata.category(c) != "Cf")[:int(os.getenv("GUARDS_MAX_INPUT", "2000"))]
