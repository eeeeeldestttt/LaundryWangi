from datetime import timedelta, timezone
import os

WIB = timezone(timedelta(hours=7))
FORMAT_WAKTU = "%Y-%m-%d %H:%M"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR", BASE_DIR)
FILE_CSV = os.path.join(DATA_DIR, "data_laundry.csv")
FILE_KODE = os.path.join(DATA_DIR, "kode_terakhir.txt")
FILE_KUNCI = os.path.join(DATA_DIR, "data_laundry.lock")

SECRET_KEY = os.environ.get("SECRET_KEY", "ganti-kunci-rahasia-laundry-bwi")
PIN_ADMIN = os.environ.get("PIN_ADMIN", "1234")
BASE_URL = os.environ.get(
    "BASE_URL", "https://andrewpiton.pythonanywhere.com"
).rstrip("/")

KOLOM = [
    "kode",
    "nama",
    "wa",
    "berat",
    "layanan",
    "total",
    "status",
    "waktu_masuk",
    "estimasi_selesai",
    "jumlah",
    "catatan",
    "metode_bayar",
    "status_bayar",
    "waktu_bayar",
    "riwayat",
]

HARI_PENGINGAT = 3
METODE_BAYAR = ["Tunai", "QRIS", "Transfer"]
PER_HALAMAN_ADMIN = 10
PER_HALAMAN_PUBLIK = 8
MAKS_PCS = 500
MAKS_CATATAN = 200

LAYANAN = {
    "Reguler": {
        "label": "Reguler (2 Hari)",
        "harga": 6000,
        "durasi": timedelta(days=2),
    },
    "Kilat": {
        "label": "Kilat (1 Hari)",
        "harga": 9000,
        "durasi": timedelta(days=1),
    },
    "Express": {
        "label": "Express (6 Jam)",
        "harga": 15000,
        "durasi": timedelta(hours=6),
    },
}

ALUR_STATUS = ["Dicuci", "Dijemur/Setrika", "Siap Diambil", "Sudah Diambil"]

# Palet Lautan Dalam (Kontras tinggi di atas #0A192F)
BADGE_STYLE = {
    "Dicuci": "bg-sky-950/80 text-sky-300 border-sky-500/40",
    "Dijemur/Setrika": "bg-amber-950/70 text-amber-300 border-amber-500/40",
    "Siap Diambil": "bg-teal-950/80 text-teal-300 border-teal-400/50",
    "Sudah Diambil": "bg-slate-900 text-slate-300 border-slate-600/50",
}
BADGE_LUNAS = "bg-teal-950/80 text-teal-300 border-teal-400/50"
BADGE_BELUM = "bg-rose-950/80 text-rose-300 border-rose-500/40"