# Ingestion dan time window (Role 1)

- Window: 2026-12-01T00:00:00Z sampai 2026-12-12T23:59:59.999Z.
- Window dipecah per hari. Akhir tiap potongan dikurangi 1 ms karena batas USGS inklusif.
- Pagination memakai `offset` (mulai dari 1) dan `limit` 1.000.
- Retry sampai 5 kali untuk status 429, 500, 502, 503, dan 504.
- Timeout: 10 detik koneksi, 90 detik baca.

## Cara mengganti window
Ubah parameter window di bagian 1 notebook, lalu jalankan semua sel.
