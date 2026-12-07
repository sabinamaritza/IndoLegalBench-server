"""QA keluaran dua bahasa lintas subtask. PBI-26 SCRUM-278 SCRUM-359, menguji SCRUM-354 (#177)
bersama SCRUM-355 (#178).

Tes #178 memakai pengguna palsu (as_role) yang bahasanya selalu bawaan, jadi sambungan dengan
bahasa akun dari #177 belum pernah diuji. Di sini pengguna login lewat fake OIDC dan memilih
bahasanya sendiri dengan PATCH /me/language.

Celah yang sudah disepakati PO sebagai follow-up #178 ditandai xfail(strict=True): CI tetap hijau
sekarang, dan tesnya langsung gagal begitu follow-up memperbaikinya, jadi tandanya wajib dicabut.

Label: Positif = jalur normal, Edge = batas atau gabungan dua subtask.
"""

from datetime import UTC, datetime

import pytest

from app.main import app
from app.modules.reports.dependencies import get_score_source
from app.modules.reports.models import ReportLanguage
from app.modules.reports.pdf_common import created_text
from app.shared.locale import Language
from tests.login import complete_login
from tests.modules.reports.test_score_files import SumberTiruan, _data

FOLLOW_UP_178 = "follow-up #178 yang disepakati PO; cabut xfail setelah diperbaiki"


@pytest.fixture
def sesi():
    data = _data()
    app.dependency_overrides[get_score_source] = lambda: SumberTiruan(data)
    yield data.record.facts.session_id
    app.dependency_overrides.pop(get_score_source, None)


@pytest.fixture
def login(client, db_session):
    """Penulis seed yang login sungguhan, dengan bahasa akun yang dipilih lewat API."""

    def masuk(bahasa: str | None = None):
        complete_login(client, db_session)
        if bahasa is not None:
            assert client.patch("/me/language", json={"language": bahasa}).status_code == 200
        return client

    return masuk


def _unduh_csv(klien, session_id, **params):
    respons = klien.get(f"/reports/sessions/{session_id}/csv", params=params)
    assert respons.status_code == 200, respons.text
    return respons.headers["content-disposition"], respons.content.decode("utf-8-sig")


# --- AC1, AC6, AC7: bahasa akun dan bahasa unduhan --------------------------------------------


def test_akun_bawaan_mengunduh_csv_inggris(login, sesi):
    """Positif: AC1, akun yang belum memilih bahasa mendapat CSV Inggris tanpa parameter."""
    # Act
    nama, isi = _unduh_csv(login(), sesi)

    # Assert
    assert nama.endswith('-en.csv"')
    assert isi.splitlines()[0].startswith("Case,")


def test_bahasa_yang_diminta_mengalahkan_bahasa_akun(login, sesi):
    """Positif: AC6, akun berbahasa Indonesia tetap bisa mengunduh versi Inggris bila diminta."""
    # Act
    nama, isi = _unduh_csv(login("id"), sesi, language="en")

    # Assert
    assert nama.endswith('-en.csv"')
    assert isi.splitlines()[0].startswith("Case,")


@pytest.mark.xfail(
    strict=True, reason=f"bahasa akun belum diteruskan ke output_language; {FOLLOW_UP_178}"
)
def test_tanpa_parameter_csv_mengikuti_bahasa_akun(login, sesi):
    """Edge: AC7, akun yang memilih Indonesia mendapat CSV Indonesia walau client tidak mengirim
    language (urutan PO: diminta, tercatat, akun, Inggris)."""
    # Act
    nama, isi = _unduh_csv(login("id"), sesi)

    # Assert
    assert nama.endswith('-id.csv"')
    assert isi.splitlines()[0].startswith("Kasus,")


# --- AC5: format tanggal di PDF ----------------------------------------------------------------

DIBUAT = datetime(2026, 12, 1, 2, 30, tzinfo=UTC)  # 1 Desember 09.30 WIB


def test_tanggal_pdf_indonesia_hari_bulan_tahun():
    """Positif: AC5, contoh di PBI '5 November 2026'."""
    assert created_text(DIBUAT, ReportLanguage.ID) == "Dibuat 1 Desember 2026"


@pytest.mark.xfail(strict=True, reason=f"PDF masih menulis '1 December 2026'; {FOLLOW_UP_178}")
def test_tanggal_pdf_inggris_bulan_hari_tahun():
    """Edge: AC5, tanggal Inggris mengikuti format Inggris ('December 1, 2026'), sama dengan
    format_date di app/shared/locale.py dari #177."""
    assert created_text(DIBUAT, ReportLanguage.EN) == "Created December 1, 2026"


# --- AC1: dua enum bahasa ----------------------------------------------------------------------


def test_enum_bahasa_laporan_dan_akun_berisi_nilai_yang_sama():
    """Edge: AC1 hanya en dan id. Selama ReportLanguage (#178) dan Language (#177) belum
    disatukan, bahasa akun harus selalu bisa dipakai sebagai bahasa laporan."""
    assert {bahasa.value for bahasa in ReportLanguage} == {bahasa.value for bahasa in Language}
