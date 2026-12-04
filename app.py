"""
Sistem Inventaris Perpustakaan Sekolah (SMP kelas 7-9)
Flask + SQLite. Memenuhi REQ-01..08, FR-01..06, NFR-01..02.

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


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    db = sqlite3.connect(DB_PATH)
    with open(os.path.join(BASE, "schema.sql"), encoding="utf-8") as f:
        db.executescript(f.read())
    if not db.execute("SELECT 1 FROM mapel LIMIT 1").fetchone():
        db.executemany("INSERT INTO mapel(kode,nama) VALUES (?,?)", [
            ("B", "Bahasa Indonesia"), ("E", "Bahasa Inggris"), ("M", "Matematika"),
            ("A", "IPA"), ("S", "IPS"), ("P", "PPKn"), ("R", "Pendidikan Agama"),
            ("J", "PJOK"), ("K", "Informatika"), ("N", "Novel / Non-akademis"),
            ("U", "Buku Umum"),
        ])
    if not db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        db.execute("INSERT INTO users(username,nama,password_hash,role) VALUES (?,?,?,?)",
                   ("admin", "Pustakawan", generate_password_hash("admin123"), "admin"))
        db.execute("INSERT INTO users(username,nama,password_hash,role) VALUES (?,?,?,?)",
                   ("siswa", "Akun Siswa", generate_password_hash("siswa123"), "siswa"))
    db.commit()
    db.close()


# ------------------------------------------------------------------ Auth + CSRF (NFR-01)
def current_user():
    if "uid" not in session:
        return None
    if "user" not in g:
        g.user = q("SELECT * FROM users WHERE id=?", (session["uid"],), one=True)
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
    for r in q("SELECT MIN(tgl_pinjam) a, MAX(tgl_pinjam) b FROM pinjaman"):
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
    return f"{p['nomor_id']} · {p['nama']} ({p['rombel'] or 'Guru'})"


def cari_peminjam(teks):
    teks = (teks or "").strip()
    if not teks:
        return None
    nomor = teks.split(" · ")[0].strip()
    p = q("SELECT * FROM peminjam WHERE nomor_id=?", (nomor,), one=True)
    if p:
        return p
    rows = q("SELECT * FROM peminjam WHERE lower(nama)=lower(?)", (teks,))
    return rows[0] if len(rows) == 1 else None


def tanggungan_hilang(peminjam_id):
    """FR-03: siswa diblokir selama ada buku berstatus 'Hilang' (belum 'Diganti')."""
    return q("""SELECT p.*, b.kode, b.judul FROM pinjaman p JOIN buku b ON b.id=p.buku_id
                WHERE p.peminjam_id=? AND p.status='Hilang'""", (peminjam_id,))


def hitung_denda(jatuh_tempo, tgl_kembali):
    jt = parse_date(jatuh_tempo)
    if not jt:
        return 0, 0
    telat = max(0, (tgl_kembali - jt).days)
    return telat, telat * DENDA_PER_HARI


def buku_by_kode(kode):
    return q("SELECT * FROM buku WHERE upper(kode)=upper(?)", ((kode or "").strip(),), one=True)


def pinjaman_aktif(buku_id):
    return q("""SELECT p.*, m.nama, m.nomor_id, m.rombel FROM pinjaman p
                JOIN peminjam m ON m.id=p.peminjam_id
                WHERE p.buku_id=? AND p.status='Dipinjam'""", (buku_id,), one=True)


@app.context_processor
def inject():
    return dict(user=current_user(), csrf_token=csrf_token, rupiah=rupiah, tgl_id=tgl_id,
                KONDISI=KONDISI, KATEGORI=KATEGORI, BULAN=BULAN, DENDA=DENDA_PER_HARI,
                LAMA=LAMA_PINJAM_NOVEL, today=today().isoformat())


# ------------------------------------------------------------------ Login
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        u = q("SELECT * FROM users WHERE username=?",
              (request.form.get("username", "").strip(),), one=True)
        if u and check_password_hash(u["password_hash"], request.form.get("password", "")):
            session.clear()
            session["uid"] = u["id"]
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
             SUM(kondisi='Layak') layak, SUM(kondisi='Rusak') rusak,
             SUM(kondisi='Usulan Penghapusan') usulan, SUM(kondisi='Hilang') hilang
             FROM buku""", one=True)
    dipinjam = q("SELECT COUNT(*) c FROM pinjaman WHERE status='Dipinjam'", one=True)["c"]
    diblokir = q("SELECT COUNT(DISTINCT peminjam_id) c FROM pinjaman WHERE status='Hilang'", one=True)["c"]
    telat = q("""SELECT p.*, b.kode, b.judul, m.nama, m.rombel FROM pinjaman p
                 JOIN buku b ON b.id=p.buku_id JOIN peminjam m ON m.id=p.peminjam_id
                 WHERE p.status='Dipinjam' AND p.jatuh_tempo IS NOT NULL AND p.jatuh_tempo < ?
                 ORDER BY p.jatuh_tempo""", (today().isoformat(),))
    telat = [dict(r, hari=(today() - parse_date(r["jatuh_tempo"])).days) for r in telat]
    per_kelas = q("""SELECT COALESCE(CAST(kelas AS TEXT),'-') kelas, COUNT(*) n FROM buku
                     GROUP BY kelas ORDER BY kelas""")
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
    rows = q("""SELECT m.*, (SELECT COUNT(*) FROM buku b WHERE b.kode_mapel=m.kode) n
                FROM mapel m ORDER BY m.nama""")
    return render_template("mapel.html", rows=rows)


# ------------------------------------------------------------------ Buku (REQ-01, FR-01)
def filter_buku():
    where, args = ["1=1"], []
    qs = request.args.get("q", "").strip()
    if qs:
        where.append("(b.judul LIKE ? OR b.kode LIKE ?)")
        args += [f"%{qs}%", f"%{qs}%"]
    for key, col in (("kelas", "b.kelas"), ("kategori", "b.kategori"),
                     ("kondisi", "b.kondisi"), ("mapel", "b.kode_mapel")):
        v = request.args.get(key, "").strip()
        if v:
            where.append(f"{col}=?")
            args.append(v)
    return " AND ".join(where), args


@app.route("/buku")
@admin_required
def buku_list():
    where, args = filter_buku()
    total = q(f"SELECT COUNT(*) c FROM buku b WHERE {where}", args, one=True)["c"]
    page, pages, off = paginate(total)
    rows = q(f"""SELECT b.*, m.nama mapel_nama,
                 (SELECT COUNT(*) FROM pinjaman p WHERE p.buku_id=b.id AND p.status='Dipinjam') dipinjam
                 FROM buku b JOIN mapel m ON m.kode=b.kode_mapel
                 WHERE {where} ORDER BY b.kelas, b.kode_mapel, b.no_induk
                 LIMIT {PER_PAGE} OFFSET {off}""", args)
    return render_template("buku_list.html", rows=rows, total=total, page=page, pages=pages,
                           mapel=q("SELECT * FROM mapel ORDER BY nama"), f=request.args)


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
        elif not jumlah:
            err = "Jumlah harus 1–500."
        elif kondisi not in KONDISI:
            err = "Kondisi tidak valid."
        if err:
            flash(err, "error")
            return render_template("buku_form.html", mapel=mp, b=f, edit=False)
        db = get_db()
        mulai = awal or (q("SELECT COALESCE(MAX(no_induk),0)+1 n FROM buku WHERE kode_mapel=?",
                           (kode_mapel,), one=True)["n"])
        kodes = [f"{kode_mapel}.{mulai + i}" for i in range(jumlah)]
        dup = [k for k in kodes if q("SELECT 1 FROM buku WHERE kode=?", (k,), one=True)]
        if dup:
            flash(f"Kode induk sudah ada: {', '.join(dup[:5])}{'…' if len(dup) > 5 else ''}", "error")
            return render_template("buku_form.html", mapel=mp, b=f, edit=False)
        for i in range(jumlah):
            db.execute("""INSERT INTO buku(kode_mapel,no_induk,kode,judul,kelas,kategori,sumber,
                          tahun,bulan,kondisi,lokasi,catatan)
                          VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (kode_mapel, mulai + i, kodes[i], judul, kelas if kelas else None, kategori,
                        f.get("sumber", "Dana BOS").strip() or "Dana BOS", tahun, bulan, kondisi,
                        f.get("lokasi", "").strip() or "Rak Perpustakaan", f.get("catatan", "").strip()))
        db.commit()
        flash(f"{jumlah} eksemplar disimpan dengan kode {kodes[0]}" +
              (f" s.d. {kodes[-1]}" if jumlah > 1 else "") + ".", "ok")
        return redirect(url_for("buku_list", q=kodes[0]) if jumlah == 1
                        else url_for("buku_list", mapel=kode_mapel, kelas=kelas or ""))
    return render_template("buku_form.html", mapel=mp, b={"jumlah": 1, "sumber": "Dana BOS",
                           "tahun": today().year, "bulan": today().month, "kondisi": "Layak"}, edit=False)


@app.route("/buku/<int:bid>/edit", methods=["GET", "POST"])
@admin_required
def buku_edit(bid):
    b = q("SELECT * FROM buku WHERE id=?", (bid,), one=True) or abort(404)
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
            get_db().execute("""UPDATE buku SET judul=?, kelas=?, kategori=?, sumber=?, tahun=?, bulan=?,
                                kondisi=?, lokasi=?, catatan=? WHERE id=?""",
                             (f["judul"].strip(), kelas, f["kategori"], f.get("sumber", "").strip() or "Dana BOS",
                              _int(f.get("tahun")), _int(f.get("bulan"), 1, 12), f["kondisi"],
                              f.get("lokasi", "").strip(), f.get("catatan", "").strip(), bid))
            get_db().commit()
            flash("Data buku diperbarui.", "ok")
            return redirect(url_for("buku_list", q=b["kode"]))
        b = dict(b, **f)
    return render_template("buku_form.html", mapel=q("SELECT * FROM mapel ORDER BY nama"), b=b, edit=True)


@app.route("/buku/<int:bid>/hapus", methods=["POST"])
@admin_required
def buku_hapus(bid):
    b = q("SELECT * FROM buku WHERE id=?", (bid,), one=True) or abort(404)
    if q("SELECT 1 FROM pinjaman WHERE buku_id=?", (bid,), one=True):
        flash(f"{b['kode']} punya riwayat peminjaman; ubah kondisinya menjadi 'Usulan Penghapusan' sebagai gantinya.", "error")
    else:
        get_db().execute("DELETE FROM buku WHERE id=?", (bid,))
        get_db().commit()
        flash(f"Buku {b['kode']} dihapus.", "ok")
    return redirect(request.referrer or url_for("buku_list"))


# ------------------------------------------------------------------ Kondisi & penghapusan (REQ-06, FR-06)
@app.route("/kondisi", methods=["GET", "POST"])
@admin_required
def kondisi():
    if request.method == "POST":
        b = buku_by_kode(request.form.get("kode")) or None
        baru = request.form.get("kondisi")
        if not b:
            flash("Kode buku tidak ditemukan.", "error")
        elif baru not in KONDISI:
            flash("Kondisi tidak valid.", "error")
        elif pinjaman_aktif(b["id"]) and baru != "Hilang":
            flash(f"{b['kode']} sedang dipinjam; kembalikan dulu sebelum mengubah kondisi.", "error")
        else:
            lokasi = "Gudang Belakang" if baru == "Usulan Penghapusan" else b["lokasi"]
            get_db().execute("UPDATE buku SET kondisi=?, lokasi=?, catatan=COALESCE(?,catatan) WHERE id=?",
                             (baru, lokasi, request.form.get("catatan", "").strip() or None, b["id"]))
            get_db().commit()
            flash(f"Kondisi {b['kode']} diubah menjadi '{baru}'."
                  + (" Buku dipindahkan ke daftar arsip penghapusan (Gudang Belakang)." if baru == "Usulan Penghapusan" else ""), "ok")
        return redirect(request.referrer or url_for("kondisi"))
    f = request.args.get("kondisi", "")
    where, args = "b.kondisi != 'Layak'", []
    if f in KONDISI:
        where, args = "b.kondisi=?", [f]
    rows = q(f"""SELECT b.*, m.nama mapel_nama FROM buku b JOIN mapel m ON m.kode=b.kode_mapel
                 WHERE {where} ORDER BY b.kondisi, b.kode_mapel, b.no_induk LIMIT 500""", args)
    return render_template("kondisi.html", rows=rows, f=f)


@app.route("/penghapusan")
@admin_required
def penghapusan():
    rows = q("""SELECT b.*, m.nama mapel_nama FROM buku b JOIN mapel m ON m.kode=b.kode_mapel
                WHERE b.kondisi='Usulan Penghapusan' ORDER BY b.kode_mapel, b.no_induk""")
    return render_template("penghapusan.html", rows=rows)


# ------------------------------------------------------------------ Peminjam (REQ-02)
@app.route("/peminjam", methods=["GET", "POST"])
@admin_required
def peminjam():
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
            err = "Rombel siswa harus 7A–9G."
        elif q("SELECT 1 FROM peminjam WHERE nomor_id=?", (nomor,), one=True):
            err = f"NIS/NIP {nomor} sudah terdaftar."
        if err:
            flash(err, "error")
        else:
            get_db().execute("INSERT INTO peminjam(nomor_id,nama,tipe,rombel,kelas) VALUES (?,?,?,?,?)",
                             (nomor, nama, tipe, rombel if tipe == "siswa" else None,
                              int(rombel[0]) if tipe == "siswa" else None))
            get_db().commit()
            flash(f"{nama} ditambahkan.", "ok")
        return redirect(url_for("peminjam"))
    where, args = ["1=1"], []
    s = request.args.get("q", "").strip()
    if s:
        where.append("(m.nama LIKE ? OR m.nomor_id LIKE ?)")
        args += [f"%{s}%"] * 2
    if request.args.get("rombel"):
        where.append("m.rombel=?")
        args.append(request.args["rombel"])
    if request.args.get("tipe") in ("siswa", "guru"):
        where.append("m.tipe=?")
        args.append(request.args["tipe"])
    W = " AND ".join(where)
    total = q(f"SELECT COUNT(*) c FROM peminjam m WHERE {W}", args, one=True)["c"]
    page, pages, off = paginate(total)
    rows = q(f"""SELECT m.*,
        (SELECT COUNT(*) FROM pinjaman p WHERE p.peminjam_id=m.id AND p.status='Dipinjam') aktif,
        (SELECT COUNT(*) FROM pinjaman p WHERE p.peminjam_id=m.id AND p.status='Hilang') hilang
        FROM peminjam m WHERE {W} ORDER BY m.tipe DESC, m.rombel, m.nama LIMIT {PER_PAGE} OFFSET {off}""", args)
    rombels = [f"{k}{h}" for k in "789" for h in "ABCDEFG"]
    return render_template("peminjam.html", rows=rows, total=total, page=page, pages=pages,
                           rombels=rombels, f=request.args)


@app.route("/peminjam/<int:pid>")
@admin_required
def peminjam_detail(pid):
    p = q("SELECT * FROM peminjam WHERE id=?", (pid,), one=True) or abort(404)
    riwayat = q("""SELECT pj.*, b.kode, b.judul FROM pinjaman pj JOIN buku b ON b.id=pj.buku_id
                   WHERE pj.peminjam_id=? ORDER BY pj.id DESC""", (pid,))
    return render_template("peminjam_detail.html", p=p, riwayat=riwayat,
                           blokir=tanggungan_hilang(pid))


@app.route("/peminjam/<int:pid>/hapus", methods=["POST"])
@admin_required
def peminjam_hapus(pid):
    if q("SELECT 1 FROM pinjaman WHERE peminjam_id=?", (pid,), one=True):
        flash("Peminjam memiliki riwayat transaksi dan tidak dapat dihapus.", "error")
    else:
        get_db().execute("DELETE FROM peminjam WHERE id=?", (pid,))
        get_db().commit()
        flash("Peminjam dihapus.", "ok")
    return redirect(url_for("peminjam"))


# ------------------------------------------------------------------ Peminjaman (REQ-02/03/04, FR-02/03/04)
def _opsi_peminjam():
    return [label_peminjam(p) for p in q("SELECT * FROM peminjam ORDER BY rombel, nama")]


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
            blok = tanggungan_hilang(p["id"])
            akt = pinjaman_aktif(b["id"])
            if blok:
                err = (f"DITOLAK: {p['nama']} memiliki tanggungan buku hilang "
                       f"({', '.join(x['kode'] for x in blok)}). Peminjaman diblokir hingga status 'Sudah Diganti'.")
            elif b["kondisi"] != "Layak":
                err = f"Buku {b['kode']} berkondisi '{b['kondisi']}' dan tidak dapat dipinjam."
            elif akt:
                err = f"Buku {b['kode']} sedang dipinjam oleh {akt['nama']}."
            elif b["kategori"] == "Paket":
                if p["tipe"] == "siswa" and b["kelas"] != p["kelas"]:
                    err = f"Buku paket kelas {b['kelas']} tidak untuk siswa kelas {p['kelas']} ({p['rombel']})."
                elif p["tipe"] == "siswa" and q("""SELECT 1 FROM pinjaman pj JOIN buku x ON x.id=pj.buku_id
                        WHERE pj.peminjam_id=? AND pj.status='Dipinjam' AND x.kategori='Paket'
                        AND x.kode_mapel=?""", (p["id"], b["kode_mapel"]), one=True):
                    err = f"{p['nama']} sudah memegang buku paket mapel {b['kode_mapel']}."
        if err:
            flash(err, "error")
        else:
            jt = None if b["kategori"] == "Paket" else (tgl + timedelta(days=LAMA_PINJAM_NOVEL)).isoformat()
            get_db().execute("""INSERT INTO pinjaman(buku_id,peminjam_id,jenis,tgl_pinjam,jatuh_tempo)
                                VALUES (?,?,?,?,?)""", (b["id"], p["id"], b["kategori"], tgl.isoformat(), jt))
            get_db().commit()
            flash(f"{b['kode']} – {b['judul']} dipinjam {p['nama']}."
                  + (f" Jatuh tempo {tgl_id(jt)}." if jt else ""), "ok")
        return redirect(url_for("pinjam"))
    aktif = q("""SELECT pj.*, b.kode, b.judul, m.nama, m.rombel, m.tipe FROM pinjaman pj
                 JOIN buku b ON b.id=pj.buku_id JOIN peminjam m ON m.id=pj.peminjam_id
                 WHERE pj.status='Dipinjam' ORDER BY pj.id DESC LIMIT 30""")
    return render_template("pinjam.html", opsi=_opsi_peminjam(), aktif=aktif)


def _kembalikan(pj, tgl, catatan=None):
    telat, denda = hitung_denda(pj["jatuh_tempo"], tgl)
    get_db().execute("""UPDATE pinjaman SET status='Dikembalikan', tgl_kembali=?, denda=?,
                        catatan=COALESCE(?, catatan) WHERE id=?""", (tgl.isoformat(), denda, catatan, pj["id"]))
    get_db().commit()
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
        pj = q("SELECT * FROM pinjaman WHERE buku_id=? AND peminjam_id=? AND status='Dipinjam'",
               (b["id"], p["id"]), one=True)
        if pj:
            telat, denda = _kembalikan(pj, tgl)
            msg = f"{b['kode']} dikembalikan oleh {p['nama']}."
            if pj["jatuh_tempo"]:
                msg += f" Terlambat {telat} hari, denda {rupiah(denda)}." if telat else " Tepat waktu, tanpa denda."
            flash(msg, "ok")
            return redirect(url_for("kembali"))
        # FR-02: kode tidak sesuai data -> Error
        lain = pinjaman_aktif(b["id"])
        if lain:
            msg = (f"Error: kode {b['kode']} tercatat dipinjam oleh {lain['nama']} ({lain['rombel'] or 'Guru'}), "
                   f"bukan {p['nama']}. Data tidak sesuai, pengembalian tidak diproses.")
            # REQ-03: toleransi penukaran antar-siswa (mapel & kelas sama)
            milik = q("""SELECT pj.*, x.kode FROM pinjaman pj JOIN buku x ON x.id=pj.buku_id
                         WHERE pj.peminjam_id=? AND pj.status='Dipinjam' AND x.kategori='Paket'
                         AND x.kode_mapel=? AND x.kelas IS ?""", (p["id"], b["kode_mapel"], b["kelas"]), one=True)
            if b["kategori"] == "Paket" and milik:
                ctx["tukar"] = dict(peminjam=request.form.get("peminjam"), kode=b["kode"],
                                    tgl=tgl.isoformat(), milik=milik["kode"], lain=lain["nama"])
            flash(msg, "error")
        else:
            flash(f"Error: buku {b['kode']} tidak sedang dipinjam oleh {p['nama']}.", "error")
        if not ctx:
            return redirect(url_for("kembali"))
    aktif = q("""SELECT pj.*, b.kode, b.judul, m.nama, m.rombel FROM pinjaman pj
                 JOIN buku b ON b.id=pj.buku_id JOIN peminjam m ON m.id=pj.peminjam_id
                 WHERE pj.status='Dipinjam' ORDER BY pj.jatuh_tempo IS NULL, pj.jatuh_tempo LIMIT 30""")
    return render_template("kembali.html", opsi=_opsi_peminjam(), aktif=aktif, **ctx)


@app.route("/kembali/tukar", methods=["POST"])
@admin_required
def kembali_tukar():
    """Toleransi penukaran kode: dua siswa saling menukar buku paket yang sama mapel & kelas."""
    p = cari_peminjam(request.form.get("peminjam"))
    b = buku_by_kode(request.form.get("kode"))
    tgl = parse_date(request.form.get("tgl"), today())
    if not p or not b:
        abort(400)
    lain = pinjaman_aktif(b["id"])
    milik = q("""SELECT pj.* FROM pinjaman pj JOIN buku x ON x.id=pj.buku_id
                 WHERE pj.peminjam_id=? AND pj.status='Dipinjam' AND x.kategori='Paket'
                 AND x.kode_mapel=? AND x.kelas IS ?""", (p["id"], b["kode_mapel"], b["kelas"]), one=True)
    if not lain or not milik or b["kategori"] != "Paket":
        flash("Penukaran tidak memenuhi syarat toleransi (harus buku paket mapel & kelas sama).", "error")
        return redirect(url_for("kembali"))
    db = get_db()
    note = f"Tukar kode {tgl.isoformat()}"
    # tukar buku_id antar dua pinjaman, lalu kembalikan pinjaman milik p
    db.execute("UPDATE pinjaman SET buku_id=?, catatan=? WHERE id=?", (milik["buku_id"], note, lain["id"]))
    db.execute("UPDATE pinjaman SET buku_id=?, catatan=? WHERE id=?", (b["id"], note, milik["id"]))
    db.commit()
    _kembalikan(milik, tgl, note)
    flash(f"Penukaran dicatat: {lain['nama']} kini memegang {q('SELECT kode FROM buku WHERE id=?', (milik['buku_id'],), one=True)['kode']}; "
          f"{b['kode']} dikembalikan oleh {p['nama']}.", "ok")
    return redirect(url_for("kembali"))


@app.route("/api/pratinjau-kembali")
@admin_required
def api_pratinjau():
    b = buku_by_kode(request.args.get("kode"))
    tgl = parse_date(request.args.get("tgl"), today())
    if not b:
        return jsonify(ok=False, pesan="Kode buku tidak ditemukan.")
    pj = pinjaman_aktif(b["id"])
    if not pj:
        return jsonify(ok=False, pesan=f"{b['kode']} – {b['judul']} tidak sedang dipinjam.")
    telat, denda = hitung_denda(pj["jatuh_tempo"], tgl)
    return jsonify(ok=True, kode=b["kode"], judul=b["judul"], peminjam=pj["nama"],
                   jenis=pj["jenis"], jatuh_tempo=tgl_id(pj["jatuh_tempo"]) if pj["jatuh_tempo"] else None,
                   telat=telat, denda=denda, denda_fmt=rupiah(denda))


@app.route("/pinjaman/<int:pid>/hilang", methods=["POST"])
@admin_required
def pinjaman_hilang(pid):
    pj = q("SELECT * FROM pinjaman WHERE id=?", (pid,), one=True) or abort(404)
    if pj["status"] != "Dipinjam":
        flash("Hanya pinjaman aktif yang dapat ditandai hilang.", "error")
    else:
        db = get_db()
        db.execute("UPDATE pinjaman SET status='Hilang', tgl_kembali=NULL WHERE id=?", (pid,))
        db.execute("UPDATE buku SET kondisi='Hilang' WHERE id=?", (pj["buku_id"],))
        db.commit()
        flash("Buku ditandai Hilang. Peminjam diblokir hingga buku diganti.", "ok")
    return redirect(request.referrer or url_for("pinjaman_list"))


@app.route("/pinjaman/<int:pid>/diganti", methods=["POST"])
@admin_required
def pinjaman_diganti(pid):
    pj = q("SELECT * FROM pinjaman WHERE id=?", (pid,), one=True) or abort(404)
    if pj["status"] != "Hilang":
        flash("Status bukan Hilang.", "error")
    else:
        db = get_db()
        db.execute("UPDATE pinjaman SET status='Diganti', tgl_kembali=? WHERE id=?", (today().isoformat(), pid))
        db.execute("UPDATE buku SET kondisi='Layak' WHERE id=?", (pj["buku_id"],))
        db.commit()
        flash("Status 'Sudah Diganti'. Blokir peminjaman dicabut dan buku pengganti tercatat Layak.", "ok")
    return redirect(request.referrer or url_for("pinjaman_list"))


@app.route("/pinjaman")
@admin_required
def pinjaman_list():
    where, args = ["1=1"], []
    st = request.args.get("status", "")
    if st in ("Dipinjam", "Dikembalikan", "Hilang", "Diganti"):
        where.append("pj.status=?")
        args.append(st)
    if request.args.get("jenis") in KATEGORI:
        where.append("pj.jenis=?")
        args.append(request.args["jenis"])
    if request.args.get("telat"):
        where.append("pj.status='Dipinjam' AND pj.jatuh_tempo < ?")
        args.append(today().isoformat())
    s = request.args.get("q", "").strip()
    if s:
        where.append("(m.nama LIKE ? OR b.kode LIKE ? OR b.judul LIKE ?)")
        args += [f"%{s}%"] * 3
    W = " AND ".join(where)
    base = f"""FROM pinjaman pj JOIN buku b ON b.id=pj.buku_id JOIN peminjam m ON m.id=pj.peminjam_id WHERE {W}"""
    total = q(f"SELECT COUNT(*) c {base}", args, one=True)["c"]
    page, pages, off = paginate(total)
    rows = q(f"""SELECT pj.*, b.kode, b.judul, m.nama, m.rombel {base}
                 ORDER BY pj.id DESC LIMIT {PER_PAGE} OFFSET {off}""", args)
    return render_template("pinjaman.html", rows=rows, total=total, page=page, pages=pages,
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
    buku = q("""SELECT b.id, b.kode, b.judul, b.kelas, b.kategori, b.kondisi, b.lokasi,
                (SELECT m.nama FROM pinjaman p JOIN peminjam m ON m.id=p.peminjam_id
                 WHERE p.buku_id=b.id AND p.status='Dipinjam') dipinjam_oleh
                FROM buku b WHERE b.kode LIKE ? OR b.judul LIKE ?
                ORDER BY (upper(b.kode)=upper(?)) DESC, b.kode_mapel, b.no_induk LIMIT 25""", (like, like, s))
    pem = q("""SELECT m.id, m.nomor_id, m.nama, m.tipe, m.rombel,
               (SELECT GROUP_CONCAT(b.kode || ' ' || b.judul, '; ') FROM pinjaman p JOIN buku b ON b.id=p.buku_id
                WHERE p.peminjam_id=m.id AND p.status='Dipinjam') pinjaman,
               (SELECT COUNT(*) FROM pinjaman p WHERE p.peminjam_id=m.id AND p.status='Hilang') hilang
               FROM peminjam m WHERE m.nama LIKE ? OR m.nomor_id LIKE ? ORDER BY m.nama LIMIT 25""", (like, like))
    return jsonify(buku=[dict(r) for r in buku], peminjam=[dict(r) for r in pem])


# ------------------------------------------------------------------ Katalog siswa (REQ-08)
@app.route("/katalog")
@login_required
def katalog():
    return render_template("katalog.html", mapel=q("SELECT * FROM mapel ORDER BY nama"))


@app.route("/api/katalog")
@login_required
def api_katalog():
    where, args = ["b.kondisi != 'Usulan Penghapusan'"], []
    s = request.args.get("q", "").strip()
    if s:
        where.append("(b.judul LIKE ? OR m.nama LIKE ?)")
        args += [f"%{s}%"] * 2
    for key, col in (("kelas", "b.kelas"), ("kategori", "b.kategori"), ("mapel", "b.kode_mapel")):
        if request.args.get(key):
            where.append(f"{col}=?")
            args.append(request.args[key])
    rows = q(f"""SELECT b.judul, b.kelas, b.kategori, m.nama mapel, COUNT(*) total,
                 SUM(CASE WHEN b.kondisi='Layak' AND NOT EXISTS
                     (SELECT 1 FROM pinjaman p WHERE p.buku_id=b.id AND p.status='Dipinjam')
                     THEN 1 ELSE 0 END) tersedia
                 FROM buku b JOIN mapel m ON m.kode=b.kode_mapel WHERE {' AND '.join(where)}
                 GROUP BY b.judul, b.kelas, b.kategori, m.nama ORDER BY b.kelas, m.nama, b.judul LIMIT 300""", args)
    return jsonify([dict(r) for r in rows])


# ------------------------------------------------------------------ Laporan semester (REQ-07, FR-05)
def data_laporan(ta, sem):
    awal, akhir = semester_range(ta, sem)
    a, z = awal.isoformat(), akhir.isoformat()
    inventaris = q("""SELECT m.kode, m.nama, COALESCE(b.kelas,0) kelas, b.kategori, COUNT(*) total,
                      SUM(b.kondisi='Layak') layak, SUM(b.kondisi='Rusak') rusak,
                      SUM(b.kondisi='Usulan Penghapusan') usulan, SUM(b.kondisi='Hilang') hilang,
                      SUM(b.created_at BETWEEN ? AND ?) baru
                      FROM buku b JOIN mapel m ON m.kode=b.kode_mapel
                      WHERE b.created_at <= ?
                      GROUP BY m.kode, m.nama, b.kelas, b.kategori ORDER BY b.kelas, m.nama""", (a, z, z))
    transaksi = q("""SELECT pj.*, b.kode, b.judul, m.nama, m.rombel, m.tipe FROM pinjaman pj
                     JOIN buku b ON b.id=pj.buku_id JOIN peminjam m ON m.id=pj.peminjam_id
                     WHERE pj.tgl_pinjam BETWEEN ? AND ? ORDER BY pj.tgl_pinjam, pj.id""", (a, z))
    ringkas = q("""SELECT jenis, COUNT(*) n, SUM(status='Dikembalikan') kembali, SUM(status='Dipinjam') aktif,
                   SUM(status IN ('Hilang','Diganti')) hilang, SUM(denda) denda
                   FROM pinjaman WHERE tgl_pinjam BETWEEN ? AND ? GROUP BY jenis""", (a, z))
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
    return render_template("laporan.html", opts=opts, sel=f"{ta}|{sem}", ta=ta, sem=sem, awal=awal, akhir=akhir,
                           inv=inv, trx=trx, ringkas=ringkas, tot_denda=sum(r["denda"] or 0 for r in ringkas))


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
        w.writerow(["Kode Mapel", "Mapel", "Kelas", "Kategori", "Total", "Layak", "Rusak", "Usulan Penghapusan", "Hilang", "Baru Semester Ini"])
        for r in inv:
            w.writerow([r["kode"], r["nama"], r["kelas"] or "-", r["kategori"], r["total"], r["layak"], r["rusak"], r["usulan"], r["hilang"], r["baru"]])
    else:
        w.writerow(["Tgl Pinjam", "Kode", "Judul", "Peminjam", "Rombel", "Jenis", "Jatuh Tempo", "Tgl Kembali", "Status", "Denda"])
        for r in trx:
            w.writerow([r["tgl_pinjam"], r["kode"], r["judul"], r["nama"], r["rombel"] or "Guru", r["jenis"],
                        r["jatuh_tempo"] or "", r["tgl_kembali"] or "", r["status"], r["denda"]])
    name = f"laporan-{jenis}-{ta.replace('/', '-')}-{sem}.csv"
    return Response("﻿" + out.getvalue(), mimetype="text/csv",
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
            get_db().execute("INSERT INTO users(username,nama,password_hash,role) VALUES (?,?,?,?)",
                             (un, nama, generate_password_hash(pw), role))
            get_db().commit()
            flash(f"Akun {un} dibuat.", "ok")
        return redirect(url_for("pengguna"))
    return render_template("pengguna.html", rows=q("SELECT * FROM users ORDER BY role, username"))


@app.route("/pengguna/<int:uid>/hapus", methods=["POST"])
@admin_required
def pengguna_hapus(uid):
    if uid == current_user()["id"]:
        flash("Tidak dapat menghapus akun yang sedang dipakai.", "error")
    else:
        get_db().execute("DELETE FROM users WHERE id=?", (uid,))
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
        get_db().execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(pw), uid))
        get_db().commit()
        flash("Kata sandi diubah.", "ok")
    return redirect(url_for("pengguna"))


# ------------------------------------------------------------------ Data demo
def seed_demo():
    db = sqlite3.connect(DB_PATH)
    if db.execute("SELECT 1 FROM buku LIMIT 1").fetchone():
        print("Data buku sudah ada, demo dilewati.")
        return
    y = date.today().year

    def add(kode_mapel, judul, kelas, kat, n, bulan=7):
        start = db.execute("SELECT COALESCE(MAX(no_induk),0)+1 FROM buku WHERE kode_mapel=?", (kode_mapel,)).fetchone()[0]
        for i in range(n):
            db.execute("""INSERT INTO buku(kode_mapel,no_induk,kode,judul,kelas,kategori,sumber,tahun,bulan,lokasi)
                          VALUES (?,?,?,?,?,?, 'Dana BOS',?,?, 'Rak Perpustakaan')""",
                       (kode_mapel, start + i, f"{kode_mapel}.{start + i}", judul, kelas, kat, y, bulan))
    add("B", "Bahasa Indonesia Kelas 7", 7, "Paket", 6)
    add("B", "Bahasa Indonesia Kelas 8", 8, "Paket", 4)
    add("M", "Matematika Kelas 7", 7, "Paket", 6)
    add("A", "IPA Kelas 9", 9, "Paket", 4)
    add("N", "Laskar Pelangi", None, "Novel", 3)
    add("N", "Bumi Manusia", None, "Novel", 2)
    for no, nama, rombel in [("1001", "Andi Pratama", "7A"), ("1002", "Budi Santoso", "7A"),
                             ("1003", "Citra Lestari", "7B"), ("2001", "Dewi Anggraini", "8C"),
                             ("3001", "Eko Wijaya", "9G")]:
        db.execute("INSERT INTO peminjam(nomor_id,nama,tipe,rombel,kelas) VALUES (?,?,?,?,?)",
                   (no, nama, "siswa", rombel, int(rombel[0])))
    db.execute("INSERT INTO peminjam(nomor_id,nama,tipe) VALUES ('198001012005','Ibu Sari, S.Pd.','guru')")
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