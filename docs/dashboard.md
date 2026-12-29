# Dashboard dan deployment (Role 3)

URL: https://gempa-bintang.streamlit.app

## Uji filter (data run pertama)
| Filter | Hasil |
|---|---|
| Tanpa filter | 4.284 |
| Indonesia | 26 |
| Indonesia, 3-10 Des, Light + Moderate, Shallow | 12 |
| Flag tsunami = Ya | 4 |

## Deployment
- File utama: `app/app.py`
- Kredensial database disimpan di Streamlit Secrets, bukan di repository.
