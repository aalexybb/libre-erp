"""Primitivas de seguridad: hashes, tokens de sesión, CSRF y rate limiting."""

import hashlib
import secrets
import threading
import time
from collections import defaultdict, deque

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error
from itsdangerous import BadSignature, URLSafeTimedSerializer

# Argon2id: parámetros por encima del mínimo recomendado (OWASP).
_hasher = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)

# Hash "falso" para que validar un usuario inexistente tarde lo mismo que
# validar uno existente (evita descubrir usuarios por tiempos de respuesta).
DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (Argon2Error, TypeError, ValueError):
        return False


def new_session_token() -> str:
    """256 bits de entropía aleatoria, URL-safe."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """Huella del token: si la BD se filtra, no sirve para secuestrar sesiones."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _serializer(secret_key: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(secret_key, salt="dev-auth/csrf")


def generate_csrf(secret_key: str) -> str:
    """Token firmado con marca de tiempo; su caducidad se aplica al validar (max_age)."""
    return _serializer(secret_key).dumps({"n": secrets.token_hex(8)})


def validate_csrf(secret_key: str, token: str | None, ttl_seconds: int) -> bool:
    if not token:
        return False
    try:
        _serializer(secret_key).loads(token, max_age=ttl_seconds)
        return True
    except BadSignature:
        return False


class SlidingWindowRateLimiter:
    """Limitador de intentos en memoria (por proceso). Suficiente para desarrollo."""

    def __init__(self, max_events: int, window_seconds: int) -> None:
        self.max_events = max_events
        self.window_seconds = window_seconds
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, events: deque[float], now: float) -> None:
        cutoff = now - self.window_seconds
        while events and events[0] <= cutoff:
            events.popleft()

    def allowed(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            events = self._events[key]
            self._prune(events, now)
            return len(events) < self.max_events

    def record(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            events = self._events[key]
            self._prune(events, now)
            events.append(now)

    def clear(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)
