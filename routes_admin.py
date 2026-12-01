from datetime import datetime
from functools import wraps
import math
import os

from flask import Blueprint, flash, redirect, render_template, request, session, url_for

from config import (
    ALUR_STATUS,
    BADGE_BELUM,
    BADGE_LUNAS,
    BADGE_STYLE,
    DATA_DIR,
    FORMAT_WAKTU,
    HARI_PENGINGAT,
    LAYANAN,
    MAKS_CATATAN,
    MAKS_PCS,
    METODE_BAYAR,
    PER_HALAMAN_ADMIN,
    PIN_ADMIN,
)
from storage import (
    baca_data,
    baca_riwayat,
    buat_kode_nota,
    buat_link_wa,
    cari_nota,
    format_rupiah,
    format_waktu_indo,
    hanya_angka,
    hitung_total,
    kunci_data,
    label_layanan,
    lengkapi,
    parse_waktu,
    rekap_harian,
    tambah_riwayat,
    tulis_data,
    validasi_form,
    waktu_sekarang,
)

admin_bp = Blueprint("admin", __name__)

TAB_FILTER = [
    ("semua", "Semua"),
    ("belum_lunas", "Belum Lunas"),
    ("pengingat", "Perlu Diingatkan"),
]


def wajib_admin(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("admin"):
            return redirect(url_for("admin.login_admin"))
        return f(*args, **kwargs)

    return decorated


def cocok_pencarian(d, q):
    kecil = q.lower()
    angka = hanya_angka(q)
    return (
        kecil in d["kode"].lower()
        or kecil in d["nama"].lower()
        or kecil in d["catatan"].lower()
        or (len(angka) >= 3 and angka in hanya_angka(d["wa"]))
    )


@admin_bp.route("/admin/login", methods=["GET", "POST"])
def login_admin():
    if session.get("admin"):
        return redirect(url_for("admin.admin"))
    if request.method == "POST":
        if request.form.get("pin") == PIN_ADMIN:
            session["admin"] = True
            return redirect(url_for("admin.admin"))
        flash("PIN Admin salah.", "galat")
    return render_template("login.html", judul="Login Admin", aktif="login")


@admin_bp.route("/admin")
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

        d.update(
            {
                "layanan_label": label_layanan(d["layanan"]),
                "estimasi": format_waktu_indo(d["estimasi_selesai"]),
                "badge": BADGE_STYLE[d["status"]],
                "berikutnya": (
                    ALUR_STATUS[idx + 1] if idx + 1 < len(ALUR_STATUS) else None
                ),
                "lunas": d["status_bayar"] == "Lunas",
                "hari_menunggu": hari,
                "perlu_ingat": hari is not None and hari >= HARI_PENGINGAT,
            }
        )
        semua.append(d)

    hasil = semua
    if filter_aktif == "belum_lunas":
        hasil = [d for d in hasil if not d["lunas"]]
    elif filter_aktif == "pengingat":
        hasil = [d for d in hasil if d["perlu_ingat"]]
    if q:
        hasil = [d for d in hasil if cocok_pencarian(d, q)]

    total_halaman = max(math.ceil(len(hasil) / PER_HALAMAN_ADMIN), 1)
    halaman = min(halaman, total_halaman)
    daftar = hasil[(halaman - 1) * PER_HALAMAN_ADMIN : halaman * PER_HALAMAN_ADMIN]
    for d in daftar:
        d["link_wa"] = buat_link_wa(d)
        d["link_wa_ingat"] = (
            buat_link_wa(d, d["hari_menunggu"]) if d["perlu_ingat"] else None
        )

    return render_template(
        "admin.html",
        judul="Panel Admin",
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


@admin_bp.route("/admin/rekap")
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
        (
            d
            for d in data
            if d["status_bayar"] == "Lunas" and d["waktu_bayar"].startswith(tanggal)
        ),
        key=lambda d: d["waktu_bayar"],
    )
    daftar_belum = [d for d in data if d["status_bayar"] != "Lunas"]

    return render_template(
        "rekap.html",
        judul="Rekap Harian",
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


@admin_bp.route("/admin/tambah", methods=["POST"])
@wajib_admin
def tambah_nota():
    bayar = request.form.get("bayar", "")
    galat, v = validasi_form(request.form, jumlah_wajib=True)
    if not galat and bayar and bayar not in METODE_BAYAR:
        galat = "Metode pembayaran tidak valid."

    if galat:
        flash(galat, "galat")
        return redirect(url_for("admin.admin"))

    sekarang = waktu_sekarang()
    masuk = sekarang.strftime(FORMAT_WAKTU)
    with kunci_data():
        data = baca_data()
        nota = lengkapi(
            {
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
            }
        )
        data.append(nota)
        tulis_data(data)
    ket = f"Lunas via {bayar}" if bayar else "belum dibayar"
    flash(f"Nota {nota['kode']} berhasil dibuat. Total: {format_rupiah(nota['total'])} ({ket})")
    return redirect(url_for("admin.admin"))


@admin_bp.route("/admin/edit/<kode>", methods=["GET", "POST"])
@wajib_admin
def edit_nota(kode):
    d = cari_nota(baca_data(), kode)
    if not d:
        flash(f"Nota {kode} tidak ditemukan.", "galat")
        return redirect(url_for("admin.admin"))

    def halaman_edit(isian, lunas):
        return render_template(
            "edit.html",
            judul="Edit Nota",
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
    if lunas:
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
            return redirect(url_for("admin.admin"))
        harga_berubah = float(n["berat"]) != v["berat"] or n["layanan"] != v["layanan"]
        if n["status_bayar"] == "Lunas" and harga_berubah:
            flash(
                "Nota ini sudah lunas, berat dan layanan tidak bisa diubah. Batalkan"
                " pembayaran terlebih dahulu bila memang perlu.",
                "galat",
            )
            return redirect(url_for("admin.edit_nota", kode=kode))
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
    return redirect(url_for("admin.admin"))


@admin_bp.route("/admin/status/<kode>", methods=["POST"])
@wajib_admin
def ubah_status(kode):
    with kunci_data():
        data = baca_data()
        d = cari_nota(data, kode)
        if not d:
            return redirect(url_for("admin.admin"))
        idx = ALUR_STATUS.index(d["status"])
        if idx + 1 >= len(ALUR_STATUS):
            return redirect(url_for("admin.admin"))
        baru = ALUR_STATUS[idx + 1]
        tambah_riwayat(d, baru, waktu_sekarang().strftime(FORMAT_WAKTU))
        d["status"] = baru
        tulis_data(data)
    if baru == "Sudah Diambil" and d["status_bayar"] != "Lunas":
        flash(f"Status {kode} diperbarui, tetapi nota ini BELUM LUNAS.", "galat")
    else:
        flash(f"Status {kode} diperbarui menjadi: {baru}")
    return redirect(url_for("admin.admin"))


@admin_bp.route("/admin/bayar/<kode>", methods=["POST"])
@wajib_admin
def bayar_nota(kode):
    metode = request.form.get("metode", "")
    if metode not in METODE_BAYAR:
        flash("Metode pembayaran tidak valid.", "galat")
        return redirect(url_for("admin.admin"))
    with kunci_data():
        data = baca_data()
        d = cari_nota(data, kode)
        if d and d["status_bayar"] != "Lunas":
            d.update(
                {
                    "status_bayar": "Lunas",
                    "metode_bayar": metode,
                    "waktu_bayar": waktu_sekarang().strftime(FORMAT_WAKTU),
                }
            )
            tulis_data(data)
            flash(f"Nota {kode} dicatat LUNAS via {metode}.")
    return redirect(url_for("admin.admin"))


@admin_bp.route("/admin/batal-bayar/<kode>", methods=["POST"])
@wajib_admin
def batal_bayar(kode):
    with kunci_data():
        data = baca_data()
        d = cari_nota(data, kode)
        if d and d["status_bayar"] == "Lunas":
            d.update({"status_bayar": "Belum Lunas", "metode_bayar": "", "waktu_bayar": ""})
            tulis_data(data)
            flash(f"Pembayaran nota {kode} dibatalkan.")
    return redirect(url_for("admin.admin"))


@admin_bp.route("/admin/hapus/<kode>", methods=["POST"])
@wajib_admin
def hapus_nota(kode):
    with kunci_data():
        sisa_data = [d for d in baca_data() if d["kode"] != kode]
        tulis_data(sisa_data)
        file_kode_lama = os.path.join(DATA_DIR, "kode_terakhir.txt")
        if os.path.exists(file_kode_lama):
            os.remove(file_kode_lama)
    flash(f"Nota {kode} telah dihapus.")
    return redirect(url_for("admin.admin"))


@admin_bp.route("/keluar")
def keluar():
    session.clear()
    return redirect(url_for("publik.papan"))