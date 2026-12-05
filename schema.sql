PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
  id_user INTEGER PRIMARY KEY AUTOINCREMENT,
  nama_lengkap TEXT NOT NULL,
  username TEXT NOT NULL UNIQUE,
  password TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('admin','siswa'))
);

CREATE TABLE IF NOT EXISTS mapel (
  kode TEXT PRIMARY KEY,
  nama TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rombel (
  id_rombel INTEGER PRIMARY KEY AUTOINCREMENT,
  tahun_ajaran TEXT NOT NULL,
  tingkat_kelas INTEGER NOT NULL CHECK (tingkat_kelas IN (7,8,9)),
  nama_rombel TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS anggota (
  id_anggota INTEGER PRIMARY KEY AUTOINCREMENT,
  nomor_id TEXT NOT NULL UNIQUE,
  nama_anggota TEXT NOT NULL,
  jenis_anggota TEXT NOT NULL CHECK (jenis_anggota IN ('siswa','guru')),
  status_anggota TEXT NOT NULL DEFAULT 'Aktif',
  id_rombel INTEGER REFERENCES rombel(id_rombel)
);

CREATE TABLE IF NOT EXISTS buku (
  id_buku INTEGER PRIMARY KEY AUTOINCREMENT,
  kode_mapel TEXT NOT NULL REFERENCES mapel(kode),
  judul_buku TEXT NOT NULL,
  kategori TEXT NOT NULL CHECK (kategori IN ('Paket','Novel','Umum')),
  tingkat_kelas INTEGER CHECK (tingkat_kelas IN (7,8,9)),
  sumber_dana TEXT NOT NULL DEFAULT 'Dana BOS',
  jadwal_pengadaan TEXT,
  stok_total INTEGER NOT NULL DEFAULT 0,
  stok_teredia INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (date('now'))
);

CREATE TABLE IF NOT EXISTS eksemplar_buku (
  id_eksemplar INTEGER PRIMARY KEY AUTOINCREMENT,
  id_buku INTEGER NOT NULL REFERENCES buku(id_buku),
  kode_eksemplar TEXT NOT NULL UNIQUE,
  nomor_induk INTEGER NOT NULL,
  kondisi_buku TEXT NOT NULL DEFAULT 'Layak'
    CHECK (kondisi_buku IN ('Layak','Rusak','Usulan Penghapusan','Hilang')),
  status_sirkulasi TEXT NOT NULL DEFAULT 'Tersedia'
    CHECK (status_sirkulasi IN ('Tersedia','Dipinjam','Hilang','Tidak Tersedia')),
  lokasi TEXT DEFAULT 'Rak Perpustakaan',
  catatan TEXT,
  UNIQUE (id_buku, nomor_induk)
);

CREATE TABLE IF NOT EXISTS peminjaman (
  id_peminjaman INTEGER PRIMARY KEY AUTOINCREMENT,
  id_anggota INTEGER NOT NULL REFERENCES anggota(id_anggota),
  id_user INTEGER REFERENCES users(id_user),
  jenis_peminjaman TEXT NOT NULL CHECK (jenis_peminjaman IN ('Paket','Novel','Umum')),
  tanggal_peminjaman TEXT NOT NULL,
  tanggal_jatuh_tempo TEXT,
  semester_ajaran TEXT,
  status TEXT NOT NULL DEFAULT 'Dipinjam'
    CHECK (status IN ('Dipinjam','Selesai','Sebagian Kembali','Hilang','Diganti')),
  catatan TEXT
);

CREATE TABLE IF NOT EXISTS detail_peminjaman (
  id_detail INTEGER PRIMARY KEY AUTOINCREMENT,
  id_peminjaman INTEGER NOT NULL REFERENCES peminjaman(id_peminjaman),
  id_eksemplar INTEGER NOT NULL REFERENCES eksemplar_buku(id_eksemplar),
  tanggal_kembali TEXT,
  status_kembali TEXT NOT NULL DEFAULT 'Dipinjam'
    CHECK (status_kembali IN ('Dipinjam','Dikembalikan','Hilang','Diganti')),
  denda INTEGER NOT NULL DEFAULT 0,
  catatan TEXT
);

CREATE TABLE IF NOT EXISTS melakukan (
  id_anggota INTEGER NOT NULL REFERENCES anggota(id_anggota),
  id_peminjaman INTEGER NOT NULL REFERENCES peminjaman(id_peminjaman),
  PRIMARY KEY (id_anggota, id_peminjaman)
);

CREATE TABLE IF NOT EXISTS penghapusan_buku (
  id_penghapusan INTEGER PRIMARY KEY AUTOINCREMENT,
  id_eksemplar INTEGER NOT NULL REFERENCES eksemplar_buku(id_eksemplar),
  id_user INTEGER REFERENCES users(id_user),
  tanggal_usulan TEXT NOT NULL DEFAULT (date('now')),
  alasan TEXT NOT NULL,
  status_persetujuan TEXT NOT NULL DEFAULT 'Menunggu'
    CHECK (status_persetujuan IN ('Menunggu','Disetujui','Ditolak'))
);

CREATE INDEX IF NOT EXISTS idx_eksemplar_buku ON eksemplar_buku(id_buku, status_sirkulasi);
CREATE INDEX IF NOT EXISTS idx_detail_eksemplar ON detail_peminjaman(id_eksemplar, status_kembali);
CREATE INDEX IF NOT EXISTS idx_peminjaman_anggota ON peminjaman(id_anggota, status);
CREATE INDEX IF NOT EXISTS idx_buku_judul ON buku(judul_buku);