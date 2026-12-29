# Quality gate dan warehouse (Role 2)

Record yang gagal disimpan di `earthquake_quarantine` beserta alasannya.

| Aturan | Run 1 | Run 2 |
|---|---|---|
| negative_magnitude | 132 | 139 |
| negative_depth | 59 | 58 |
| invalid_magnitude | 2 | 2 |
| Record unik ditolak | 176 | 183 |

Satu record bisa melanggar lebih dari satu aturan.

## Catatan
- UPSERT berdasarkan `event_id`, jadi re-run tidak membuat ID ganda.
- Event yang dihapus atau digabung oleh USGS masih tersimpan.
