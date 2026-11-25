"""
Sistem Pendaftaran & Penjadwalan Laundry Kiloan Mahasiswa
Aplikasi web berbasis Flask (Siap Deploy ke Render).

Halaman:
    /           -> Papan Pantau Publik (Antrean & Info Harga)
    /pelanggan  -> Halaman Khusus Pelanggan (Lacak Detail Nota & Progress)
    /admin      -> Halaman Khusus Admin / Kasir (Perlu PIN: 1234)
"""

import csv
from datetime import datetime, timedelta, timezone
from functools import wraps
import os
import threading
from urllib.parse import quote

from flask import (
    Flask,
    flash,
    redirect,
    render_template_string,
    request,
    session,
    url_for,
)

app = Flask(__name__)
app.secret_key = os.environ.get(
    "SECRET_KEY", "ganti-kunci-rahasia-laundry-bwi"
)
PIN_ADMIN = os.environ.get("PIN_ADMIN", "1234")

# Zona waktu WIB (UTC+7) agar jam sesuai dengan Banyuwangi saat di-deploy ke server cloud
WIB = timezone(timedelta(hours=7))

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FILE_CSV = os.path.join(BASE_DIR, "data_laundry.csv")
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
]
kunci_file = threading.Lock()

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


# ----------------------------------------------------------------------
# Fungsi Bantu: Data, Format & Privasi
# ----------------------------------------------------------------------
def waktu_sekarang():
  return datetime.now(WIB)


def baca_data():
  if not os.path.exists(FILE_CSV):
    return []
  with kunci_file, open(FILE_CSV, newline="", encoding="utf-8") as f:
    return list(csv.DictReader(f))


def tulis_data(baris):
  with kunci_file, open(FILE_CSV, "w", newline="", encoding="utf-8") as f:
    penulis = csv.DictWriter(f, fieldnames=KOLOM)
    penulis.writeheader()
    penulis.writerows(baris)


def buat_kode_nota(data):
  last_id = max([int(d["kode"].split("-")[1]) for d in data], default=0)
  return f"LND-{last_id + 1:03d}"


def hitung_total(berat, jenis):
  return int(round(berat * LAYANAN[jenis]["harga"]))


@app.template_filter("rupiah")
def rupiah(angka):
  return f"Rp{int(float(angka)):,}".replace(",", ".")


@app.template_filter("waktu_indo")
def format_waktu(teks):
  try:
    return datetime.strptime(teks, "%Y-%m-%d %H:%M").strftime("%d %b, %H:%M")
  except ValueError:
    return teks


def samarkan_wa(nomor):
  angka = "".join(c for c in nomor if c.isdigit())
  if len(angka) <= 8:
    return "•" * len(angka)
  return angka[:4] + "•" * (len(angka) - 8) + angka[-4:]


def samarkan_nama(nama):
  bagian = nama.strip().split()
  if len(bagian) <= 1:
    return nama.strip()
  return f"{bagian[0]} {bagian[1][0].upper()}."


def buat_link_wa(nota):
  """Membuat link wa.me otomatis untuk notifikasi pelanggan."""
  no_hp = nota["wa"]
  if no_hp.startswith("0"):
    no_hp = "62" + no_hp[1:]
  pesan = (
      f"Halo *{nota['nama']}* 👋\nCucian Anda dengan kode nota *{nota['kode']}*"
      f" ({nota['layanan']}, {nota['berat']} kg) saat ini berstatus:"
      f" *{nota['status'].upper()}*.\nTotal biaya:"
      f" *{rupiah(nota['total'])}*.\nTerima kasih! 🧺"
  )
  return f"https://wa.me/{no_hp}?text={quote(pesan)}"


def wajib_admin(f):
  @wraps(f)
  def decorated(*args, **kwargs):
    if not session.get("admin"):
      return redirect(url_for("login_admin"))
    return f(*args, **kwargs)

  return decorated


# ----------------------------------------------------------------------
# Base Template (Onyx Dark Minimalist + Navigasi 3 Halaman)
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
# 2. HALAMAN KHUSUS PELANGGAN (LACAK NOTA & STEPPER PROGRESS)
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

    <!-- Stepper Visual Progres Cucian -->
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
        <span class="text-slate-200">{{ nota.layanan_label }} • <b>{{ nota.berat }} kg</b></span>
      </div>
      <div>
        <span class="text-xs text-slate-400 block">Total Biaya</span>
        <span class="text-lg font-bold text-cyan-400">{{ nota.total|rupiah }}</span>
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
# 3. HALAMAN LOGIN & PANEL KHUSUS ADMIN
# ----------------------------------------------------------------------
HALAMAN_LOGIN = """
<div class="max-w-sm mx-auto mt-10 bg-[#12161F] p-6 md:p-8 rounded-2xl border border-slate-800/80 shadow-xl">
  <div class="text-center mb-6">
    <div class="w-12 h-12 bg-cyan-500/10 text-cyan-400 rounded-xl flex items-center justify-center mx-auto text-xl border border-cyan-500/20 mb-3">🔐</div>
    <h1 class="text-xl font-bold text-white">Login Admin / Kasir</h1>
    <p class="text-xs text-slate-400 mt-1">Masukkan PIN untuk mengelola data laundry</p>
  </div>
  <form method="post" class="space-y-4">
    <input type="password" name="pin" placeholder="PIN (Default: 1234)" required autofocus
           class="w-full bg-[#0B0E14] border border-slate-700 rounded-xl px-4 py-3 text-center tracking-widest text-white focus:outline-none focus:border-cyan-500">
    <button type="submit" class="w-full bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-bold py-2.5 rounded-xl text-sm transition cursor-pointer">
      Masuk Panel Admin
    </button>
  </form>
</div>
"""

HALAMAN_ADMIN = """
<!-- Ringkasan Hari Ini -->
<div class="grid grid-cols-1 sm:grid-cols-3 gap-4">
  <div class="bg-[#12161F] p-5 rounded-2xl border border-slate-800/80">
    <p class="text-xs text-slate-400">Nota Masuk Hari Ini</p>
    <p class="text-2xl font-bold text-white mt-1">{{ ringkas.nota }} <span class="text-xs font-normal text-slate-500">nota</span></p>
  </div>
  <div class="bg-[#12161F] p-5 rounded-2xl border border-slate-800/80">
    <p class="text-xs text-slate-400">Total Berat Hari Ini</p>
    <p class="text-2xl font-bold text-cyan-400 mt-1">{{ ringkas.berat }} <span class="text-xs font-normal text-slate-500">kg</span></p>
  </div>
  <div class="bg-[#12161F] p-5 rounded-2xl border border-slate-800/80">
    <p class="text-xs text-slate-400">Pendapatan Hari Ini</p>
    <p class="text-2xl font-bold text-emerald-400 mt-1">{{ ringkas.pendapatan }}</p>
  </div>
</div>

<!-- Form Input Nota Baru -->
<div class="bg-[#12161F] p-6 rounded-2xl border border-slate-800/80 shadow-xl">
  <h2 class="text-sm font-semibold uppercase tracking-wider text-slate-400 mb-4">+ Buat Nota Cucian Baru</h2>
  <form method="post" action="{{ url_for('tambah_nota') }}" class="grid grid-cols-1 md:grid-cols-5 gap-3">
    <input name="nama" placeholder="Nama Mahasiswa" required maxlength="60"
           class="bg-[#0B0E14] border border-slate-700/80 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-cyan-500">
    <input name="wa" placeholder="No. WA (0812...)" required inputmode="numeric"
           class="bg-[#0B0E14] border border-slate-700/80 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-cyan-500">
    <input name="berat" type="number" step="0.1" min="0.1" max="100" placeholder="Berat (kg)" required
           class="bg-[#0B0E14] border border-slate-700/80 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-cyan-500">
    <select name="layanan"
            class="bg-[#0B0E14] border border-slate-700/80 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-cyan-500">
      {% for k, v in layanan.items() %}
      <option value="{{ k }}">{{ v.label }} - {{ v.harga|rupiah }}/kg</option>
      {% endfor %}
    </select>
    <button type="submit"
            class="bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-bold py-2.5 px-4 rounded-xl text-sm transition cursor-pointer">
      Simpan Nota
    </button>
  </form>
</div>

<!-- Tabel Manajemen Admin -->
<div class="bg-[#12161F] rounded-2xl border border-slate-800/80 shadow-xl overflow-hidden">
  <div class="p-5 border-b border-slate-800/80 flex justify-between items-center">
    <h2 class="font-bold text-white text-base">⚙️ Kelola Seluruh Data Cucian</h2>
    <span class="text-xs text-slate-400">Total {{ daftar|length }} transaksi</span>
  </div>
  <div class="overflow-x-auto">
    <table class="w-full text-left border-collapse">
      <thead>
        <tr class="bg-[#0B0E14]/60 text-slate-400 text-xs uppercase tracking-wider border-b border-slate-800">
          <th class="py-3.5 px-4">Nota</th>
          <th class="py-3.5 px-4">Pelanggan & WA</th>
          <th class="py-3.5 px-4">Layanan & Berat</th>
          <th class="py-3.5 px-4">Total</th>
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
            <div class="text-xs text-slate-400">{{ n.berat }} kg</div>
          </td>
          <td class="py-4 px-4 font-semibold text-white">{{ n.total|rupiah }}</td>
          <td class="py-4 px-4">
            <span class="px-2.5 py-1 rounded-full text-xs font-medium border {{ n.badge }}">{{ n.status }}</span>
          </td>
          <td class="py-4 px-4 text-right whitespace-nowrap space-x-1.5">
            {% if n.berikutnya %}
            <form method="post" action="{{ url_for('ubah_status', kode=n.kode) }}" class="inline">
              <button type="submit" class="px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-cyan-500/15 text-cyan-300 hover:bg-cyan-500/25 border border-cyan-500/25 cursor-pointer">
                → {{ n.berikutnya }}
              </button>
            </form>
            {% endif %}
            <a href="{{ n.link_wa }}" target="_blank" title="Kirim Info via WhatsApp"
               class="inline-block px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-emerald-500/15 text-emerald-300 hover:bg-emerald-500/25 border border-emerald-500/25">
              WA
            </a>
            <form method="post" action="{{ url_for('hapus_nota', kode=n.kode) }}" class="inline"
                  onsubmit="return confirm('Hapus permanen nota {{ n.kode }}?')">
              <button type="submit" title="Hapus Nota"
                      class="px-2 py-1.5 rounded-lg text-xs font-semibold bg-rose-500/15 text-rose-400 hover:bg-rose-500/25 border border-rose-500/25 cursor-pointer">
                ✕
              </button>
            </form>
          </td>
        </tr>
        {% else %}
        <tr>
          <td colspan="6" class="py-10 text-center text-slate-500 text-sm">Belum ada nota tercatat.</td>
        </tr>
        {% endfor %}
      </tbody>
    </table>
  </div>
</div>
"""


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
          "layanan_label": LAYANAN[d["layanan"]]["label"],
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

  if kode:
    for d in baca_data():
      if d["kode"] == kode:
        nota = {
            **d,
            "nama_samar": samarkan_nama(d["nama"]),
            "wa_samar": samarkan_wa(d["wa"]),
            "layanan_label": LAYANAN[d["layanan"]]["label"],
            "badge": BADGE_STYLE[d["status"]],
            "step_idx": ALUR_STATUS.index(d["status"]),
        }
        break

  return tampilkan(
      "Cek Nota Pelanggan",
      HALAMAN_PELANGGAN,
      aktif="pelanggan",
      kode=kode,
      nota=nota,
      alur=ALUR_STATUS,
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


@app.route("/admin")
@wajib_admin
def admin():
  data = baca_data()
  hari_ini = waktu_sekarang().strftime("%Y-%m-%d")
  masuk_hari_ini = [d for d in data if d["waktu_masuk"].startswith(hari_ini)]

  ringkas = {
      "nota": len(masuk_hari_ini),
      "berat": round(sum(float(d["berat"]) for d in masuk_hari_ini), 1),
      "pendapatan": rupiah(sum(int(d["total"]) for d in masuk_hari_ini)),
  }

  daftar = []
  for d in reversed(data):
    idx = ALUR_STATUS.index(d["status"])
    daftar.append({
        **d,
        "layanan_label": LAYANAN[d["layanan"]]["label"],
        "estimasi": format_waktu(d["estimasi_selesai"]),
        "badge": BADGE_STYLE[d["status"]],
        "berikutnya": (
            ALUR_STATUS[idx + 1] if idx + 1 < len(ALUR_STATUS) else None
        ),
        "link_wa": buat_link_wa(d),
    })

  return tampilkan(
      "Panel Admin",
      HALAMAN_ADMIN,
      aktif="admin",
      ringkas=ringkas,
      daftar=daftar,
      layanan=LAYANAN,
  )


@app.route("/admin/tambah", methods=["POST"])
@wajib_admin
def tambah_nota():
  nama = request.form.get("nama", "").strip()
  wa = "".join(c for c in request.form.get("wa", "") if c.isdigit())
  jenis = request.form.get("layanan", "")

  try:
    berat = float(request.form.get("berat", "0").replace(",", "."))
  except ValueError:
    berat = 0

  if not nama:
    flash("Nama tidak boleh kosong.", "galat")
  elif not (9 <= len(wa) <= 15):
    flash("Nomor WA harus 9-15 digit angka.", "galat")
  elif not (0 < berat <= 100):
    flash("Berat harus lebih dari 0 dan maksimal 100 kg.", "galat")
  elif jenis not in LAYANAN:
    flash("Jenis layanan tidak valid.", "galat")
  else:
    data = baca_data()
    sekarang = waktu_sekarang()
    nota = {
        "kode": buat_kode_nota(data),
        "nama": nama,
        "wa": wa,
        "berat": round(berat, 1),
        "layanan": jenis,
        "total": hitung_total(berat, jenis),
        "status": "Dicuci",
        "waktu_masuk": sekarang.strftime("%Y-%m-%d %H:%M"),
        "estimasi_selesai": (sekarang + LAYANAN[jenis]["durasi"]).strftime(
            "%Y-%m-%d %H:%M"
        ),
    }
    data.append(nota)
    tulis_data(data)
    flash(
        f"Nota {nota['kode']} berhasil dibuat. Total:"
        f" {rupiah(nota['total'])}"
    )

  return redirect(url_for("admin"))


@app.route("/admin/status/<kode>", methods=["POST"])
@wajib_admin
def ubah_status(kode):
  data = baca_data()
  for d in data:
    if d["kode"] == kode:
      idx = ALUR_STATUS.index(d["status"])
      if idx + 1 < len(ALUR_STATUS):
        d["status"] = ALUR_STATUS[idx + 1]
        tulis_data(data)
        flash(f"Status {kode} diperbarui menjadi: {d['status']}")
      break
  return redirect(url_for("admin"))


@app.route("/admin/hapus/<kode>", methods=["POST"])
@wajib_admin
def hapus_nota(kode):
  data = [d for d in baca_data() if d["kode"] != kode]
  tulis_data(data)
  flash(f"Nota {kode} telah dihapus.")
  return redirect(url_for("admin"))


@app.route("/keluar")
def keluar():
  session.clear()
  return redirect(url_for("papan"))


if __name__ == "__main__":
  port = int(os.environ.get("PORT", 5000))
  app.run(host="0.0.0.0", port=port, debug=False)