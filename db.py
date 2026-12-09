"""Warstwa bazy danych (Neon Postgres) dla kanałów."""
import os
import re
import requests
import psycopg2
import psycopg2.extras

DATABASE_URL = os.getenv("DATABASE_URL")


def get_conn():
    if not DATABASE_URL:
        raise RuntimeError("Brak zmiennej DATABASE_URL")
    return psycopg2.connect(DATABASE_URL)


def init_db():
    """Tworzy tabelę kanałów jeśli nie istnieje i dodaje brakujące kolumny."""
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS channels (
                id          SERIAL PRIMARY KEY,
                category    TEXT NOT NULL,
                channel_id  TEXT NOT NULL,
                title       TEXT,
                added_at    TIMESTAMPTZ DEFAULT now(),
                UNIQUE (category, channel_id)
            );
        """)
        # Idempotentna migracja — nie psuje istniejących danych
        cur.execute("""
            ALTER TABLE channels
            ADD COLUMN IF NOT EXISTS is_commentary BOOLEAN DEFAULT false;
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS ai_ratings (
                video_id      TEXT PRIMARY KEY,
                is_commentary BOOLEAN NOT NULL,
                confidence    INT NOT NULL,
                reason        TEXT,
                rated_at      TIMESTAMPTZ DEFAULT now()
            );
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS saved_shorts (
                id          SERIAL PRIMARY KEY,
                video_id    TEXT UNIQUE NOT NULL,
                title       TEXT,
                channel     TEXT,
                thumbnail   TEXT,
                url         TEXT,
                views       BIGINT DEFAULT 0,
                likes       BIGINT DEFAULT 0,
                duration    TEXT,
                published   TEXT,
                status      TEXT DEFAULT 'todo',
                note        TEXT,
                saved_at    TIMESTAMPTZ DEFAULT now()
            );
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS video_metadata (
                video_id    TEXT PRIMARY KEY,
                title       TEXT,
                description TEXT,
                channel     TEXT,
                channel_id  TEXT,
                thumbnail   TEXT,
                tags        TEXT,
                views       BIGINT DEFAULT 0,
                likes       BIGINT DEFAULT 0,
                duration    TEXT,
                published   TEXT,
                source      TEXT,
                updated_at  TIMESTAMPTZ DEFAULT now()
            );
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS channel_countries (
                channel_id  TEXT PRIMARY KEY,
                country     TEXT,
                fetched_at  TIMESTAMPTZ DEFAULT now()
            );
        """)
        # Snapshoty dla dashboardu — YouTube API nie daje historii wyświetleń,
        # więc budujemy ją sami i liczymy przyrosty jako różnice między pomiarami.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS channel_snapshots (
                id           SERIAL PRIMARY KEY,
                channel_id   TEXT NOT NULL,
                title        TEXT,
                subs         BIGINT DEFAULT 0,
                total_views  BIGINT DEFAULT 0,
                video_count  BIGINT DEFAULT 0,
                taken_at     TIMESTAMPTZ DEFAULT now()
            );
        """)
        cur.execute("""
            CREATE INDEX IF NOT EXISTS idx_chsnap_ch_time
            ON channel_snapshots (channel_id, taken_at DESC);
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS video_snapshots (
                id          SERIAL PRIMARY KEY,
                video_id    TEXT NOT NULL,
                channel_id  TEXT,
                views       BIGINT DEFAULT 0,
                likes       BIGINT DEFAULT 0,
                comments    BIGINT DEFAULT 0,
                taken_at    TIMESTAMPTZ DEFAULT now()
            );
        """)
        cur.execute("""
            CREATE INDEX IF NOT EXISTS idx_vidsnap_vid_time
            ON video_snapshots (video_id, taken_at DESC);
        """)
        # Wektory semantyczne tytułów — podstawa funkcji "podobne".
        # Shorty prawie nie mają tagów, więc tytuł jest jedynym pewnym sygnałem
        # treści. Wektor liczymy raz na film i trzymamy na stałe, jak ai_ratings.
        # Przechowujemy ZNORMALIZOWANE wektory, więc iloczyn skalarny = cosinus.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS video_embeddings (
                video_id   TEXT PRIMARY KEY,
                vec        REAL[] NOT NULL,
                dim        INT NOT NULL,
                model      TEXT,
                created_at TIMESTAMPTZ DEFAULT now()
            );
        """)
        conn.commit()


def get_ai_ratings(video_ids):
    """Zwraca dict video_id -> {is_commentary, confidence, reason} dla już ocenionych."""
    if not video_ids:
        return {}
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT video_id, is_commentary, confidence, reason "
            "FROM ai_ratings WHERE video_id = ANY(%s)",
            (list(video_ids),)
        )
        return {row[0]: {"is_commentary": bool(row[1]), "confidence": row[2], "reason": row[3]}
                for row in cur.fetchall()}


def save_ai_ratings(ratings):
    """Upsertuje listę {video_id, is_commentary, confidence, reason}."""
    if not ratings:
        return
    with get_conn() as conn, conn.cursor() as cur:
        psycopg2.extras.execute_values(
            cur,
            """INSERT INTO ai_ratings (video_id, is_commentary, confidence, reason)
               VALUES %s
               ON CONFLICT (video_id) DO UPDATE SET
                 is_commentary = EXCLUDED.is_commentary,
                 confidence    = EXCLUDED.confidence,
                 reason        = EXCLUDED.reason,
                 rated_at      = now()""",
            [(r["video_id"], r["is_commentary"], r["confidence"], r.get("reason", ""))
             for r in ratings]
        )
        conn.commit()


def is_empty():
    """True jeśli tabela channels nie ma żadnych wierszy."""
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM channels LIMIT 1")
        return cur.fetchone() is None


def get_channels(category):
    """Zwraca listę channel_id dla danej kategorii."""
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT channel_id FROM channels WHERE category = %s ORDER BY added_at",
            (category,),
        )
        return [row[0] for row in cur.fetchall()]


def get_all_channels():
    """Zwraca listę unikalnych channel_id ze wszystkich kategorii (dla viral)."""
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT DISTINCT channel_id FROM channels")
        return [row[0] for row in cur.fetchall()]


def get_all_channels_with_flags():
    """Zwraca listę (channel_id, is_commentary) — unikalnych kanałów (dla commentary)."""
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (channel_id) channel_id, is_commentary "
            "FROM channels ORDER BY channel_id, is_commentary DESC"
        )
        return [(row[0], bool(row[1])) for row in cur.fetchall()]


def list_channels(category):
    """Zwraca pełne rekordy (do wyświetlenia w panelu)."""
    with get_conn() as conn, conn.cursor(
        cursor_factory=psycopg2.extras.RealDictCursor
    ) as cur:
        cur.execute(
            "SELECT id, channel_id, title, added_at, is_commentary FROM channels "
            "WHERE category = %s ORDER BY added_at DESC",
            (category,),
        )
        return [dict(r) for r in cur.fetchall()]


def set_channel_commentary(channel_id, value):
    """Ustawia flagę is_commentary dla wszystkich wierszy danego kanału. Zwraca liczbę zmienionych wierszy."""
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE channels SET is_commentary = %s WHERE channel_id = %s",
            (bool(value), channel_id),
        )
        updated = cur.rowcount
        conn.commit()
        return updated


def add_channel(category, channel_id, title=None):
    """Dodaje kanał. Zwraca True jeśli dodano, False jeśli już istniał."""
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO channels (category, channel_id, title) "
            "VALUES (%s, %s, %s) ON CONFLICT (category, channel_id) DO NOTHING",
            (category, channel_id, title),
        )
        added = cur.rowcount > 0
        conn.commit()
        return added


def delete_channel(row_id):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM channels WHERE id = %s", (row_id,))
        conn.commit()
        return cur.rowcount > 0


# ---------- Parser linków YouTube ----------

def resolve_channel_id(link, api_key):
    """
    Z linku/ID wyciąga channel_id (UC...).
    Zwraca (channel_id, title) lub (None, błąd).
    Zużywa 0 jednostek quota dla linków /channel/UC..., 1 dla pozostałych.
    """
    link = (link or "").strip()
    if not link:
        return None, "Pusty link"

    # 1. Samo ID kanału wklejone wprost
    if re.fullmatch(r"UC[\w-]{22}", link):
        return link, None

    # 2. /channel/UC... — ID jest w URL, zero zapytań
    m = re.search(r"/channel/(UC[\w-]{22})", link)
    if m:
        return m.group(1), None

    if not api_key:
        return None, "Brak klucza API do rozpoznania linku"

    # 3. Handle: /@nazwa
    m = re.search(r"/@([\w.\-]+)", link)
    if m:
        handle = m.group(1)
        try:
            url = ("https://www.googleapis.com/youtube/v3/channels"
                   f"?part=snippet&forHandle=@{handle}&key={api_key}")
            res = requests.get(url, timeout=10).json()
            items = res.get("items", [])
            if items:
                return items[0]["id"], items[0]["snippet"]["title"]
            return None, "Nie znaleziono kanału dla tego handle"
        except Exception as e:
            return None, f"Błąd API: {e}"

    # 4. Link do filmu: watch?v=, /shorts/, youtu.be/
    video_id = None
    m = (re.search(r"[?&]v=([\w-]{11})", link)
         or re.search(r"/shorts/([\w-]{11})", link)
         or re.search(r"youtu\.be/([\w-]{11})", link))
    if m:
        video_id = m.group(1)
    if video_id:
        try:
            url = ("https://www.googleapis.com/youtube/v3/videos"
                   f"?part=snippet&id={video_id}&key={api_key}")
            res = requests.get(url, timeout=10).json()
            items = res.get("items", [])
            if items:
                ch_id = items[0]["snippet"]["channelId"]
                ch_title = items[0]["snippet"].get("channelTitle")
                return ch_id, ch_title
            return None, "Nie znaleziono filmu"
        except Exception as e:
            return None, f"Błąd API: {e}"

    return None, "Nie rozpoznano linku (wklej link do kanału lub filmu)"


# ---------- Zapisane shorty ----------

def save_short(data):
    """Zapisuje short. Zwraca (added: bool, id: int)."""
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO saved_shorts
               (video_id, title, channel, thumbnail, url, views, likes, duration, published)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (video_id) DO NOTHING
               RETURNING id""",
            (data["video_id"], data.get("title"), data.get("channel"),
             data.get("thumbnail"), data.get("url"),
             int(data.get("views") or 0), int(data.get("likes") or 0),
             data.get("duration"), data.get("published"))
        )
        row = cur.fetchone()
        conn.commit()
        return (True, row[0]) if row else (False, None)


def delete_short(video_id):
    """Usuwa z zapisanych. Zwraca True jeśli usunięto."""
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM saved_shorts WHERE video_id = %s", (video_id,))
        conn.commit()
        return cur.rowcount > 0


def get_saved_shorts(status=None):
    """Zwraca listę zapisanych shortów, opcjonalnie filtrując po statusie."""
    with get_conn() as conn, conn.cursor(
        cursor_factory=psycopg2.extras.RealDictCursor
    ) as cur:
        if status:
            cur.execute(
                "SELECT * FROM saved_shorts WHERE status = %s ORDER BY saved_at DESC",
                (status,)
            )
        else:
            cur.execute("SELECT * FROM saved_shorts ORDER BY saved_at DESC")
        return [dict(r) for r in cur.fetchall()]


def get_saved_ids():
    """Zwraca zbiór video_id wszystkich zapisanych shortów."""
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT video_id FROM saved_shorts")
        return [row[0] for row in cur.fetchall()]


# ---------- Wektory semantyczne (funkcja "podobne") ----------

def save_video_embeddings(rows, model):
    """Upsertuje listę {video_id, vec} — vec musi być już znormalizowany."""
    if not rows:
        return
    with get_conn() as conn, conn.cursor() as cur:
        psycopg2.extras.execute_values(
            cur,
            """INSERT INTO video_embeddings (video_id, vec, dim, model)
               VALUES %s
               ON CONFLICT (video_id) DO UPDATE SET
                 vec = EXCLUDED.vec, dim = EXCLUDED.dim,
                 model = EXCLUDED.model, created_at = now()""",
            [(r["video_id"], r["vec"], len(r["vec"]), model) for r in rows]
        )
        conn.commit()


def count_video_embeddings():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM video_embeddings")
        return int(cur.fetchone()[0])


def get_videos_needing_embedding(limit=50, min_title_len=12):
    """Filmy z video_metadata, które jeszcze nie mają wektora.

    Bierzemy najpierw najpopularniejsze — przy ograniczonym budżecie lepiej
    osadzić to, co faktycznie oglądane. Pomijamy puste i bardzo krótkie
    tytuły, bo z nich nie da się wyciągnąć sensownego wektora.
    """
    with get_conn() as conn, conn.cursor(
        cursor_factory=psycopg2.extras.RealDictCursor
    ) as cur:
        cur.execute(
            """SELECT m.video_id, m.title
               FROM video_metadata m
               LEFT JOIN video_embeddings e ON e.video_id = m.video_id
               WHERE e.video_id IS NULL
                 AND m.title IS NOT NULL
                 AND length(m.title) >= %s
               ORDER BY m.views DESC
               LIMIT %s""",
            (int(min_title_len), int(limit))
        )
        return [dict(r) for r in cur.fetchall()]


def has_embedding(video_id):
    """True jeśli film ma już policzony wektor."""
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM video_embeddings WHERE video_id = %s", (video_id,))
        return cur.fetchone() is not None


def find_similar_videos(video_id, limit=24, min_sim=0.55, same_channel=None):
    """Najbliższe semantycznie filmy. Cosinus liczy Postgres, nie aplikacja.

    Wektory są znormalizowane, więc sum(x*y) to wprost podobieństwo cosinusowe.
    Liczenie w bazie zamiast w Pythonie trzyma zużycie pamięci na zerze —
    wczytywanie wektorów do procesu wysadziłoby workera jak kiedyś metadane.

    same_channel: None = bez znaczenia, False = wyklucz ten sam kanał
    (do szukania CUDZYCH podobnych treści).
    """
    with get_conn() as conn, conn.cursor(
        cursor_factory=psycopg2.extras.RealDictCursor
    ) as cur:
        extra = ""
        if same_channel is False:
            extra = ("AND COALESCE(m.channel_id,'') <> "
                     "COALESCE((SELECT channel_id FROM video_metadata "
                     "WHERE video_id = %(vid)s), '') ")
        cur.execute(
            f"""WITH q AS (SELECT vec AS qv FROM video_embeddings
                           WHERE video_id = %(vid)s)
                SELECT m.video_id, m.title, m.channel, m.channel_id,
                       m.thumbnail, m.duration, m.published, m.views, m.likes,
                       (SELECT sum(x*y) FROM unnest(e.vec, q.qv) AS u(x,y)) AS sim
                FROM video_embeddings e
                JOIN video_metadata m ON m.video_id = e.video_id
                CROSS JOIN q
                WHERE e.video_id <> %(vid)s {extra}
                ORDER BY sim DESC NULLS LAST
                LIMIT %(lim)s""",
            {"vid": video_id, "lim": int(limit)}
        )
        out = []
        for r in cur.fetchall():
            d = dict(r)
            sim = float(d.pop("sim") or 0)
            if sim < min_sim:
                continue
            d["similarity"] = round(sim, 4)
            out.append(d)
        return out


# ---------- Snapshoty dashboardu ----------

def save_channel_snapshots(rows):
    """Zapisuje pomiary kanałów: lista {channel_id, title, subs, total_views, video_count}."""
    if not rows:
        return
    with get_conn() as conn, conn.cursor() as cur:
        psycopg2.extras.execute_values(
            cur,
            """INSERT INTO channel_snapshots
               (channel_id, title, subs, total_views, video_count) VALUES %s""",
            [(r["channel_id"], r.get("title"), int(r.get("subs") or 0),
              int(r.get("total_views") or 0), int(r.get("video_count") or 0))
             for r in rows]
        )
        conn.commit()


def save_video_snapshots(rows):
    """Zapisuje pomiary filmów: lista {video_id, channel_id, views, likes, comments}."""
    if not rows:
        return
    with get_conn() as conn, conn.cursor() as cur:
        psycopg2.extras.execute_values(
            cur,
            """INSERT INTO video_snapshots
               (video_id, channel_id, views, likes, comments) VALUES %s""",
            [(r["video_id"], r.get("channel_id"), int(r.get("views") or 0),
              int(r.get("likes") or 0), int(r.get("comments") or 0))
             for r in rows]
        )
        conn.commit()


def last_snapshot_age(channel_ids):
    """Wiek najnowszego snapshotu w sekundach, albo None gdy nie ma żadnego."""
    if not channel_ids:
        return None
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT EXTRACT(EPOCH FROM (now() - MAX(taken_at))) "
            "FROM channel_snapshots WHERE channel_id = ANY(%s)",
            (list(channel_ids),)
        )
        row = cur.fetchone()
        return float(row[0]) if row and row[0] is not None else None


def get_channel_snapshot_series(channel_ids, hours=48):
    """Zwraca pomiary kanałów z ostatnich N godzin, rosnąco po czasie."""
    if not channel_ids:
        return []
    with get_conn() as conn, conn.cursor(
        cursor_factory=psycopg2.extras.RealDictCursor
    ) as cur:
        cur.execute(
            """SELECT channel_id, title, subs, total_views, video_count, taken_at
               FROM channel_snapshots
               WHERE channel_id = ANY(%s) AND taken_at >= now() - (%s || ' hours')::interval
               ORDER BY taken_at ASC""",
            (list(channel_ids), str(int(hours)))
        )
        out = []
        for r in cur.fetchall():
            d = dict(r)
            d["taken_at"] = d["taken_at"].isoformat()
            out.append(d)
        return out


def get_snapshot_at(channel_ids, minutes_ago):
    """Dla każdego kanału zwraca pomiar najbliższy momentowi 'minutes_ago' minut temu.

    Szuka najnowszego pomiaru NIE PÓŹNIEJSZEGO niż ten moment — dzięki temu
    przyrost liczony jest względem faktycznej przeszłości, nie interpolacji.
    """
    if not channel_ids:
        return {}
    with get_conn() as conn, conn.cursor(
        cursor_factory=psycopg2.extras.RealDictCursor
    ) as cur:
        cur.execute(
            """SELECT DISTINCT ON (channel_id)
                      channel_id, subs, total_views, video_count, taken_at
               FROM channel_snapshots
               WHERE channel_id = ANY(%s)
                 AND taken_at <= now() - (%s || ' minutes')::interval
               ORDER BY channel_id, taken_at DESC""",
            (list(channel_ids), str(int(minutes_ago)))
        )
        out = {}
        for r in cur.fetchall():
            d = dict(r)
            d["taken_at"] = d["taken_at"].isoformat()
            out[d["channel_id"]] = d
        return out


def get_latest_channel_snapshots(channel_ids):
    """Najnowszy pomiar każdego kanału."""
    if not channel_ids:
        return {}
    with get_conn() as conn, conn.cursor(
        cursor_factory=psycopg2.extras.RealDictCursor
    ) as cur:
        cur.execute(
            """SELECT DISTINCT ON (channel_id)
                      channel_id, title, subs, total_views, video_count, taken_at
               FROM channel_snapshots
               WHERE channel_id = ANY(%s)
               ORDER BY channel_id, taken_at DESC""",
            (list(channel_ids),)
        )
        out = {}
        for r in cur.fetchall():
            d = dict(r)
            d["taken_at"] = d["taken_at"].isoformat()
            out[d["channel_id"]] = d
        return out


def get_video_deltas(channel_ids, minutes_ago):
    """Przyrost wyświetleń per film od pomiaru sprzed 'minutes_ago' minut.

    Zwraca dict video_id -> {views_then, views_now, delta}.
    """
    if not channel_ids:
        return {}
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """WITH now_snap AS (
                 SELECT DISTINCT ON (video_id) video_id, views
                 FROM video_snapshots
                 WHERE channel_id = ANY(%s)
                 ORDER BY video_id, taken_at DESC
               ), then_snap AS (
                 SELECT DISTINCT ON (video_id) video_id, views
                 FROM video_snapshots
                 WHERE channel_id = ANY(%s)
                   AND taken_at <= now() - (%s || ' minutes')::interval
                 ORDER BY video_id, taken_at DESC
               )
               SELECT n.video_id, t.views AS views_then, n.views AS views_now
               FROM now_snap n JOIN then_snap t ON t.video_id = n.video_id""",
            (list(channel_ids), list(channel_ids), str(int(minutes_ago)))
        )
        return {
            row[0]: {
                "views_then": int(row[1]),
                "views_now": int(row[2]),
                "delta": int(row[2]) - int(row[1]),
            }
            for row in cur.fetchall()
        }


def get_hourly_view_series(channel_ids, hours=48):
    """Suma wyświetleń wszystkich kanałów zagregowana do pełnych godzin.

    Zwraca listę {hour, total_views} rosnąco — podstawa do słupków przyrostu.
    """
    if not channel_ids:
        return []
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """WITH per_hour AS (
                 SELECT DISTINCT ON (channel_id, date_trunc('hour', taken_at))
                        channel_id,
                        date_trunc('hour', taken_at) AS hour,
                        total_views
                 FROM channel_snapshots
                 WHERE channel_id = ANY(%s)
                   AND taken_at >= now() - (%s || ' hours')::interval
                 ORDER BY channel_id, date_trunc('hour', taken_at), taken_at DESC
               )
               SELECT hour, SUM(total_views) AS total
               FROM per_hour
               GROUP BY hour
               HAVING COUNT(DISTINCT channel_id) = %s
               ORDER BY hour ASC""",
            (list(channel_ids), str(int(hours)), len(channel_ids))
        )
        return [{"hour": row[0].isoformat(), "total_views": int(row[1])}
                for row in cur.fetchall()]


def prune_snapshots(keep_days=30):
    """Usuwa stare pomiary, żeby tabele nie rosły bez końca."""
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "DELETE FROM channel_snapshots WHERE taken_at < now() - (%s || ' days')::interval",
            (str(int(keep_days)),)
        )
        a = cur.rowcount
        cur.execute(
            "DELETE FROM video_snapshots WHERE taken_at < now() - (%s || ' days')::interval",
            (str(int(keep_days)),)
        )
        b = cur.rowcount
        conn.commit()
        return a + b


# ---------- Kraje kanałów ----------

def get_channel_countries(channel_ids):
    """Zwraca dict channel_id -> country (może być None gdy kanał nie podaje kraju)."""
    if not channel_ids:
        return {}
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT channel_id, country FROM channel_countries WHERE channel_id = ANY(%s)",
            (list(channel_ids),)
        )
        return {row[0]: row[1] for row in cur.fetchall()}


def save_channel_countries(mapping):
    """Upsertuje dict channel_id -> country (None też zapisujemy, żeby nie pytać ponownie)."""
    if not mapping:
        return
    with get_conn() as conn, conn.cursor() as cur:
        psycopg2.extras.execute_values(
            cur,
            """INSERT INTO channel_countries (channel_id, country)
               VALUES %s
               ON CONFLICT (channel_id) DO UPDATE SET
                 country = EXCLUDED.country, fetched_at = now()""",
            list(mapping.items())
        )
        conn.commit()


# ---------- Metadane shortów (dla analizy hashtagów) ----------

def upsert_video_metadata(videos, source):
    """Upsertuje metadane shortów. Wywołaj po każdym fetchu — zero dodatkowej quota."""
    if not videos:
        return
    import json as _json
    with get_conn() as conn, conn.cursor() as cur:
        psycopg2.extras.execute_values(
            cur,
            """INSERT INTO video_metadata
               (video_id, title, description, channel, channel_id, thumbnail,
                tags, views, likes, duration, published, source)
               VALUES %s
               ON CONFLICT (video_id) DO UPDATE SET
                 title      = EXCLUDED.title,
                 views      = EXCLUDED.views,
                 likes      = EXCLUDED.likes,
                 tags       = EXCLUDED.tags,
                 thumbnail  = EXCLUDED.thumbnail,
                 source     = EXCLUDED.source,
                 updated_at = now()""",
            [(v.get("id"), v.get("title"), (v.get("description") or "")[:1000],
              v.get("channel"), v.get("channel_id"), v.get("thumbnail"),
              _json.dumps(v.get("tags") or []),
              int(v.get("views") or 0), int(v.get("likes") or 0),
              v.get("duration"), v.get("published"), source)
             for v in videos]
        )
        conn.commit()


def get_video_metadata_by_ids(video_ids):
    """Metadane tylko wskazanych filmów — zamiast ciągnięcia całej tabeli."""
    if not video_ids:
        return {}
    with get_conn() as conn, conn.cursor(
        cursor_factory=psycopg2.extras.RealDictCursor
    ) as cur:
        cur.execute(
            "SELECT * FROM video_metadata WHERE video_id = ANY(%s)",
            (list(video_ids),)
        )
        return {r["video_id"]: dict(r) for r in cur.fetchall()}


_VM_COLS = ("video_id, title, description, channel, channel_id, thumbnail, "
            "tags, views, likes, duration, published, source")


def iter_video_metadata(batch_size=500):
    """Strumieniuje wiersze video_metadata kursorem serwerowym.

    Wczytanie całej tabeli do pamięci kosztowało ~255 MB przy 50 tys. wierszy
    (opisy po ~1 kB każdy) i wywalało workera na Renderze. Kursor serwerowy
    trzyma w pamięci tylko jedną paczkę, więc zużycie nie rośnie z rozmiarem
    tabeli. Używaj tego wszędzie, gdzie wystarczy przejść po wierszach raz.
    """
    conn = get_conn()
    try:
        with conn.cursor(name="vm_stream",
                         cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.itersize = batch_size
            cur.execute(f"SELECT {_VM_COLS} FROM video_metadata")
            for row in cur:
                yield dict(row)
    finally:
        conn.close()


def count_video_metadata():
    """Liczba wierszy — bez ściągania ich do pamięci."""
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM video_metadata")
        return int(cur.fetchone()[0])


def patch_short(video_id, status=None, note=None):
    """Zmienia status i/lub notatkę. Zwraca True jeśli rekord istnieje."""
    if status is None and note is None:
        return False
    with get_conn() as conn, conn.cursor() as cur:
        if status is not None and note is not None:
            cur.execute(
                "UPDATE saved_shorts SET status=%s, note=%s WHERE video_id=%s",
                (status, note, video_id)
            )
        elif status is not None:
            cur.execute(
                "UPDATE saved_shorts SET status=%s WHERE video_id=%s",
                (status, video_id)
            )
        else:
            cur.execute(
                "UPDATE saved_shorts SET note=%s WHERE video_id=%s",
                (note, video_id)
            )
        conn.commit()
        return cur.rowcount > 0
