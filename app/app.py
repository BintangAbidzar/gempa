from contextlib import closing, contextmanager
from datetime import datetime, time, timedelta, timezone
from io import BytesIO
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
ACCENT = "#38BDF8"
SORTS = {"Terbaru": "event_time_utc DESC", "Terlama": "event_time_utc ASC",
         "Magnitudo terbesar": "magnitude DESC", "Terdalam": "depth_km DESC"}
EXPLORER_COLUMNS = """event_id, event_time_utc, place, country_region, magnitude,
    magnitude_category, depth_km, depth_category, latitude, longitude,
    tsunami, alert, event_type, significance"""


@contextmanager
def reader():
    try:
        host = st.secrets["SUPABASE_POOLER_HOST"]
        user = st.secrets["SUPABASE_POOLER_USER"]
        password = st.secrets["SUPABASE_DB_PASSWORD"]
    except KeyError as exc:
        raise StreamlitSecretNotFoundError("Konfigurasi Session Pooler belum lengkap.") from exc
    conn = psycopg2.connect(
        host=host, port=5432, dbname="postgres", user=user, password=password,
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


@st.cache_data(ttl=300, show_spinner="Memuat filter katalog…")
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
        with st.expander("Waktu dan wilayah", expanded=True):
            dates = st.date_input("Rentang tanggal UTC", value=(first.date(), last.date()),
                                  min_value=first.date(), max_value=last.date(), format="YYYY-MM-DD")
            col1, col2 = st.columns(2)
            begin = col1.time_input("Mulai UTC", time.min, step=1)
            finish = col2.time_input("Akhir UTC", time(23, 59, 59), step=1)
            regions = st.multiselect("Negara / wilayah", choices["country_region"])
        with st.expander("Magnitudo dan kedalaman"):
            mag = range_slider("Magnitudo", mag_min, mag_max)
            tiers = st.multiselect("Kategori magnitudo", MAG_TIERS)
            depth = range_slider("Kedalaman (km)", depth_min, depth_max)
            zones = st.multiselect("Kategori kedalaman", DEPTH_ZONES)
        with st.expander("Risiko dan tipe event"):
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


@st.cache_data(ttl=120, max_entries=32, show_spinner="Menghitung statistik gempa…")
def analytics(where, params, period):
    # KPI dan grafik membaca snapshot transaksi yang sama.
    with reader() as cur:
        cur.execute(f"SELECT count(*) FROM {EVENTS}")
        total = cur.fetchone()[0]
        source = f"FROM {EVENTS} WHERE {where}"
        cur.execute(f"""SELECT avg(magnitude), max(magnitude),
                        count(*) FILTER (WHERE tsunami IS TRUE) {source}""", params)
        measures = cur.fetchone()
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
        return total, measures, trend, distributions, points


def explorer_query(where, params, search, sort):
    if search:
        where += """ AND (strpos(lower(event_id), lower(%s)) > 0
                      OR strpos(lower(place), lower(%s)) > 0
                      OR strpos(lower(country_region), lower(%s)) > 0)"""
        params = (*params, search, search, search)
    source = f"FROM {EVENTS} WHERE {where}"
    statement = f"SELECT {EXPLORER_COLUMNS} {source} ORDER BY {SORTS[sort]}, event_id"
    return source, statement, params


@st.cache_data(ttl=120, max_entries=128, show_spinner="Memuat event…")
def explorer(where, params, search, sort, page):
    source, statement, params = explorer_query(where, params, search, sort)
    with reader() as cur:
        cur.execute(f"SELECT count(*) {source}", params)
        count = cur.fetchone()[0]
        last_page = max(1, ceil(count / PAGE_SIZE))
        current = min(page, last_page)
        data = frame(cur, statement + " LIMIT %s OFFSET %s",
                     (*params, PAGE_SIZE, (current - 1) * PAGE_SIZE))
        return count, current, last_page, data


@st.cache_data(ttl=120, max_entries=2, show_spinner="Menyiapkan CSV…")
def export_csv(where, params, search, sort):
    _, statement, params = explorer_query(where, params, search, sort)
    with reader() as cur, BytesIO() as output:
        query = cur.mogrify(statement, params)
        cur.copy_expert(b"COPY (" + query + b") TO STDOUT WITH (FORMAT CSV, HEADER, ENCODING 'UTF8')", output)
        return output.getvalue()


@st.cache_data(ttl=60, show_spinner="Memuat riwayat pipeline…")
def audit_history():
    with reader() as cur:
        return frame(cur, """SELECT started_at AS started_at_utc, run_id::text, status,
                     window_start_utc, window_end_utc, raw_count, clean_count, rejected_count,
                     execution_duration_sec::float8 AS execution_duration_sec
                     FROM public.pipeline_run_audit ORDER BY started_at DESC, run_id LIMIT 100""")


def show_chart(panel, figure, height):
    figure.update_layout(template="plotly_dark", paper_bgcolor="rgba(0,0,0,0)",
                         plot_bgcolor="rgba(0,0,0,0)", font_color="#F8FAFC",
                         hoverlabel=dict(bgcolor="#1E293B", font_color="#F8FAFC"),
                         height=height, margin=dict(l=8, r=10, t=12, b=10))
    figure.update_xaxes(gridcolor="#334155", automargin=True)
    figure.update_yaxes(gridcolor="#334155", automargin=True)
    panel.plotly_chart(figure, theme=None, width="stretch")


def plot_counts(panel, title, data, key, order):
    panel.subheader(title)
    counts = data.set_index(key)["jumlah"].reindex(order, fill_value=0).reset_index()
    figure = px.bar(counts, x=key, y="jumlah", labels={key: "", "jumlah": "Jumlah gempa"},
                    color_discrete_sequence=["#82BDD8"])
    show_chart(panel, figure, 260)


def render_kpis(filtered, total, avg_mag, max_mag, tsunami):
    metrics = [
        ("Gempa terfilter", f"{filtered:,}"), ("Total di database", f"{total:,}"),
        ("Rata-rata magnitudo", "N/A" if avg_mag is None else f"{avg_mag:.2f}"),
        ("Magnitudo maksimum", "N/A" if max_mag is None else f"{max_mag:.2f}"),
        ("Flag tsunami aktif", f"{tsunami:,}"),
    ]
    for column, (label, value) in zip(st.columns(len(metrics)), metrics):
        with column.container(border=True):
            st.metric(label, value)


def overview(params, daily, trend, dist):
    freq = "D" if daily else "h"
    bins = pd.date_range(pd.Timestamp(params[0]).floor(freq),
                         pd.Timestamp(params[1] - timedelta(microseconds=1)).floor(freq),
                         freq=freq, name="utc")
    series = trend.set_index("utc")["jumlah"].reindex(bins, fill_value=0).reset_index()
    chart = px.line(series, x="utc", y="jumlah", markers=len(series) < 32,
                    labels={"utc": "Waktu (UTC)", "jumlah": "Jumlah gempa"},
                    color_discrete_sequence=[ACCENT])
    chart.update_yaxes(rangemode="tozero")
    show_chart(st, chart, 300)

    left, right = st.columns(2)
    plot_counts(left, "Distribusi magnitudo", dist["magnitude_category"], "magnitude_category", MAG_TIERS)
    plot_counts(right, "Distribusi kedalaman", dist["depth_category"], "depth_category", DEPTH_ZONES)


def geospatial(points, regions, filtered):
    st.subheader("Peta episentrum")
    if filtered > MAP_LIMIT:
        st.caption(f"Peta menampilkan {MAP_LIMIT:,} gempa terbaru dari {filtered:,} hasil filter.")
    geo = px.scatter_geo(points, lat="latitude", lon="longitude", color="magnitude",
                         hover_name="country_region", hover_data=["event_id", "event_time_utc", "depth_km"],
                         labels={"magnitude": "Magnitudo", "depth_km": "Kedalaman (km)",
                                 "event_time_utc": "Waktu UTC"},
                         color_continuous_scale=["#63A4CA", "#B4ECFF", "#FFC77A"],
                         projection="natural earth")
    geo.update_geos(showcountries=True, showland=True, landcolor="#334155", countrycolor="#64748B",
                    bgcolor="rgba(0,0,0,0)", oceancolor="#101F35", showocean=True)
    show_chart(st, geo, 430)
    st.subheader("Wilayah dengan gempa terbanyak")
    top = regions.iloc[::-1]
    bars = px.bar(top, x="jumlah", y="country_region", orientation="h",
                  labels={"country_region": "", "jumlah": "Jumlah gempa"},
                  color_discrete_sequence=[ACCENT])
    bars.update_yaxes(categoryorder="array", categoryarray=top["country_region"].tolist())
    show_chart(st, bars, max(190, len(top) * 32 + 60))

def data_explorer(where, params):
    left, right = st.columns([2, 1])
    search = left.text_input("Cari ID event, lokasi, atau wilayah").strip()
    sort = right.selectbox("Urutkan event", SORTS.keys())
    page_key = "explorer_page"
    criteria = (where, params, search, sort)
    if st.session_state.get("explorer_criteria") != criteria:
        st.session_state[page_key] = 1
        st.session_state["explorer_criteria"] = criteria
    count, current, last, data = explorer(*criteria, st.session_state.get(page_key, 1))
    if count:
        st.session_state[page_key] = current
        st.number_input("Halaman", 1, last, step=1, key=page_key)
        st.caption(f"{count:,} hasil · Halaman {current} dari {last}")
        st.dataframe(data, hide_index=True, width="stretch")
        if last == 1:
            csv = data.to_csv(index=False).encode("utf-8")
        elif st.button(f"Siapkan CSV seluruh {count:,} hasil"):
            csv = export_csv(*criteria)
        else:
            return
        st.download_button("Unduh hasil sebagai CSV", csv, "katalog-gempa.csv", "text/csv", on_click="ignore")
    else:
        st.info("Tidak ada event yang cocok dengan pencarian.")


def main():
    st.set_page_config(page_title="Katalog gempa USGS", layout="wide")
    st.markdown("""
        <style>
        [data-testid="stMainBlockContainer"] {padding-top: 3.5rem; max-width: 96rem}
        [data-testid="stMetricValue"] {font-size: clamp(1.55rem, 2.4vw, 2.5rem);
            font-weight: 600; font-variant-numeric: tabular-nums; line-height: 1.2}
        [data-testid="stTabPanel"] {padding-top: .8rem}
        [data-testid="stSidebarBlockContainer"] {padding-inline: 1rem}
        .st-key-kpi_strip [data-testid="stMetricValue"] {color: #F8FAFC}
        .st-key-kpi_strip [data-testid="stColumn"]:first-child [data-testid="stMetricValue"] {color: #38BDF8}
        [role="tablist"] {overflow-x: auto}
        button, summary, select, label[for], [role="tab"], [role="radio"],
        [role="combobox"], [role="slider"], a[href] {cursor: pointer}
        button:disabled {cursor: not-allowed}
        button:focus-visible, summary:focus-visible {outline: 2px solid #38BDF8; outline-offset: 2px}
        button[role="tab"], summary {min-height: 44px}
        @media (max-width: 640px) {
            [data-testid="stMainBlockContainer"] {padding-inline: 1rem}
            [role="tablist"] {flex-wrap: wrap; height: auto; gap: .25rem .8rem}
            .st-key-kpi_strip [data-testid="stHorizontalBlock"] {
                display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .5rem}
            .st-key-kpi_strip [data-testid="stColumn"] {width: 100%; min-width: 0}
            .st-key-kpi_strip [data-testid="stColumn"]:first-child {grid-column: 1 / -1}
        }
        </style>""", unsafe_allow_html=True)
    st.title("Katalog gempa USGS")
    try:
        bounds, choices = catalog()
        selection = filters(bounds, choices) if bounds[0] else None
        cards = st.container(key="kpi_strip")
        trend_tab, geo_tab, explorer_tab, audit_tab = st.tabs([
            "Overview & Tren", "Geospasial & Wilayah", "Data Explorer", "Pipeline Audit Log"])
        filtered = 0
        message = "Pilih rentang waktu UTC yang lengkap."
        if selection:
            with trend_tab:
                st.subheader("Aktivitas seismik")
                daily = st.radio("Interval tren UTC", ["Harian", "Per jam"], horizontal=True) == "Harian"
            where, params = selection
            total, measures, trend, dist, points = analytics(where, params, "day" if daily else "hour")
            filtered = int(trend["jumlah"].sum())
            with cards:
                render_kpis(filtered, total, *measures)
            message = "Tidak ada gempa yang cocok dengan filter ini."
        elif bounds[0] is None:
            with cards:
                render_kpis(0, 0, None, None, 0)
            message = "Katalog masih kosong. Jalankan notebook ETL untuk memuat event."
        if filtered:
            with trend_tab:
                overview(params, daily, trend, dist)
            with geo_tab:
                geospatial(points, dist["country_region"], filtered)
            with explorer_tab:
                data_explorer(where, params)
        else:
            for tab in (trend_tab, geo_tab, explorer_tab):
                tab.info(message)
        with audit_tab:
            st.subheader("Riwayat run pipeline")
            history = audit_history()
            if history.empty:
                st.info("Belum ada run pipeline yang tercatat.")
            else:
                st.caption("Hingga 100 run terbaru · Semua waktu dalam UTC")
                st.dataframe(history, hide_index=True, width="stretch", column_config={
                    "status": "Status", "clean_count": "Valid", "rejected_count": "Karantina",
                    "raw_count": "Mentah", "execution_duration_sec": "Durasi (detik)"})
    except StreamlitSecretNotFoundError:
        st.error("Lengkapi Streamlit Secrets: SUPABASE_POOLER_HOST, SUPABASE_POOLER_USER, dan SUPABASE_DB_PASSWORD.")
    except psycopg2.Error:
        st.error("Gagal membaca warehouse. Periksa koneksi Session Pooler, hak SELECT, dan skema tabel.")


if __name__ == "__main__":
    main()
