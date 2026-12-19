"""Lane TLS: a database on another machine is reached with `sslmode=verify-full` and a CA file.

`sslmode=require` encrypts but never asks who answers: a machine in the middle can show any
certificate. `verify-full` checks the certificate against the CA file (`FINHIVE_DATABASE_CA_FILE`)
and the host name against the certificate. Only `verify-full` is accepted: `verify-ca` does not
check the host name, and Supabase's CA signs certificates for every project, so a certificate for
somebody else's project would pass it.

No network and no real Supabase. The checks and the connect arguments are tested without a
server; one real TLS handshake runs against a throwaway server this file starts itself, on a free
loopback port, with a CA it makes itself. Every refusal is one fixed sentence that names a setting
and never a value (rule 9).
"""

from __future__ import annotations

import ast
import datetime
import re
import socket
import ssl
import threading
from pathlib import Path

import pytest
from loan_manager import config
from loan_manager.infrastructure.database import database_url
from loan_manager.infrastructure.database.database_url import (
    DatabaseUrlError,
    resolve_database_url,
)

CA_ENV = "FINHIVE_DATABASE_CA_FILE"
REMOTE = "postgresql://postgres.abcref:s3cretpw@aws-0-ap-south-1.pooler.supabase.com:5432/postgres"
LEAKS = ("s3cretpw", "abcref", "supabase.com", "postgres.abcref")
FAKE_PEM = "-----BEGIN CERTIFICATE-----\nMIIBfake\n-----END CERTIFICATE-----\n"


@pytest.fixture
def ca_file(tmp_path: Path) -> Path:
    path = tmp_path / "supabase-ca.crt"
    path.write_text(FAKE_PEM, encoding="utf-8")
    return path


def _resolve(url: str, ca: Path | str | None = None):
    env = {config.DATABASE_URL_ENV: url}
    if ca is not None:
        env[CA_ENV] = str(ca)
    return resolve_database_url(env)


def _no_leaks(text: str, *extra: str) -> None:
    for secret in (*LEAKS, *extra):
        assert secret not in text, secret


# ---- item 1: the floor rises -----------------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "",
        "?sslmode=disable",
        "?sslmode=allow",
        "?sslmode=prefer",
        "?sslmode=require",
        "?sslmode=verify-ca",
        "?sslmode=verify-full&sslmode=require",  # one value that is not verify-full is enough
    ],
)
def test_a_remote_url_that_is_not_verify_full_is_refused_even_with_a_ca_file(query, ca_file):
    with pytest.raises(DatabaseUrlError) as refused:
        _resolve(REMOTE + query, ca_file)
    text = str(refused.value)
    assert "sslmode=verify-full" in text and CA_ENV in text
    _no_leaks(text, str(ca_file))


def test_verify_full_with_a_ca_file_is_accepted_and_hands_the_file_to_libpq(ca_file):
    url = _resolve(REMOTE + "?sslmode=verify-full", ca_file)
    assert url.drivername == "postgresql+psycopg" and url.port == 5432
    assert url.query.get("sslmode") == "verify-full"
    assert url.query.get("sslrootcert") == str(ca_file)


def test_verify_full_without_a_ca_setting_is_refused_and_names_the_setting():
    with pytest.raises(DatabaseUrlError) as refused:
        _resolve(REMOTE + "?sslmode=verify-full")
    assert CA_ENV in str(refused.value)
    _no_leaks(str(refused.value))


def test_a_blank_ca_setting_counts_as_unset():
    with pytest.raises(DatabaseUrlError) as refused:
        _resolve(REMOTE + "?sslmode=verify-full", "   ")
    assert CA_ENV in str(refused.value)


def _broken_cas(tmp_path: Path) -> dict[str, Path | str]:
    empty = tmp_path / "empty.crt"
    empty.write_bytes(b"")
    key = tmp_path / "key.pem"
    key.write_text("-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n")
    notes = tmp_path / "notes.txt"
    notes.write_text("this is not a certificate")
    huge = tmp_path / "huge.crt"
    huge.write_text(FAKE_PEM + ("A" * 300_000))
    return {
        "missing": tmp_path / "no-such-file.crt",
        "a folder": tmp_path,
        "empty": empty,
        "a private key": key,
        "text": notes,
        "far too large": huge,
        "relative": "supabase-ca.crt",
    }


def test_a_ca_file_that_cannot_be_used_refuses_with_one_fixed_sentence(tmp_path):
    sentences = set()
    for name, ca in _broken_cas(tmp_path).items():
        with pytest.raises(DatabaseUrlError) as refused:
            _resolve(REMOTE + "?sslmode=verify-full", ca)
        text = str(refused.value)
        assert CA_ENV in text, name
        _no_leaks(text, str(ca), str(tmp_path), "no-such-file", "key.pem")
        sentences.add(text)
    assert len(sentences) == 1, sentences  # the same words whatever is wrong with the file


def test_the_ca_setting_never_moves_the_connection_past_the_checks(ca_file):
    for moved in ("&hostaddr=203.0.113.9", "&port=6543"):
        with pytest.raises(DatabaseUrlError) as refused:
            _resolve(REMOTE + "?sslmode=verify-full" + moved, ca_file)
        assert "203.0.113.9" not in str(refused.value)
    with pytest.raises(DatabaseUrlError):  # the Transaction pooler stays refused
        _resolve(REMOTE.replace(":5432", ":6543") + "?sslmode=verify-full", ca_file)


def test_a_url_may_not_carry_its_own_sslrootcert(ca_file, tmp_path):
    """The file is given in one place only. A path in the URL would travel inside the secret, and
    `sslrootcert=system` would trust every public CA instead of Supabase's."""
    for value in (str(ca_file), "system", "/dev/null"):
        with pytest.raises(DatabaseUrlError) as refused:
            _resolve(REMOTE + f"?sslmode=verify-full&sslrootcert={value}", ca_file)
        text = str(refused.value)
        assert "sslrootcert" in text and CA_ENV in text
        _no_leaks(text, str(ca_file), "/dev/null")


def test_a_list_of_hosts_with_one_remote_host_needs_the_ca_file_too(ca_file):
    url = "postgresql://postgres:s3cretpw@/postgres?host=localhost,db.abcref.supabase.co"
    with pytest.raises(DatabaseUrlError):
        _resolve(url + "&sslmode=require", ca_file)
    assert _resolve(url + "&sslmode=verify-full", ca_file).query["sslrootcert"] == str(ca_file)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://postgres@127.0.0.1:54329/postgres",
        "postgresql://postgres@localhost:5432/postgres",
        "postgresql://postgres@[::1]:5432/postgres",
        "postgresql://postgres@/postgres?host=/tmp/some-socket-dir",
        "postgresql://postgres@127.0.0.1:5432/postgres?sslmode=prefer",
    ],
)
def test_a_local_host_is_unchanged_whatever_the_ca_setting_says(url, tmp_path):
    plain = resolve_database_url({config.DATABASE_URL_ENV: url})
    with_a_bad_ca = resolve_database_url(
        {config.DATABASE_URL_ENV: url, CA_ENV: str(tmp_path / "no-such-file.crt")}
    )
    assert with_a_bad_ca == plain
    assert "sslrootcert" not in plain.query


def test_sqlite_is_unchanged(tmp_path):
    url = resolve_database_url({CA_ENV: str(tmp_path / "x")}, sqlite_path=tmp_path / "a.db")
    assert url.get_backend_name() == "sqlite" and not url.query


def test_the_connect_arguments_carry_the_ca_file_and_verify_full(ca_file):
    url = _resolve(REMOTE + "?sslmode=verify-full", ca_file)
    _args, kwargs = database_url.create_database_engine(url).dialect.create_connect_args(url)
    assert kwargs.get("sslmode") == "verify-full"
    assert kwargs.get("sslrootcert") == str(ca_file)


# ---- item 2: every way in --------------------------------------------------------------------

HOSTED_ENV = {
    config.HOSTED_ENV: "1",
    config.ALLOWED_HOSTS_ENV: "testserver",
    config.PROXY_KEY_ENV: "k" * 20,
    "FINHIVE_KEY_VERSION": "1",
    "FINHIVE_MASTER_KEY_V1": "QkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkI=",
}


@pytest.fixture
def no_engine(monkeypatch):
    """Any attempt to build a server engine is recorded and refused."""
    attempts: list[object] = []

    def refuse(*args, **kwargs):
        attempts.append(args)
        raise AssertionError("a server engine was built for a URL that failed the check")

    monkeypatch.setattr(database_url, "create_engine", refuse)
    return attempts


def _service_start(monkeypatch, capsys, caplog):
    from fastapi.testclient import TestClient
    from loan_manager.api.app import create_app
    from loan_manager.api.lifecycle import StartupError

    with pytest.raises(StartupError) as refused:
        TestClient(create_app()).__enter__()
    return str(refused.value) + caplog.text


def _upgrade_ledger(monkeypatch, capsys, caplog):
    from loan_manager.tools import upgrade_ledger

    assert upgrade_ledger.main(["--backup-confirmed"]) == 1
    return capsys.readouterr().err


def _check_rls(monkeypatch, capsys, caplog):
    from loan_manager.tools import check_rls

    assert check_rls.main([]) == 2
    return capsys.readouterr().err


def _add_member(monkeypatch, capsys, caplog):
    from loan_manager.tools import add_member

    assert add_member.main(["--list"]) == 1
    return capsys.readouterr().err


def _rotate_server_key(monkeypatch, capsys, caplog):
    from loan_manager.tools import rotate_server_key

    assert rotate_server_key.main(["--backup-confirmed"]) == 1
    return capsys.readouterr().err


def _send_key_reminder_test(monkeypatch, capsys, caplog):
    from loan_manager.tools import send_key_reminder_test

    assert send_key_reminder_test.main([]) == 1
    return capsys.readouterr().err


def _demo_seeder(monkeypatch, capsys, caplog):
    from loan_manager.infrastructure.seed import demo_seed

    assert demo_seed.main([]) == 1
    out = capsys.readouterr()
    return out.err + out.out + caplog.text


def _postgres_test_harness(monkeypatch, capsys, caplog):
    from tests.postgres_support import TEST_POSTGRES_ENV, server_url_for_tests

    monkeypatch.setenv(TEST_POSTGRES_ENV, REMOTE + "?sslmode=require")
    with pytest.raises(DatabaseUrlError) as refused:
        server_url_for_tests()
    return str(refused.value)


ENTRY_POINTS = {
    "service start": _service_start,
    "upgrade_ledger": _upgrade_ledger,
    "check_rls": _check_rls,
    "add_member": _add_member,
    "rotate_server_key": _rotate_server_key,
    "send_key_reminder_test": _send_key_reminder_test,
    "demo seeder on a server database": _demo_seeder,
    "Postgres test harness": _postgres_test_harness,
}


@pytest.mark.parametrize("entry", ENTRY_POINTS)
def test_every_entry_point_applies_the_same_check(entry, monkeypatch, capsys, caplog, no_engine):
    for name, value in HOSTED_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(config.DATABASE_URL_ENV, REMOTE + "?sslmode=require")
    monkeypatch.delenv(CA_ENV, raising=False)
    monkeypatch.delenv(config.GO_LIVE_ENV, raising=False)
    seen = ENTRY_POINTS[entry](monkeypatch, capsys, caplog)
    assert "sslmode=verify-full" in seen and CA_ENV in seen, seen
    _no_leaks(seen)
    assert no_engine == []


SOURCE_ROOT = Path(__file__).resolve().parents[2] / "loan_manager"
# The only modules that may build an engine: the first owns the check; the second builds the SQLite
# engine and reaches a server engine through `database_url.create_database_engine`.
MAY_BUILD_AN_ENGINE = {
    "infrastructure/database/database_url.py",
    "infrastructure/database/session.py",
}


def _calls(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            func = node.func
            names.add(func.id if isinstance(func, ast.Name) else getattr(func, "attr", ""))
    return names


def _imported_names(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
    return names


def test_no_module_opens_a_server_engine_without_resolve_database_url():
    """A new tool that calls `create_database_engine` must call `resolve_database_url` in the same
    file, and nothing but the two modules above may call SQLAlchemy's `create_engine` or import the
    driver."""
    offenders = []
    for path in sorted(SOURCE_ROOT.rglob("*.py")):
        relative = path.relative_to(SOURCE_ROOT).as_posix()
        calls, imported = _calls(path), _imported_names(path)
        if relative not in MAY_BUILD_AN_ENGINE:
            if "create_engine" in calls:
                offenders.append(f"{relative}: create_engine")
            if "psycopg" in imported or "psycopg2" in imported or "asyncpg" in imported:
                offenders.append(f"{relative}: imports a Postgres driver")
        opens_one = "create_database_engine" in calls and relative not in MAY_BUILD_AN_ENGINE
        if opens_one and "resolve_database_url" not in calls:
            offenders.append(f"{relative}: create_database_engine without resolve_database_url")
    assert offenders == []


# ---- item 1, for real: one TLS handshake ---------------------------------------------------------


def _make_ca_and_server_certificate(folder: Path, server_name: str):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    now = datetime.datetime.now(datetime.timezone.utc)

    def make(common_name, issuer=None, signer=None, ca=False, san=None):
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
        builder = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(issuer or name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        )
        if san:
            builder = builder.add_extension(
                x509.SubjectAlternativeName([x509.DNSName(san)]), critical=False
            )
        cert = builder.sign(signer or key, hashes.SHA256())
        return key, cert, name

    def write(cert, path):
        path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))

    ca_key, ca_cert, ca_name = make("throwaway test CA", ca=True)
    other_key, other_cert, _ = make("another throwaway CA", ca=True)
    server_key, server_cert, _ = make(server_name, issuer=ca_name, signer=ca_key, san=server_name)
    write(ca_cert, folder / "ca.crt")
    write(other_cert, folder / "other-ca.crt")
    write(server_cert, folder / "server.crt")
    (folder / "server.key").write_bytes(
        server_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )


class _TlsOnlyServer:
    """Speaks just enough of the Postgres wire protocol for a TLS handshake: it answers the 8-byte
    SSLRequest with `S`, runs the TLS handshake, and then closes. It never sees a password."""

    def __init__(self, folder: Path) -> None:
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(folder / "server.crt", folder / "server.key")
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(4)
        self.listener.settimeout(0.2)
        self.port = self.listener.getsockname()[1]
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join(timeout=5)
        self.listener.close()
        assert not self.thread.is_alive()

    def _serve(self) -> None:
        while not self.stop.is_set():
            try:
                client, _ = self.listener.accept()
            except (TimeoutError, OSError):
                continue
            try:
                client.settimeout(3)
                if len(client.recv(8)) == 8:
                    client.sendall(b"S")
                    client = self.context.wrap_socket(client, server_side=True)
                    client.recv(1)
            except (OSError, ssl.SSLError):
                pass
            finally:
                client.close()


SERVER_NAME = "db.finhive-test.example"


def _connect_to(port: int, url, *, name: str = SERVER_NAME) -> str:
    """Connect with the arguments the app would use, to the throwaway server. `hostaddr` is how
    this test points a name at 127.0.0.1 (the app refuses it in a URL). Returns libpq's message."""
    import psycopg

    engine = database_url.create_database_engine(url)
    _args, kwargs = engine.dialect.create_connect_args(url)
    kwargs.update(hostaddr="127.0.0.1", port=port, host=name, connect_timeout=5)
    kwargs.pop("prepare_threshold", None)
    with pytest.raises(psycopg.OperationalError) as ended:
        psycopg.connect(**kwargs)
    return str(ended.value)


@pytest.fixture
def tls_folder(tmp_path):
    pytest.importorskip("cryptography")
    _make_ca_and_server_certificate(tmp_path, SERVER_NAME)
    return tmp_path


def _url_for(host: str, folder: Path, ca: str = "ca.crt"):
    return resolve_database_url(
        {
            config.DATABASE_URL_ENV: f"postgresql://u:pw@{host}:5432/db?sslmode=verify-full",
            CA_ENV: str(folder / ca),
        }
    )


def test_a_real_handshake_passes_with_the_right_ca_and_name(tls_folder):
    with _TlsOnlyServer(tls_folder) as server:
        message = _connect_to(server.port, _url_for(SERVER_NAME, tls_folder))
    assert "certificate" not in message.lower(), message  # the handshake itself passed


def test_a_real_handshake_fails_when_the_certificate_is_from_another_ca(tls_folder):
    with _TlsOnlyServer(tls_folder) as server:
        message = _connect_to(server.port, _url_for(SERVER_NAME, tls_folder, "other-ca.crt"))
    assert "certificate verify failed" in message, message


def test_a_real_handshake_fails_when_the_name_does_not_match_the_certificate(tls_folder):
    with _TlsOnlyServer(tls_folder) as server:
        wrong = "db.someone-elses-project.example"
        message = _connect_to(server.port, _url_for(wrong, tls_folder), name=wrong)
    assert "does not match" in message or "verify failed" in message, message


def test_require_alone_accepts_a_certificate_from_any_ca_which_is_why_it_is_refused(tls_folder):
    """The reason for the whole change, shown with libpq itself: under `sslmode=require` the same
    server, whose certificate no trusted CA signed, is accepted."""
    import psycopg

    url = resolve_database_url(
        {config.DATABASE_URL_ENV: "postgresql://postgres@127.0.0.1:5432/db?sslmode=require"}
    )
    with _TlsOnlyServer(tls_folder) as server:
        engine = database_url.create_database_engine(url)
        _args, kwargs = engine.dialect.create_connect_args(url)
        kwargs.update(port=server.port, connect_timeout=5)
        kwargs.pop("prepare_threshold", None)
        with pytest.raises(psycopg.OperationalError) as ended:
            psycopg.connect(**kwargs)
    assert "certificate" not in str(ended.value).lower(), str(ended.value)


# ---- the start-up sentence ---------------------------------------------------------------------


def test_the_service_start_refusal_names_the_setting_not_the_address_user_or_password(
    monkeypatch, capsys, caplog, no_engine
):
    from loan_manager.api import lifecycle

    for name, value in HOSTED_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(config.DATABASE_URL_ENV, REMOTE + "?sslmode=verify-full")
    monkeypatch.setenv(CA_ENV, "/no/such/place/ca.crt")
    monkeypatch.delenv(config.GO_LIVE_ENV, raising=False)
    seen = _service_start(monkeypatch, capsys, caplog)
    assert CA_ENV in seen
    assert lifecycle.LEDGER_NOT_OPENED_STEP not in seen  # that sentence blames address and password
    _no_leaks(seen, "/no/such/place")


def test_a_message_never_carries_a_url_part():
    """Every sentence this module can raise, rendered, with the secret parts of a URL checked."""
    url = REMOTE + "?sslmode=verify-full"
    messages = []
    for ca in (None, "relative.crt", "/no/such/file.crt"):
        with pytest.raises(DatabaseUrlError) as refused:
            _resolve(url, ca)
        messages.append(str(refused.value))
    for query in ("", "?sslmode=require", "?sslmode=verify-full&sslrootcert=/x"):
        with pytest.raises(DatabaseUrlError) as refused:
            _resolve(REMOTE + query, "/no/such/file.crt")
        messages.append(str(refused.value))
    for text in messages:
        _no_leaks(text, "/no/such/file.crt", "relative.crt")
        assert not re.search(r"[:/]{2}|@", text), text  # no URL, no user@host
