# LaundryWangi

Sistem pendaftaran dan pelacakan laundry kiloan (Flask). Data disimpan di file **CSV** (`data_laundry.csv`) yang bisa dibuka di Excel.

## Fitur
- **Papan antrean publik** dengan nama dan nomor WA disamarkan
- **Lacak nota pelanggan**: progres + waktu tiap tahap, jumlah pakaian, catatan, status pembayaran
- **Pembayaran** tunai / QRIS / transfer, tagihan belum lunas
- **Rekap harian** (`/admin/rekap`): uang diterima per metode, cek selisih kas tunai
- **Edit nota**: koreksi nama, WA, berat, layanan, jumlah pakaian, catatan (total dihitung ulang; nota yang sudah lunas dikunci berat/layanannya)
- **Jumlah pakaian (pcs) dan catatan** per nota, tampil di panel admin, halaman pelanggan, dan pesan WA
- **Pencarian** (nama, kode nota, no. WA, catatan), filter, dan halaman (15 nota per halaman)
- **Pengingat** cucian "Siap Diambil" > 3 hari, dengan tombol WA pengingat
- Pesan WhatsApp berisi status, info pembayaran, dan link lacak

## Menjalankan di komputer
```bash
pip install -r requirements.txt
python app.py
```
Buka http://localhost:5000 . Admin: `/admin` (PIN default `1234`).

## Format data
`data_laundry.csv` punya 15 kolom. 9 kolom pertama sama dengan versi lama, jadi **file CSV lama tetap bisa dipakai**; kolom baru (`jumlah, catatan, metode_bayar, status_bayar, waktu_bayar, riwayat`) terisi otomatis saat nota disimpan atau diubah.
Kolom `riwayat` berisi tahap dan jamnya (`Dicuci@2026-11-23 09:39|Siap Diambil@...`). Sebaiknya jangan diedit manual.
Nomor nota disimpan di `kode_terakhir.txt` agar nomor yang sudah dihapus tidak dipakai lagi.
Kalau mengedit CSV di Excel, simpan sebagai **CSV UTF-8** dan tutup file sebelum menjalankan aplikasi.

## Environment variable
| Nama | Fungsi |
|---|---|
| `PIN_ADMIN` | PIN login admin (**wajib diganti** saat deploy) |
| `SECRET_KEY` | Kunci sesi (**wajib diganti** saat deploy) |
| `BASE_URL` | Alamat situs, mis. `https://laundrywangi.onrender.com` (untuk link lacak di WA) |
| `DATA_DIR` | Folder penyimpanan CSV, mis. `/var/data` (Persistent Disk Render) |

## Deploy di Render
- Start command: `gunicorn app:app`
- **Penting:** disk Render biasa dihapus saat redeploy, sehingga CSV ikut hilang. Pasang **Persistent Disk** (mis. mount ke `/var/data`) dan set `DATA_DIR=/var/data`.
- `.gitignore` sudah mengabaikan `data_laundry.csv`. Jika file itu sudah pernah di-commit, hapus dari GitHub dengan `git rm --cached data_laundry.csv` lalu commit.
- Cadangkan `data_laundry.csv` secara berkala (unduh dari disk atau salin manual).