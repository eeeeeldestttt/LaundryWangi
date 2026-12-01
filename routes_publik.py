import math
from flask import Blueprint, render_template, request

from config import (
    ALUR_STATUS,
    BADGE_BELUM,
    BADGE_LUNAS,
    BADGE_STYLE,
    LAYANAN,
    PER_HALAMAN_PUBLIK,
)
from storage import (
    baca_data,
    baca_riwayat,
    cari_nota,
    format_waktu_indo,
    label_layanan,
    samarkan_nama,
    samarkan_wa,
)

publik_bp = Blueprint("publik", __name__)


@publik_bp.route("/")
def papan():
    data = [d for d in baca_data() if d["status"] != "Sudah Diambil"]
    urutan = {s: i for i, s in enumerate(["Siap Diambil", "Dijemur/Setrika", "Dicuci"])}
    data.sort(key=lambda d: (urutan.get(d["status"], 9), d["kode"]))

    try:
        halaman = max(int(request.args.get("halaman", "1")), 1)
    except ValueError:
        halaman = 1

    total_aktif = len(data)
    total_halaman = max(math.ceil(total_aktif / PER_HALAMAN_PUBLIK), 1)
    halaman = min(halaman, total_halaman)
    potongan = data[(halaman - 1) * PER_HALAMAN_PUBLIK : halaman * PER_HALAMAN_PUBLIK]

    daftar = [
        {
            "kode": d["kode"],
            "nama_samar": samarkan_nama(d["nama"]),
            "wa_samar": samarkan_wa(d["wa"]),
            "layanan_label": label_layanan(d["layanan"]),
            "estimasi": format_waktu_indo(d["estimasi_selesai"]),
            "status": d["status"],
            "badge": BADGE_STYLE[d["status"]],
        }
        for d in potongan
    ]

    return render_template(
        "papan.html",
        judul="Papan Antrean",
        aktif="papan",
        refresh=True,
        daftar=daftar,
        total_aktif=total_aktif,
        halaman=halaman,
        total_halaman=total_halaman,
        layanan=LAYANAN,
    )


@publik_bp.route("/pelanggan")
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

    return render_template(
        "pelanggan.html",
        judul="Cek Nota Pelanggan",
        aktif="pelanggan",
        kode=kode,
        nota=nota,
        alur=ALUR_STATUS,
        riwayat=riwayat,
        badge_lunas=BADGE_LUNAS,
        badge_belum=BADGE_BELUM,
    )