# Katalog Gempa USGS

Proyek ini mengambil data gempa USGS untuk rentang waktu UTC yang dipilih, memvalidasi setiap event dengan PySpark di Google Colab, lalu menyimpannya di Supabase PostgreSQL. Dashboard Streamlit membaca katalog tersebut untuk menjawab pertanyaan seperti “berapa banyak gempa dangkal bermagnitudo 5 atau lebih yang tercatat di Indonesia selama periode ini?”

## Menjalankan proyek

### 1. Siapkan database Supabase

Buka **SQL Editor** di proyek Supabase dan jalankan [sql/schema.sql](sql/schema.sql). Skrip membuat tabel event, karantina, ringkasan, audit, serta indeks untuk filter dashboard. Di menu **Connect**, pilih **Session pooler** dan salin host serta nama pengguna. Notebook dan dashboard menggunakan database `postgres`, port `5432`, dan TLS.

### 2. Muat katalog dari Google Colab

1. Buka [notebook ETL](notebooks/etl_pipeline.ipynb) di Google Colab.
2. Di panel **Secrets**, tambahkan tiga nilai berikut dan aktifkan akses notebook untuk ketiganya.

   | Nama secret | Nilai |
   | --- | --- |
   | `SUPABASE_POOLER_HOST` | Host dari koneksi Session pooler |
   | `SUPABASE_POOLER_USER` | Nama pengguna dari koneksi yang sama, termasuk referensi proyek |
   | `SUPABASE_DB_PASSWORD` | Password database untuk pengguna tersebut |

3. Atur `starttime` dan `endtime` dalam UTC. Misalnya, untuk mengambil seluruh Januari 2025, gunakan `2025-01-01T00:00:00.000Z` sampai `2025-01-31T23:59:59.999Z`. Kedua batas termasuk dalam pengambilan data.
4. Pilih **Runtime → Run all**. Sel pertama memasang dependensi ETL. Sel terakhir menampilkan `run_id`, jumlah record mentah, valid, dan ditolak.

Notebook membagi periode menjadi sub-window sepanjang maksimal satu hari, membaca halaman USGS dengan offset, dan mencoba ulang permintaan saat terjadi rate limit atau gangguan server. Ukuran halaman 1.000 event mengatur volume per respons. Pengambilan berlanjut sampai sub-window selesai.

### 3. Jalankan dashboard secara lokal

Dari direktori utama repositori, siapkan lingkungan Python. Contoh untuk PowerShell di Windows:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Simpan kredensial lokal di `~/.streamlit/secrets.toml` pada direktori pengguna. Gunakan tiga nama yang sama dengan Colab, dalam format TOML:

```toml
SUPABASE_POOLER_HOST = "<host-session-pooler>"
SUPABASE_POOLER_USER = "<user-session-pooler>"
SUPABASE_DB_PASSWORD = "<password-database>"
```

Jalankan aplikasi dari direktori utama agar Streamlit juga memuat [konfigurasi tema](.streamlit/config.toml).

```powershell
.\.venv\Scripts\python.exe -m streamlit run app/app.py
```

Buka alamat lokal yang ditampilkan di terminal. Jika katalog masih kosong, selesaikan satu run ETL terlebih dahulu.

### 4. Deploy ke Streamlit Community Cloud

Pilih repositori `BintangAbidzar/gempa`, branch `main`, dan main file [app/app.py](app/app.py). Tempel konfigurasi TOML di **Advanced settings → Secrets**, lalu pilih **Deploy**. Dependensi dashboard tercantum di [requirements.txt](requirements.txt). Kredensial disimpan melalui pengaturan aplikasi dan tidak perlu masuk ke Git.

## Membaca dashboard

Filter sidebar menggabungkan tanggal dan waktu UTC, negara/wilayah, rentang dan kategori magnitudo serta kedalaman, flag tsunami, level alert, dan tipe event. Kartu **Total di database** menghitung semua event bersih. Empat kartu lainnya mengikuti filter aktif. **Flag tsunami aktif** menghitung event dengan nilai `tsunami = true`.

| Tab | Yang dapat dilakukan |
| --- | --- |
| Overview & Tren | Ganti interval harian atau per jam UTC, lalu bandingkan distribusi kategori magnitudo dan kedalaman. |
| Geospasial & Wilayah | Periksa episentrum pada peta interaktif dan lihat 10 wilayah dengan event terbanyak. Peta menampilkan hingga 5.000 event terbaru yang cocok. Peringkat memakai seluruh hasil filter. |
| Data Explorer | Cari ID event, lokasi, atau wilayah dan urutkan hasilnya. Setiap halaman memuat hingga 100 baris. Untuk ekspor beberapa halaman, pilih **Siapkan CSV** lalu unduh seluruh hasil pencarian. |
| Pipeline Audit Log | Periksa hingga 100 run terbaru beserta window UTC, status, durasi, serta jumlah record mentah, valid, dan karantina. |

Dashboard memakai cache 60 detik untuk riwayat audit, 120 detik untuk analitik dan hasil pencarian, serta 300 detik untuk pilihan filter. Setelah ETL selesai, data baru akan terbaca saat aplikasi menjalankan ulang query setelah cache terkait kedaluwarsa.

## Kualitas data dan perilaku saat dijalankan ulang

| Tabel | Isi dan perilaku |
| --- | --- |
| `earthquake_events` | Satu baris per `event_id`. Saat window yang sama dimuat ulang, `ON CONFLICT DO UPDATE` memperbarui event yang sudah tersimpan. |
| `earthquake_quarantine` | Record mentah, `run_id`, dan daftar alasan penolakan. Satu record dapat melanggar beberapa aturan. |
| `summary_magnitude`, `summary_depth`, `summary_daily_utc`, `summary_hourly_utc`, `summary_country_region` | Jumlah event per dimensi. Kelima ringkasan dihitung kembali dari seluruh katalog setelah upsert agar revisi event tercermin pada kelompok yang tepat. |
| `pipeline_run_audit` | Satu entri per eksekusi dengan status `running`, `success`, atau `failed`. Untuk run sukses berlaku `raw_count = clean_count + rejected_count`. |

Quality gate memeriksa ID kosong, koordinat di luar rentang, magnitudo atau kedalaman negatif maupun tidak valid, serta timestamp rusak atau di luar window. Jika beberapa record valid dalam satu run memiliki ID sama, notebook memilih revisi dengan waktu `updated` terbaru dan mencatat sisanya sebagai `duplicate_event_id`.

Kategori magnitudo proyek adalah **Minor** (M < 4), **Light** (4 ≤ M < 5), **Moderate** (5 ≤ M < 6), dan **Strong** (M ≥ 6). Untuk kedalaman, **Shallow** berada di bawah 70 km, **Intermediate** mencakup 70 hingga 300 km, dan **Deep** di atas 300 km. Label wilayah diturunkan dari deskripsi lokasi USGS sehingga dapat mewakili negara, negara bagian, atau wilayah laut.

Untuk memeriksa hasil pemuatan di SQL Editor, bandingkan jumlah baris katalog dengan jumlah ID unik, lalu lihat audit run terakhir:

```sql
SELECT count(*) AS total_event, count(DISTINCT event_id) AS id_unik
FROM public.earthquake_events;

SELECT run_id, status, window_start_utc, window_end_utc,
       raw_count, clean_count, rejected_count, execution_duration_sec
FROM public.pipeline_run_audit
ORDER BY started_at DESC
LIMIT 1;
```
