"""FinHive's own secrets in the ledger, encrypted with the master key (Q247). Today one: the key of
the AI service behind Ask FinHive. A key rotation re-encrypts it with the rest (`*_ct`)."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator, Mapping

from sqlalchemy.orm import Session

from finhive_app.infrastructure.database.models import AppSecretModel
from finhive_app.infrastructure.security.key_provider import active_key_version


class AppSecrets:
    def __init__(self, sessions: Callable[[], Session]) -> None:
        self._sessions = sessions

    def get(self, name: str) -> str | None:
        with self._sessions() as session:
            row = session.get(AppSecretModel, name)
            return None if row is None else row.value

    def put(self, name: str, value: str) -> None:
        with self._sessions() as session:
            row = session.get(AppSecretModel, name) or AppSecretModel(name=name)
            row.value, row.key_version = value, active_key_version()
            session.add(row)
            session.commit()

    def remove(self, name: str) -> bool:
        with self._sessions() as session:
            row = session.get(AppSecretModel, name)
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True


class SecretsFirst(Mapping[str, str]):
    """The environment, with FinHive's own store in front of it for `names`. Read at each call, so
    a key saved on screen works for the next question."""

    def __init__(self, secrets: AppSecrets, names: frozenset[str]) -> None:
        self._secrets = secrets
        self._names = names

    def __getitem__(self, name: str) -> str:
        stored = self._secrets.get(name) if name in self._names else None
        return os.environ[name] if stored is None else stored

    def __iter__(self) -> Iterator[str]:
        return iter({*os.environ, *(n for n in self._names if self._secrets.get(n))})

    def __len__(self) -> int:
        return sum(1 for _ in self)
