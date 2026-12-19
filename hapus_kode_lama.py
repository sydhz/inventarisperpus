"""Hapus PERMANEN semua buku berkode lama (huruf.angka, mis. N.4 / B.1 / M.3),
beserta riwayat peminjaman dan usulan penghapusannya.

Kode format baru (mis. B_7_2026_1) TIDAK disentuh.

Cara pakai (dari folder proyek, hentikan aplikasi dulu):
    python hapus_kode_lama.py          # pratinjau, belum menghapus apa pun
    python hapus_kode_lama.py --jalan  # benar-benar menghapus (otomatis membuat cadangan .bak)
"""
import os, re, shutil, sqlite3, sys

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("INVENTARIS_DB", os.path.join(BASE, "data", "inventaris.db"))
jalan = "--jalan" in sys.argv
LAMA = re.compile(r"^[A-Za-z]+\.\d+$")          # huruf.angka

db = sqlite3.connect(DB_PATH)
db.execute("PRAGMA foreign_keys = ON")

eks = [r for r in db.execute(
    """SELECT e.id_eksemplar, e.kode_eksemplar, e.id_buku, b.judul_buku
         FROM eksemplar_buku e JOIN buku b ON b.id_buku=e.id_buku
        ORDER BY e.id_buku, e.nomor_induk""") if LAMA.match(r[1])]
if not eks:
    print("Tidak ada buku berkode lama. Tidak ada yang perlu dihapus.")
    sys.exit(0)

ids = [r[0] for r in eks]
judul_terkait = sorted({r[2] for r in eks})
ph = ",".join("?" * len(ids))

n_detail = db.execute(f"SELECT COUNT(*) FROM detail_peminjaman WHERE id_eksemplar IN ({ph})", ids).fetchone()[0]
n_usul = db.execute(f"SELECT COUNT(*) FROM penghapusan_buku WHERE id_eksemplar IN ({ph})", ids).fetchone()[0]
pinjam_terkait = [r[0] for r in db.execute(
    f"SELECT DISTINCT id_peminjaman FROM detail_peminjaman WHERE id_eksemplar IN ({ph})", ids)]

print("Buku yang akan dihapus permanen:")
per_judul = {}
for _, kode, _, judul in eks:
    per_judul.setdefault(judul, []).append(kode)
for judul, kodes in per_judul.items():
    print(f"  {judul}: {', '.join(kodes)}")
print(f"\nTotal {len(eks)} buku, {len(per_judul)} judul")
print(f"Riwayat peminjaman (baris detail) ikut terhapus : {n_detail}")
print(f"Usulan penghapusan ikut terhapus                 : {n_usul}")

if not jalan:
    print("\nIni hanya pratinjau. Jalankan dengan --jalan untuk menghapus.")
    sys.exit(0)

shutil.copy(DB_PATH, DB_PATH + ".bak")
try:
    db.execute(f"DELETE FROM penghapusan_buku WHERE id_eksemplar IN ({ph})", ids)
    db.execute(f"DELETE FROM detail_peminjaman WHERE id_eksemplar IN ({ph})", ids)
    # transaksi peminjaman yang kini tidak punya detail sama sekali ikut dibersihkan
    kosong = [p for p in pinjam_terkait if not db.execute(
        "SELECT 1 FROM detail_peminjaman WHERE id_peminjaman=?", (p,)).fetchone()]
    for p in kosong:
        db.execute("DELETE FROM melakukan WHERE id_peminjaman=?", (p,))
        db.execute("DELETE FROM peminjaman WHERE id_peminjaman=?", (p,))
    db.execute(f"DELETE FROM eksemplar_buku WHERE id_eksemplar IN ({ph})", ids)
    # judul yang jadi tanpa buku dihapus; sisanya hitung ulang stok
    judul_dihapus = 0
    for idb in judul_terkait:
        if db.execute("SELECT 1 FROM eksemplar_buku WHERE id_buku=?", (idb,)).fetchone():
            total = db.execute("SELECT COUNT(*) FROM eksemplar_buku WHERE id_buku=? AND kondisi_buku!='Usulan Penghapusan'", (idb,)).fetchone()[0]
            ters = db.execute("""SELECT COUNT(*) FROM eksemplar_buku e WHERE e.id_buku=? AND e.kondisi_buku='Layak'
                                  AND e.status_sirkulasi='Tersedia' AND NOT EXISTS (SELECT 1 FROM detail_peminjaman dp
                                  WHERE dp.id_eksemplar=e.id_eksemplar AND dp.status_kembali='Dipinjam')""", (idb,)).fetchone()[0]
            db.execute("UPDATE buku SET stok_total=?, stok_teredia=? WHERE id_buku=?", (total, ters, idb))
        else:
            db.execute("DELETE FROM buku WHERE id_buku=?", (idb,))
            judul_dihapus += 1
    db.commit()
except Exception:
    db.rollback()
    raise
print(f"\nSelesai. {len(eks)} buku, {n_detail} riwayat, {len(kosong)} transaksi kosong, {judul_dihapus} judul dihapus.")
print("Cadangan sebelum penghapusan:", DB_PATH + ".bak")
