"""QA bahasa antarmuka di PostgreSQL. PBI-26 SCRUM-278 SCRUM-359, menguji SCRUM-354 (#177).

Tes #177 berjalan di SQLite. Yang hanya bisa dibuktikan di PostgreSQL:
- AC1: akun yang sudah ada sebelum migrasi a3c5e7f91d24 menjadi bahasa Inggris, dan migrasi
  bisa di-rollback (kolom dan enum user_language_enum hilang, lalu bisa dinaikkan lagi);
- AC1: enum native menolak bahasa lain, termasuk huruf besar, walau aplikasi dilewati;
- AC7: alur nyata (login fake OIDC, PATCH /me/language, login ulang) tersimpan di PostgreSQL.

Tes migrasi men-downgrade database bersama dan selalu kembali ke head. Tes lain berjalan di
transaksi yang dibatalkan. Dilewati kalau TEST_POSTGRES_URL kosong.

Label: Positif = jalur normal, Negatif = harus ditolak, Edge = data batas.
"""

import os
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.main import app
from app.modules.auth.models import User
from app.shared.config import get_settings
from app.shared.database import get_db
from app.shared.security import Role
from tests.login import complete_login

POSTGRES_URL = os.environ.get("TEST_POSTGRES_URL", "")
SEBELUM = "ff8f38c22a8e"  # pragma: allowlist secret (revision id)
ROOT = Path(__file__).resolve().parents[2]

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(not POSTGRES_URL, reason="TEST_POSTGRES_URL tidak diisi"),
]


@pytest.fixture
def engine():
    mesin = create_engine(POSTGRES_URL)
    yield mesin
    mesin.dispose()


@pytest.fixture
def alembic_cfg(monkeypatch):
    if os.environ.get("PYTEST_XDIST_WORKER"):
        pytest.skip("migrasi men-downgrade database bersama; jalankan tanpa xdist")
    monkeypatch.setenv("DATABASE_URL", POSTGRES_URL)
    get_settings.cache_clear()
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    yield cfg
    command.upgrade(cfg, "head")
    get_settings.cache_clear()


@pytest.fixture
def conn(engine):
    with engine.connect() as koneksi:
        transaksi = koneksi.begin()
        try:
            yield koneksi
        finally:
            transaksi.rollback()


@pytest.fixture
def db_pg(conn):
    """Session aplikasi di dalam transaksi tes; commit aplikasi hanya melepas savepoint."""
    with Session(bind=conn, join_transaction_mode="create_savepoint") as sesi:
        yield sesi


@pytest.fixture
def penulis(db_pg) -> User:
    """Akun sendiri dengan sub unik. seed_users berhenti bila tabel users sudah berisi, dan tes
    PostgreSQL lain meninggalkan pengguna di database bersama, jadi akun seed tidak bisa diandalkan."""
    user_id = uuid.uuid4()
    akun = User(
        id=user_id,
        zitadel_sub=f"qa-359-{user_id.hex}",
        email=f"qa-359-{user_id.hex}@veritask.test",
        name="QA 359",
        role=Role.CONTRIBUTOR,
    )
    db_pg.add(akun)
    db_pg.commit()
    return akun


@pytest.fixture
def klien_pg(db_pg):
    app.dependency_overrides[get_db] = lambda: db_pg
    yield lambda: TestClient(app)
    app.dependency_overrides.clear()


def _kolom_bahasa_ada(conn) -> bool:
    return conn.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
            "WHERE table_name = 'users' AND column_name = 'language')"
        )
    ).scalar()


def _enum_ada(conn) -> bool:
    return conn.execute(
        text("SELECT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'user_language_enum')")
    ).scalar()


# --- Migrasi --------------------------------------------------------------------------------


def test_akun_lama_menjadi_inggris_setelah_migrasi(alembic_cfg, engine):
    """Edge: AC1, akun yang dibuat sebelum kolom language ada mendapat 'en', bukan NULL."""
    # Arrange
    command.downgrade(alembic_cfg, SEBELUM)
    user_id = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (id, email, name, role) VALUES (:id, :email, 'QA 359', 'admin')"
            ),
            {"id": user_id, "email": f"qa-359-{user_id.hex}@veritask.test"},
        )

    try:
        # Act
        command.upgrade(alembic_cfg, "head")

        # Assert
        with engine.connect() as conn:
            bahasa = conn.execute(
                text("SELECT language::text FROM users WHERE id = :id"), {"id": user_id}
            ).scalar()
        assert bahasa == "en"
    finally:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})


def test_rollback_menghapus_kolom_dan_enum_lalu_bisa_naik_lagi(alembic_cfg, engine):
    """Positif: DoD migrasi bisa di-rollback; enum ikut dihapus supaya upgrade ulang tidak
    gagal karena tipe sudah ada."""
    # Act
    command.downgrade(alembic_cfg, SEBELUM)
    with engine.connect() as conn:
        setelah_turun = (_kolom_bahasa_ada(conn), _enum_ada(conn))
    command.upgrade(alembic_cfg, "head")
    with engine.connect() as conn:
        setelah_naik = (_kolom_bahasa_ada(conn), _enum_ada(conn))

    # Assert
    assert setelah_turun == (False, False)
    assert setelah_naik == (True, True)


# --- Database ------------------------------------------------------------------------------


@pytest.mark.parametrize("bahasa", ["fr", "EN", "", "id-ID"])
def test_enum_menolak_bahasa_lain_walau_aplikasi_dilewati(conn, bahasa):
    """Negatif: AC1 hanya dua bahasa. Penolakan ada di database, bukan hanya di schema API."""
    # Arrange
    user_id = uuid.uuid4()
    conn.execute(
        text("INSERT INTO users (id, email, name, role) VALUES (:id, :email, 'QA 359', 'viewer')"),
        {"id": user_id, "email": f"qa-359-{user_id.hex}@veritask.test"},
    )

    # Act / Assert
    with pytest.raises(DBAPIError, match="user_language_enum"), conn.begin_nested():
        conn.execute(
            text("UPDATE users SET language = :bahasa WHERE id = :id"),
            {"bahasa": bahasa, "id": user_id},
        )


# --- Alur API di PostgreSQL ----------------------------------------------------------------


def test_bahasa_tersimpan_dan_tetap_setelah_login_ulang(klien_pg, db_pg, penulis):
    """Positif: AC1 bawaan Inggris, AC7 pilihan tetap di kunjungan berikutnya (klien baru,
    seperti browser lain)."""
    # Arrange
    pertama = klien_pg()
    complete_login(pertama, db_pg, penulis.zitadel_sub)
    awal = pertama.get("/me").json()["language"]

    # Act
    ubah = pertama.patch("/me/language", json={"language": "id"})
    kedua = klien_pg()
    complete_login(kedua, db_pg, penulis.zitadel_sub)

    # Assert
    assert awal == "en"
    assert (ubah.status_code, ubah.json()["language"]) == (200, "id")
    assert kedua.get("/me").json()["language"] == "id"
    db_pg.expire_all()
    assert db_pg.get(User, penulis.id).language.value == "id"


def test_bahasa_tidak_dikenal_ditolak_dan_tidak_tersimpan(klien_pg, db_pg, penulis):
    """Negatif: 422 dan nilai lama tetap, jadi enum PostgreSQL tidak pernah menerima nilai asing."""
    # Arrange
    klien = klien_pg()
    complete_login(klien, db_pg, penulis.zitadel_sub)
    assert klien.patch("/me/language", json={"language": "id"}).status_code == 200

    # Act
    response = klien.patch("/me/language", json={"language": "fr"})

    # Assert
    assert response.status_code == 422
    assert klien.get("/me").json()["language"] == "id"
