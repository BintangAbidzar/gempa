BEGIN;

-- Buat audit berstatus running sebelum memuat data. Finalisasi setelah load.
CREATE TABLE IF NOT EXISTS public.pipeline_run_audit (
    run_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    window_start_utc timestamptz NOT NULL,
    window_end_utc timestamptz NOT NULL,
    raw_count bigint NOT NULL DEFAULT 0 CHECK (raw_count >= 0),
    clean_count bigint NOT NULL DEFAULT 0 CHECK (clean_count >= 0),
    rejected_count bigint NOT NULL DEFAULT 0 CHECK (rejected_count >= 0),
    execution_duration_sec numeric CHECK (execution_duration_sec >= 0 AND execution_duration_sec < 'Infinity'),
    status text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'success', 'failed')),
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (window_start_utc <= window_end_utc),
    CHECK (status = 'running' OR execution_duration_sec IS NOT NULL),
    CHECK (status <> 'success' OR raw_count = clean_count + rejected_count)
);

-- Loader memakai ON CONFLICT (event_id) DO UPDATE untuk window bertumpang tindih.
-- PySpark memvalidasi waktu event terhadap window dan mengisi kategori serta wilayah.
CREATE TABLE IF NOT EXISTS public.earthquake_events (
    event_id text PRIMARY KEY CHECK (event_id ~ '[^[:space:]]'),
    run_id uuid NOT NULL REFERENCES public.pipeline_run_audit (run_id),
    event_time_utc timestamptz NOT NULL CHECK (isfinite(event_time_utc)),
    event_date_utc date GENERATED ALWAYS AS ((event_time_utc AT TIME ZONE 'UTC')::date) STORED,
    hour_utc smallint GENERATED ALWAYS AS (extract(hour FROM event_time_utc AT TIME ZONE 'UTC')) STORED,
    -- ISO day of week: Senin = 1, Minggu = 7.
    day_of_week_utc smallint GENERATED ALWAYS AS (extract(isodow FROM event_time_utc AT TIME ZONE 'UTC')) STORED,
    latitude double precision NOT NULL CHECK (latitude BETWEEN -90 AND 90),
    longitude double precision NOT NULL CHECK (longitude BETWEEN -180 AND 180),
    magnitude double precision NOT NULL CHECK (magnitude >= 0 AND magnitude < 'Infinity'),
    magnitude_category text NOT NULL CHECK (magnitude_category IN ('Minor', 'Light', 'Moderate', 'Strong')),
    depth_km double precision NOT NULL CHECK (depth_km >= 0 AND depth_km < 'Infinity'),
    depth_category text NOT NULL CHECK (depth_category = CASE
        WHEN depth_km < 70 THEN 'Shallow'
        WHEN depth_km <= 300 THEN 'Intermediate'
        ELSE 'Deep' END),
    place text,
    country_region text NOT NULL CHECK (country_region ~ '[^[:space:]]'),
    tsunami boolean,
    alert text,
    event_type text,
    significance integer
);

-- event_id boleh kosong karena ID yang hilang juga merupakan alasan penolakan.
-- Simpan satu baris per record mentah dengan satu kode per aturan yang gagal.
CREATE TABLE IF NOT EXISTS public.earthquake_quarantine (
    quarantine_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES public.pipeline_run_audit (run_id),
    event_id text,
    raw_record jsonb NOT NULL,
    rejection_reasons text[] NOT NULL CHECK (
        cardinality(rejection_reasons) > 0
        AND array_ndims(rejection_reasons) = 1
        AND array_position(rejection_reasons, NULL) IS NULL
        AND array_position(rejection_reasons, '') IS NULL
    ),
    rejected_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- Snapshot seluruh fact table. Setelah upsert, loader mengganti isi kelima tabel
-- dalam satu transaksi dari agregasi seluruh event unik, termasuk revisi event.
-- Untuk kombinasi filter lintas dimensi, agregasikan earthquake_events.
CREATE TABLE IF NOT EXISTS public.summary_magnitude (
    magnitude_category text PRIMARY KEY CHECK (magnitude_category IN ('Minor', 'Light', 'Moderate', 'Strong')),
    event_count bigint NOT NULL CHECK (event_count >= 0)
);

CREATE TABLE IF NOT EXISTS public.summary_depth (
    depth_category text PRIMARY KEY CHECK (depth_category IN ('Shallow', 'Intermediate', 'Deep')),
    event_count bigint NOT NULL CHECK (event_count >= 0)
);

CREATE TABLE IF NOT EXISTS public.summary_daily_utc (
    event_date_utc date PRIMARY KEY,
    event_count bigint NOT NULL CHECK (event_count >= 0)
);

-- Setiap jam diidentifikasi oleh tanggal dan jam UTC (0 sampai 23).
CREATE TABLE IF NOT EXISTS public.summary_hourly_utc (
    event_date_utc date NOT NULL,
    hour_utc smallint NOT NULL CHECK (hour_utc BETWEEN 0 AND 23),
    event_count bigint NOT NULL CHECK (event_count >= 0),
    PRIMARY KEY (event_date_utc, hour_utc)
);

CREATE TABLE IF NOT EXISTS public.summary_country_region (
    country_region text PRIMARY KEY CHECK (country_region ~ '[^[:space:]]'),
    event_count bigint NOT NULL CHECK (event_count >= 0)
);

CREATE INDEX IF NOT EXISTS earthquake_time_idx ON public.earthquake_events (event_time_utc);
CREATE INDEX IF NOT EXISTS earthquake_region_time_idx ON public.earthquake_events (country_region, event_time_utc);
CREATE INDEX IF NOT EXISTS earthquake_mag_category_time_idx ON public.earthquake_events (magnitude_category, event_time_utc);
CREATE INDEX IF NOT EXISTS earthquake_depth_category_time_idx ON public.earthquake_events (depth_category, event_time_utc);
CREATE INDEX IF NOT EXISTS earthquake_magnitude_idx ON public.earthquake_events (magnitude);
CREATE INDEX IF NOT EXISTS earthquake_depth_idx ON public.earthquake_events (depth_km);
CREATE INDEX IF NOT EXISTS earthquake_tsunami_time_idx ON public.earthquake_events (event_time_utc) WHERE tsunami IS TRUE;
CREATE INDEX IF NOT EXISTS quarantine_run_idx ON public.earthquake_quarantine (run_id);
CREATE INDEX IF NOT EXISTS pipeline_run_started_idx ON public.pipeline_run_audit (started_at DESC);

COMMIT;
