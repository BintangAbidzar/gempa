from contextlib import closing, contextmanager
from datetime import datetime, time, timedelta, timezone
from math import ceil, floor

import pandas as pd
import plotly.express as px
import psycopg2
import streamlit as st
from streamlit.errors import StreamlitSecretNotFoundError


EVENTS = "public.earthquake_events"
MAP_LIMIT = 5000
PAGE_SIZE = 100
MAG_TIERS = ["Minor", "Light", "Moderate", "Strong"]
DEPTH_ZONES = ["Shallow", "Intermediate", "Deep"]
UNKNOWN = "Tidak diketahui"
EXPLORER_COLUMNS = """event_id, event_time_utc, place, country_region, magnitude,
    magnitude_category, depth_km, depth_category, latitude, longitude,
    tsunami, alert, event_type, significance"""


@contextmanager
def reader():
    conn = psycopg2.connect(
        host=st.secrets["SUPABASE_POOLER_HOST"], port=5432, dbname="postgres",
        user=st.secrets["SUPABASE_POOLER_USER"], password=st.secrets["SUPABASE_DB_PASSWORD"],
        sslmode="require", connect_timeout=10, application_name="streamlit_gempa",
    )
    with closing(conn):
        conn.set_session(readonly=True, isolation_level="REPEATABLE READ")
        with conn.cursor() as cur:
            cur.execute("SET LOCAL TIME ZONE 'UTC'")
            yield cur


def frame(cur, statement, params=()):
    cur.execute(statement, params)
    return pd.DataFrame.from_records(cur.fetchall(), columns=[col.name for col in cur.description])


@st.cache_data(ttl=300, show_spinner=False)
def catalog():
    with reader() as cur:
        cur.execute(f"""SELECT min(event_time_utc), max(event_time_utc),
                    min(magnitude), max(magnitude), min(depth_km), max(depth_km)
                    FROM {EVENTS}""")
        bounds = cur.fetchone()
        choices = {}
        for column in ("country_region", "alert", "event_type"):
            cur.execute(f"SELECT DISTINCT {column} FROM {EVENTS} ORDER BY 1 NULLS LAST")
            choices[column] = [row[0] for row in cur]
        return bounds, choices


def range_slider(label, lowest, highest):
    lower = floor(lowest * 10) / 10
    upper = ceil(highest * 10) / 10
    if upper == lower:
        st.caption(f"{label} · {lower:g}")
        return lower, upper
    return st.slider(label, lower, upper, (lower, upper), step=0.1)


def filters(bounds, choices):
    first, last, mag_min, mag_max, depth_min, depth_max = bounds
    with st.sidebar:
        st.header("Filter katalog")
        dates = st.date_input("Rentang tanggal UTC", value=(first.date(), last.date()),
                              min_value=first.date(), max_value=last.date(), format="YYYY-MM-DD")
        col1, col2 = st.columns(2)
        begin = col1.time_input("Mulai UTC", time.min, step=1)
        finish = col2.time_input("Akhir UTC", time(23, 59, 59), step=1)
        regions = st.multiselect("Negara / wilayah", choices["country_region"])
        mag = range_slider("Magnitudo", mag_min, mag_max)
        tiers = st.multiselect("Kategori magnitudo", MAG_TIERS)
        depth = range_slider("Kedalaman (km)", depth_min, depth_max)
        zones = st.multiselect("Kategori kedalaman", DEPTH_ZONES)
        st.subheader("Risiko dan tipe")
        tsunami = st.selectbox("Flag tsunami", ["Semua", "Ya", "Tidak", UNKNOWN])
        alerts = st.multiselect("Level alert", choices["alert"], format_func=domain_label)
        types = st.multiselect("Tipe event", choices["event_type"], format_func=domain_label)

    if len(dates) != 2:
        st.info("Pilih tanggal akhir untuk melengkapi rentang UTC.")
        return
    start = datetime.combine(dates[0], begin, timezone.utc)
    # Seluruh pecahan detik pada detik akhir termasuk dalam rentang.
    stop = datetime.combine(dates[1], finish, timezone.utc) + timedelta(seconds=1)
    if stop <= start:
        st.warning("Waktu akhir harus sama dengan atau sesudah waktu mulai.")
        return

    clauses = ["event_time_utc >= %s", "event_time_utc < %s",
               "magnitude BETWEEN %s AND %s", "depth_km BETWEEN %s AND %s"]
    params = [start, stop, *mag, *depth]
    for column, selected in (("country_region", regions), ("magnitude_category", tiers),
                             ("depth_category", zones), ("alert", alerts), ("event_type", types)):
        if selected:
            match = f"{column} = ANY(%s)"
            params.append([v for v in selected if v is not None])
            if None in selected:
                match = f"({match} OR {column} IS NULL)"
            clauses.append(match)
    if tsunami != "Semua":
        clauses.append({"Ya": "tsunami IS TRUE", "Tidak": "tsunami IS FALSE",
                        UNKNOWN: "tsunami IS NULL"}[tsunami])
    return " AND ".join(clauses), tuple(params)


def domain_label(value):
    return UNKNOWN if value is None else value


@st.cache_data(ttl=120, max_entries=32, show_spinner=False)
def analytics(where, params, period):
    # Semua grafik dan kedua KPI membaca snapshot transaksi yang sama.
    with reader() as cur:
        cur.execute(f"SELECT count(*) FROM {EVENTS}")
        total = cur.fetchone()[0]
        source = f"FROM {EVENTS} WHERE {where}"
        trend = frame(cur, f"""SELECT date_trunc(%s, event_time_utc) AS utc, count(*) AS jumlah
                          {source} GROUP BY 1 ORDER BY 1""", (period, *params))
        distributions = {}
        for key in ("magnitude_category", "depth_category", "country_region"):
            limit = "LIMIT 10" if key == "country_region" else ""
            distributions[key] = frame(cur, f"""SELECT {key}, count(*) AS jumlah {source}
                                        GROUP BY 1 ORDER BY jumlah DESC, 1 {limit}""", params)
        points = frame(cur, f"""SELECT event_id, latitude, longitude, magnitude, depth_km,
                           country_region, event_time_utc {source}
                           ORDER BY event_time_utc DESC, event_id LIMIT %s""", (*params, MAP_LIMIT))
        return total, trend, distributions, points


@st.cache_data(ttl=120, max_entries=128, show_spinner=False)
def explorer(where, params, search, page):
    if search:
        where += """ AND (strpos(lower(event_id), lower(%s)) > 0
                      OR strpos(lower(place), lower(%s)) > 0
                      OR strpos(lower(country_region), lower(%s)) > 0)"""
        params = (*params, search, search, search)
    with reader() as cur:
        cur.execute(f"SELECT count(*) FROM {EVENTS} WHERE {where}", params)
        count = cur.fetchone()[0]
        last_page = max(1, ceil(count / PAGE_SIZE))
        current = min(page, last_page)
        data = frame(cur, f"""SELECT {EXPLORER_COLUMNS} FROM {EVENTS} WHERE {where}
                         ORDER BY event_time_utc DESC, event_id LIMIT %s OFFSET %s""",
                     (*params, PAGE_SIZE, (current - 1) * PAGE_SIZE))
        return count, current, last_page, data


@st.cache_data(ttl=60, show_spinner=False)
def audit_history():
    with reader() as cur:
        return frame(cur, """SELECT started_at AS started_at_utc, run_id::text, status,
                     window_start_utc, window_end_utc, raw_count, clean_count, rejected_count,
                     execution_duration_sec::float8 AS execution_duration_sec
                     FROM public.pipeline_run_audit ORDER BY started_at DESC, run_id LIMIT 100""")


def plot_counts(panel, title, data, key, order):
    panel.subheader(title)
    counts = data.set_index(key)["jumlah"].reindex(order, fill_value=0).reset_index()
    figure = px.bar(counts, x=key, y="jumlah", labels={key: "", "jumlah": "Jumlah gempa"},
                    color_discrete_sequence=["#18776e"])
    figure.update_layout(height=280, margin=dict(t=10, b=10))
    panel.plotly_chart(figure, width="stretch")


def dashboard(where, params):
    interval = st.radio("Interval tren UTC", ["Harian", "Per jam"], horizontal=True)
    daily = interval == "Harian"
    total, trend, dist, points = analytics(where, params, "day" if daily else "hour")
    filtered = int(trend["jumlah"].sum())
    col1, col2 = st.columns(2)
    col1.metric("Gempa terfilter", f"{filtered:,}", border=True)
    col2.metric("Total gempa di database", f"{total:,}", border=True)
    if not filtered:
        st.info("Tidak ada gempa yang cocok. Ubah rentang UTC atau pilihan filter.")
        return

    st.subheader("Aktivitas seismik · UTC")
    freq = "D" if daily else "h"
    bins = pd.date_range(pd.Timestamp(params[0]).floor(freq),
                         pd.Timestamp(params[1] - timedelta(microseconds=1)).floor(freq),
                         freq=freq, name="utc")
    series = trend.set_index("utc")["jumlah"].reindex(bins, fill_value=0).reset_index()
    chart = px.line(series, x="utc", y="jumlah", markers=len(series) < 32,
                    labels={"utc": "Waktu (UTC)", "jumlah": "Jumlah gempa"},
                    color_discrete_sequence=["#18776e"])
    chart.update_layout(height=300, margin=dict(t=10, b=10))
    st.plotly_chart(chart, width="stretch")

    left, right = st.columns(2)
    plot_counts(left, "Distribusi magnitudo", dist["magnitude_category"], "magnitude_category", MAG_TIERS)
    plot_counts(right, "Distribusi kedalaman", dist["depth_category"], "depth_category", DEPTH_ZONES)

    st.subheader("Negara / wilayah dengan gempa terbanyak")
    top = dist["country_region"].iloc[::-1]
    bars = px.bar(top, x="jumlah", y="country_region", orientation="h",
                  labels={"country_region": "", "jumlah": "Jumlah gempa"},
                  color_discrete_sequence=["#18776e"])
    bars.update_yaxes(categoryorder="array", categoryarray=top["country_region"].tolist())
    bars.update_layout(height=max(190, len(top) * 32 + 60), margin=dict(t=10, b=10))
    st.plotly_chart(bars, width="stretch")

    st.subheader("Peta episentrum")
    if filtered > MAP_LIMIT:
        st.caption(f"Peta menampilkan {MAP_LIMIT:,} gempa terbaru dari {filtered:,} hasil filter.")
    geo = px.scatter_geo(points, lat="latitude", lon="longitude", color="magnitude",
                         hover_name="country_region", hover_data=["event_id", "event_time_utc", "depth_km"],
                         labels={"magnitude": "Magnitudo", "depth_km": "Kedalaman (km)",
                                 "event_time_utc": "Waktu UTC"}, color_continuous_scale="Viridis",
                         projection="natural earth")
    geo.update_geos(showcountries=True, showland=True, landcolor="#e0e8e6")
    geo.update_layout(height=460, margin=dict(t=0, b=0, l=0, r=0))
    st.plotly_chart(geo, width="stretch")

    st.subheader("Data explorer")
    search = st.text_input("Cari ID event, lokasi, atau wilayah").strip()
    page_key = "explorer_page"
    criteria = (where, params, search)
    if st.session_state.get("explorer_criteria") != criteria:
        st.session_state[page_key] = 1
        st.session_state["explorer_criteria"] = criteria
    count, current, last, data = explorer(where, params, search, st.session_state.get(page_key, 1))
    if count:
        st.session_state[page_key] = current
        st.number_input("Halaman", 1, last, step=1, key=page_key)
        st.caption(f"{count:,} hasil · Halaman {current} dari {last}")
        st.dataframe(data, hide_index=True, width="stretch")
    else:
        st.info("Tidak ada event yang cocok dengan pencarian.")


def main():
    st.set_page_config(page_title="Katalog gempa USGS", layout="wide")
    st.title("Katalog gempa USGS")
    try:
        bounds, choices = catalog()
        if bounds[0] is None:
            st.metric("Total gempa di database", "0", border=True)
            st.info("Katalog masih kosong. Jalankan notebook ETL untuk memuat event.")
        else:
            selection = filters(bounds, choices)
            if selection:
                dashboard(*selection)
        st.subheader("Riwayat run pipeline")
        history = audit_history()
        if history.empty:
            st.info("Belum ada run pipeline yang tercatat.")
        else:
            st.caption("100 run terbaru · Semua waktu dalam UTC")
            st.dataframe(history, hide_index=True, width="stretch")
    except (KeyError, StreamlitSecretNotFoundError):
        st.error("Lengkapi Streamlit Secrets: SUPABASE_POOLER_HOST, SUPABASE_POOLER_USER, dan SUPABASE_DB_PASSWORD.")
    except psycopg2.Error:
        st.error("Gagal membaca warehouse. Periksa koneksi Session Pooler, hak SELECT, dan skema tabel.")


if __name__ == "__main__":
    main()
