"""Ubah kode buku lama (mis. B.1) menjadi format baru matpel_kelas_tahun_nomor (mis. B_7_2026_1).

Cara pakai (dari folder proyek):
    python migrasi_kode.py          # pratinjau, belum mengubah apa pun
    python migrasi_kode.py --jalan  # benar-benar mengubah (otomatis membuat cadangan .bak)
"""
import os, shutil, sqlite3, sys

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("INVENTARIS_DB", os.path.join(BASE, "data", "inventaris.db"))
jalan = "--jalan" in sys.argv

db = sqlite3.connect(DB_PATH)
rows = db.execute("""SELECT e.id_eksemplar, e.kode_eksemplar, b.kode_mapel, b.tingkat_kelas, b.jadwal_pengadaan, e.id_buku
                     FROM eksemplar_buku e JOIN buku b ON b.id_buku=e.id_buku
                     ORDER BY b.kode_mapel, b.tingkat_kelas, b.jadwal_pengadaan, e.nomor_induk""").fetchall()
urut, perubahan = {}, []
for id_e, lama, mapel, kelas, jadwal, id_buku in rows:
    if lama.count("_") == 3:      # sudah format baru
        continue
    tahun = (jadwal or "")[:4] or "0000"
    prefix = f"{mapel}_{kelas or 0}_{tahun}"
    urut[prefix] = urut.get(prefix, 0) + 1
    perubahan.append((id_e, lama, f"{prefix}_{urut[prefix]}", urut[prefix]))

for _, lama, baru, _ in perubahan[:15]:
    print(f"{lama:12} -> {baru}")
print(f"Total {len(perubahan)} kode akan diubah.")

if jalan and perubahan:
    shutil.copy(DB_PATH, DB_PATH + ".bak")
    # nomor_induk ikut disesuaikan; dua tahap agar tidak bentrok dengan UNIQUE
    db.execute("UPDATE eksemplar_buku SET nomor_induk = nomor_induk + 1000000")
    for id_e, _, baru, no in perubahan:
        db.execute("UPDATE eksemplar_buku SET kode_eksemplar=?, nomor_induk=? WHERE id_eksemplar=?", (baru, no, id_e))
    db.commit()
    print("Selesai. Cadangan:", DB_PATH + ".bak")
elif not jalan:
    print("Ini hanya pratinjau. Jalankan dengan --jalan untuk menerapkan.")
