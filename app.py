"""
Sistem Pendaftaran & Penjadwalan Laundry Kiloan Mahasiswa
Aplikasi web berbasis Flask, data disimpan dalam file CSV (Siap Deploy ke Render).

Halaman:
    /             -> Papan Pantau Publik (Antrean & Info Harga)
    /pelanggan    -> Halaman Pelanggan (Lacak Nota, Progres, Pembayaran)
    /admin        -> Halaman Admin / Kasir (Perlu PIN): cari, filter, bayar, edit
    /admin/rekap  -> Rekap Harian (pembayaran per metode, selisih kas)

Data: data_laundry.csv (bisa dibuka di Excel). File lama dengan 9 kolom tetap
terbaca; kolom baru diisi otomatis saat ada nota yang disimpan.

Environment variable (opsional):
    SECRET_KEY, PIN_ADMIN, BASE_URL (mis. https://laundrywangi.onrender.com),
    DATA_DIR (folder penyimpanan CSV, mis. /var/data di Render Persistent Disk)
"""

import csv
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import wraps
import math
import os
import tempfile
import threading
from urllib.parse import quote

try:
  import fcntl  # kunci antar-proses (Linux/Mac, termasuk Render)
except ImportError:  # Windows: cukup kunci antar-thread
  fcntl = None

from flask import (
    Flask,
    flash,
    redirect,
    render_template_string,
    request,
    session,
    url_for,
)
from werkzeug.middleware.proxy_fix import ProxyFix

app = Flask(__name__)
# Di Render aplikasi berjalan di belakang proxy; ini membuat link https benar.
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)
app.secret_key = os.environ.get(
    "SECRET_KEY", "ganti-kunci-rahasia-laundry-bwi"
)
PIN_ADMIN = os.environ.get("PIN_ADMIN", "1234")

# Zona waktu WIB (UTC+7) agar jam sesuai dengan Banyuwangi saat di-deploy ke server cloud
WIB = timezone(timedelta(hours=7))
FORMAT_WAKTU = "%Y-%m-%d %H:%M"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR", BASE_DIR)
FILE_CSV = os.path.join(DATA_DIR, "data_laundry.csv")
FILE_KODE = os.path.join(DATA_DIR, "kode_terakhir.txt")  # penghitung nomor nota
FILE_KUNCI = os.path.join(DATA_DIR, "data_laundry.lock")
BASE_URL = os.environ.get("BASE_URL", "").rstrip("/")

# 9 kolom pertama sama dengan file CSV lama.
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

HARI_PENGINGAT = 3  # cucian "Siap Diambil" lebih dari ini ditandai untuk diingatkan
METODE_BAYAR = ["Tunai", "QRIS", "Transfer"]
PER_HALAMAN = 15  # jumlah nota per halaman di panel admin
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
BADGE_STYLE = {
    "Dicuci": "bg-rose-500/10 text-rose-400 border-rose-500/30",
    "Dijemur/Setrika": "bg-amber-500/10 text-amber-400 border-amber-500/30",
    "Siap Diambil": "bg-emerald-500/10 text-emerald-400 border-emerald-500/30",
    "Sudah Diambil": "bg-slate-700/30 text-slate-400 border-slate-600/30",
}
BADGE_LUNAS = "bg-emerald-500/10 text-emerald-400 border-emerald-500/30"
BADGE_BELUM = "bg-rose-500/10 text-rose-400 border-rose-500/30"


# ----------------------------------------------------------------------
# Penyimpanan CSV: baca bebas, tulis atomik di bawah kunci
# ----------------------------------------------------------------------
_kunci_thread = threading.RLock()


@contextmanager
def kunci_data():
  """Kunci untuk proses baca -> ubah -> tulis, supaya dua kasir tidak saling menimpa."""
  with _kunci_thread:
    if fcntl is None:
      yield
      return
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(FILE_KUNCI, "a") as f:
      fcntl.flock(f, fcntl.LOCK_EX)
      try:
        yield
      finally:
        fcntl.flock(f, fcntl.LOCK_UN)


def _tulis_atomik(path, isi_fn, **opsi_open):
  """Tulis ke file sementara lalu ganti file asli, sehingga tidak pernah setengah tertulis."""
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
  """Menormalkan satu baris CSV (kolom hilang diisi default; baris CSV lama tetap valid)."""
  d = {}
  for k in KOLOM:
    nilai = mentah.get(k)
    nilai = "" if nilai is None else str(nilai)  # angka dari form -> teks, seperti isi CSV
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
  """Nomor berikutnya. Tidak memakai ulang nomor nota yang sudah dihapus."""
  terakhir = max((nomor_kode(d["kode"]) for d in data), default=0)
  try:
    with open(FILE_KODE, encoding="utf-8") as f:
      terakhir = max(terakhir, int(f.read().strip()))
  except (OSError, ValueError):
    pass
  baru = terakhir + 1
  _tulis_atomik(FILE_KODE, lambda f: f.write(str(baru)))
  return f"LND-{baru:03d}"


# ----------------------------------------------------------------------
# Riwayat status: disimpan dalam satu kolom, "Status@waktu|Status@waktu"
# ----------------------------------------------------------------------
def baca_riwayat(d):
  hasil = []
  for bagian in d["riwayat"].split("|"):
    if bagian:
      status, _, waktu = bagian.partition("@")
      hasil.append((status, waktu))
  if not hasil:  # nota lama: hanya waktu masuk yang diketahui
    idx = ALUR_STATUS.index(d["status"])
    hasil = [
        (s, d["waktu_masuk"] if i == 0 else "")
        for i, s in enumerate(ALUR_STATUS[: idx + 1])
    ]
  return hasil


def tambah_riwayat(d, status, waktu):
  riwayat = baca_riwayat(d)  # panggil sebelum d["status"] diganti
  riwayat.append((status, waktu))
  d["riwayat"] = "|".join(f"{s}@{w}" for s, w in riwayat)


# ----------------------------------------------------------------------
# Fungsi Bantu: Waktu, Format & Privasi
# ----------------------------------------------------------------------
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


@app.template_filter("rupiah")
def rupiah(angka):
  n = int(float(angka))
  tanda = "-" if n < 0 else ""
  return f"{tanda}Rp{abs(n):,}".replace(",", ".")


@app.template_filter("waktu_indo")
def format_waktu(teks):
  try:
    return datetime.strptime(teks, FORMAT_WAKTU).strftime("%d %b, %H:%M")
  except (ValueError, TypeError):
    return teks


def samarkan_wa(nomor):
  angka = hanya_angka(nomor)
  if len(angka) <= 8:
    return "•" * len(angka)
  return angka[:4] + "•" * (len(angka) - 8) + angka[-4:]


def samarkan_nama(nama):
  bagian = nama.strip().split()
  if len(bagian) <= 1:
    return nama.strip()
  return f"{bagian[0]} {bagian[1][0].upper()}."


def link_lacak(kode):
  """Link halaman lacak nota untuk pelanggan (dipakai di pesan WhatsApp)."""
  if BASE_URL:
    return BASE_URL + url_for("pelanggan", kode=kode)
  return url_for("pelanggan", kode=kode, _external=True)


def buat_link_wa(nota, hari_menunggu=None):
  """Membuat link wa.me. Jika hari_menunggu diisi, pesannya berupa pengingat."""
  no_hp = nota["wa"]
  if no_hp.startswith("0"):
    no_hp = "62" + no_hp[1:]

  if nota["status_bayar"] == "Lunas":
    info_bayar = f"Lunas ({nota['metode_bayar']})"
  else:
    info_bayar = f"BELUM LUNAS, tagihan {rupiah(nota['total'])}"
  rincian = f"{nota['layanan']}, {nota['berat']} kg"
  if nota["jumlah"]:
    rincian += f", {nota['jumlah']} pcs"

  if hari_menunggu is not None:
    pesan = (
        f"Halo *{nota['nama']}* \nCucian Anda (nota *{nota['kode']}*) sudah"
        f" siap diambil sejak {hari_menunggu} hari lalu. Mohon segera diambil"
        f" ya.\nPembayaran: *{info_bayar}*\nLacak nota:"
        f" {link_lacak(nota['kode'])}\nTerima kasih! "
    )
  else:
    pesan = (
        f"Halo *{nota['nama']}* \nCucian Anda dengan kode nota"
        f" *{nota['kode']}* ({rincian}) saat ini"
        f" berstatus: *{nota['status'].upper()}*.\nTotal biaya:"
        f" *{rupiah(nota['total'])}*\nPembayaran: *{info_bayar}*\nLacak"
        f" progres cucian: {link_lacak(nota['kode'])}\nTerima kasih! "
    )
  return f"https://wa.me/{no_hp}?text={quote(pesan)}"


def wajib_admin(f):
  @wraps(f)
  def decorated(*args, **kwargs):
    if not session.get("admin"):
      return redirect(url_for("login_admin"))
    return f(*args, **kwargs)

  return decorated


def rekap_harian(data, tanggal):
  """Ringkasan satu hari (tanggal 'YYYY-MM-DD'): nota masuk & uang yang diterima."""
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
  """Memeriksa isian nota. Mengembalikan (pesan_galat, nilai_bersih)."""
  nama = form.get("nama", "").strip()
  wa = hanya_angka(form.get("wa", ""))
  jenis = form.get("layanan", "")
  jumlah_teks = form.get("jumlah", "").strip()
  catatan = " ".join(form.get("catatan", "").split())  # rapikan spasi & baris baru

  try:
    berat = float(form.get("berat", "0").replace(",", "."))
  except ValueError:
    berat = 0

  jumlah = ""
  if jumlah_teks:
    if jumlah_teks.isdigit() and 1 <= int(jumlah_teks) <= MAKS_PCS:
      jumlah = str(int(jumlah_teks))
    else:
      return f"Jumlah pakaian harus angka 1-{MAKS_PCS}.", None

  galat = None
  if not nama:
    galat = "Nama tidak boleh kosong."
  elif len(nama) > 60:
    galat = "Nama maksimal 60 karakter."
  elif not (9 <= len(wa) <= 15):
    galat = "Nomor WA harus 9-15 digit angka."
  elif not (0 < berat <= 100):
    galat = "Berat harus lebih dari 0 dan maksimal 100 kg."
  elif jenis not in LAYANAN:
    galat = "Jenis layanan tidak valid."
  elif jumlah_wajib and not jumlah:
    galat = "Jumlah pakaian wajib diisi (untuk menghindari sengketa)."
  elif len(catatan) > MAKS_CATATAN:
    galat = f"Catatan maksimal {MAKS_CATATAN} karakter."
  if galat:
    return galat, None
  return None, {
      "nama": nama, "wa": wa, "berat": round(berat, 1), "layanan": jenis,
      "jumlah": jumlah, "catatan": catatan,
  }

# ----------------------------------------------------------------------
# Base Template (Onyx Dark Minimalist + Navigasi)
# ----------------------------------------------------------------------

BASE_HTML = """
<!doctype html>
<html lang="id" class="dark">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{{ judul }} - Laundry Kiloan Mahasiswa</title>
  {% if refresh %}<meta http-equiv="refresh" content="30">{% endif %}
  <script src="https://cdn.tailwindcss.com"></script>
</head>
<body class="bg-[#0B0E14] text-slate-200 min-h-screen flex flex-col font-sans antialiased">

  <!-- Navbar -->
  <header class="bg-[#12161F]/90 backdrop-blur border-b border-slate-800/80 sticky top-0 z-50">
    <div class="max-w-5xl mx-auto px-4 md:px-8 h-16 flex items-center justify-between gap-2">
      <a href="{{ url_for('papan') }}" class="flex items-center gap-2.5 shrink-0">
        <span class="text-2xl">🧺</span>
        <div>
          <span class="font-bold text-white tracking-tight block leading-none">LaundryKilat</span>
          <span class="text-[10px] uppercase tracking-widest text-cyan-400 font-semibold">Mahasiswa Hub</span>
        </div>
      </a>

      <nav class="flex items-center gap-1.5 sm:gap-2 text-xs sm:text-sm">
        <a href="{{ url_for('papan') }}"
           class="px-3 py-1.5 rounded-lg transition {{ 'bg-cyan-500/10 text-cyan-400 font-semibold border border-cyan-500/20' if aktif == 'papan' else 'text-slate-400 hover:text-white' }}">
          Papan Antrean
        </a>
        <a href="{{ url_for('pelanggan') }}"
           class="px-3 py-1.5 rounded-lg transition {{ 'bg-cyan-500/10 text-cyan-400 font-semibold border border-cyan-500/20' if aktif == 'pelanggan' else 'text-slate-400 hover:text-white' }}">
          Cek Nota Pelanggan
        </a>
        {% if session.get('admin') %}
          <a href="{{ url_for('admin') }}"
             class="px-3 py-1.5 rounded-lg transition {{ 'bg-cyan-500/10 text-cyan-400 font-semibold border border-cyan-500/20' if aktif == 'admin' else 'text-slate-400 hover:text-white' }}">
            Panel Admin
          </a>
          <a href="{{ url_for('rekap') }}"
             class="px-3 py-1.5 rounded-lg transition {{ 'bg-cyan-500/10 text-cyan-400 font-semibold border border-cyan-500/20' if aktif == 'rekap' else 'text-slate-400 hover:text-white' }}">
            Rekap Harian
          </a>
          <a href="{{ url_for('keluar') }}"
             class="px-2.5 py-1.5 rounded-lg text-rose-400 hover:bg-rose-500/10 transition font-medium">
            Keluar
          </a>
        {% else %}
          <a href="{{ url_for('login_admin') }}"
             class="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 font-medium transition border border-slate-700 {{ 'ring-1 ring-cyan-500' if aktif == 'login' else '' }}">
            Admin
          </a>
        {% endif %}
      </nav>
    </div>
  </header>

  <!-- Konten Utama -->
  <main class="max-w-5xl w-full mx-auto p-4 md:p-8 flex-1 space-y-6">
    {% for kategori, isi in get_flashed_messages(with_categories=true) %}
      <div class="px-4 py-3 rounded-xl text-sm border {{ 'bg-rose-500/10 border-rose-500/30 text-rose-300' if kategori == 'galat' else 'bg-emerald-500/10 border-emerald-500/30 text-emerald-300' }}">
        {{ isi }}
      </div>
    {% endfor %}

    {{ isi_halaman | safe }}
  </main>

  <footer class="border-t border-slate-800/60 py-5 text-center text-xs text-slate-500">
    Sistem Pendaftaran & Penjadwalan Laundry Kiloan Mahasiswa • Banyuwangi
  </footer>
</body>
</html>
"""

# ----------------------------------------------------------------------
# 1. HALAMAN PUBLIK: PAPAN PANTAU ANTREAN
# ----------------------------------------------------------------------

HALAMAN_PAPAN = """
<div class="bg-gradient-to-br from-[#12161F] to-[#0E131D] p-6 md:p-8 rounded-2xl border border-slate-800/80 shadow-xl flex flex-col md:flex-row justify-between items-start md:items-center gap-6">
  <div class="space-y-1.5">
    <span class="px-2.5 py-0.5 rounded-full text-xs font-semibold bg-cyan-500/10 text-cyan-400 border border-cyan-500/20">Auto-Refresh 30 Detik</span>
    <h1 class="text-2xl md:text-3xl font-bold text-white">Papan Pantau Antrean Cucian</h1>
    <p class="text-sm text-slate-400">Nama dan nomor WhatsApp disamarkan demi menjaga privasi mahasiswa.</p>
  </div>
  <a href="{{ url_for('pelanggan') }}"
     class="bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-bold px-5 py-3 rounded-xl text-sm transition shadow-lg shadow-cyan-500/20 shrink-0">
    🔍 Lacak Detail Nota Saya →
  </a>
</div>

<!-- Kartu Daftar Harga & Estimasi -->
<div class="grid grid-cols-1 md:grid-cols-3 gap-4">
  {% for k, v in layanan.items() %}
  <div class="bg-[#12161F] p-4 rounded-xl border border-slate-800/80 flex justify-between items-center">
    <div>
      <p class="text-xs text-slate-400">Paket Layanan</p>
      <p class="font-semibold text-white text-sm mt-0.5">{{ v.label }}</p>
    </div>
    <span class="text-cyan-400 font-bold text-base">{{ v.harga|rupiah }}<span class="text-xs text-slate-500 font-normal">/kg</span></span>
  </div>
  {% endfor %}
</div>

<!-- Tabel Antrean Aktif -->
<div class="bg-[#12161F] rounded-2xl border border-slate-800/80 shadow-xl overflow-hidden">
  <div class="p-5 border-b border-slate-800/80 flex justify-between items-center">
    <h2 class="font-bold text-white text-base">📋 Antrean Sedang Diproses & Siap Diambil</h2>
    <span class="text-xs text-slate-400">{{ daftar|length }} cucian aktif</span>
  </div>
  <div class="overflow-x-auto">
    <table class="w-full text-left border-collapse">
      <thead>
        <tr class="bg-[#0B0E14]/60 text-slate-400 text-xs uppercase tracking-wider border-b border-slate-800">
          <th class="py-3.5 px-5">Kode Nota</th>
          <th class="py-3.5 px-5">Pelanggan</th>
          <th class="py-3.5 px-5">No. WA</th>
          <th class="py-3.5 px-5">Layanan</th>
          <th class="py-3.5 px-5">Estimasi Selesai</th>
          <th class="py-3.5 px-5">Status</th>
        </tr>
      </thead>
      <tbody class="divide-y divide-slate-800/60 text-sm">
        {% for n in daftar %}
        <tr class="hover:bg-slate-800/30 transition">
          <td class="py-4 px-5 font-mono font-bold text-cyan-400">
            <a href="{{ url_for('pelanggan', kode=n.kode) }}" class="hover:underline">{{ n.kode }}</a>
          </td>
          <td class="py-4 px-5 font-medium text-white">{{ n.nama_samar }}</td>
          <td class="py-4 px-5 font-mono text-xs text-slate-400">{{ n.wa_samar }}</td>
          <td class="py-4 px-5 text-slate-300">{{ n.layanan_label }}</td>
          <td class="py-4 px-5 text-slate-300 text-xs">{{ n.estimasi }}</td>
          <td class="py-4 px-5">
            <span class="px-3 py-1 rounded-full text-xs font-medium border {{ n.badge }}">{{ n.status }}</span>
          </td>
        </tr>
        {% else %}
        <tr>
          <td colspan="6" class="py-10 text-center text-slate-500 text-sm">Belum ada antrean cucian aktif saat ini.</td>
        </tr>
        {% endfor %}
      </tbody>
    </table>
  </div>
</div>
"""

# ----------------------------------------------------------------------
# 2. HALAMAN PELANGGAN (LACAK NOTA, PROGRES & PEMBAYARAN)
# ----------------------------------------------------------------------

HALAMAN_PELANGGAN = """
<div class="max-w-2xl mx-auto space-y-6">
  <!-- Kotak Pencarian Nota -->
  <div class="bg-[#12161F] p-6 md:p-8 rounded-2xl border border-slate-800/80 shadow-xl">
    <span class="text-xs font-semibold uppercase tracking-wider text-cyan-400">Portal Pelanggan</span>
    <h1 class="text-2xl font-bold text-white mt-1">Cek Status & Estimasi Selesai</h1>
    <p class="text-sm text-slate-400 mt-1 mb-5">Masukkan kode nota yang diberikan kasir untuk melihat progres cucian dan rincian biaya.</p>

    <form method="get" action="{{ url_for('pelanggan') }}" class="flex gap-2.5">
      <input type="text" name="kode" value="{{ kode }}" placeholder="Contoh: LND-001" required
             class="flex-1 bg-[#0B0E14] border border-slate-700 rounded-xl px-4 py-3 text-sm font-mono uppercase text-white focus:outline-none focus:border-cyan-500">
      <button type="submit"
              class="bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-bold px-6 py-3 rounded-xl text-sm transition cursor-pointer">
        Cek Nota
      </button>
    </form>
  </div>

  {% if kode and not nota %}
  <div class="bg-rose-500/10 border border-rose-500/30 text-rose-300 p-5 rounded-2xl text-center text-sm">
    Kode nota <b class="font-mono">{{ kode }}</b> tidak ditemukan. Pastikan penulisan kode sudah benar.
  </div>
  {% endif %}

  {% if nota %}
  <!-- Kartu Detail Nota Pelanggan -->
  <div class="bg-[#12161F] rounded-2xl border border-slate-800/80 shadow-xl overflow-hidden">
    <div class="p-6 border-b border-slate-800/80 flex flex-wrap justify-between items-center gap-4 bg-[#0E121A]">
      <div>
        <span class="text-xs text-slate-400 block">Kode Nota Cucian</span>
        <span class="text-2xl font-mono font-bold text-cyan-400">{{ nota.kode }}</span>
      </div>
      <span class="px-3.5 py-1.5 rounded-full text-xs font-semibold border {{ nota.badge }}">
        {{ nota.status }}
      </span>
    </div>

    <!-- Stepper Visual Progres Cucian (dengan waktu tiap tahap) -->
    <div class="p-6 border-b border-slate-800/80">
      <p class="text-xs font-semibold uppercase tracking-wider text-slate-400 mb-4">Progres Pengerjaan</p>
      <div class="grid grid-cols-4 gap-2">
        {% for tahap in alur %}
          {% set aktif_tahap = loop.index0 <= nota.step_idx %}
          <div class="space-y-2">
            <div class="h-2 rounded-full {{ 'bg-cyan-400 shadow-sm shadow-cyan-400/50' if aktif_tahap else 'bg-slate-800' }}"></div>
            <p class="text-[11px] sm:text-xs font-medium {{ 'text-white' if aktif_tahap else 'text-slate-500' }}">
              {{ loop.index }}. {{ tahap }}
            </p>
            {% if aktif_tahap %}
            <p class="text-[10px] sm:text-[11px] text-slate-400">{{ riwayat.get(tahap, '')|waktu_indo }}</p>
            {% endif %}
          </div>
        {% endfor %}
      </div>
    </div>

    <!-- Rincian Informasi Nota -->
    <div class="p-6 grid grid-cols-2 gap-y-4 gap-x-6 text-sm">
      <div>
        <span class="text-xs text-slate-400 block">Nama Pelanggan</span>
        <span class="font-semibold text-white">{{ nota.nama_samar }}</span>
      </div>
      <div>
        <span class="text-xs text-slate-400 block">Nomor WhatsApp</span>
        <span class="font-mono text-slate-300">{{ nota.wa_samar }}</span>
      </div>
      <div>
        <span class="text-xs text-slate-400 block">Waktu Masuk</span>
        <span class="text-slate-200">{{ nota.waktu_masuk|waktu_indo }}</span>
      </div>
      <div>
        <span class="text-xs text-slate-400 block">Estimasi Selesai</span>
        <span class="font-semibold text-emerald-400">{{ nota.estimasi_selesai|waktu_indo }}</span>
      </div>
      <div>
        <span class="text-xs text-slate-400 block">Paket & Berat</span>
        <span class="text-slate-200">{{ nota.layanan_label }} • <b>{{ nota.berat }} kg</b>{% if nota.jumlah %} • <b>{{ nota.jumlah }} pcs</b>{% endif %}</span>
      </div>
      <div>
        <span class="text-xs text-slate-400 block">Total Biaya</span>
        <span class="text-lg font-bold text-cyan-400">{{ nota.total|rupiah }}</span>
      </div>
      {% if nota.catatan %}
      <div class="col-span-2">
        <span class="text-xs text-slate-400 block">Catatan Cucian</span>
        <span class="text-slate-200">{{ nota.catatan }}</span>
      </div>
      {% endif %}
      <div class="col-span-2">
        <span class="text-xs text-slate-400 block mb-1">Pembayaran</span>
        {% if nota.status_bayar == 'Lunas' %}
        <span class="px-3 py-1 rounded-full text-xs font-semibold border {{ badge_lunas }}">Lunas • {{ nota.metode_bayar }}{% if nota.waktu_bayar %} • {{ nota.waktu_bayar|waktu_indo }}{% endif %}</span>
        {% else %}
        <span class="px-3 py-1 rounded-full text-xs font-semibold border {{ badge_belum }}">Belum Lunas</span>
        <span class="text-xs text-slate-400 ml-2">Bayar saat mengambil cucian (tunai, QRIS, atau transfer).</span>
        {% endif %}
      </div>
    </div>

    {% if nota.status == 'Siap Diambil' %}
    <div class="px-6 py-4 bg-emerald-500/10 border-t border-emerald-500/20 text-emerald-300 text-xs sm:text-sm">
      ✅ <b>Cucian Anda sudah siap!</b> Silakan datang ke outlet dengan menunjukkan kode nota <b>{{ nota.kode }}</b>.
    </div>
    {% endif %}
  </div>
  {% endif %}
</div>
"""

# ----------------------------------------------------------------------
# 3. HALAMAN LOGIN & PANEL ADMIN
# ----------------------------------------------------------------------

HALAMAN_LOGIN = """
<div class="max-w-sm mx-auto mt-10 bg-[#12161F] p-6 md:p-8 rounded-2xl border border-slate-800/80 shadow-xl">
  <div class="text-center mb-6">
    <div class="w-12 h-12 bg-cyan-500/10 text-cyan-400 rounded-xl flex items-center justify-center mx-auto text-xl border border-cyan-500/20 mb-3">🔐</div>
    <h1 class="text-xl font-bold text-white">Login Admin / Kasir</h1>
    <p class="text-xs text-slate-400 mt-1">Masukkan PIN untuk mengelola data laundry</p>
  </div>
  <form method="post" class="space-y-4">
    <input type="password" name="pin" placeholder="Masukkan PIN" required autofocus
           class="w-full bg-[#0B0E14] border border-slate-700 rounded-xl px-4 py-3 text-center tracking-widest text-white focus:outline-none focus:border-cyan-500">
    <button type="submit" class="w-full bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-bold py-2.5 rounded-xl text-sm transition cursor-pointer">
      Masuk Panel Admin
    </button>
  </form>
</div>
"""

HALAMAN_ADMIN = """
<!-- Ringkasan Hari Ini -->
<div class="grid grid-cols-2 lg:grid-cols-4 gap-4">
  <div class="bg-[#12161F] p-5 rounded-2xl border border-slate-800/80">
    <p class="text-xs text-slate-400">Nota Masuk Hari Ini</p>
    <p class="text-2xl font-bold text-white mt-1">{{ ringkas.nota }} <span class="text-xs font-normal text-slate-500">nota</span></p>
    <p class="text-xs text-cyan-400 mt-1">{{ ringkas.berat }} kg</p>
  </div>
  <a href="{{ url_for('rekap') }}" class="bg-[#12161F] p-5 rounded-2xl border border-slate-800/80 hover:border-emerald-500/40 transition block">
    <p class="text-xs text-slate-400">Uang Diterima Hari Ini</p>
    <p class="text-2xl font-bold text-emerald-400 mt-1">{{ ringkas.uang_masuk|rupiah }}</p>
    <p class="text-xs text-slate-500 mt-1">Lihat rekap harian →</p>
  </a>
  <a href="{{ url_for('admin', filter='belum_lunas') }}" class="bg-[#12161F] p-5 rounded-2xl border border-slate-800/80 hover:border-rose-500/40 transition block">
    <p class="text-xs text-slate-400">Tagihan Belum Lunas</p>
    <p class="text-2xl font-bold text-rose-400 mt-1">{{ ringkas.belum_total|rupiah }}</p>
    <p class="text-xs text-slate-500 mt-1">{{ ringkas.belum_n }} nota</p>
  </a>
  <a href="{{ url_for('admin', filter='pengingat') }}" class="bg-[#12161F] p-5 rounded-2xl border border-slate-800/80 hover:border-amber-500/40 transition block">
    <p class="text-xs text-slate-400">Perlu Diingatkan</p>
    <p class="text-2xl font-bold text-amber-400 mt-1">{{ n_pengingat }} <span class="text-xs font-normal text-slate-500">nota</span></p>
    <p class="text-xs text-slate-500 mt-1">Siap diambil &gt; {{ hari_pengingat }} hari</p>
  </a>
</div>

<!-- Form Input Nota Baru -->
<div class="bg-[#12161F] p-6 rounded-2xl border border-slate-800/80 shadow-xl">
  <h2 class="text-sm font-semibold uppercase tracking-wider text-slate-400 mb-4">+ Buat Nota Cucian Baru</h2>
  <form method="post" action="{{ url_for('tambah_nota') }}" class="grid grid-cols-1 md:grid-cols-6 gap-3">
    <input name="nama" placeholder="Nama Mahasiswa" required maxlength="60"
           class="bg-[#0B0E14] border border-slate-700/80 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-cyan-500">
    <input name="wa" placeholder="No. WA (0812...)" required inputmode="numeric"
           class="bg-[#0B0E14] border border-slate-700/80 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-cyan-500">
    <input name="berat" type="number" step="0.1" min="0.1" max="100" placeholder="Berat (kg)" required
           class="bg-[#0B0E14] border border-slate-700/80 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-cyan-500">
    <input name="jumlah" type="number" min="1" max="{{ maks_pcs }}" placeholder="Jumlah pakaian (pcs)" required
           class="bg-[#0B0E14] border border-slate-700/80 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-cyan-500">
    <select name="layanan"
            class="bg-[#0B0E14] border border-slate-700/80 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-cyan-500">
      {% for k, v in layanan.items() %}
      <option value="{{ k }}">{{ v.label }} - {{ v.harga|rupiah }}/kg</option>
      {% endfor %}
    </select>
    <select name="bayar" title="Pembayaran"
            class="bg-[#0B0E14] border border-slate-700/80 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-cyan-500">
      <option value="">Bayar nanti</option>
      {% for m in metode_bayar %}
      <option value="{{ m }}">Lunas - {{ m }}</option>
      {% endfor %}
    </select>
    <input name="catatan" placeholder="Catatan (opsional): mis. kemeja putih ada noda di lengan" maxlength="{{ maks_catatan }}"
           class="md:col-span-5 bg-[#0B0E14] border border-slate-700/80 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-cyan-500">
    <button type="submit"
            class="bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-bold py-2.5 px-4 rounded-xl text-sm transition cursor-pointer">
      Simpan Nota
    </button>
  </form>
</div>

<!-- Tabel Manajemen Admin -->
<div class="bg-[#12161F] rounded-2xl border border-slate-800/80 shadow-xl overflow-hidden">
  <div class="p-5 border-b border-slate-800/80 flex flex-wrap justify-between items-center gap-3">
    <h2 class="font-bold text-white text-base">⚙️ Kelola Seluruh Data Cucian</h2>
    <div class="flex items-center gap-1.5 text-xs">
      {% for kunci, label in tab_filter %}
      <a href="{{ url_for('admin', filter=kunci, q=q or None) }}"
         class="px-3 py-1.5 rounded-lg border transition {{ 'bg-cyan-500/10 text-cyan-400 border-cyan-500/30 font-semibold' if filter_aktif == kunci else 'text-slate-400 border-slate-700 hover:text-white' }}">
        {{ label }}
      </a>
      {% endfor %}
      <span class="text-slate-500 ml-1">{{ total_hasil }} nota</span>
    </div>
  </div>
  <!-- Pencarian -->
  <form method="get" action="{{ url_for('admin') }}" class="px-5 py-3 border-b border-slate-800/80 flex flex-wrap gap-2 items-center">
    <input type="hidden" name="filter" value="{{ filter_aktif }}">
    <input type="search" name="q" value="{{ q }}" placeholder="Cari nama, kode nota, no. WA, atau catatan"
           class="flex-1 min-w-[200px] bg-[#0B0E14] border border-slate-700/80 rounded-xl px-4 py-2 text-sm text-white focus:outline-none focus:border-cyan-500">
    <button type="submit" class="bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-bold py-2 px-4 rounded-xl text-sm transition cursor-pointer">Cari</button>
    {% if q %}<a href="{{ url_for('admin', filter=filter_aktif) }}" class="text-xs text-slate-400 hover:text-white">✕ Hapus pencarian</a>{% endif %}
  </form>
  <div class="overflow-x-auto">
    <table class="w-full text-left border-collapse">
      <thead>
        <tr class="bg-[#0B0E14]/60 text-slate-400 text-xs uppercase tracking-wider border-b border-slate-800">
          <th class="py-3.5 px-4">Nota</th>
          <th class="py-3.5 px-4">Pelanggan & WA</th>
          <th class="py-3.5 px-4">Layanan & Berat</th>
          <th class="py-3.5 px-4">Total & Bayar</th>
          <th class="py-3.5 px-4">Status</th>
          <th class="py-3.5 px-4 text-right">Kontrol Admin</th>
        </tr>
      </thead>
      <tbody class="divide-y divide-slate-800/60 text-sm">
        {% for n in daftar %}
        <tr class="hover:bg-slate-800/30 transition">
          <td class="py-4 px-4">
            <span class="font-mono font-bold text-cyan-400">{{ n.kode }}</span>
            <div class="text-[11px] text-slate-500">Selesai: {{ n.estimasi }}</div>
          </td>
          <td class="py-4 px-4">
            <div class="font-medium text-white">{{ n.nama }}</div>
            <div class="text-xs font-mono text-emerald-400">{{ n.wa }}</div>
          </td>
          <td class="py-4 px-4">
            <div class="text-slate-200">{{ n.layanan_label }}</div>
            <div class="text-xs text-slate-400">{{ n.berat }} kg{% if n.jumlah %} • {{ n.jumlah }} pcs{% endif %}</div>
            {% if n.catatan %}<div class="text-[11px] text-slate-500 italic max-w-[200px]">{{ n.catatan }}</div>{% endif %}
          </td>
          <td class="py-4 px-4">
            <div class="font-semibold text-white">{{ n.total|rupiah }}</div>
            {% if n.lunas %}
            <span class="inline-block mt-1 px-2 py-0.5 rounded-full text-[11px] font-medium border {{ badge_lunas }}">Lunas • {{ n.metode_bayar }}</span>
            {% else %}
            <span class="inline-block mt-1 px-2 py-0.5 rounded-full text-[11px] font-medium border {{ badge_belum }}">Belum Lunas</span>
            {% endif %}
          </td>
          <td class="py-4 px-4">
            <span class="px-2.5 py-1 rounded-full text-xs font-medium border {{ n.badge }}">{{ n.status }}</span>
            {% if n.perlu_ingat %}
            <div class="text-[11px] text-amber-400 mt-1.5">⏰ {{ n.hari_menunggu }} hari belum diambil</div>
            {% endif %}
          </td>
          <td class="py-4 px-4">
            <div class="flex flex-wrap justify-end items-center gap-1.5">
              {% if n.berikutnya %}
              <form method="post" action="{{ url_for('ubah_status', kode=n.kode) }}" class="inline">
                <button type="submit" class="px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-cyan-500/15 text-cyan-300 hover:bg-cyan-500/25 border border-cyan-500/25 cursor-pointer">
                  → {{ n.berikutnya }}
                </button>
              </form>
              {% endif %}

              {% if n.lunas %}
              <form method="post" action="{{ url_for('batal_bayar', kode=n.kode) }}" class="inline"
                    onsubmit="return confirm('Batalkan pembayaran nota {{ n.kode }}?')">
                <button type="submit" title="Batalkan pembayaran (koreksi salah input)"
                        class="px-2 py-1.5 rounded-lg text-xs font-semibold bg-slate-700/30 text-slate-300 hover:bg-slate-700/50 border border-slate-600/30 cursor-pointer">
                  ↺ Bayar
                </button>
              </form>
              {% else %}
              <form method="post" action="{{ url_for('bayar_nota', kode=n.kode) }}" class="inline-flex gap-1">
                <select name="metode" title="Metode pembayaran"
                        class="bg-[#0B0E14] border border-slate-700/80 rounded-lg px-1.5 py-1 text-xs text-white focus:outline-none focus:border-cyan-500">
                  {% for m in metode_bayar %}<option value="{{ m }}">{{ m }}</option>{% endfor %}
                </select>
                <button type="submit" class="px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-emerald-500/15 text-emerald-300 hover:bg-emerald-500/25 border border-emerald-500/25 cursor-pointer">
                  Lunas
                </button>
              </form>
              {% endif %}

              <a href="{{ url_for('edit_nota', kode=n.kode) }}" title="Edit nota"
                 class="inline-block px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-slate-700/30 text-slate-200 hover:bg-slate-700/50 border border-slate-600/30">
                ✎ Edit
              </a>
              <a href="{{ n.link_wa }}" target="_blank" title="Kirim Info via WhatsApp"
                 class="inline-block px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-emerald-500/15 text-emerald-300 hover:bg-emerald-500/25 border border-emerald-500/25">
                WA
              </a>
              {% if n.perlu_ingat %}
              <a href="{{ n.link_wa_ingat }}" target="_blank" title="Kirim pengingat cucian belum diambil"
                 class="inline-block px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-amber-500/15 text-amber-300 hover:bg-amber-500/25 border border-amber-500/25">
                ⏰ Ingatkan
              </a>
              {% endif %}
              <form method="post" action="{{ url_for('hapus_nota', kode=n.kode) }}" class="inline"
                    onsubmit="return confirm('Hapus permanen nota {{ n.kode }}?')">
                <button type="submit" title="Hapus Nota"
                        class="px-2 py-1.5 rounded-lg text-xs font-semibold bg-rose-500/15 text-rose-400 hover:bg-rose-500/25 border border-rose-500/25 cursor-pointer">
                  ✕
                </button>
              </form>
            </div>
          </td>
        </tr>
        {% else %}
        <tr>
          <td colspan="6" class="py-10 text-center text-slate-500 text-sm">Tidak ada nota yang cocok.</td>
        </tr>
        {% endfor %}
      </tbody>
    </table>
  </div>
  {% if total_halaman > 1 %}
  <div class="px-5 py-3 border-t border-slate-800/80 flex items-center justify-between text-xs text-slate-400">
    <span>Halaman {{ halaman }} dari {{ total_halaman }}</span>
    <div class="flex gap-2">
      {% if halaman > 1 %}<a href="{{ url_for('admin', filter=filter_aktif, q=q or None, halaman=halaman - 1) }}" class="px-3 py-1.5 rounded-lg border border-slate-700 hover:text-white">← Sebelumnya</a>{% endif %}
      {% if halaman < total_halaman %}<a href="{{ url_for('admin', filter=filter_aktif, q=q or None, halaman=halaman + 1) }}" class="px-3 py-1.5 rounded-lg border border-slate-700 hover:text-white">Berikutnya →</a>{% endif %}
    </div>
  </div>
  {% endif %}
</div>
"""

# ----------------------------------------------------------------------
# 4. HALAMAN REKAP HARIAN & EDIT NOTA (ADMIN)
# ----------------------------------------------------------------------

HALAMAN_REKAP = """
<div class="bg-[#12161F] p-6 rounded-2xl border border-slate-800/80 shadow-xl">
  <h1 class="text-xl font-bold text-white">Rekap Harian</h1>
  <p class="text-sm text-slate-400 mt-1 mb-4">Pilih tanggal. Isi uang tunai di laci (hitungan manual) untuk mengecek selisih kas.</p>
  <form method="get" action="{{ url_for('rekap') }}" class="grid grid-cols-1 sm:grid-cols-3 gap-3">
    <input type="date" name="tanggal" value="{{ tanggal }}" required
           class="bg-[#0B0E14] border border-slate-700/80 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-cyan-500">
    <input type="text" name="laci" value="{{ laci_teks }}" inputmode="numeric"
           placeholder="Uang tunai di laci (Rp), opsional"
           class="bg-[#0B0E14] border border-slate-700/80 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-cyan-500">
    <button type="submit"
            class="bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-bold py-2.5 px-4 rounded-xl text-sm transition cursor-pointer">
      Tampilkan Rekap
    </button>
  </form>
</div>

<div class="grid grid-cols-1 sm:grid-cols-3 gap-4">
  <div class="bg-[#12161F] p-5 rounded-2xl border border-slate-800/80">
    <p class="text-xs text-slate-400">Nota Masuk ({{ tanggal|replace('-', '/') }})</p>
    <p class="text-2xl font-bold text-white mt-1">{{ r.nota }} <span class="text-xs font-normal text-slate-500">nota • {{ r.berat }} kg</span></p>
    <p class="text-xs text-slate-500 mt-1">Nilai nota: {{ r.nilai|rupiah }}</p>
  </div>
  <div class="bg-[#12161F] p-5 rounded-2xl border border-slate-800/80">
    <p class="text-xs text-slate-400">Uang Diterima</p>
    <p class="text-2xl font-bold text-emerald-400 mt-1">{{ r.uang_masuk|rupiah }}</p>
    <p class="text-xs text-slate-500 mt-1">Dari pembayaran yang dicatat pada tanggal ini</p>
  </div>
  <div class="bg-[#12161F] p-5 rounded-2xl border border-slate-800/80">
    <p class="text-xs text-slate-400">Tagihan Belum Lunas (semua tanggal)</p>
    <p class="text-2xl font-bold text-rose-400 mt-1">{{ r.belum_total|rupiah }}</p>
    <p class="text-xs text-slate-500 mt-1">{{ r.belum_n }} nota</p>
  </div>
</div>

<!-- Pembayaran per metode -->
<div class="bg-[#12161F] rounded-2xl border border-slate-800/80 shadow-xl overflow-hidden">
  <div class="p-5 border-b border-slate-800/80"><h2 class="font-bold text-white text-base">💰 Pembayaran per Metode</h2></div>
  <table class="w-full text-left text-sm">
    <thead>
      <tr class="bg-[#0B0E14]/60 text-slate-400 text-xs uppercase tracking-wider border-b border-slate-800">
        <th class="py-3 px-5">Metode</th><th class="py-3 px-5">Transaksi</th><th class="py-3 px-5 text-right">Total</th>
      </tr>
    </thead>
    <tbody class="divide-y divide-slate-800/60">
      {% for m in r.per_metode %}
      <tr><td class="py-3 px-5 text-white">{{ m.metode }}</td><td class="py-3 px-5 text-slate-300">{{ m.jumlah }}</td><td class="py-3 px-5 text-right font-semibold text-white">{{ m.total|rupiah }}</td></tr>
      {% endfor %}
      <tr class="bg-[#0B0E14]/40"><td class="py-3 px-5 font-bold text-white">Total</td><td class="py-3 px-5 text-slate-300">{{ r.per_metode|sum(attribute='jumlah') }}</td><td class="py-3 px-5 text-right font-bold text-emerald-400">{{ r.uang_masuk|rupiah }}</td></tr>
    </tbody>
  </table>
</div>

<!-- Cek selisih kas -->
<div class="bg-[#12161F] p-6 rounded-2xl border border-slate-800/80 shadow-xl">
  <h2 class="font-bold text-white text-base mb-3">🧮 Cek Selisih Kas Tunai</h2>
  {% if laci is none %}
  <p class="text-sm text-slate-400">Isi kolom "Uang tunai di laci" di atas, lalu tampilkan rekap. Sistem membandingkannya dengan pembayaran tunai yang tercatat.</p>
  {% else %}
  <div class="grid grid-cols-3 gap-4 text-sm">
    <div><span class="text-xs text-slate-400 block">Tunai menurut sistem</span><span class="font-semibold text-white">{{ tunai|rupiah }}</span></div>
    <div><span class="text-xs text-slate-400 block">Uang tunai di laci</span><span class="font-semibold text-white">{{ laci|rupiah }}</span></div>
    <div><span class="text-xs text-slate-400 block">Selisih</span>
      <span class="font-bold {{ 'text-emerald-400' if selisih == 0 else 'text-rose-400' }}">{{ selisih|rupiah }}{% if selisih == 0 %} (cocok){% elif selisih > 0 %} (lebih){% else %} (kurang){% endif %}</span>
    </div>
  </div>
  <p class="text-xs text-slate-500 mt-3">Hitung hanya uang dari transaksi hari itu, tanpa modal awal laci.</p>
  {% endif %}
</div>

<!-- Daftar pembayaran hari itu -->
<div class="bg-[#12161F] rounded-2xl border border-slate-800/80 shadow-xl overflow-hidden">
  <div class="p-5 border-b border-slate-800/80"><h2 class="font-bold text-white text-base">🧾 Pembayaran Tercatat Tanggal Ini</h2></div>
  <div class="overflow-x-auto">
  <table class="w-full text-left text-sm">
    <thead>
      <tr class="bg-[#0B0E14]/60 text-slate-400 text-xs uppercase tracking-wider border-b border-slate-800">
        <th class="py-3 px-5">Jam</th><th class="py-3 px-5">Nota</th><th class="py-3 px-5">Pelanggan</th><th class="py-3 px-5">Metode</th><th class="py-3 px-5 text-right">Jumlah</th>
      </tr>
    </thead>
    <tbody class="divide-y divide-slate-800/60">
      {% for b in daftar_bayar %}
      <tr><td class="py-3 px-5 text-slate-400 font-mono text-xs">{{ b.waktu_bayar[11:16] }}</td><td class="py-3 px-5 font-mono font-bold text-cyan-400">{{ b.kode }}</td><td class="py-3 px-5 text-white">{{ b.nama }}</td><td class="py-3 px-5 text-slate-300">{{ b.metode_bayar }}</td><td class="py-3 px-5 text-right text-white">{{ b.total|rupiah }}</td></tr>
      {% else %}
      <tr><td colspan="5" class="py-8 text-center text-slate-500">Belum ada pembayaran tercatat pada tanggal ini.</td></tr>
      {% endfor %}
    </tbody>
  </table>
  </div>
</div>

<!-- Tagihan belum lunas -->
<div class="bg-[#12161F] rounded-2xl border border-slate-800/80 shadow-xl overflow-hidden">
  <div class="p-5 border-b border-slate-800/80"><h2 class="font-bold text-white text-base">⚠️ Tagihan Belum Lunas</h2></div>
  <div class="overflow-x-auto">
  <table class="w-full text-left text-sm">
    <thead>
      <tr class="bg-[#0B0E14]/60 text-slate-400 text-xs uppercase tracking-wider border-b border-slate-800">
        <th class="py-3 px-5">Nota</th><th class="py-3 px-5">Pelanggan</th><th class="py-3 px-5">Status Cucian</th><th class="py-3 px-5 text-right">Tagihan</th>
      </tr>
    </thead>
    <tbody class="divide-y divide-slate-800/60">
      {% for b in daftar_belum %}
      <tr><td class="py-3 px-5 font-mono font-bold text-cyan-400">{{ b.kode }}</td><td class="py-3 px-5 text-white">{{ b.nama }} <span class="text-xs font-mono text-slate-500">{{ b.wa }}</span></td><td class="py-3 px-5 text-slate-300">{{ b.status }}</td><td class="py-3 px-5 text-right font-semibold text-rose-400">{{ b.total|rupiah }}</td></tr>
      {% else %}
      <tr><td colspan="4" class="py-8 text-center text-slate-500">Semua nota sudah lunas. 🎉</td></tr>
      {% endfor %}
    </tbody>
  </table>
  </div>
</div>
"""

HALAMAN_EDIT = """
<div class="max-w-2xl mx-auto bg-[#12161F] p-6 md:p-8 rounded-2xl border border-slate-800/80 shadow-xl">
  <span class="text-xs font-semibold uppercase tracking-wider text-cyan-400">Edit Nota</span>
  <h1 class="text-2xl font-bold text-white mt-1 font-mono">{{ n.kode }}</h1>
  <p class="text-sm text-slate-400 mt-1 mb-5">Status cucian dan pembayaran tidak berubah. Total dihitung ulang bila berat atau layanan diubah.</p>

  {% if lunas %}
  <div class="mb-5 px-4 py-3 rounded-xl text-xs border bg-amber-500/10 border-amber-500/30 text-amber-300">
    Nota ini sudah <b>lunas</b>, jadi berat dan layanan dikunci agar total tidak berubah. Untuk mengubahnya, batalkan pembayaran dulu (tombol ↺ Bayar di panel admin).
  </div>
  {% endif %}

  <form method="post" action="{{ url_for('edit_nota', kode=n.kode) }}" class="grid grid-cols-1 sm:grid-cols-2 gap-4">
    <label class="block"><span class="text-xs text-slate-400">Nama</span>
      <input name="nama" value="{{ f.nama }}" required maxlength="60" class="mt-1 w-full bg-[#0B0E14] border border-slate-700/80 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-cyan-500"></label>
    <label class="block"><span class="text-xs text-slate-400">No. WA</span>
      <input name="wa" value="{{ f.wa }}" required inputmode="numeric" class="mt-1 w-full bg-[#0B0E14] border border-slate-700/80 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-cyan-500"></label>
    <label class="block"><span class="text-xs text-slate-400">Berat (kg)</span>
      <input name="berat" type="number" step="0.1" min="0.1" max="100" value="{{ f.berat }}" required {% if lunas %}disabled{% endif %} class="mt-1 w-full bg-[#0B0E14] border border-slate-700/80 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-cyan-500 disabled:opacity-50"></label>
    <label class="block"><span class="text-xs text-slate-400">Layanan</span>
      <select name="layanan" {% if lunas %}disabled{% endif %} class="mt-1 w-full bg-[#0B0E14] border border-slate-700/80 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-cyan-500 disabled:opacity-50">
        {% for k, v in layanan.items() %}
        <option value="{{ k }}" {% if f.layanan == k %}selected{% endif %}>{{ v.label }} - {{ v.harga|rupiah }}/kg</option>
        {% endfor %}
      </select></label>
    <label class="block"><span class="text-xs text-slate-400">Jumlah pakaian (pcs)</span>
      <input name="jumlah" type="number" min="1" max="{{ maks_pcs }}" value="{{ f.jumlah }}" {% if n.jumlah %}required{% endif %} class="mt-1 w-full bg-[#0B0E14] border border-slate-700/80 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-cyan-500"></label>
    <label class="block sm:col-span-2"><span class="text-xs text-slate-400">Catatan</span>
      <input name="catatan" value="{{ f.catatan }}" maxlength="{{ maks_catatan }}" class="mt-1 w-full bg-[#0B0E14] border border-slate-700/80 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-cyan-500"></label>
    <div class="sm:col-span-2 flex gap-3 pt-2">
      <button type="submit" class="bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-bold py-2.5 px-6 rounded-xl text-sm transition cursor-pointer">Simpan Perubahan</button>
      <a href="{{ url_for('admin') }}" class="py-2.5 px-5 rounded-xl text-sm text-slate-300 border border-slate-700 hover:text-white">Batal</a>
    </div>
  </form>
</div>
"""

# ----------------------------------------------------------------------
# Routes
# ----------------------------------------------------------------------

def tampilkan(judul, templat, aktif="", refresh=False, **konteks):
  isi = render_template_string(templat, **konteks)
  return render_template_string(
      BASE_HTML, judul=judul, isi_halaman=isi, aktif=aktif, refresh=refresh
  )


# ----------------------------------------------------------------------
# Routes: 1. Halaman Publik (Papan Antrean)
# ----------------------------------------------------------------------
@app.route("/")
def papan():
  data = [d for d in baca_data() if d["status"] != "Sudah Diambil"]
  urutan = {
      s: i for i, s in enumerate(["Siap Diambil", "Dijemur/Setrika", "Dicuci"])
  }
  data.sort(key=lambda d: (urutan.get(d["status"], 9), d["kode"]))

  daftar = [
      {
          "kode": d["kode"],
          "nama_samar": samarkan_nama(d["nama"]),
          "wa_samar": samarkan_wa(d["wa"]),
          "layanan_label": label_layanan(d["layanan"]),
          "estimasi": format_waktu(d["estimasi_selesai"]),
          "status": d["status"],
          "badge": BADGE_STYLE[d["status"]],
      }
      for d in data
  ]

  return tampilkan(
      "Papan Antrean",
      HALAMAN_PAPAN,
      aktif="papan",
      refresh=True,
      daftar=daftar,
      layanan=LAYANAN,
  )


# ----------------------------------------------------------------------
# Routes: 2. Halaman Khusus Pelanggan
# ----------------------------------------------------------------------
@app.route("/pelanggan")
def pelanggan():
  kode = request.args.get("kode", "").strip().upper()
  nota = None
  riwayat = {}

  if kode:
    d = cari_nota(baca_data(), kode)
    if d:
      nota = {
          **d,
          "nama_samar": samarkan_nama(d["nama"]),
          "wa_samar": samarkan_wa(d["wa"]),
          "layanan_label": label_layanan(d["layanan"]),
          "badge": BADGE_STYLE[d["status"]],
          "step_idx": ALUR_STATUS.index(d["status"]),
      }
      riwayat = dict(baca_riwayat(d))

  return tampilkan(
      "Cek Nota Pelanggan",
      HALAMAN_PELANGGAN,
      aktif="pelanggan",
      kode=kode,
      nota=nota,
      alur=ALUR_STATUS,
      riwayat=riwayat,
      badge_lunas=BADGE_LUNAS,
      badge_belum=BADGE_BELUM,
  )


# ----------------------------------------------------------------------
# Routes: 3. Halaman Khusus Admin / Kasir
# ----------------------------------------------------------------------
@app.route("/admin/login", methods=["GET", "POST"])
def login_admin():
  if session.get("admin"):
    return redirect(url_for("admin"))
  if request.method == "POST":
    if request.form.get("pin") == PIN_ADMIN:
      session["admin"] = True
      return redirect(url_for("admin"))
    flash("PIN Admin salah.", "galat")
  return tampilkan("Login Admin", HALAMAN_LOGIN, aktif="login")


TAB_FILTER = [
    ("semua", "Semua"),
    ("belum_lunas", "Belum Lunas"),
    ("pengingat", "Perlu Diingatkan"),
]


def cocok_pencarian(d, q):
  kecil = q.lower()
  angka = hanya_angka(q)
  return (
      kecil in d["kode"].lower()
      or kecil in d["nama"].lower()
      or kecil in d["catatan"].lower()
      or (len(angka) >= 3 and angka in hanya_angka(d["wa"]))
  )


@app.route("/admin")
@wajib_admin
def admin():
  data = baca_data()
  sekarang = waktu_sekarang()
  filter_aktif = request.args.get("filter", "semua")
  if filter_aktif not in dict(TAB_FILTER):
    filter_aktif = "semua"
  q = request.args.get("q", "").strip()[:60]
  try:
    halaman = max(int(request.args.get("halaman", "1")), 1)
  except ValueError:
    halaman = 1

  semua = []
  for d in reversed(data):
    d = dict(d)
    idx = ALUR_STATUS.index(d["status"])

    hari = None
    if d["status"] == "Siap Diambil":
      siap = dict(baca_riwayat(d)).get("Siap Diambil")
      t = parse_waktu(siap) or parse_waktu(d["estimasi_selesai"])
      if t:
        hari = max((sekarang - t).days, 0)

    d.update({
        "layanan_label": label_layanan(d["layanan"]),
        "estimasi": format_waktu(d["estimasi_selesai"]),
        "badge": BADGE_STYLE[d["status"]],
        "berikutnya": (
            ALUR_STATUS[idx + 1] if idx + 1 < len(ALUR_STATUS) else None
        ),
        "lunas": d["status_bayar"] == "Lunas",
        "hari_menunggu": hari,
        "perlu_ingat": hari is not None and hari >= HARI_PENGINGAT,
    })
    semua.append(d)

  hasil = semua
  if filter_aktif == "belum_lunas":
    hasil = [d for d in hasil if not d["lunas"]]
  elif filter_aktif == "pengingat":
    hasil = [d for d in hasil if d["perlu_ingat"]]
  if q:
    hasil = [d for d in hasil if cocok_pencarian(d, q)]

  total_halaman = max(math.ceil(len(hasil) / PER_HALAMAN), 1)
  halaman = min(halaman, total_halaman)
  daftar = hasil[(halaman - 1) * PER_HALAMAN : halaman * PER_HALAMAN]
  for d in daftar:  # link WA hanya dibuat untuk baris yang tampil
    d["link_wa"] = buat_link_wa(d)
    d["link_wa_ingat"] = (
        buat_link_wa(d, d["hari_menunggu"]) if d["perlu_ingat"] else None
    )

  return tampilkan(
      "Panel Admin",
      HALAMAN_ADMIN,
      aktif="admin",
      ringkas=rekap_harian(data, sekarang.strftime("%Y-%m-%d")),
      n_pengingat=sum(1 for d in semua if d["perlu_ingat"]),
      hari_pengingat=HARI_PENGINGAT,
      daftar=daftar,
      total_hasil=len(hasil),
      layanan=LAYANAN,
      metode_bayar=METODE_BAYAR,
      tab_filter=TAB_FILTER,
      filter_aktif=filter_aktif,
      q=q,
      halaman=halaman,
      total_halaman=total_halaman,
      maks_pcs=MAKS_PCS,
      maks_catatan=MAKS_CATATAN,
      badge_lunas=BADGE_LUNAS,
      badge_belum=BADGE_BELUM,
  )


@app.route("/admin/rekap")
@wajib_admin
def rekap():
  data = baca_data()
  tanggal = request.args.get("tanggal", "").strip()
  try:
    datetime.strptime(tanggal, "%Y-%m-%d")
  except ValueError:
    tanggal = waktu_sekarang().strftime("%Y-%m-%d")

  laci_teks = request.args.get("laci", "").strip()
  angka = hanya_angka(laci_teks)
  laci = int(angka) if angka else None

  r = rekap_harian(data, tanggal)
  tunai = next((m["total"] for m in r["per_metode"] if m["metode"] == "Tunai"), 0)

  daftar_bayar = sorted(
      (d for d in data
       if d["status_bayar"] == "Lunas" and d["waktu_bayar"].startswith(tanggal)),
      key=lambda d: d["waktu_bayar"],
  )
  daftar_belum = [d for d in data if d["status_bayar"] != "Lunas"]

  return tampilkan(
      "Rekap Harian",
      HALAMAN_REKAP,
      aktif="rekap",
      tanggal=tanggal,
      laci_teks=laci_teks,
      laci=laci,
      tunai=tunai,
      selisih=(laci - tunai) if laci is not None else None,
      r=r,
      daftar_bayar=daftar_bayar,
      daftar_belum=daftar_belum,
  )


@app.route("/admin/tambah", methods=["POST"])
@wajib_admin
def tambah_nota():
  bayar = request.form.get("bayar", "")
  galat, v = validasi_form(request.form, jumlah_wajib=True)
  if not galat and bayar and bayar not in METODE_BAYAR:
    galat = "Metode pembayaran tidak valid."

  if galat:
    flash(galat, "galat")
    return redirect(url_for("admin"))

  sekarang = waktu_sekarang()
  masuk = sekarang.strftime(FORMAT_WAKTU)
  with kunci_data():
    data = baca_data()
    nota = lengkapi({
        **v,
        "kode": buat_kode_nota(data),
        "total": hitung_total(v["berat"], v["layanan"]),
        "status": "Dicuci",
        "waktu_masuk": masuk,
        "estimasi_selesai": (sekarang + LAYANAN[v["layanan"]]["durasi"]).strftime(
            FORMAT_WAKTU
        ),
        "metode_bayar": bayar,
        "status_bayar": "Lunas" if bayar else "Belum Lunas",
        "waktu_bayar": masuk if bayar else "",
        "riwayat": f"Dicuci@{masuk}",
    })
    data.append(nota)
    tulis_data(data)
  ket = f"Lunas via {bayar}" if bayar else "belum dibayar"
  flash(f"Nota {nota['kode']} berhasil dibuat. Total: {rupiah(nota['total'])} ({ket})")
  return redirect(url_for("admin"))


@app.route("/admin/edit/<kode>", methods=["GET", "POST"])
@wajib_admin
def edit_nota(kode):
  d = cari_nota(baca_data(), kode)
  if not d:
    flash(f"Nota {kode} tidak ditemukan.", "galat")
    return redirect(url_for("admin"))

  def halaman_edit(isian, lunas):
    return tampilkan(
        "Edit Nota",
        HALAMAN_EDIT,
        aktif="admin",
        n=d,
        f=isian,
        lunas=lunas,
        layanan=LAYANAN,
        maks_pcs=MAKS_PCS,
        maks_catatan=MAKS_CATATAN,
    )

  lunas = d["status_bayar"] == "Lunas"
  if request.method == "GET":
    return halaman_edit(d, lunas)

  form = request.form.to_dict()
  if lunas:  # berat & layanan dikunci agar total tidak berubah setelah dibayar
    form["berat"], form["layanan"] = d["berat"], d["layanan"]
  galat, v = validasi_form(form, jumlah_wajib=bool(d["jumlah"]))
  if galat:
    flash(galat, "galat")
    return halaman_edit(form, lunas)

  with kunci_data():
    data = baca_data()
    n = cari_nota(data, kode)
    if not n:
      flash(f"Nota {kode} tidak ditemukan.", "galat")
      return redirect(url_for("admin"))
    harga_berubah = (
        float(n["berat"]) != v["berat"] or n["layanan"] != v["layanan"]
    )
    if n["status_bayar"] == "Lunas" and harga_berubah:
      flash(
          "Nota ini sudah lunas, berat dan layanan tidak bisa diubah. Batalkan"
          " pembayaran (↺ Bayar) dulu bila memang perlu.",
          "galat",
      )
      return redirect(url_for("edit_nota", kode=kode))
    if n["layanan"] != v["layanan"]:
      masuk = parse_waktu(n["waktu_masuk"])
      if masuk:
        n["estimasi_selesai"] = (masuk + LAYANAN[v["layanan"]]["durasi"]).strftime(
            FORMAT_WAKTU
        )
    n.update(v)
    n["total"] = hitung_total(v["berat"], v["layanan"])
    tulis_data(data)
  flash(f"Nota {kode} berhasil diperbarui.")
  return redirect(url_for("admin"))


@app.route("/admin/status/<kode>", methods=["POST"])
@wajib_admin
def ubah_status(kode):
  with kunci_data():
    data = baca_data()
    d = cari_nota(data, kode)
    if not d:
      return redirect(url_for("admin"))
    idx = ALUR_STATUS.index(d["status"])
    if idx + 1 >= len(ALUR_STATUS):
      return redirect(url_for("admin"))
    baru = ALUR_STATUS[idx + 1]
    tambah_riwayat(d, baru, waktu_sekarang().strftime(FORMAT_WAKTU))
    d["status"] = baru
    tulis_data(data)
  if baru == "Sudah Diambil" and d["status_bayar"] != "Lunas":
    flash(f"Status {kode} diperbarui, tetapi nota ini BELUM LUNAS.", "galat")
  else:
    flash(f"Status {kode} diperbarui menjadi: {baru}")
  return redirect(url_for("admin"))


@app.route("/admin/bayar/<kode>", methods=["POST"])
@wajib_admin
def bayar_nota(kode):
  metode = request.form.get("metode", "")
  if metode not in METODE_BAYAR:
    flash("Metode pembayaran tidak valid.", "galat")
    return redirect(url_for("admin"))
  with kunci_data():
    data = baca_data()
    d = cari_nota(data, kode)
    if d and d["status_bayar"] != "Lunas":
      d.update({
          "status_bayar": "Lunas",
          "metode_bayar": metode,
          "waktu_bayar": waktu_sekarang().strftime(FORMAT_WAKTU),
      })
      tulis_data(data)
      flash(f"Nota {kode} dicatat LUNAS via {metode}.")
  return redirect(url_for("admin"))


@app.route("/admin/batal-bayar/<kode>", methods=["POST"])
@wajib_admin
def batal_bayar(kode):
  with kunci_data():
    data = baca_data()
    d = cari_nota(data, kode)
    if d and d["status_bayar"] == "Lunas":
      d.update({"status_bayar": "Belum Lunas", "metode_bayar": "", "waktu_bayar": ""})
      tulis_data(data)
      flash(f"Pembayaran nota {kode} dibatalkan.")
  return redirect(url_for("admin"))


@app.route("/admin/hapus/<kode>", methods=["POST"])
@wajib_admin
def hapus_nota(kode):
  with kunci_data():
    tulis_data([d for d in baca_data() if d["kode"] != kode])
  flash(f"Nota {kode} telah dihapus.")
  return redirect(url_for("admin"))


@app.route("/keluar")
def keluar():
  session.clear()
  return redirect(url_for("papan"))


if __name__ == "__main__":
  port = int(os.environ.get("PORT", 5000))
  app.run(host="0.0.0.0", port=port, debug=False)