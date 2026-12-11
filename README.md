# Inventaris Perpustakaan Sekolah (SMP Kelas 7–9)

Aplikasi web (Flask + SQLite) berdasarkan dokumen REQ/FR/NFR.

## Menjalankan
```bash
pip install -r requirements.txt
python app.py --demo      # --demo opsional: isi data contoh
# buka http://localhost:5000
```
# cloudflared tunnel --url http://127.0.0.1:5000

Akun awal: `admin / admin123` (pustakawan & kepala perpus) dan `siswa / siswa123` (hanya katalog).
**Ganti kata sandi** di menu *Akun* sebelum dipakai. Untuk jaringan sekolah: `HOST=0.0.0.0 python app.py`
(produksi: `gunicorn app:app`). Database: `data/inventaris.db` (backup = salin file ini).

## Pemetaan kebutuhan
| Kebutuhan | Lokasi di aplikasi |
|---|---|
| REQ-01 / FR-01 kode `mapel_kelas_tahun_nomor` (mis. B_7_2026_1), kelas, kategori, Dana BOS, tahun/bulan, jumlah | Inventaris Buku → Tambah |
| REQ-02 / FR-02 distribusi paket per rombel 7A–9G & guru; kode tertukar = "Error" | Peminjaman, Pengembalian, Peminjam |
| REQ-03 / FR-03 buku hilang, blokir otomatis, "Sudah Diganti", toleransi tukar kode | Riwayat / detail Peminjam / Pengembalian |
| REQ-04 / FR-04 jatuh tempo +3 hari, denda Rp 100/hari (ubah di `app.py`: `LAMA_PINJAM_NOVEL`, `DENDA_PER_HARI`) | Peminjaman & Pengembalian (pratinjau denda) |
| REQ-05 / FR-05 pencarian instan + scan (pemindai USB atau kamera) + filter semester | Cari, Laporan |
| REQ-06 / FR-06 kondisi Layak/Rusak/Usulan Penghapusan/Hilang, arsip gudang | Kondisi & Penghapusan (cetak) |
| REQ-07 laporan semester (Ganjil Jul–Des, Genap Jan–Jun), cetak & CSV | Laporan |
| REQ-08 / NFR-01 katalog siswa terpisah, RBAC server-side | Katalog; siswa dapat 403 di menu admin |
| NFR-02 UI sederhana tema biru | `static/style.css` |

## Catatan perilaku
- Satu baris buku = satu eksemplar; menambah "jumlah 30" membuat 30 kode berurutan.
- Penukaran kode hanya ditoleransi untuk buku paket dengan mapel & kelas sama.
- Buku yang sudah punya riwayat pinjam tidak dapat dihapus (gunakan Usulan Penghapusan).
- Kamera scan memakai `BarcodeDetector` (Chrome/Edge); pemindai USB bekerja di semua browser.
