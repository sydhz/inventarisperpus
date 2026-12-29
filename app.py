"""
Sistem Inventaris Perpustakaan Sekolah (SMP kelas 7-9)
Flask + SQLite. Memenuhi REQ-01..08, FR-01..06, NFR-01..02 & ERD SIBS2C-11.

Jalankan:  python app.py            (http://localhost:5000)
Data demo: python app.py --demo
"""
import csv
import io
import os
import re
import secrets
import sqlite3
import sys
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (Flask, Response, abort, flash, g, jsonify, redirect,
                   render_template, request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("INVENTARIS_DB", os.path.join(BASE, "data", "inventaris.db"))

# ---- Aturan bisnis (REQ-04 / FR-04) ----
LAMA_PINJAM_NOVEL = 3      # hari
DENDA_PER_HARI = 100       # Rp / hari
KONDISI = ["Layak", "Rusak", "Usulan Penghapusan", "Hilang"]
KATEGORI = ["Paket", "Novel", "Umum"]
ROMBEL_RE = re.compile(r"^[789][A-G]$")
PER_PAGE = 50

app = Flask(__name__)


def _secret():
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    p = os.path.join(os.path.dirname(DB_PATH), "secret.key")
    if not os.path.exists(p):
        with open(p, "w") as f:
            f.write(secrets.token_hex(32))
    return open(p).read().strip()


app.secret_key = _secret()
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"


# ------------------------------------------------------------------ DB
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def q(sql, args=(), one=False):
    cur = get_db().execute(sql, args)
    rows = cur.fetchall()
    return (rows[0] if rows else None) if one else rows


def _ensure_rombel(db, rombel_kode, d=None):
    rombel_kode = (rombel_kode or "").strip().upper()
    if not ROMBEL_RE.match(rombel_kode):
        return None
    row = db.execute("SELECT id_rombel FROM rombel WHERE nama_rombel=?", (rombel_kode,)).fetchone()
    if row:
        return row[0]
    ta, _ = semester_of(d or today())
    kelas = int(rombel_kode[0])
    cur = db.execute(
        "INSERT INTO rombel(tahun_ajaran, tingkat_kelas, nama_rombel) VALUES (?,?,?)",
        (ta, kelas, rombel_kode)
    )
    return cur.lastrowid


def sinkron_stok_buku(db, id_buku):
    """Sinkronkan stok_total dan stok_teredia pada tabel buku dari eksemplar_buku + detail_peminjaman."""
    total = db.execute(
        "SELECT COUNT(*) FROM eksemplar_buku WHERE id_buku=? AND kondisi_buku != 'Usulan Penghapusan'",
        (id_buku,)
    ).fetchone()[0]
    tersedia = db.execute(
        """SELECT COUNT(*) FROM eksemplar_buku e
           WHERE e.id_buku=?
             AND e.kondisi_buku = 'Layak'
             AND e.status_sirkulasi = 'Tersedia'
             AND NOT EXISTS (
                 SELECT 1 FROM detail_peminjaman dp
                 WHERE dp.id_eksemplar = e.id_eksemplar AND dp.status_kembali = 'Dipinjam'
             )""",
        (id_buku,)
    ).fetchone()[0]
    db.execute(
        "UPDATE buku SET stok_total=?, stok_teredia=? WHERE id_buku=?",
        (total, tersedia, id_buku)
    )


def pulihkan_status_eksemplar(db):
    """Eksemplar berstatus 'Dipinjam' tanpa pinjaman aktif dikembalikan ke status sebenarnya."""
    macet = db.execute("""SELECT id_eksemplar, id_buku FROM eksemplar_buku e
                          WHERE status_sirkulasi='Dipinjam' AND NOT EXISTS (
                              SELECT 1 FROM detail_peminjaman dp
                              WHERE dp.id_eksemplar=e.id_eksemplar AND dp.status_kembali='Dipinjam')""").fetchall()
    for id_eksemplar, id_buku in macet:
        db.execute("""UPDATE eksemplar_buku SET status_sirkulasi=
                        CASE WHEN kondisi_buku='Layak' THEN 'Tersedia' ELSE 'Tidak Tersedia' END
                      WHERE id_eksemplar=?""", (id_eksemplar,))
        sinkron_stok_buku(db, id_buku)
    db.commit()


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    db = sqlite3.connect(DB_PATH)
    db.execute("PRAGMA foreign_keys = ON")
    with open(os.path.join(BASE, "schema.sql"), encoding="utf-8") as f:
        db.executescript(f.read())
    if not db.execute("SELECT 1 FROM mapel LIMIT 1").fetchone():
        db.executemany("INSERT INTO mapel(kode,nama) VALUES (?,?)", [
            ("B", "Bahasa Indonesia"), ("E", "Bahasa Inggris"), ("M", "Matematika"),
            ("A", "IPA"), ("S", "IPS"), ("P", "Pancasila"), ("R", "PAI dan Budi Pekerti"),
            ("J", "PJOK"), ("K", "Informatika"), ("N", "Novel / Non-akademis"),
            ("U", "Buku Umum"),
        ])
    # Samakan nama mapel dengan formulir peminjaman asli & tambah yang belum ada.
    # Aman dijalankan berulang; kode mapel (dan kode buku) tidak berubah.
    for kode, lama, baru in (("P", "PPKn", "Pancasila"),
                             ("R", "Pendidikan Agama", "PAI dan Budi Pekerti")):
        db.execute("UPDATE mapel SET nama=? WHERE kode=? AND nama=?", (baru, kode, lama))
    # kode 2 huruf versi awal (SB, BS) dipindah ke 1 huruf; buku & kode bukunya ikut diperbarui
    for lama, baru in (("SB", "T"), ("BS", "D")):
        row = db.execute("SELECT nama FROM mapel WHERE kode=?", (lama,)).fetchone()
        if row and not db.execute("SELECT 1 FROM mapel WHERE kode=?", (baru,)).fetchone():
            db.execute("INSERT INTO mapel(kode,nama) VALUES (?,?)", (baru, row[0]))
            db.execute("UPDATE buku SET kode_mapel=? WHERE kode_mapel=?", (baru, lama))
            db.execute("""UPDATE eksemplar_buku SET kode_eksemplar = ? || substr(kode_eksemplar, ?)
                           WHERE kode_eksemplar LIKE ? ESCAPE '\\'""",
                       (baru, len(lama) + 1, lama + "\\_%"))
            db.execute("DELETE FROM mapel WHERE kode=?", (lama,))
    db.executemany("INSERT OR IGNORE INTO mapel(kode,nama) VALUES (?,?)", [
        ("T", "Seni Budaya: Seni Tari/Musik/Teater/Rupa"), ("D", "Bahasa Sunda"),
    ])
    if not db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        db.execute(
            "INSERT INTO users(nama_lengkap,username,password,role) VALUES (?,?,?,?)",
            ("Pustakawan", "admin", generate_password_hash("admin123"), "admin")
        )
        db.execute(
            "INSERT INTO users(nama_lengkap,username,password,role) VALUES (?,?,?,?)",
            ("Akun Siswa", "siswa", generate_password_hash("siswa123"), "siswa")
        )
    pulihkan_status_eksemplar(db)
    db.commit()
    db.close()


# ------------------------------------------------------------------ Auth + CSRF (NFR-01)
def current_user():
    if "uid" not in session:
        return None
    if "user" not in g:
        g.user = q("SELECT * FROM users WHERE id_user=?", (session["uid"],), one=True)
    return g.user


def login_required(f):
    @wraps(f)
    def w(*a, **k):
        if not current_user():
            return redirect(url_for("login", next=request.path))
        return f(*a, **k)
    return w


def admin_required(f):
    @wraps(f)
    def w(*a, **k):
        u = current_user()
        if not u:
            return redirect(url_for("login", next=request.path))
        if u["role"] != "admin":
            abort(403)
        return f(*a, **k)
    return w


def siswa_required(f):
    @wraps(f)
    def w(*a, **k):
        u = current_user()
        if not u:
            return redirect(url_for("login", next=request.path))
        if u["role"] != "siswa":
            return redirect(url_for("dashboard"))
        return f(*a, **k)
    return w


def buat_prefix(kode_mapel, kelas, tahun):
    """Format kode buku: matpel_kelas_tahunterbit_nomorbuku (kelas 0 = novel/umum)."""
    return f"{kode_mapel}_{kelas or 0}_{tahun}"


def nomor_berikutnya(db, prefix):
    """Nomor buku berikutnya untuk kombinasi matpel_kelas_tahun yang sama."""
    row = db.execute(
        """SELECT COALESCE(MAX(nomor_induk),0)+1 FROM eksemplar_buku
           WHERE kode_eksemplar LIKE ? ESCAPE '\\'""",
        (prefix.replace("_", "\\_") + "\\_%",)
    ).fetchone()
    return row[0]


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


@app.before_request
def check_csrf():
    if request.method == "POST":
        if not secrets.compare_digest(request.form.get("_csrf", ""), session.get("csrf", "x")):
            abort(400, "Token CSRF tidak valid. Muat ulang halaman.")


@app.errorhandler(403)
def forbidden(_):
    return render_template("error.html", kode=403,
                           pesan="Anda tidak memiliki hak akses ke halaman ini."), 403


@app.errorhandler(404)
def notfound(_):
    return render_template("error.html", kode=404, pesan="Halaman tidak ditemukan."), 404


@app.errorhandler(400)
def badreq(e):
    return render_template("error.html", kode=400, pesan=getattr(e, "description", "Permintaan tidak valid.")), 400


# ------------------------------------------------------------------ Helper
def today():
    return date.today()


def parse_date(s, default=None):
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return default


def rupiah(n):
    return "Rp " + f"{int(n or 0):,}".replace(",", ".")


def tgl_id(s):
    d = parse_date(s)
    return d.strftime("%d-%m-%Y") if d else "-"


BULAN = ["", "Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli",
         "Agustus", "September", "Oktober", "November", "Desember"]


def semester_of(d):
    """Juli-Desember = Ganjil, Januari-Juni = Genap."""
    if d.month >= 7:
        return f"{d.year}/{d.year + 1}", "Ganjil"
    return f"{d.year - 1}/{d.year}", "Genap"


def semester_range(ta, sem):
    y = int(ta.split("/")[0])
    if sem == "Ganjil":
        return date(y, 7, 1), date(y, 12, 31)
    return date(y + 1, 1, 1), date(y + 1, 6, 30)


def semester_options():
    years = {today().year}
    for r in q("SELECT MIN(tanggal_peminjaman) a, MAX(tanggal_peminjaman) b FROM peminjaman"):
        for v in (r["a"], r["b"]):
            d = parse_date(v)
            if d:
                years.add(d.year)
    for r in q("SELECT MIN(created_at) a FROM buku"):
        d = parse_date(r["a"])
        if d:
            years.add(d.year)
    opts = set()
    for y in years:
        for d in (date(y, 8, 1), date(y, 2, 1)):
            opts.add(semester_of(d))
    return sorted(opts, reverse=True)


def paginate(total):
    page = max(1, request.args.get("page", 1, type=int))
    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    page = min(page, pages)
    return page, pages, (page - 1) * PER_PAGE


def label_peminjam(p):
    rombel_label = p["nama_rombel"] or "Guru"
    return f"{p['nomor_id']} · {p['nama_anggota']} ({rombel_label})"


def cari_peminjam(teks):
    teks = (teks or "").strip()
    if not teks:
        return None
    nomor = teks.split(" · ")[0].strip()
    p = q("""SELECT a.*, r.nama_rombel, r.tingkat_kelas AS kelas,
                a.nama_anggota AS nama, a.jenis_anggota AS tipe
             FROM anggota a
             LEFT JOIN rombel r ON r.id_rombel = a.id_rombel
             WHERE a.nomor_id=?""", (nomor,), one=True)
    if p:
        return p
    rows = q("""SELECT a.*, r.nama_rombel, r.tingkat_kelas AS kelas,
                   a.nama_anggota AS nama, a.jenis_anggota AS tipe
                FROM anggota a
                LEFT JOIN rombel r ON r.id_rombel = a.id_rombel
                WHERE lower(a.nama_anggota)=lower(?)""", (teks,))
    return rows[0] if len(rows) == 1 else None


def tanggungan_hilang(anggota_id):
    """FR-03: anggota diblokir selama ada eksemplar berstatus 'Hilang' (belum 'Diganti')."""
    return q("""SELECT dp.*, p.id_peminjaman, p.id_anggota, e.kode_eksemplar AS kode, b.judul_buku AS judul
                FROM detail_peminjaman dp
                JOIN peminjaman p ON p.id_peminjaman = dp.id_peminjaman
                JOIN eksemplar_buku e ON e.id_eksemplar = dp.id_eksemplar
                JOIN buku b ON b.id_buku = e.id_buku
                WHERE p.id_anggota=? AND dp.status_kembali='Hilang'""", (anggota_id,))


def hitung_denda(jatuh_tempo, tgl_kembali):
    jt = parse_date(jatuh_tempo)
    if not jt:
        return 0, 0
    telat = max(0, (tgl_kembali - jt).days)
    return telat, telat * DENDA_PER_HARI


def buku_by_kode(kode):
    """Mengambil detail eksemplar beserta info induk bukunya berdasarkan kode_eksemplar."""
    return q("""SELECT e.*, e.kode_eksemplar AS kode, e.kondisi_buku AS kondisi,
                   b.judul_buku AS judul, b.kode_mapel, b.kategori, b.tingkat_kelas AS kelas
                FROM eksemplar_buku e
                JOIN buku b ON b.id_buku = e.id_buku
                WHERE upper(e.kode_eksemplar)=upper(?)""", ((kode or "").strip(),), one=True)


def pinjaman_aktif(id_eksemplar):
    return q("""SELECT dp.*, p.id_peminjaman, p.id_anggota, p.jenis_peminjaman AS jenis,
                   p.tanggal_peminjaman AS tgl_pinjam, p.tanggal_jatuh_tempo AS jatuh_tempo,
                   a.nama_anggota AS nama, a.nomor_id, r.nama_rombel AS rombel
                FROM detail_peminjaman dp
                JOIN peminjaman p ON p.id_peminjaman = dp.id_peminjaman
                JOIN anggota a ON a.id_anggota = p.id_anggota
                LEFT JOIN rombel r ON r.id_rombel = a.id_rombel
                WHERE dp.id_eksemplar=? AND dp.status_kembali='Dipinjam'""", (id_eksemplar,), one=True)


def aset_versi(nama):
    """Versi file static (waktu ubah) -> ?v=... agar browser selalu memuat CSS/JS terbaru."""
    try:
        return int(os.path.getmtime(os.path.join(BASE, "static", nama)))
    except OSError:
        return 0


@app.context_processor
def inject():
    return dict(user=current_user(), csrf_token=csrf_token, rupiah=rupiah, tgl_id=tgl_id,
                KONDISI=KONDISI, KATEGORI=KATEGORI, BULAN=BULAN, DENDA=DENDA_PER_HARI,
                LAMA=LAMA_PINJAM_NOVEL, today=today().isoformat(), aset_v=aset_versi)


# ------------------------------------------------------------------ Login
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        u = q("SELECT * FROM users WHERE username=?",
              (request.form.get("username", "").strip(),), one=True)
        if u and check_password_hash(u["password"], request.form.get("password", "")):
            session.clear()
            session["uid"] = u["id_user"]
            nxt = request.args.get("next", "")
            if u["role"] == "siswa":
                return redirect(url_for("katalog"))
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("dashboard"))
        flash("Nama pengguna atau kata sandi salah.", "error")
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@login_required
def index():
    return redirect(url_for("dashboard" if current_user()["role"] == "admin" else "katalog"))


# ------------------------------------------------------------------ Dashboard
@app.route("/dashboard")
@admin_required
def dashboard():
    s = q("""SELECT COUNT(*) total,
             SUM(kondisi_buku='Layak') layak, SUM(kondisi_buku='Rusak') rusak,
             SUM(kondisi_buku='Usulan Penghapusan') usulan, SUM(kondisi_buku='Hilang') hilang
             FROM eksemplar_buku""", one=True)
    dipinjam = q("SELECT COUNT(*) c FROM detail_peminjaman WHERE status_kembali='Dipinjam'", one=True)["c"]
    diblokir = q("""SELECT COUNT(DISTINCT p.id_anggota) c
                    FROM detail_peminjaman dp
                    JOIN peminjaman p ON p.id_peminjaman = dp.id_peminjaman
                    WHERE dp.status_kembali='Hilang'""", one=True)["c"]
    telat = q("""SELECT dp.*, p.tanggal_jatuh_tempo AS jatuh_tempo, e.kode_eksemplar AS kode,
                    b.judul_buku AS judul, a.nama_anggota AS nama, r.nama_rombel AS rombel
                 FROM detail_peminjaman dp
                 JOIN peminjaman p ON p.id_peminjaman = dp.id_peminjaman
                 JOIN eksemplar_buku e ON e.id_eksemplar = dp.id_eksemplar
                 JOIN buku b ON b.id_buku = e.id_buku
                 JOIN anggota a ON a.id_anggota = p.id_anggota
                 LEFT JOIN rombel r ON r.id_rombel = a.id_rombel
                 WHERE dp.status_kembali='Dipinjam'
                   AND p.tanggal_jatuh_tempo IS NOT NULL
                   AND p.tanggal_jatuh_tempo < ?
                 ORDER BY p.tanggal_jatuh_tempo""", (today().isoformat(),))
    telat = [dict(r, hari=(today() - parse_date(r["jatuh_tempo"])).days) for r in telat]
    per_kelas = q("""SELECT COALESCE(CAST(b.tingkat_kelas AS TEXT),'-') kelas, COUNT(*) n
                     FROM eksemplar_buku e
                     JOIN buku b ON b.id_buku = e.id_buku
                     GROUP BY b.tingkat_kelas ORDER BY b.tingkat_kelas""")
    return render_template("dashboard.html", s=s, dipinjam=dipinjam, diblokir=diblokir,
                           telat=telat, per_kelas=per_kelas)


# ------------------------------------------------------------------ Mapel
@app.route("/mapel", methods=["GET", "POST"])
@admin_required
def mapel():
    if request.method == "POST":
        kode = request.form.get("kode", "").strip().upper()
        nama = request.form.get("nama", "").strip()
        if not re.fullmatch(r"[A-Z0-9]{1,5}", kode) or not nama:
            flash("Kode mapel 1–5 huruf/angka dan nama wajib diisi.", "error")
        elif q("SELECT 1 FROM mapel WHERE kode=?", (kode,), one=True):
            flash(f"Kode {kode} sudah dipakai.", "error")
        else:
            get_db().execute("INSERT INTO mapel(kode,nama) VALUES (?,?)", (kode, nama))
            get_db().commit()
            flash(f"Mapel {kode} – {nama} ditambahkan.", "ok")
        return redirect(url_for("mapel"))
    rows = q("""SELECT m.*, (SELECT COUNT(*) FROM eksemplar_buku e JOIN buku b ON b.id_buku=e.id_buku WHERE b.kode_mapel=m.kode) n
                FROM mapel m ORDER BY m.nama""")
    return render_template("mapel.html", rows=rows)


# ------------------------------------------------------------------ Buku & Eksemplar (REQ-01, FR-01)
def masuk_label(jadwal):
    """'2026-07' -> 'Juli 2026'; '2026' -> '2026'."""
    j = (jadwal or "").strip()
    if len(j) >= 7 and j[4] == "-" and j[5:7].isdigit() and 1 <= int(j[5:7]) <= 12:
        return f"{BULAN[int(j[5:7])]} {j[:4]}"
    return j[:4]


SQL_DIPINJAM = """EXISTS (SELECT 1 FROM detail_peminjaman dp
                           WHERE dp.id_eksemplar=e.id_eksemplar AND dp.status_kembali='Dipinjam')"""


def filter_buku():
    """Filter tingkat JUDUL. Pencarian kode & kondisi dicocokkan ke eksemplar milik judul tsb."""
    where, args = ["EXISTS (SELECT 1 FROM eksemplar_buku e0 WHERE e0.id_buku=b.id_buku)"], []
    qs = request.args.get("q", "").strip()
    if qs:
        where.append("""(b.judul_buku LIKE ? OR EXISTS (SELECT 1 FROM eksemplar_buku e1
                         WHERE e1.id_buku=b.id_buku AND e1.kode_eksemplar LIKE ?))""")
        args += [f"%{qs}%", f"%{qs}%"]
    kond = request.args.get("kondisi", "").strip()
    if kond:
        where.append("""EXISTS (SELECT 1 FROM eksemplar_buku e2
                         WHERE e2.id_buku=b.id_buku AND e2.kondisi_buku=?)""")
        args.append(kond)
    for key, col in (("kelas", "b.tingkat_kelas"), ("kategori", "b.kategori"), ("mapel", "b.kode_mapel")):
        v = request.args.get(key, "").strip()
        if v:
            where.append(f"{col}=?")
            args.append(v)
    return " AND ".join(where), args


@app.route("/buku")
@admin_required
def buku_list():
    where, args = filter_buku()
    base = """FROM buku b JOIN mapel m ON m.kode = b.kode_mapel"""
    total = q(f"SELECT COUNT(*) c {base} WHERE {where}", args, one=True)["c"]
    page, pages, off = paginate(total)
    rows = q(f"""SELECT b.id_buku AS id, b.judul_buku AS judul, b.tingkat_kelas AS kelas, b.kategori,
                    b.sumber_dana AS sumber, b.jadwal_pengadaan, b.kode_mapel, m.nama mapel_nama,
                    (SELECT COUNT(*) FROM eksemplar_buku e WHERE e.id_buku=b.id_buku) jumlah,
                    (SELECT COUNT(*) FROM eksemplar_buku e WHERE e.id_buku=b.id_buku
                        AND e.kondisi_buku='Layak' AND NOT {SQL_DIPINJAM}) tersedia,
                    (SELECT COUNT(*) FROM eksemplar_buku e WHERE e.id_buku=b.id_buku
                        AND {SQL_DIPINJAM}) dipinjam,
                    (SELECT COUNT(*) FROM eksemplar_buku e WHERE e.id_buku=b.id_buku
                        AND e.kondisi_buku IN ('Rusak','Hilang')) rusak_hilang
                 {base}
                 WHERE {where}
                 ORDER BY b.tingkat_kelas, b.kode_mapel, b.judul_buku
                 LIMIT {PER_PAGE} OFFSET {off}""", args)
    rows = [dict(r, masuk=masuk_label(r["jadwal_pengadaan"])) for r in rows]
    return render_template("buku_list.html", rows=rows, total=total, page=page, pages=pages,
                           mapel=q("SELECT * FROM mapel ORDER BY nama"), f=request.args)


@app.route("/buku/<int:idb>/detail")
@admin_required
def buku_detail(idb):
    jd = q("""SELECT b.id_buku AS id, b.judul_buku AS judul, b.tingkat_kelas AS kelas, b.kategori,
                     b.sumber_dana AS sumber, b.jadwal_pengadaan, b.kode_mapel, m.nama mapel_nama
                FROM buku b JOIN mapel m ON m.kode = b.kode_mapel
               WHERE b.id_buku=?""", (idb,), one=True) or abort(404)
    jumlah = q("SELECT COUNT(*) c FROM eksemplar_buku WHERE id_buku=?", (idb,), one=True)["c"]
    cari = request.args.get("q", "").strip()
    where, args = "e.id_buku=?", [idb]
    if cari:
        where += " AND e.kode_eksemplar LIKE ?"
        args.append(f"%{cari}%")
    total = q(f"SELECT COUNT(*) c FROM eksemplar_buku e WHERE {where}", args, one=True)["c"]
    page, pages, off = paginate(total)
    rows = q(f"""SELECT e.id_eksemplar AS id, e.kode_eksemplar AS kode, e.nomor_induk AS no_induk,
                    e.kondisi_buku AS kondisi, e.status_sirkulasi, e.lokasi, e.catatan,
                    (SELECT COUNT(*) FROM detail_peminjaman dp
                     WHERE dp.id_eksemplar=e.id_eksemplar AND dp.status_kembali='Dipinjam') dipinjam
                 FROM eksemplar_buku e
                 WHERE {where}
                 ORDER BY e.nomor_induk
                 LIMIT {PER_PAGE} OFFSET {off}""", args)
    return render_template("buku_detail.html", j=dict(jd, masuk=masuk_label(jd["jadwal_pengadaan"])),
                           rows=rows, total=total, jumlah=jumlah, cari=cari, page=page, pages=pages)


def _int(v, lo=None, hi=None):
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    if (lo is not None and n < lo) or (hi is not None and n > hi):
        return None
    return n


@app.route("/buku/tambah", methods=["GET", "POST"])
@admin_required
def buku_tambah():
    mp = q("SELECT * FROM mapel ORDER BY nama")
    if request.method == "POST":
        f = request.form
        judul = f.get("judul", "").strip()
        kategori = f.get("kategori")
        kode_mapel = f.get("kode_mapel")
        kelas = _int(f.get("kelas"), 7, 9)
        jumlah = _int(f.get("jumlah", 1), 1, 500)
        tahun = _int(f.get("tahun"), 1990, 2100)
        bulan = _int(f.get("bulan"), 1, 12)
        awal = _int(f.get("no_awal"), 1) if f.get("no_awal") else None
        kondisi = f.get("kondisi", "Layak")
        err = None
        if not judul:
            err = "Judul wajib diisi."
        elif kategori not in KATEGORI:
            err = "Kategori tidak valid."
        elif not q("SELECT 1 FROM mapel WHERE kode=?", (kode_mapel,), one=True):
            err = "Mata pelajaran tidak valid."
        elif kategori == "Paket" and not kelas:
            err = "Buku paket wajib memiliki tingkat kelas (7, 8, atau 9)."
        elif not tahun:
            err = "Tahun terbit wajib diisi (1990–2100)."
        elif not jumlah:
            err = "Jumlah harus 1–500."
        elif kondisi not in KONDISI:
            err = "Kondisi tidak valid."
        if err:
            flash(err, "error")
            return render_template("buku_form.html", mapel=mp, b=f, edit=False)

        db = get_db()
        prefix = buat_prefix(kode_mapel, kelas, tahun)
        mulai = awal or nomor_berikutnya(db, prefix)
        kodes = [f"{prefix}_{mulai + i}" for i in range(jumlah)]
        dup = [k for k in kodes if db.execute("SELECT 1 FROM eksemplar_buku WHERE kode_eksemplar=?", (k,)).fetchone()]
        if dup:
            flash(f"Kode induk sudah ada: {', '.join(dup[:5])}{'…' if len(dup) > 5 else ''}", "error")
            return render_template("buku_form.html", mapel=mp, b=f, edit=False)

        sumber = f.get("sumber", "Dana BOS").strip() or "Dana BOS"
        jadwal = f"{tahun}-{bulan:02d}" if (tahun and bulan) else (str(tahun) if tahun else None)
        kelas_val = kelas if kelas else None

        induk = db.execute(
            """SELECT id_buku FROM buku
               WHERE judul_buku=? AND kode_mapel=? AND kategori=? AND tingkat_kelas IS ?
                 AND substr(jadwal_pengadaan,1,4)=?""",
            (judul, kode_mapel, kategori, kelas_val, str(tahun))
        ).fetchone()
        if induk:
            id_buku = induk[0]
        else:
            cur = db.execute(
                """INSERT INTO buku(kode_mapel,judul_buku,kategori,tingkat_kelas,sumber_dana,jadwal_pengadaan)
                   VALUES (?,?,?,?,?,?)""",
                (kode_mapel, judul, kategori, kelas_val, sumber, jadwal)
            )
            id_buku = cur.lastrowid

        sirkulasi = "Tersedia" if kondisi == "Layak" else "Tidak Tersedia"
        lokasi_awal = f.get("lokasi", "").strip() or "Rak Perpustakaan"
        catatan_awal = f.get("catatan", "").strip()
        for i in range(jumlah):
            db.execute(
                """INSERT INTO eksemplar_buku(id_buku,kode_eksemplar,nomor_induk,kondisi_buku,status_sirkulasi,lokasi,catatan)
                   VALUES (?,?,?,?,?,?,?)""",
                (id_buku, kodes[i], mulai + i, kondisi, sirkulasi, lokasi_awal, catatan_awal)
            )
        sinkron_stok_buku(db, id_buku)
        db.commit()
        flash(f"{jumlah} buku disimpan dengan kode {kodes[0]}" +
              (f" s.d. {kodes[-1]}" if jumlah > 1 else "") + ".", "ok")
        return redirect(url_for("buku_detail", idb=id_buku))
    return render_template("buku_form.html", mapel=mp, b={"jumlah": 1, "sumber": "Dana BOS",
                           "tahun": today().year, "bulan": today().month, "kondisi": "Layak"}, edit=False)


@app.route("/buku/<int:bid>/edit", methods=["GET", "POST"])
@admin_required
def buku_edit(bid):
    row = q("""SELECT e.id_eksemplar AS id, e.id_buku, e.kode_eksemplar AS kode, e.nomor_induk AS no_induk,
                    e.kondisi_buku AS kondisi, e.status_sirkulasi, e.lokasi, e.catatan,
                    b.judul_buku AS judul, b.tingkat_kelas AS kelas, b.kategori,
                    b.sumber_dana AS sumber, b.jadwal_pengadaan, b.kode_mapel
                 FROM eksemplar_buku e
                 JOIN buku b ON b.id_buku = e.id_buku
                 WHERE e.id_eksemplar=?""", (bid,), one=True) or abort(404)
    b = dict(row)
    # isi awal form: pecah jadwal_pengadaan ('2021-12' atau '2021') jadi tahun & bulan
    j = (b.get("jadwal_pengadaan") or "").strip()
    b["tahun"] = int(j[:4]) if j[:4].isdigit() else ""
    b["bulan"] = int(j[5:7]) if len(j) >= 7 and j[4] == "-" and j[5:7].isdigit() else ""
    if request.method == "POST":
        f = request.form
        kelas = _int(f.get("kelas"), 7, 9)
        if not f.get("judul", "").strip():
            flash("Judul wajib diisi.", "error")
        elif f.get("kategori") not in KATEGORI or f.get("kondisi") not in KONDISI:
            flash("Kategori/kondisi tidak valid.", "error")
        elif f.get("kategori") == "Paket" and not kelas:
            flash("Buku paket wajib memiliki tingkat kelas.", "error")
        else:
            db = get_db()
            thn = _int(f.get("tahun"))
            bln = _int(f.get("bulan"), 1, 12)
            jadwal = f"{thn}-{bln:02d}" if (thn and bln) else (str(thn) if thn else b["jadwal_pengadaan"])
            db.execute(
                """UPDATE buku SET judul_buku=?, tingkat_kelas=?, kategori=?, sumber_dana=?, jadwal_pengadaan=?
                   WHERE id_buku=?""",
                (f["judul"].strip(), kelas, f["kategori"], f.get("sumber", "").strip() or "Dana BOS",
                 jadwal, b["id_buku"])
            )
            sirkulasi = "Dipinjam" if pinjaman_aktif(bid) else ("Tersedia" if f["kondisi"] == "Layak" else "Tidak Tersedia")
            db.execute(
                """UPDATE eksemplar_buku SET kondisi_buku=?, status_sirkulasi=?, lokasi=?, catatan=?
                   WHERE id_eksemplar=?""",
                (f["kondisi"], sirkulasi, f.get("lokasi", "").strip(), f.get("catatan", "").strip(), bid)
            )
            sinkron_stok_buku(db, b["id_buku"])
            db.commit()
            flash("Data buku diperbarui.", "ok")
            return redirect(url_for("buku_detail", idb=b["id_buku"]))
        b = dict(b, **f)
    return render_template("buku_form.html", mapel=q("SELECT * FROM mapel ORDER BY nama"), b=b, edit=True)


@app.route("/buku/<int:bid>/hapus", methods=["POST"])
@admin_required
def buku_hapus(bid):
    row = q("""SELECT e.id_eksemplar, e.id_buku, e.kode_eksemplar AS kode
                 FROM eksemplar_buku e WHERE e.id_eksemplar=?""", (bid,), one=True) or abort(404)
    if q("SELECT 1 FROM detail_peminjaman WHERE id_eksemplar=?", (bid,), one=True):
        flash(f"{row['kode']} punya riwayat peminjaman; ubah kondisinya menjadi 'Usulan Penghapusan' sebagai gantinya.", "error")
    else:
        db = get_db()
        db.execute("DELETE FROM penghapusan_buku WHERE id_eksemplar=?", (bid,))
        db.execute("DELETE FROM eksemplar_buku WHERE id_eksemplar=?", (bid,))
        sinkron_stok_buku(db, row["id_buku"])
        db.commit()
        flash(f"Buku {row['kode']} dihapus.", "ok")
    return redirect(request.referrer or url_for("buku_list"))


# ------------------------------------------------------------------ Kondisi & penghapusan (REQ-06, FR-06)
@app.route("/kondisi", methods=["GET", "POST"])
@admin_required
def kondisi():
    if request.method == "POST":
        b = buku_by_kode(request.form.get("kode"))
        baru = request.form.get("kondisi")
        alasan = request.form.get("catatan", "").strip()
        if not b:
            flash("Kode buku tidak ditemukan.", "error")
        elif baru not in KONDISI:
            flash("Kondisi tidak valid.", "error")
        elif pinjaman_aktif(b["id_eksemplar"]) and baru != "Hilang":
            flash(f"{b['kode']} sedang dipinjam; kembalikan dulu sebelum mengubah kondisi.", "error")
        else:
            db = get_db()
            lokasi = "Gudang Belakang" if baru == "Usulan Penghapusan" else b["lokasi"]
            sirkulasi = "Dipinjam" if pinjaman_aktif(b["id_eksemplar"]) else (
                "Hilang" if baru == "Hilang" else ("Tersedia" if baru == "Layak" else "Tidak Tersedia")
            )
            db.execute(
                """UPDATE eksemplar_buku
                   SET kondisi_buku=?, status_sirkulasi=?, lokasi=?, catatan=COALESCE(?, catatan)
                   WHERE id_eksemplar=?""",
                (baru, sirkulasi, lokasi, alasan or None, b["id_eksemplar"])
            )
            if baru == "Usulan Penghapusan":
                u = current_user()
                db.execute(
                    """INSERT INTO penghapusan_buku(id_eksemplar, id_user, tanggal_usulan, alasan, status_persetujuan)
                       VALUES (?,?,?,?,?)""",
                    (b["id_eksemplar"], u["id_user"] if u else None, today().isoformat(),
                     alasan or "Diubah ke Usulan Penghapusan", "Menunggu")
                )
            sinkron_stok_buku(db, b["id_buku"])
            db.commit()
            flash(f"Kondisi {b['kode']} diubah menjadi '{baru}'."
                  + (" Buku dipindahkan ke daftar arsip penghapusan (Gudang Belakang)." if baru == "Usulan Penghapusan" else ""), "ok")
        return redirect(request.referrer or url_for("kondisi"))
    f = request.args.get("kondisi", "")
    where, args = "e.kondisi_buku != 'Layak'", []
    if f in KONDISI:
        where, args = "e.kondisi_buku=?", [f]
    rows = q(f"""SELECT e.id_eksemplar AS id, e.kode_eksemplar AS kode, e.nomor_induk AS no_induk,
                    e.kondisi_buku AS kondisi, e.lokasi, e.catatan,
                    b.judul_buku AS judul, b.tingkat_kelas AS kelas, b.kategori,
                    b.kode_mapel, m.nama mapel_nama
                 FROM eksemplar_buku e
                 JOIN buku b ON b.id_buku = e.id_buku
                 JOIN mapel m ON m.kode = b.kode_mapel
                 WHERE {where}
                 ORDER BY e.kondisi_buku, b.kode_mapel, e.nomor_induk LIMIT 500""", args)
    return render_template("kondisi.html", rows=rows, f=f)


@app.route("/penghapusan")
@admin_required
def penghapusan():
    rows = q("""SELECT e.id_eksemplar AS id, e.kode_eksemplar AS kode, e.nomor_induk AS no_induk,
                    e.kondisi_buku AS kondisi, e.lokasi,
                    COALESCE(ph.alasan, e.catatan) AS catatan,
                    ph.tanggal_usulan, ph.status_persetujuan,
                    b.judul_buku AS judul, b.tingkat_kelas AS kelas, b.kategori,
                    CAST(substr(b.jadwal_pengadaan,1,4) AS INTEGER) AS tahun,
                    b.kode_mapel, m.nama mapel_nama
                 FROM eksemplar_buku e
                 JOIN buku b ON b.id_buku = e.id_buku
                 JOIN mapel m ON m.kode = b.kode_mapel
                 LEFT JOIN penghapusan_buku ph ON ph.id_penghapusan =
                      (SELECT MAX(id_penghapusan) FROM penghapusan_buku WHERE id_eksemplar = e.id_eksemplar)
                 WHERE e.kondisi_buku='Usulan Penghapusan'
                 ORDER BY b.kode_mapel, e.nomor_induk""")
    return render_template("penghapusan.html", rows=rows)


# ------------------------------------------------------------------ Anggota / Rombel (REQ-02)
@app.route("/peminjam", methods=["GET", "POST"])
@admin_required
def peminjam():
    db = get_db()
    if request.method == "POST":
        f = request.form
        nama, nomor = f.get("nama", "").strip(), f.get("nomor_id", "").strip()
        tipe, rombel = f.get("tipe"), f.get("rombel", "").strip().upper()
        err = None
        if not nama or not nomor:
            err = "Nama dan NIS/NIP wajib diisi."
        elif tipe not in ("siswa", "guru"):
            err = "Tipe tidak valid."
        elif tipe == "siswa" and not ROMBEL_RE.match(rombel):
            err = "Kelas siswa harus 7A–9G."
        elif db.execute("SELECT 1 FROM anggota WHERE nomor_id=?", (nomor,)).fetchone():
            err = f"NIS/NIP {nomor} sudah terdaftar."
        if err:
            flash(err, "error")
        else:
            id_rombel = _ensure_rombel(db, rombel) if tipe == "siswa" else None
            db.execute(
                """INSERT INTO anggota(nomor_id, nama_anggota, jenis_anggota, status_anggota, id_rombel)
                   VALUES (?,?,?,?,?)""",
                (nomor, nama, tipe, "Aktif", id_rombel)
            )
            db.commit()
            flash(f"{nama} ditambahkan.", "ok")
        return redirect(url_for("peminjam"))

    where, args = ["1=1"], []
    s = request.args.get("q", "").strip()
    if s:
        where.append("(a.nama_anggota LIKE ? OR a.nomor_id LIKE ?)")
        args += [f"%{s}%"] * 2
    if request.args.get("rombel"):
        where.append("r.nama_rombel=?")
        args.append(request.args["rombel"])
    if request.args.get("tipe") in ("siswa", "guru"):
        where.append("a.jenis_anggota=?")
        args.append(request.args["tipe"])
    W = " AND ".join(where)
    base = "FROM anggota a LEFT JOIN rombel r ON r.id_rombel = a.id_rombel"
    total = q(f"SELECT COUNT(*) c {base} WHERE {W}", args, one=True)["c"]
    page, pages, off = paginate(total)
    rows = q(f"""SELECT a.id_anggota AS id, a.nomor_id, a.nama_anggota AS nama,
                    a.jenis_anggota AS tipe, a.status_anggota,
                    r.nama_rombel AS rombel, r.tingkat_kelas AS kelas,
        (SELECT COUNT(*) FROM detail_peminjaman dp
         JOIN peminjaman p ON p.id_peminjaman = dp.id_peminjaman
         WHERE p.id_anggota=a.id_anggota AND dp.status_kembali='Dipinjam') aktif,
        (SELECT COUNT(*) FROM detail_peminjaman dp
         JOIN peminjaman p ON p.id_peminjaman = dp.id_peminjaman
         WHERE p.id_anggota=a.id_anggota AND dp.status_kembali='Hilang') hilang
        {base} WHERE {W}
        ORDER BY a.jenis_anggota DESC, r.nama_rombel, a.nama_anggota
        LIMIT {PER_PAGE} OFFSET {off}""", args)
    rombels = [f"{k}{h}" for k in "789" for h in "ABCDEFG"]
    return render_template("peminjam.html", rows=rows, total=total, page=page, pages=pages,
                           rombels=rombels, f=request.args)


@app.route("/peminjam/<int:pid>")
@admin_required
def peminjam_detail(pid):
    p = q("""SELECT a.id_anggota AS id, a.nomor_id, a.nama_anggota AS nama,
                 a.jenis_anggota AS tipe, a.status_anggota,
                 r.nama_rombel AS rombel, r.tingkat_kelas AS kelas
              FROM anggota a
              LEFT JOIN rombel r ON r.id_rombel = a.id_rombel
              WHERE a.id_anggota=?""", (pid,), one=True) or abort(404)
    riwayat = q("""SELECT dp.id_detail AS id, p.id_peminjaman, p.jenis_peminjaman AS jenis,
                      p.tanggal_peminjaman AS tgl_pinjam, p.tanggal_jatuh_tempo AS jatuh_tempo,
                      dp.tanggal_kembali AS tgl_kembali, dp.status_kembali AS status,
                      dp.denda, dp.catatan, """ + SQL_KODE + """ AS kode, b.judul_buku AS judul
                   FROM detail_peminjaman dp
                   JOIN peminjaman p ON p.id_peminjaman = dp.id_peminjaman
                   JOIN eksemplar_buku e ON e.id_eksemplar = dp.id_eksemplar
                   JOIN buku b ON b.id_buku = e.id_buku
                   WHERE p.id_anggota=?
                   ORDER BY dp.id_detail DESC""", (pid,))
    return render_template("peminjam_detail.html", p=p, riwayat=riwayat,
                           blokir=tanggungan_hilang(pid))


@app.route("/peminjam/<int:pid>/hapus", methods=["POST"])
@admin_required
def peminjam_hapus(pid):
    if q("SELECT 1 FROM peminjaman WHERE id_anggota=?", (pid,), one=True):
        flash("Peminjam memiliki riwayat transaksi dan tidak dapat dihapus.", "error")
    else:
        db = get_db()
        db.execute("DELETE FROM melakukan WHERE id_anggota=?", (pid,))
        db.execute("DELETE FROM anggota WHERE id_anggota=?", (pid,))
        db.commit()
        flash("Peminjam dihapus.", "ok")
    return redirect(url_for("peminjam"))


# ------------------------------------------------------------------ Peminjaman (REQ-02/03/04, FR-02/03/04)
def _opsi_peminjam():
    rows = q("""SELECT a.nomor_id, a.nama_anggota, r.nama_rombel
              FROM anggota a LEFT JOIN rombel r ON r.id_rombel = a.id_rombel
              ORDER BY r.nama_rombel, a.nama_anggota""")
    return [label_peminjam(p) for p in rows]


ROMBELS = [f"{k}{h}" for k in "789" for h in "ABCDEFG"]


def _aktif_ctx(order):
    """Daftar pinjaman aktif (halaman Peminjaman & Pengembalian) + filter pencarian:
    ?q= (kode/judul/nama/NIS), ?rombel= (7A–9G atau 'guru'), ?jenis= (Paket/Novel/Umum)."""
    af = {k: request.args.get(k, "").strip() for k in ("q", "rombel", "jenis")}
    where, args = ["dp.status_kembali='Dipinjam'"], []
    if af["q"]:
        where.append(f"({SQL_KODE} LIKE ? OR b.judul_buku LIKE ? "
                     "OR a.nama_anggota LIKE ? OR a.nomor_id LIKE ?)")
        args += [f"%{af['q']}%"] * 4
    if af["rombel"] == "guru":
        where.append("a.jenis_anggota='guru'")
    elif af["rombel"]:
        where.append("r.nama_rombel=?")
        args.append(af["rombel"])
    if af["jenis"]:
        where.append("p.jenis_peminjaman=?")
        args.append(af["jenis"])
    dari = """FROM detail_peminjaman dp
                 JOIN peminjaman p ON p.id_peminjaman = dp.id_peminjaman
                 JOIN eksemplar_buku e ON e.id_eksemplar = dp.id_eksemplar
                 JOIN buku b ON b.id_buku = e.id_buku
                 JOIN anggota a ON a.id_anggota = p.id_anggota
                 LEFT JOIN rombel r ON r.id_rombel = a.id_rombel
                 WHERE """ + " AND ".join(where)
    total = q("SELECT COUNT(*) c " + dari, args, one=True)["c"]
    batas = 200 if any(af.values()) else 30
    aktif = q("""SELECT dp.id_detail AS id, p.id_peminjaman, p.jenis_peminjaman AS jenis,
                    p.tanggal_peminjaman AS tgl_pinjam, p.tanggal_jatuh_tempo AS jatuh_tempo,
                    """ + SQL_KODE + """ AS kode, b.judul_buku AS judul,
                    a.nama_anggota AS nama, r.nama_rombel AS rombel, a.jenis_anggota AS tipe
                 """ + dari + f" ORDER BY {order} LIMIT {batas}", args)
    return dict(aktif=aktif, af=af, atotal=total, rombels=ROMBELS)


@app.route("/pinjam", methods=["GET", "POST"])
@admin_required
def pinjam():
    if request.method == "POST":
        p = cari_peminjam(request.form.get("peminjam"))
        b = buku_by_kode(request.form.get("kode"))
        tgl = parse_date(request.form.get("tgl"), today())
        err = None
        if not p:
            err = "Peminjam tidak ditemukan. Pilih dari daftar atau tambahkan di menu Peminjam."
        elif not b:
            err = "Kode buku tidak ditemukan."
        else:
            blok = tanggungan_hilang(p["id_anggota"])
            akt = pinjaman_aktif(b["id_eksemplar"])
            # Siswa hanya boleh meminjam buku kelasnya sendiri (semua kategori).
            # Buku tanpa tingkat kelas (novel/umum) bebas dipinjam; guru tidak dibatasi.
            if p["tipe"] == "siswa" and b["kelas"] and b["kelas"] != p["kelas"]:
                err = f"Kelas {p['kelas']} tidak dapat meminjam buku kelas {b['kelas']}"
            elif blok:
                err = (f"DITOLAK: {p['nama']} memiliki tanggungan buku hilang "
                       f"({', '.join(x['kode'] for x in blok)}). Peminjaman diblokir hingga status 'Sudah Diganti'.")
            elif b["kondisi"] != "Layak":
                err = f"Buku {b['kode']} berkondisi '{b['kondisi']}' dan tidak dapat dipinjam."
            elif akt or b["status_sirkulasi"] == "Dipinjam":
                nama_akt = akt["nama"] if akt else "peminjam lain"
                err = f"Buku {b['kode']} sedang dipinjam oleh {nama_akt}."
            elif b["kategori"] != "Paket" and (pegang := q("""SELECT e.kode_eksemplar AS kode,
                            pj.tanggal_jatuh_tempo AS jatuh_tempo
                        FROM detail_peminjaman dp
                        JOIN peminjaman pj ON pj.id_peminjaman = dp.id_peminjaman
                        JOIN eksemplar_buku e ON e.id_eksemplar = dp.id_eksemplar
                        WHERE pj.id_anggota=? AND dp.status_kembali='Dipinjam'
                          AND pj.jenis_peminjaman IN ('Novel','Umum')""", (p["id_anggota"],))):
                daftar = []
                for x in pegang:
                    hari = hitung_denda(x["jatuh_tempo"], today())[0]
                    daftar.append(x["kode"] + (f" (terlambat {hari} hari)" if hari else ""))
                err = (f"DITOLAK: {p['nama']} belum mengembalikan {', '.join(daftar)}. "
                       "Kembalikan dulu sebelum meminjam novel atau buku umum lagi.")
            elif b["kategori"] == "Paket":
                if p["tipe"] == "siswa" and q("""SELECT 1 FROM detail_peminjaman dp
                        JOIN peminjaman pj ON pj.id_peminjaman = dp.id_peminjaman
                        JOIN eksemplar_buku e ON e.id_eksemplar = dp.id_eksemplar
                        JOIN buku x ON x.id_buku = e.id_buku
                        WHERE pj.id_anggota=? AND dp.status_kembali='Dipinjam'
                          AND x.kategori='Paket' AND x.kode_mapel=?""", (p["id_anggota"], b["kode_mapel"]), one=True):
                    err = f"{p['nama']} sudah memegang buku paket mapel {b['kode_mapel']}."
        if err:
            flash(err, "error")
        else:
            db = get_db()
            jt = None if b["kategori"] == "Paket" else (tgl + timedelta(days=LAMA_PINJAM_NOVEL)).isoformat()
            ta, sem = semester_of(tgl)
            u = current_user()
            cur = db.execute(
                """INSERT INTO peminjaman(id_anggota, id_user, jenis_peminjaman, tanggal_peminjaman,
                                          tanggal_jatuh_tempo, semester_ajaran, status)
                   VALUES (?,?,?,?,?,?,?)""",
                (p["id_anggota"], u["id_user"] if u else None, b["kategori"],
                 tgl.isoformat(), jt, f"{ta} {sem}", "Dipinjam")
            )
            id_pinjam = cur.lastrowid
            db.execute(
                "INSERT OR IGNORE INTO melakukan(id_anggota, id_peminjaman) VALUES (?,?)",
                (p["id_anggota"], id_pinjam)
            )
            db.execute(
                """INSERT INTO detail_peminjaman(id_peminjaman, id_eksemplar, status_kembali, denda)
                   VALUES (?,?,?,0)""",
                (id_pinjam, b["id_eksemplar"], "Dipinjam")
            )
            db.execute(
                "UPDATE eksemplar_buku SET status_sirkulasi='Dipinjam' WHERE id_eksemplar=?",
                (b["id_eksemplar"],)
            )
            sinkron_stok_buku(db, b["id_buku"])
            db.commit()
            flash(f"{b['kode']} – {b['judul']} dipinjam {p['nama']}."
                  + (f" Jatuh tempo {tgl_id(jt)}." if jt else ""), "ok")
        return redirect(url_for("pinjam"))

    return render_template("pinjam.html", opsi=_opsi_peminjam(), **_aktif_ctx("dp.id_detail DESC"))


AWALAN_TERCATAT = "Kode tercatat: "
SQL_KODE = (f"CASE WHEN dp.status_kembali='Dipinjam' AND dp.catatan LIKE '{AWALAN_TERCATAT}%' "
            f"THEN substr(dp.catatan, {len(AWALAN_TERCATAT) + 1}) ELSE e.kode_eksemplar END")


def kode_tercatat(catatan, kode_fisik):
    if catatan and catatan.startswith(AWALAN_TERCATAT):
        return catatan[len(AWALAN_TERCATAT):]
    return kode_fisik


def pinjaman_untuk_kembali(id_anggota, b):
    """Pinjaman aktif milik peminjam yang cocok dengan buku yang dibawa: kode yang sama
    didahulukan, lalu judul & tingkat kelas yang sama (kode boleh beda)."""
    return q("""SELECT dp.*, p.tanggal_jatuh_tempo AS jatuh_tempo, p.jenis_peminjaman AS jenis,
                   e.kode_eksemplar AS kode, e.id_buku, a.nama_anggota AS nama
                FROM detail_peminjaman dp
                JOIN peminjaman p ON p.id_peminjaman = dp.id_peminjaman
                JOIN eksemplar_buku e ON e.id_eksemplar = dp.id_eksemplar
                JOIN buku x ON x.id_buku = e.id_buku
                JOIN anggota a ON a.id_anggota = p.id_anggota
                WHERE p.id_anggota=? AND dp.status_kembali='Dipinjam'
                  AND (e.id_eksemplar=? OR (lower(trim(x.judul_buku))=lower(trim(?))
                                            AND x.tingkat_kelas IS ?))
                ORDER BY e.id_eksemplar<>?, p.tanggal_peminjaman, dp.id_detail""",
             (id_anggota, b["id_eksemplar"], b["judul"], b["kelas"], b["id_eksemplar"]), one=True)


def _kembalikan(pj, tgl, catatan=None):
    telat, denda = hitung_denda(pj["jatuh_tempo"], tgl)
    db = get_db()
    db.execute(
        """UPDATE detail_peminjaman
           SET status_kembali='Dikembalikan', tanggal_kembali=?, denda=?, catatan=COALESCE(?, catatan)
           WHERE id_detail=?""",
        (tgl.isoformat(), denda, catatan, pj["id_detail"])
    )
    eksemplar = db.execute(
        "SELECT id_buku, kondisi_buku FROM eksemplar_buku WHERE id_eksemplar=?",
        (pj["id_eksemplar"],)
    ).fetchone()
    if eksemplar:
        sirkulasi = "Tersedia" if eksemplar["kondisi_buku"] == "Layak" else "Tidak Tersedia"
        if pinjaman_aktif(pj["id_eksemplar"]):
            sirkulasi = "Dipinjam"  # kode ini masih tercatat dipinjam orang lain
        db.execute(
            "UPDATE eksemplar_buku SET status_sirkulasi=? WHERE id_eksemplar=?",
            (sirkulasi, pj["id_eksemplar"])
        )
        sinkron_stok_buku(db, eksemplar["id_buku"])

    sisa_aktif = db.execute(
        "SELECT COUNT(*) FROM detail_peminjaman WHERE id_peminjaman=? AND status_kembali='Dipinjam'",
        (pj["id_peminjaman"],)
    ).fetchone()[0]
    if sisa_aktif == 0:
        db.execute("UPDATE peminjaman SET status='Selesai' WHERE id_peminjaman=?", (pj["id_peminjaman"],))
    else:
        db.execute("UPDATE peminjaman SET status='Sebagian Kembali' WHERE id_peminjaman=?", (pj["id_peminjaman"],))
    db.commit()
    return telat, denda


@app.route("/kembali", methods=["GET", "POST"])
@admin_required
def kembali():
    ctx = {}
    if request.method == "POST":
        p = cari_peminjam(request.form.get("peminjam"))
        b = buku_by_kode(request.form.get("kode"))
        tgl = parse_date(request.form.get("tgl"), today())
        if not p or not b:
            flash("Error: " + ("peminjam tidak ditemukan." if not p else "kode buku tidak ditemukan."), "error")
            return redirect(url_for("kembali"))
        lain = pinjaman_aktif(b["id_eksemplar"])
        if not lain:
            flash(f"Error: buku {b['kode']} sedang tidak dipinjam (sudah ada di perpustakaan).", "error")
            return redirect(url_for("kembali"))
        pj = pinjaman_untuk_kembali(p["id_anggota"], b)
        if not pj:
            flash(f"Error: {p['nama']} tidak sedang meminjam buku berjudul '{b['judul']}'"
                  + (f" kelas {b['kelas']}." if b["kelas"] else "."), "error")
            return redirect(url_for("kembali"))

        # 'tercatat' = kode yang tertulis atas nama peminjam; id_eksemplar = buku fisik yang masih di luar.
        tercatat = kode_tercatat(pj["catatan"], pj["kode"])
        catatan = f"Kembali beda kode: {tercatat} -> {b['kode']}" if tercatat != b["kode"] else None
        if pj["id_eksemplar"] != b["id_eksemplar"]:
            db = get_db()
            db.execute("UPDATE detail_peminjaman SET id_eksemplar=? WHERE id_detail=?",
                       (b["id_eksemplar"], pj["id_detail"]))
            # Orang lain tetap tercatat dengan kodenya sendiri, tetapi buku fisik yang
            # belum kembali atas pinjamannya sekarang adalah kode lama peminjam ini.
            kode_lain = kode_tercatat(lain["catatan"], b["kode"])
            db.execute("UPDATE detail_peminjaman SET id_eksemplar=?, catatan=? WHERE id_detail=?",
                       (pj["id_eksemplar"],
                        None if kode_lain == pj["kode"] else AWALAN_TERCATAT + kode_lain,
                        lain["id_detail"]))
            sinkron_stok_buku(db, pj["id_buku"])
            pj = dict(pj, id_eksemplar=b["id_eksemplar"])

        telat, denda = _kembalikan(pj, tgl, catatan)
        msg = f"{b['kode']} dikembalikan oleh {p['nama']}."
        if catatan:
            msg += f" (Tercatat dipinjam dengan kode {tercatat})"
        if pj["jatuh_tempo"]:
            msg += f" Terlambat {telat} hari, denda {rupiah(denda)}." if telat else " Tepat waktu, tanpa denda."
        flash(msg, "ok")
        return redirect(url_for("kembali"))

    ctx.update(_aktif_ctx("p.tanggal_jatuh_tempo IS NULL, p.tanggal_jatuh_tempo"))
    return render_template("kembali.html", opsi=_opsi_peminjam(), **ctx)


@app.route("/api/pratinjau-kembali")
@admin_required
def api_pratinjau():
    b = buku_by_kode(request.args.get("kode"))
    tgl = parse_date(request.args.get("tgl"), today())
    if not b:
        return jsonify(ok=False, pesan="Kode buku tidak ditemukan.")
    p = cari_peminjam(request.args.get("peminjam"))
    lain = pinjaman_aktif(b["id_eksemplar"])
    if not lain:
        return jsonify(ok=False, pesan=f"{b['kode']} – {b['judul']}: buku ini sedang tidak dipinjam.")
    pj = pinjaman_untuk_kembali(p["id_anggota"], b) if p else lain
    if not pj:
        return jsonify(ok=False, pesan=f"{b['kode']} – {b['judul']}: peminjam ini tidak sedang meminjam judul tersebut.")
    telat, denda = hitung_denda(pj["jatuh_tempo"], tgl)
    return jsonify(ok=True, kode=b["kode"], judul=b["judul"], peminjam=pj["nama"],
                   jenis=pj["jenis"], jatuh_tempo=tgl_id(pj["jatuh_tempo"]) if pj["jatuh_tempo"] else None,
                   telat=telat, denda=denda, denda_fmt=rupiah(denda))


@app.route("/pinjaman/<int:pid>/hilang", methods=["POST"])
@admin_required
def pinjaman_hilang(pid):
    dp = q("SELECT * FROM detail_peminjaman WHERE id_detail=?", (pid,), one=True) or abort(404)
    if dp["status_kembali"] != "Dipinjam":
        flash("Hanya pinjaman aktif yang dapat ditandai hilang.", "error")
    else:
        db = get_db()
        db.execute("UPDATE detail_peminjaman SET status_kembali='Hilang', tanggal_kembali=NULL WHERE id_detail=?", (pid,))
        db.execute("UPDATE eksemplar_buku SET kondisi_buku='Hilang', status_sirkulasi='Hilang' WHERE id_eksemplar=?",
                   (dp["id_eksemplar"],))
        eks = db.execute("SELECT id_buku FROM eksemplar_buku WHERE id_eksemplar=?", (dp["id_eksemplar"],)).fetchone()
        if eks:
            sinkron_stok_buku(db, eks["id_buku"])
        db.commit()
        flash("Buku ditandai Hilang. Peminjam diblokir hingga buku diganti.", "ok")
    return redirect(request.referrer or url_for("pinjaman_list"))


@app.route("/pinjaman/<int:pid>/diganti", methods=["POST"])
@admin_required
def pinjaman_diganti(pid):
    dp = q("SELECT * FROM detail_peminjaman WHERE id_detail=?", (pid,), one=True) or abort(404)
    if dp["status_kembali"] != "Hilang":
        flash("Status bukan Hilang.", "error")
    else:
        db = get_db()
        db.execute("UPDATE detail_peminjaman SET status_kembali='Diganti', tanggal_kembali=? WHERE id_detail=?",
                   (today().isoformat(), pid))
        db.execute("UPDATE eksemplar_buku SET kondisi_buku='Layak', status_sirkulasi='Tersedia' WHERE id_eksemplar=?",
                   (dp["id_eksemplar"],))
        eks = db.execute("SELECT id_buku FROM eksemplar_buku WHERE id_eksemplar=?", (dp["id_eksemplar"],)).fetchone()
        if eks:
            sinkron_stok_buku(db, eks["id_buku"])
        sisa_aktif = db.execute(
            "SELECT COUNT(*) FROM detail_peminjaman WHERE id_peminjaman=? AND status_kembali='Dipinjam'",
            (dp["id_peminjaman"],)
        ).fetchone()[0]
        if sisa_aktif == 0:
            db.execute("UPDATE peminjaman SET status='Selesai' WHERE id_peminjaman=?", (dp["id_peminjaman"],))
        db.commit()
        flash("Status 'Sudah Diganti'. Blokir peminjaman dicabut dan buku pengganti tercatat Layak.", "ok")
    return redirect(request.referrer or url_for("pinjaman_list"))


@app.route("/pinjaman")
@login_required
def pinjaman_list():
    where, args = ["1=1"], []
    st = request.args.get("status", "")
    if st in ("Dipinjam", "Dikembalikan", "Hilang", "Diganti"):
        where.append("dp.status_kembali=?")
        args.append(st)
    if request.args.get("jenis") in KATEGORI:
        where.append("pj.jenis_peminjaman=?")
        args.append(request.args["jenis"])
    if request.args.get("telat"):
        # terlambat = (belum kembali & sudah lewat jatuh tempo) ATAU (sudah kembali tapi melewati jatuh tempo)
        where.append("""pj.tanggal_jatuh_tempo IS NOT NULL AND (
                          (dp.status_kembali='Dipinjam' AND pj.tanggal_jatuh_tempo < ?)
                          OR (dp.tanggal_kembali IS NOT NULL AND dp.tanggal_kembali > pj.tanggal_jatuh_tempo))""")
        args.append(today().isoformat())
    s = request.args.get("q", "").strip()
    if s:
        where.append(f"(a.nama_anggota LIKE ? OR {SQL_KODE} LIKE ? OR b.judul_buku LIKE ?)")
        args += [f"%{s}%"] * 3
    W = " AND ".join(where)
    base = """FROM detail_peminjaman dp
              JOIN peminjaman pj ON pj.id_peminjaman = dp.id_peminjaman
              JOIN eksemplar_buku e ON e.id_eksemplar = dp.id_eksemplar
              JOIN buku b ON b.id_buku = e.id_buku
              JOIN anggota a ON a.id_anggota = pj.id_anggota
              LEFT JOIN rombel r ON r.id_rombel = a.id_rombel"""
    total = q(f"SELECT COUNT(*) c {base} WHERE {W}", args, one=True)["c"]
    tot_denda = q(f"SELECT COALESCE(SUM(dp.denda), 0) s {base} WHERE {W}", args, one=True)["s"]
    page, pages, off = paginate(total)
    rows = q(f"""SELECT dp.id_detail AS id, pj.jenis_peminjaman AS jenis,
                    pj.tanggal_peminjaman AS tgl_pinjam, pj.tanggal_jatuh_tempo AS jatuh_tempo,
                    dp.tanggal_kembali AS tgl_kembali, dp.status_kembali AS status, dp.denda, dp.catatan,
                    {SQL_KODE} AS kode, b.judul_buku AS judul,
                    a.nama_anggota AS nama, r.nama_rombel AS rombel,
                    CASE WHEN dp.status_kembali='Dipinjam' AND pj.tanggal_jatuh_tempo < ?
                         THEN CAST(julianday(?) - julianday(pj.tanggal_jatuh_tempo) AS INTEGER) END AS telat_hari
                 {base} WHERE {W}
                 ORDER BY dp.id_detail DESC LIMIT {PER_PAGE} OFFSET {off}""",
             [today().isoformat(), today().isoformat()] + args)
    return render_template("pinjaman.html", rows=rows, total=total, tot_denda=tot_denda, page=page, pages=pages,
                           f=request.args, hari_ini=today().isoformat())


# ------------------------------------------------------------------ Pencarian cepat (REQ-05, FR-05)
@app.route("/cari")
@admin_required
def cari():
    return render_template("cari.html")


@app.route("/api/cari")
@admin_required
def api_cari():
    s = request.args.get("q", "").strip()
    if not s:
        return jsonify(buku=[], peminjam=[])
    like = f"%{s}%"
    buku = q("""SELECT e.id_eksemplar AS id, e.kode_eksemplar AS kode, b.judul_buku AS judul,
                   b.tingkat_kelas AS kelas, b.kategori, e.kondisi_buku AS kondisi, e.lokasi,
                   (SELECT a.nama_anggota FROM detail_peminjaman dp
                    JOIN peminjaman p ON p.id_peminjaman = dp.id_peminjaman
                    JOIN anggota a ON a.id_anggota = p.id_anggota
                    WHERE dp.id_eksemplar=e.id_eksemplar AND dp.status_kembali='Dipinjam') dipinjam_oleh
                FROM eksemplar_buku e
                JOIN buku b ON b.id_buku = e.id_buku
                WHERE e.kode_eksemplar LIKE ? OR b.judul_buku LIKE ?
                ORDER BY (upper(e.kode_eksemplar)=upper(?)) DESC, b.kode_mapel, e.nomor_induk LIMIT 25""",
             (like, like, s))
    pem = q("""SELECT a.id_anggota AS id, a.nomor_id, a.nama_anggota AS nama,
                  a.jenis_anggota AS tipe, r.nama_rombel AS rombel,
                  (SELECT GROUP_CONCAT(e.kode_eksemplar || ' ' || b.judul_buku, '; ')
                   FROM detail_peminjaman dp
                   JOIN peminjaman p ON p.id_peminjaman = dp.id_peminjaman
                   JOIN eksemplar_buku e ON e.id_eksemplar = dp.id_eksemplar
                   JOIN buku b ON b.id_buku = e.id_buku
                   WHERE p.id_anggota=a.id_anggota AND dp.status_kembali='Dipinjam') pinjaman,
                  (SELECT COUNT(*) FROM detail_peminjaman dp
                   JOIN peminjaman p ON p.id_peminjaman = dp.id_peminjaman
                   WHERE p.id_anggota=a.id_anggota AND dp.status_kembali='Hilang') hilang
               FROM anggota a
               LEFT JOIN rombel r ON r.id_rombel = a.id_rombel
               WHERE a.nama_anggota LIKE ? OR a.nomor_id LIKE ?
               ORDER BY a.nama_anggota LIMIT 25""", (like, like))
    return jsonify(buku=[dict(r) for r in buku], peminjam=[dict(r) for r in pem])


# ------------------------------------------------------------------ Katalog siswa (REQ-08)
@app.route("/katalog")
@siswa_required
def katalog():
    return render_template("katalog.html", mapel=q("SELECT * FROM mapel ORDER BY nama"))


@app.route("/api/katalog")
@siswa_required
def api_katalog():
    where, args = ["e.kondisi_buku != 'Usulan Penghapusan'"], []
    s = request.args.get("q", "").strip()
    if s:
        where.append("(b.judul_buku LIKE ? OR m.nama LIKE ?)")
        args += [f"%{s}%"] * 2
    for key, col in (("kelas", "b.tingkat_kelas"), ("kategori", "b.kategori"), ("mapel", "b.kode_mapel")):
        if request.args.get(key):
            where.append(f"{col}=?")
            args.append(request.args[key])
    rows = q(f"""SELECT b.judul_buku AS judul, b.tingkat_kelas AS kelas, b.kategori,
                    m.nama mapel, COUNT(*) total,
                    SUM(CASE WHEN e.kondisi_buku='Layak' AND NOT EXISTS
                        (SELECT 1 FROM detail_peminjaman dp
                         WHERE dp.id_eksemplar=e.id_eksemplar AND dp.status_kembali='Dipinjam')
                        THEN 1 ELSE 0 END) tersedia
                 FROM eksemplar_buku e
                 JOIN buku b ON b.id_buku = e.id_buku
                 JOIN mapel m ON m.kode = b.kode_mapel
                 WHERE {' AND '.join(where)}
                 GROUP BY b.judul_buku, b.tingkat_kelas, b.kategori, m.nama
                 ORDER BY b.tingkat_kelas, m.nama, b.judul_buku LIMIT 300""", args)
    return jsonify([dict(r) for r in rows])


# ------------------------------------------------------------------ Laporan semester (REQ-07, FR-05)
def data_laporan(ta, sem):
    awal, akhir = semester_range(ta, sem)
    a, z = awal.isoformat(), akhir.isoformat()
    inventaris = q("""SELECT m.kode, m.nama, COALESCE(b.tingkat_kelas,0) kelas, b.kategori, COUNT(*) total,
                      SUM(e.kondisi_buku='Layak') layak, SUM(e.kondisi_buku='Rusak') rusak,
                      SUM(e.kondisi_buku='Usulan Penghapusan') usulan, SUM(e.kondisi_buku='Hilang') hilang,
                      SUM(b.created_at BETWEEN ? AND ?) baru
                      FROM eksemplar_buku e
                      JOIN buku b ON b.id_buku = e.id_buku
                      JOIN mapel m ON m.kode = b.kode_mapel
                      WHERE b.created_at <= ?
                      GROUP BY m.kode, m.nama, b.tingkat_kelas, b.kategori
                      ORDER BY b.tingkat_kelas, m.nama""", (a, z, z))
    transaksi = q("""SELECT pj.tanggal_peminjaman AS tgl_pinjam, pj.tanggal_jatuh_tempo AS jatuh_tempo,
                      pj.jenis_peminjaman AS jenis, dp.tanggal_kembali AS tgl_kembali,
                      dp.status_kembali AS status, dp.denda,
                      e.kode_eksemplar AS kode, b.judul_buku AS judul,
                      a.nama_anggota AS nama, r.nama_rombel AS rombel, a.jenis_anggota AS tipe
                   FROM detail_peminjaman dp
                   JOIN peminjaman pj ON pj.id_peminjaman = dp.id_peminjaman
                   JOIN eksemplar_buku e ON e.id_eksemplar = dp.id_eksemplar
                   JOIN buku b ON b.id_buku = e.id_buku
                   JOIN anggota a ON a.id_anggota = pj.id_anggota
                   LEFT JOIN rombel r ON r.id_rombel = a.id_rombel
                   WHERE pj.tanggal_peminjaman BETWEEN ? AND ?
                   ORDER BY pj.tanggal_peminjaman, dp.id_detail""", (a, z))
    ringkas = q("""SELECT pj.jenis_peminjaman AS jenis, COUNT(*) n,
                      SUM(dp.status_kembali='Dikembalikan') kembali,
                      SUM(dp.status_kembali='Dipinjam') aktif,
                      SUM(dp.status_kembali IN ('Hilang','Diganti')) hilang,
                      SUM(dp.denda) denda
                   FROM detail_peminjaman dp
                   JOIN peminjaman pj ON pj.id_peminjaman = dp.id_peminjaman
                   WHERE pj.tanggal_peminjaman BETWEEN ? AND ?
                   GROUP BY pj.jenis_peminjaman""", (a, z))
    return awal, akhir, inventaris, transaksi, ringkas


@app.route("/laporan")
@admin_required
def laporan():
    opts = semester_options()
    sel = request.args.get("sem") or "%s|%s" % semester_of(today())
    ta, sem = (sel.split("|") + ["Ganjil"])[:2]
    if sem not in ("Ganjil", "Genap") or not re.fullmatch(r"\d{4}/\d{4}", ta):
        abort(400)
    awal, akhir, inv, trx, ringkas = data_laporan(ta, sem)
    inv_paket = [r for r in inv if r["kategori"] == "Paket"]
    inv_non = [r for r in inv if r["kategori"] != "Paket"]   # Novel + Umum
    return render_template("laporan.html", opts=opts, sel=f"{ta}|{sem}", ta=ta, sem=sem, awal=awal, akhir=akhir,
                           inv=inv, inv_paket=inv_paket, inv_non=inv_non, trx=trx, ringkas=ringkas, tot_denda=sum(r["denda"] or 0 for r in ringkas))


@app.route("/laporan/csv")
@admin_required
def laporan_csv():
    ta, sem = (request.args.get("sem", "").split("|") + [""])[:2]
    if sem not in ("Ganjil", "Genap") or not re.fullmatch(r"\d{4}/\d{4}", ta):
        abort(400)
    jenis = request.args.get("jenis", "peminjaman")
    _, _, inv, trx, _ = data_laporan(ta, sem)
    out = io.StringIO()
    w = csv.writer(out)
    if jenis == "inventaris":
        w.writerow(["Kelompok", "Kode Mapel", "Mapel", "Kelas", "Kategori", "Total", "Layak", "Rusak", "Usulan Penghapusan", "Hilang", "Baru Semester Ini"])
        for kel, rows in (("Buku Paket", [r for r in inv if r["kategori"] == "Paket"]),
                          ("Novel / Non-akademis", [r for r in inv if r["kategori"] != "Paket"])):
            for r in rows:
                w.writerow([kel, r["kode"], r["nama"], r["kelas"] or "-", r["kategori"], r["total"], r["layak"], r["rusak"], r["usulan"], r["hilang"], r["baru"]])
    else:
        w.writerow(["Tgl Pinjam", "Kode", "Judul", "Peminjam", "Kelas", "Jenis", "Jatuh Tempo", "Tgl Kembali", "Status", "Denda"])
        for r in trx:
            w.writerow([r["tgl_pinjam"], r["kode"], r["judul"], r["nama"], r["rombel"] or "Guru", r["jenis"],
                        r["jatuh_tempo"] or "", r["tgl_kembali"] or "", r["status"], r["denda"]])
    name = f"laporan-{jenis}-{ta.replace('/', '-')}-{sem}.csv"
    return Response("\ufeff" + out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={name}"})


# ------------------------------------------------------------------ Pengguna (akun login)
@app.route("/pengguna", methods=["GET", "POST"])
@admin_required
def pengguna():
    if request.method == "POST":
        f = request.form
        un, nama, pw, role = f.get("username", "").strip(), f.get("nama", "").strip(), f.get("password", ""), f.get("role")
        if not un or not nama or len(pw) < 6 or role not in ("admin", "siswa"):
            flash("Semua kolom wajib diisi; kata sandi minimal 6 karakter.", "error")
        elif q("SELECT 1 FROM users WHERE username=?", (un,), one=True):
            flash("Nama pengguna sudah dipakai.", "error")
        else:
            get_db().execute(
                "INSERT INTO users(nama_lengkap,username,password,role) VALUES (?,?,?,?)",
                (nama, un, generate_password_hash(pw), role)
            )
            get_db().commit()
            flash(f"Akun {un} dibuat.", "ok")
        return redirect(url_for("pengguna"))
    rows = q("SELECT id_user AS id, nama_lengkap AS nama, username, role FROM users ORDER BY role, username")
    return render_template("pengguna.html", rows=rows)


@app.route("/pengguna/<int:uid>/hapus", methods=["POST"])
@admin_required
def pengguna_hapus(uid):
    if uid == current_user()["id_user"]:
        flash("Tidak dapat menghapus akun yang sedang dipakai.", "error")
    else:
        get_db().execute("DELETE FROM users WHERE id_user=?", (uid,))
        get_db().commit()
        flash("Akun dihapus.", "ok")
    return redirect(url_for("pengguna"))


@app.route("/pengguna/<int:uid>/sandi", methods=["POST"])
@admin_required
def pengguna_sandi(uid):
    pw = request.form.get("password", "")
    if len(pw) < 6:
        flash("Kata sandi minimal 6 karakter.", "error")
    else:
        get_db().execute("UPDATE users SET password=? WHERE id_user=?", (generate_password_hash(pw), uid))
        get_db().commit()
        flash("Kata sandi diubah.", "ok")
    return redirect(url_for("pengguna"))


# ------------------------------------------------------------------ Data demo
def seed_demo():
    db = sqlite3.connect(DB_PATH)
    db.execute("PRAGMA foreign_keys = ON")
    if db.execute("SELECT 1 FROM eksemplar_buku LIMIT 1").fetchone():
        print("Data buku sudah ada, demo dilewati.")
        db.close()
        return
    y = date.today().year
    jadwal_demo = f"{y}-07"

    def add(kode_mapel, judul, kelas, kat, n):
        prefix = buat_prefix(kode_mapel, kelas, y)
        start = nomor_berikutnya(db, prefix)
        cur = db.execute(
            """INSERT INTO buku(kode_mapel,judul_buku,kategori,tingkat_kelas,sumber_dana,jadwal_pengadaan)
               VALUES (?,?,?,?, 'Dana BOS', ?)""",
            (kode_mapel, judul, kat, kelas, jadwal_demo)
        )
        id_buku = cur.lastrowid
        for i in range(n):
            db.execute(
                """INSERT INTO eksemplar_buku(id_buku,kode_eksemplar,nomor_induk,kondisi_buku,status_sirkulasi,lokasi)
                   VALUES (?,?,?,?, 'Tersedia', 'Rak Perpustakaan')""",
                (id_buku, f"{prefix}_{start + i}", start + i, "Layak")
            )
        sinkron_stok_buku(db, id_buku)

    add("B", "Bahasa Indonesia Kelas 7", 7, "Paket", 6)
    add("B", "Bahasa Indonesia Kelas 8", 8, "Paket", 4)
    add("M", "Matematika Kelas 7", 7, "Paket", 6)
    add("A", "IPA Kelas 9", 9, "Paket", 4)
    add("N", "Laskar Pelangi", None, "Novel", 3)
    add("N", "Bumi Manusia", None, "Novel", 2)

    for no, nama, rombel in [("1001", "Andi Pratama", "7A"), ("1002", "Budi Santoso", "7A"),
                             ("1003", "Citra Lestari", "7B"), ("2001", "Dewi Anggraini", "8C"),
                             ("3001", "Eko Wijaya", "9G")]:
        id_rombel = _ensure_rombel(db, rombel)
        db.execute(
            """INSERT INTO anggota(nomor_id, nama_anggota, jenis_anggota, status_anggota, id_rombel)
               VALUES (?,?,?,?,?)""",
            (no, nama, "siswa", "Aktif", id_rombel)
        )
    db.execute(
        """INSERT INTO anggota(nomor_id, nama_anggota, jenis_anggota, status_anggota, id_rombel)
           VALUES ('198001012005','Ibu Sari, S.Pd.','guru','Aktif',NULL)"""
    )
    db.commit()
    db.close()
    print("Data demo dibuat.")


init_db()

if __name__ == "__main__":
    if "--demo" in sys.argv:
        seed_demo()
    app.run(host=os.environ.get("HOST", "127.0.0.1"),
            port=int(os.environ.get("PORT", 5000)),
            debug=True)