CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT NOT NULL UNIQUE,
  nama TEXT NOT NULL,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('admin','siswa'))
);

CREATE TABLE IF NOT EXISTS mapel (
  kode TEXT PRIMARY KEY,
  nama TEXT NOT NULL
);

-- Satu baris = satu eksemplar buku (kode induk unik, mis. B.1)
CREATE TABLE IF NOT EXISTS buku (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kode_mapel TEXT NOT NULL REFERENCES mapel(kode),
  no_induk INTEGER NOT NULL,
  kode TEXT NOT NULL UNIQUE,
  judul TEXT NOT NULL,
  kelas INTEGER CHECK (kelas IN (7,8,9)),
  kategori TEXT NOT NULL CHECK (kategori IN ('Paket','Novel','Umum')),
  sumber TEXT NOT NULL DEFAULT 'Dana BOS',
  tahun INTEGER,
  bulan INTEGER,
  kondisi TEXT NOT NULL DEFAULT 'Layak'
    CHECK (kondisi IN ('Layak','Rusak','Usulan Penghapusan','Hilang')),
  lokasi TEXT DEFAULT 'Rak Perpustakaan',
  catatan TEXT,
  created_at TEXT NOT NULL DEFAULT (date('now')),
  UNIQUE (kode_mapel, no_induk)
);

CREATE TABLE IF NOT EXISTS peminjam (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  nomor_id TEXT NOT NULL UNIQUE,          -- NIS / NIP
  nama TEXT NOT NULL,
  tipe TEXT NOT NULL CHECK (tipe IN ('siswa','guru')),
  rombel TEXT,                            -- 7A .. 9G (siswa)
  kelas INTEGER                           -- 7/8/9 (turunan dari rombel)
);

CREATE TABLE IF NOT EXISTS pinjaman (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  buku_id INTEGER NOT NULL REFERENCES buku(id),
  peminjam_id INTEGER NOT NULL REFERENCES peminjam(id),
  jenis TEXT NOT NULL,                    -- Paket / Novel / Umum
  tgl_pinjam TEXT NOT NULL,
  jatuh_tempo TEXT,                       -- hanya Novel/Umum (+3 hari)
  tgl_kembali TEXT,
  status TEXT NOT NULL DEFAULT 'Dipinjam'
    CHECK (status IN ('Dipinjam','Dikembalikan','Hilang','Diganti')),
  denda INTEGER NOT NULL DEFAULT 0,
  catatan TEXT
);

CREATE INDEX IF NOT EXISTS idx_pinjaman_buku ON pinjaman(buku_id, status);
CREATE INDEX IF NOT EXISTS idx_pinjaman_peminjam ON pinjaman(peminjam_id, status);
CREATE INDEX IF NOT EXISTS idx_buku_judul ON buku(judul);
