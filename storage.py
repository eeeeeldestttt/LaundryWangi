from contextlib import contextmanager
import csv
from datetime import datetime
import os
import tempfile
import threading
from urllib.parse import quote

from flask import url_for
from config import (
    ALUR_STATUS,
    BASE_URL,
    DATA_DIR,
    FILE_CSV,
    FILE_KODE,
    FILE_KUNCI,
    FORMAT_WAKTU,
    KOLOM,
    LAYANAN,
    MAKS_CATATAN,
    MAKS_PCS,
    METODE_BAYAR,
    WIB,
)

try:
    import fcntl
except ImportError:
    fcntl = None

_kunci_thread = threading.RLock()


@contextmanager
def kunci_data():
    """Kunci proses baca -> ubah -> tulis agar dua kasir tidak saling menimpa."""
    with _kunci_thread:
        if fcntl is None:
            yield
            return
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(FILE_KUNCI, "a", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)


def _tulis_atomik(path, isi_fn, **opsi_open):
    """Menulis ke berkas sementara lalu mengganti berkas utama secara atomik."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, sementara = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", **opsi_open) as f:
            isi_fn(f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(sementara, path)
    except BaseException:
        if os.path.exists(sementara):
            os.remove(sementara)
        raise


def lengkapi(mentah):
    d = {}
    for k in KOLOM:
        nilai = mentah.get(k)
        nilai = "" if nilai is None else str(nilai)
        d[k] = nilai if k == "catatan" else nilai.strip()
    if not d["status_bayar"]:
        d["status_bayar"] = "Belum Lunas"
    status = {s.lower(): s for s in ALUR_STATUS}
    d["status"] = status.get(d["status"].lower(), ALUR_STATUS[0])
    return d


def baca_data():
    if not os.path.exists(FILE_CSV):
        return []
    with open(FILE_CSV, newline="", encoding="utf-8") as f:
        return [lengkapi(baris) for baris in csv.DictReader(f)]


def tulis_data(baris):
    def isi(f):
        penulis = csv.DictWriter(f, fieldnames=KOLOM)
        penulis.writeheader()
        penulis.writerows(baris)

    _tulis_atomik(FILE_CSV, isi, newline="")


def cari_nota(data, kode):
    return next((d for d in data if d["kode"] == kode), None)


def nomor_kode(kode):
    try:
        return int(kode.split("-")[1])
    except (IndexError, ValueError):
        return 0


def buat_kode_nota(data):
    terakhir = max((nomor_kode(d["kode"]) for d in data), default=0)
    try:
        with open(FILE_KODE, encoding="utf-8") as f:
            terakhir = max(terakhir, int(f.read().strip()))
    except (OSError, ValueError):
        pass
    baru = terakhir + 1
    _tulis_atomik(FILE_KODE, lambda f: f.write(str(baru)))
    return f"LND-{baru:03d}"


def baca_riwayat(d):
    hasil = []
    for bagian in d["riwayat"].split("|"):
        if bagian:
            status, _, waktu = bagian.partition("@")
            hasil.append((status, waktu))
    if not hasil:
        idx = ALUR_STATUS.index(d["status"])
        hasil = [
            (s, d["waktu_masuk"] if i == 0 else "")
            for i, s in enumerate(ALUR_STATUS[: idx + 1])
        ]
    return hasil


def tambah_riwayat(d, status, waktu):
    riwayat = baca_riwayat(d)
    riwayat.append((status, waktu))
    d["riwayat"] = "|".join(f"{s}@{w}" for s, w in riwayat)


def waktu_sekarang():
    return datetime.now(WIB)


def parse_waktu(teks):
    try:
        return datetime.strptime(teks, FORMAT_WAKTU).replace(tzinfo=WIB)
    except (ValueError, TypeError):
        return None


def hitung_total(berat, jenis):
    return int(round(berat * LAYANAN[jenis]["harga"]))


def label_layanan(jenis):
    return LAYANAN.get(jenis, {"label": jenis})["label"]


def hanya_angka(teks):
    return "".join(c for c in teks if c.isdigit())


def format_rupiah(angka):
    n = int(float(angka))
    tanda = "-" if n < 0 else ""
    return f"{tanda}Rp{abs(n):,}".replace(",", ".")


def format_waktu_indo(teks):
    try:
        return datetime.strptime(teks, FORMAT_WAKTU).strftime("%d %b, %H:%M")
    except (ValueError, TypeError):
        return teks


def samarkan_wa(nomor):
    angka = hanya_angka(nomor)
    if len(angka) <= 8:
        return "*" * len(angka)
    return angka[:4] + "*" * (len(angka) - 8) + angka[-4:]


def samarkan_nama(nama):
    bagian = nama.strip().split()
    if len(bagian) <= 1:
        return nama.strip()
    return f"{bagian[0]} {bagian[1][0].upper()}."


def link_lacak(kode):
    if BASE_URL:
        return BASE_URL + url_for("publik.pelanggan", kode=kode)
    return url_for("publik.pelanggan", kode=kode, _external=True)


def buat_link_wa(nota, hari_menunggu=None):
    no_hp = nota["wa"]
    if no_hp.startswith("0"):
        no_hp = "62" + no_hp[1:]

    if nota["status_bayar"] == "Lunas":
        info_bayar = f"Lunas ({nota['metode_bayar']})"
    else:
        info_bayar = f"BELUM LUNAS, tagihan {format_rupiah(nota['total'])}"
    rincian = f"{nota['layanan']}, {nota['berat']} kg"
    if nota["jumlah"]:
        rincian += f", {nota['jumlah']} pcs"

    if hari_menunggu is not None:
        pesan = (
            f"Halo *{nota['nama']}*,\nCucian Anda (nota *{nota['kode']}*) sudah"
            f" siap diambil sejak {hari_menunggu} hari lalu. Mohon segera diambil"
            f" ya.\nPembayaran: *{info_bayar}*\nLacak nota:"
            f" {link_lacak(nota['kode'])}\nTerima kasih."
        )
    else:
        pesan = (
            f"Halo *{nota['nama']}*,\nCucian Anda dengan kode nota"
            f" *{nota['kode']}* ({rincian}) saat ini"
            f" berstatus: *{nota['status'].upper()}*.\nTotal biaya:"
            f" *{format_rupiah(nota['total'])}*\nPembayaran: *{info_bayar}*\nLacak"
            f" progres cucian: {link_lacak(nota['kode'])}\nTerima kasih."
        )
    return f"https://wa.me/{no_hp}?text={quote(pesan)}"


def rekap_harian(data, tanggal):
    masuk = [d for d in data if d["waktu_masuk"].startswith(tanggal)]
    per_metode = {m: {"metode": m, "jumlah": 0, "total": 0} for m in METODE_BAYAR}
    for d in data:
        if d["status_bayar"] == "Lunas" and d["waktu_bayar"].startswith(tanggal):
            baris = per_metode.setdefault(
                d["metode_bayar"],
                {"metode": d["metode_bayar"] or "Lainnya", "jumlah": 0, "total": 0},
            )
            baris["jumlah"] += 1
            baris["total"] += int(float(d["total"]))
    belum = [d for d in data if d["status_bayar"] != "Lunas"]
    return {
        "nota": len(masuk),
        "berat": round(sum(float(d["berat"]) for d in masuk), 1),
        "nilai": sum(int(float(d["total"])) for d in masuk),
        "per_metode": list(per_metode.values()),
        "uang_masuk": sum(m["total"] for m in per_metode.values()),
        "belum_n": len(belum),
        "belum_total": sum(int(float(d["total"])) for d in belum),
    }


def validasi_form(form, jumlah_wajib):
    nama = form.get("nama", "").strip()
    wa = hanya_angka(form.get("wa", ""))
    jenis = form.get("layanan", "")
    jumlah_teks = form.get("jumlah", "").strip()
    catatan = " ".join(form.get("catatan", "").split())

    try:
        berat = float(form.get("berat", "0").replace(",", "."))
    except ValueError:
        berat = 0

    jumlah = ""
    if jumlah_teks:
        if jumlah_teks.isdigit() and 1 <= int(jumlah_teks) <= MAKS_PCS:
            jumlah = str(int(jumlah_teks))
        else:
            return f"Jumlah pakaian harus angka 1 sampai {MAKS_PCS}.", None

    galat = None
    if not nama:
        galat = "Nama tidak boleh kosong."
    elif len(nama) > 60:
        galat = "Nama maksimal 60 karakter."
    elif not (9 <= len(wa) <= 15):
        galat = "Nomor WA harus 9 sampai 15 digit angka."
    elif not (0 < berat <= 100):
        galat = "Berat harus lebih dari 0 dan maksimal 100 kg."
    elif jenis not in LAYANAN:
        galat = "Jenis layanan tidak valid."
    elif jumlah_wajib and not jumlah:
        galat = "Jumlah pakaian wajib diisi untuk menghindari sengketa."
    elif len(catatan) > MAKS_CATATAN:
        galat = f"Catatan maksimal {MAKS_CATATAN} karakter."
    if galat:
        return galat, None
    return None, {
        "nama": nama,
        "wa": wa,
        "berat": round(berat, 1),
        "layanan": jenis,
        "jumlah": jumlah,
        "catatan": catatan,
    }