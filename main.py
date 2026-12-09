print("✅ Ładuję mój właściwy main.py")
from flask import Flask, jsonify, send_from_directory, request, Response
import os, json, requests, time, statistics, re, threading
from dotenv import load_dotenv
import isodate
import db
from commentary_patterns import score_commentary, LANG_FLAGS
from discovery_keywords import DISCOVERY_KEYWORDS, KEYWORD_CATEGORIES, KEYWORD_LANG_NAMES

load_dotenv()

API_KEYS = [k for k in (
    os.getenv("YOUTUBE_API_KEY_1"),
    os.getenv("YOUTUBE_API_KEY_2"),
    os.getenv("YOUTUBE_API_KEY_3"),
    os.getenv("YOUTUBE_API_KEY_4"),
    os.getenv("YOUTUBE_API_KEY_5"),
    os.getenv("YOUTUBE_API_KEY_6"),
    os.getenv("YOUTUBE_API_KEY_7"),
    os.getenv("YOUTUBE_API_KEY_8"),
    os.getenv("YOUTUBE_API_KEY_9"),
) if k]

SHORT_MAX_SECONDS = 180
UPLOADS_PER_CHANNEL = 5
CACHE_TTL = 900
MAX_LINK_LEN = 300

# Parametry algorytmu Hity
HITS_UPLOADS = 20
HITS_DAYS = 7
HITS_MIN_VIEWS = 50000
HITS_MULTIPLIER = 3.0
HITS_CACHE_TTL = 21600

# Cache kategorii YT (24h)
CATEGORIES_CACHE_TTL = 86400

# Parametry endpointu Commentary
# Kraje do przeszukania trendów (1 jednostka API per kraj, ×5 z kategoriami)
COMMENTARY_COUNTRIES = ["US", "GB", "RU", "BR", "ES", "MX", "DE", "FR", "IT", "PL",
                        "IN", "PT", "AR", "CO", "TR", "ID", "JP", "KR", "CA", "AU", "DK", "VN"]
# Kategorie YT z których pobieramy dodatkowe trendy (1 jednostka per kraj×kategoria)
# 24=Entertainment, 22=People&Blogs, 28=Science&Tech, 26=Howto&Style
COMMENTARY_EXTRA_CATEGORIES = ["24", "22", "28", "26"]
# Minimalny wynik żeby short trafił do wyników (łatwy do podkręcenia)
COMMENTARY_MIN_SCORE = 10
# Bonus dla shortów z kanałów w mojej bazie (nawet nieoznaczonych 🎙️).
# Równy progowi => każdy short z moich kanałów przechodzi filtr.
# Ustaw 0 żeby wrócić do starego zachowania (tylko scoring po treści).
COMMENTARY_MY_CHANNEL_BONUS = 10
# Ile ostatnich uploadów pobieramy z każdego kanału.
# playlistItems kosztuje 1 jednostkę niezależnie od maxResults (1-50),
# więc podniesienie z 20 na 50 kosztuje tylko dodatkowe paczki videos.list.
COMMENTARY_UPLOADS = 50
# TTL cache commentary — droższe przez wiele krajów, więc dłuższe (2h)
COMMENTARY_CACHE_TTL = 7200

# Parametry endpointu AI (Gemini)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
# Alias zawsze wskazujący aktualny model Lite (tani, lekki) — potwierdzony przez ListModels
GEMINI_MODEL = "gemini-flash-lite-latest"
# Minimalny confidence Gemini żeby short trafił do wyników (0-100)
AI_MIN_CONFIDENCE = 60
# TTL cache wyników AI (2h)
AI_CACHE_TTL = 7200
# Max kandydatów do oceny per request — reszta zostanie w DB cache przy kolejnym odświeżeniu
AI_MAX_NEW_PER_REQUEST = 150
# Ile procent budżetu Gemini rezerwujemy na filmy SPOZA mojej bazy (trendy).
# Kanały z bazy i tak widać w /commentary, a pula kanałów (50 uploadów × N kanałów)
# potrafi przytłoczyć trendy — bez tego podziału Gemini ocenia prawie same moje kanały.
AI_TREND_SHARE = 0.7
# Minimalny darmowy score (commentary_patterns) żeby w ogóle pytać Gemini.
# Score 0 = film 121-180 s bez trafienia w żadne słowo-klucz w 13 językach.
# Podnieś żeby oszczędzać tokeny, obniż do 0 żeby Gemini widział wszystko.
AI_PRESCORE_MIN = 3
# Ile znaków opisu wysyłamy do Gemini. Opisy shortów to głównie hashtagi i linki,
# więc obcięcie z 300 do 120 tnie tokeny wejściowe o ~45% prawie bez utraty sygnału.
AI_DESC_CHARS = 120
# Ile filmów z /commentary przepuszczamy przez Gemini na jedno kliknięcie
# "Dodaj z Commentary". Zero quota YouTube — pula jest już pobrana.
# 50 filmów = 2 paczki po 25, czyli ~15 s przy wolnym Gemini. Przy 100 (4 paczki)
# request potrafił przekroczyć limit czasu workera i kończył się błędem.
AI_FROM_COMMENTARY_LIMIT = 50
# Twardy sufit — nawet gdy frontend poprosi o więcej
AI_FROM_COMMENTARY_MAX = 100

# ---------- Parametry funkcji "podobne" (embeddingi tytułów) ----------
# Shorty prawie nie mają tagów, a hashtagi ograniczają się do #shorts — więc
# podobieństwo liczymy semantycznie z tytułu. Model wykrywamy automatycznie
# przez ListModels (szukamy takiego, który wspiera embedContent), bo nazwy
# modeli Google zmienia; EMBED_MODEL_HINTS to tylko kolejność preferencji.
# Kolejność preferencji. gemini-embedding-2 jest droższy ($0.20 vs $0.15 za 1 mln
# tokenów), ale przy osadzaniu samych tytułów różnica na całej bazie 50 tys.
# filmów to ~4 centy, a nowszy model lepiej radzi sobie z 13 językami naraz.
EMBED_MODEL_HINTS = ["gemini-embedding-2", "gemini-embedding-001",
                     "text-embedding-005", "text-embedding-004", "embedding-001"]
# 128 wymiarów wystarcza dla krótkich tytułów, a o połowę skraca czas
# zapytania o podobne (zmierzone: 256 wymiarów = ~580 ms przy 20 tys. filmów)
EMBED_DIM = 128
# Ile tekstów w jednym wywołaniu batchEmbedContents
EMBED_BATCH = 50
# Domyślny rozmiar jednej porcji uzupełniania — swiadomie maly, zeby najpierw
# zmierzyc faktyczne zuzycie tokenow na probce
EMBED_BACKFILL_DEFAULT = 40
EMBED_BACKFILL_MAX = 200
# Próg podobieństwa: niżej pojawiają się przypadkowe dopasowania
EMBED_MIN_SIM = 0.55
EMBED_TIMEOUT = 30

# Lekkie anty-wzorce dla preselekcji przed Gemini (tylko oczywiste przypadki)
_AI_HARD_REJECT = [
    "official trailer", "official clip", "clip from", "official video",
    "trailer oficial", "clipe oficial", "trailer dublado", "dublado", "legendado",
    "oficjalny zwiastun", "oficjalny trailer",
    "официальный трейлер", "официальный клип",
    "subtitulado", "doblado", "dubbed", "subbed",
]

_GEMINI_SYSTEM_PROMPT = (
    "Oceniasz YouTube Shorts pod kątem czy to COMMENTARY / reakcja / ciekawostka / "
    "edutainment z narracją lektora (NIE czysty klip z filmu/serialu, trailer, teledysk, "
    "surowy materiał bez komentarza). Rozumiesz wszystkie języki. "
    "Zwróć czysty JSON (bez markdown), tablicę obiektów: "
    "{video_id, is_commentary (bool), confidence (0-100), reason (krótko po polsku)}. "
    "Nic poza JSON."
)

_cache = {}
# Cztery endpointy budują klucze cache dynamicznie (hashtagi po kombinacji
# filtrów, trendy po kraju i kategorii, odkrywaj po frazie), a nic nigdy nie
# usuwało przedawnionych wpisów — więc słownik rósł bez końca.
CACHE_HARD_TTL = 21600   # najdłuższy TTL w aplikacji (6 h) — starsze wyrzucamy
CACHE_MAX_ENTRIES = 40   # po przekroczeniu usuwamy najstarsze wpisy


def _cache_housekeeping():
    """Usuwa przedawnione wpisy i ogranicza rozmiar cache'u."""
    now = time.time()
    for k in [k for k, v in _cache.items() if now - v[0] > CACHE_HARD_TTL]:
        _cache.pop(k, None)
    if len(_cache) > CACHE_MAX_ENTRIES:
        oldest = sorted(_cache.items(), key=lambda kv: kv[1][0])
        for k, _ in oldest[:len(_cache) - CACHE_MAX_ENTRIES]:
            _cache.pop(k, None)


# Prawidłowe kategorie (zamiast plików JSON)
CATEGORIES = ["main", "nauka", "zwierzeta", "fun",
              "k1", "k2", "k3", "k4", "k5", "k6"]

app = Flask(__name__)


@app.before_request
def _before_request_cache_gc():
    """Sprzątanie cache'u przed każdym requestem — skan ≤40 wpisów, więc tanie."""
    _cache_housekeeping()

# Inicjalizacja bazy przy starcie (nie wywala apki gdy brak DATABASE_URL lokalnie)
try:
    db.init_db()
    print("✅ Baza danych gotowa")
    # Automatyczna migracja z JSON-ów — wykona się TYLKO gdy baza jest pusta.
    # Po pierwszym razie sama się pomija (baza ma już kanały).
    try:
        if db.is_empty():
            import migrate_json_to_db
            migrate_json_to_db.main()
            print("✅ Automatyczna migracja JSON -> baza zakończona")
        else:
            print("ℹ️ Baza ma już kanały — migracja pominięta")
    except Exception as e:
        print(f"⚠️ Migracja pominięta z powodu błędu: {e}")
except Exception as e:
    print(f"⚠️ Nie udało się zainicjalizować bazy: {e}")


@app.route('/')
@app.route('/shorty')
@app.route('/nauka')
@app.route('/zwierzeta')
@app.route('/fun')
@app.route('/k1')
@app.route('/k2')
@app.route('/k3')
@app.route('/k4')
@app.route('/k5')
@app.route('/k6')
@app.route('/viral')
@app.route('/hity')
@app.route('/trendy')
@app.route('/commentary')
@app.route('/ai')
@app.route('/saved')
@app.route('/hashtagi')
@app.route('/odkrywaj')
@app.route('/manage')
def index():
    return send_from_directory('frontend', 'index.html')


@app.route('/style.css')
def style():
    return send_from_directory('frontend', 'style.css')


@app.route('/favicon.ico')
def favicon():
    return Response(status=204)


def _chunk(lst, n):
    for i in range(0, len(lst), n):
        yield lst[i:i + n]


def _norm_category(category):
    category = (category or "").lower()
    if not category:
        return "main"
    return category


def fetch_videos_for_channels(channel_ids):
    if not API_KEYS:
        return [], 0

    quota_used = 0
    key_idx = [0]

    video_ids = []
    for channel_id in channel_ids:
        uploads_playlist_id = "UU" + channel_id[2:]
        attempts = 0
        while attempts < len(API_KEYS):
            try:
                url = ("https://www.googleapis.com/youtube/v3/playlistItems"
                       f"?part=contentDetails&playlistId={uploads_playlist_id}"
                       f"&maxResults={UPLOADS_PER_CHANNEL}"
                       f"&key={API_KEYS[key_idx[0] % len(API_KEYS)]}")
                res = requests.get(url, timeout=10).json()
                quota_used += 1
                if 'error' in res:
                    print(f"Błąd API (playlistItems): {res['error'].get('message')}")
                    key_idx[0] += 1
                    attempts += 1
                    continue
                for item in res.get("items", []):
                    vid = item["contentDetails"].get("videoId")
                    if vid:
                        video_ids.append(vid)
                break
            except Exception as e:
                print(f"Błąd playlistItems dla {channel_id}: {e}")
                key_idx[0] += 1
                attempts += 1
                time.sleep(0.3)

    videos, q = _fetch_video_details_batch(video_ids, key_idx)
    quota_used += q
    return videos, quota_used


def _parse_video_details(items):
    """Parsuje listę items z YouTube videos API do słowników shortów."""
    videos = []
    for details in items:
        duration_iso = details["contentDetails"].get("duration", "PT0S")
        try:
            total_seconds = int(isodate.parse_duration(duration_iso).total_seconds())
        except Exception:
            total_seconds = 0
        if total_seconds == 0 or total_seconds > SHORT_MAX_SECONDS:
            continue
        mm, ss = total_seconds // 60, total_seconds % 60
        snip = details["snippet"]
        stats = details["statistics"]
        videos.append({
            "id": details["id"],
            "title": snip["title"],
            "channel": snip.get("channelTitle", "Nieznany kanał"),
            "channel_id": snip.get("channelId", ""),
            "published": snip.get("publishedAt", ""),
            "url": f"https://www.youtube.com/shorts/{details['id']}",
            "thumbnail": snip["thumbnails"]["medium"]["url"],
            "views": int(stats.get("viewCount", 0)),
            "likes": int(stats.get("likeCount", 0)),
            "comment_count": int(stats.get("commentCount", 0)),
            "duration": f"{mm}:{str(ss).zfill(2)}",
            "duration_seconds": total_seconds,
            "tags": snip.get("tags", []),
            "description": snip.get("description", "")[:500],
            "audio_lang": snip.get("defaultAudioLanguage") or snip.get("defaultLanguage") or "",
            "category_id": snip.get("categoryId", ""),
        })
    return videos


# Ustawiane na True, gdy projekt nie ma jeszcze metody videos:batchGetStats
_batch_stats_unavailable = False


def _batch_get_stats(video_ids, key_index_ref):
    """Pobiera SAME statystyki filmów metodą videos:batchGetStats.

    Ta metoda ma własny worek quota (1 jednostka na wywołanie, 10 000 wywołań
    na dobę i 600 na minutę), niezależny od głównego limitu — więc odświeżanie
    statystyk nie zjada quoty potrzebnej na szukanie nowych filmów.

    Zwraca (dict video_id -> {views, likes, comments, duration, published},
    zużyta quota, czy_uzyto_nowej_metody).

    UWAGA: batchGetStats zwraca wyłącznie statystyki — w snippet jest tylko
    publishTime, bez tytułu, kanału, miniatury i tagów. Do odkrywania filmów
    nadal trzeba videos.list (patrz _fetch_video_details_batch).
    """
    global _batch_stats_unavailable
    out = {}
    quota = 0
    if not video_ids or not API_KEYS:
        return out, quota, False

    # Bez deduplikacji te same ID z dwóch kanałów poszłyby w osobnych paczkach
    uniq = list(dict.fromkeys(video_ids))

    # Raz stwierdzony brak metody pamiętamy — inaczej każdy pomiar marnowałby
    # jedną jednostkę na próbę, która i tak skończy się błędem 404
    if _batch_stats_unavailable:
        rows, q = _fetch_stats_legacy(uniq, key_index_ref)
        return rows, q, False

    used_new = True
    for batch in _chunk(uniq, 50):
        for attempt in range(len(API_KEYS)):
            key = API_KEYS[key_index_ref[0] % len(API_KEYS)]
            try:
                url = ("https://youtube.googleapis.com/youtube/v3/videos:batchGetStats"
                       f"?part=statistics,contentDetails,snippet"
                       f"&id={','.join(batch)}&key={key}")
                res = requests.get(url, timeout=10)
                payload = res.json()
                quota += 1
                if res.status_code in (400, 403, 404) or "error" in payload:
                    msg = (payload.get("error", {}) or {}).get("message", res.status_code)
                    # Metoda jest nowa — gdy projekt jej nie ma, wracamy do videos.list
                    if res.status_code in (400, 404):
                        _batch_stats_unavailable = True
                        print(f"ℹ️ batchGetStats niedostępne ({msg}) — "
                              "przechodzę na videos.list do końca życia procesu")
                        rows, q = _fetch_stats_legacy(uniq, key_index_ref)
                        return rows, quota + q, False
                    key_index_ref[0] += 1
                    continue
                for item in payload.get("items", []):
                    st = item.get("statistics", {}) or {}
                    out[item["id"]] = {
                        "views": int(st.get("viewCount", 0) or 0),
                        "likes": int(st.get("likeCount", 0) or 0),
                        "comments": int(st.get("commentCount", 0) or 0),
                        "duration": (item.get("contentDetails", {}) or {}).get("duration", ""),
                        "published": (item.get("snippet", {}) or {}).get("publishTime", ""),
                    }
                break
            except Exception as e:
                print(f"⚠️ batchGetStats batch: {e}")
                key_index_ref[0] += 1
    return out, quota, used_new


def _fetch_stats_legacy(video_ids, key_index_ref):
    """Awaryjna ścieżka: te same statystyki przez videos.list (główna quota)."""
    out = {}
    quota = 0
    for batch in _chunk(list(video_ids), 50):
        for _ in range(len(API_KEYS)):
            try:
                url = ("https://www.googleapis.com/youtube/v3/videos"
                       f"?part=statistics,contentDetails&id={','.join(batch)}"
                       f"&key={API_KEYS[key_index_ref[0] % len(API_KEYS)]}")
                res = requests.get(url, timeout=10).json()
                quota += 1
                if "error" in res:
                    key_index_ref[0] += 1
                    continue
                for item in res.get("items", []):
                    st = item.get("statistics", {}) or {}
                    out[item["id"]] = {
                        "views": int(st.get("viewCount", 0) or 0),
                        "likes": int(st.get("likeCount", 0) or 0),
                        "comments": int(st.get("commentCount", 0) or 0),
                        "duration": (item.get("contentDetails", {}) or {}).get("duration", ""),
                        "published": "",
                    }
                break
            except Exception as e:
                print(f"⚠️ videos.list stats batch: {e}")
                key_index_ref[0] += 1
    return out, quota


def _fetch_video_details_batch(video_ids, key_index_ref):
    """Pobiera szczegóły filmów w batchach po 50. Modyfikuje key_index_ref[0]."""
    videos = []
    quota = 0
    for batch in _chunk(video_ids, 50):
        ids = ",".join(batch)
        attempts = 0
        while attempts < len(API_KEYS):
            try:
                url = ("https://www.googleapis.com/youtube/v3/videos"
                       f"?part=statistics,snippet,contentDetails&id={ids}"
                       f"&key={API_KEYS[key_index_ref[0] % len(API_KEYS)]}")
                res = requests.get(url, timeout=10).json()
                quota += 1
                if 'error' in res:
                    key_index_ref[0] += 1
                    attempts += 1
                    continue
                videos.extend(_parse_video_details(res.get("items", [])))
                break
            except Exception as e:
                print(f"Błąd videos batch: {e}")
                key_index_ref[0] += 1
                attempts += 1
                time.sleep(0.3)
    return videos, quota


def _country_flag(code):
    """Kod ISO (np. 'PL') -> emoji flagi. Pusty/None -> ''."""
    code = (code or "").upper()
    if len(code) != 2 or not code.isalpha():
        return ""
    return chr(0x1F1E6 + ord(code[0]) - 65) + chr(0x1F1E6 + ord(code[1]) - 65)


# Fallback: wykryty język -> najbardziej prawdopodobny kraj (gdy kanał nie podaje kraju)
_LANG_TO_COUNTRY = {
    "en": "US", "pl": "PL", "ru": "RU", "es": "ES", "pt": "BR", "de": "DE",
    "fr": "FR", "it": "IT", "uk": "UA", "tr": "TR", "id": "ID", "hi": "IN",
    "ar": "SA",
}


def _enrich_with_country(videos):
    """Dodaje 'country' i 'country_flag' do filmów na podstawie kraju kanału.

    Kraj kanału trzymamy na stałe w DB (channel_countries) — brakujące pobieramy
    jednorazowo przez channels.list (1 jednostka quota per 50 kanałów).
    Zwraca zużytą quota.
    """
    channel_ids = list({v.get("channel_id") for v in videos if v.get("channel_id")})
    if not channel_ids:
        return 0

    try:
        known = db.get_channel_countries(channel_ids)
    except Exception as e:
        print(f"⚠️ channel_countries read: {e}")
        known = {}

    missing = [ch for ch in channel_ids if ch not in known]
    quota = 0
    if missing and API_KEYS:
        fetched = {}
        key_idx = [0]
        for batch in _chunk(missing, 50):
            ids = ",".join(batch)
            attempts = 0
            while attempts < len(API_KEYS):
                try:
                    url = ("https://www.googleapis.com/youtube/v3/channels"
                           f"?part=snippet&id={ids}&maxResults=50"
                           f"&key={API_KEYS[key_idx[0] % len(API_KEYS)]}")
                    res = requests.get(url, timeout=10).json()
                    quota += 1
                    if 'error' in res:
                        key_idx[0] += 1
                        attempts += 1
                        continue
                    for item in res.get("items", []):
                        fetched[item["id"]] = item["snippet"].get("country")
                    break
                except Exception as e:
                    print(f"Błąd channels country batch: {e}")
                    key_idx[0] += 1
                    attempts += 1
                    time.sleep(0.3)
        # Kanały bez odpowiedzi też zapisz jako None, żeby nie pytać w kółko
        for ch in batchless_missing(missing, fetched):
            fetched.setdefault(ch, None)
        try:
            db.save_channel_countries(fetched)
        except Exception as e:
            print(f"⚠️ channel_countries write: {e}")
        known.update(fetched)

    for v in videos:
        country = known.get(v.get("channel_id"))
        v["country_guessed"] = False
        if not country:
            # Fallback: szacuj kraj po języku tytułu/opisu
            _, lang = score_commentary(v.get("title", ""), v.get("description", ""),
                                       v.get("duration_seconds", 0), False)
            country = _LANG_TO_COUNTRY.get(lang)
            if country:
                v["country_guessed"] = True
        v["country"] = country or ""
        v["country_flag"] = _country_flag(country)
    return quota


def batchless_missing(missing, fetched):
    """Kanały o które pytaliśmy, ale API nic nie zwróciło (np. usunięte)."""
    return [ch for ch in missing if ch not in fetched]


@app.route('/api/hits')
def get_hits():
    now = time.time()
    cached = _cache.get("hity")
    if cached and now - cached[0] < HITS_CACHE_TTL:
        payload = dict(cached[1])
        payload["cached"] = True
        return jsonify(payload)

    if not API_KEYS:
        return jsonify({"videos": [], "quota_used": 0, "cached": False})

    try:
        channels = db.get_all_channels()
    except Exception as e:
        return jsonify({"videos": [], "quota_used": 0, "cached": False, "error": str(e)})

    key_idx = [0]
    quota_used = 0
    cutoff_ts = now - HITS_DAYS * 86400

    # Zbierz video_id per kanał
    channel_video_ids = {}
    for channel_id in channels:
        uploads_playlist_id = "UU" + channel_id[2:]
        attempts = 0
        while attempts < len(API_KEYS):
            try:
                url = ("https://www.googleapis.com/youtube/v3/playlistItems"
                       f"?part=contentDetails&playlistId={uploads_playlist_id}"
                       f"&maxResults={HITS_UPLOADS}"
                       f"&key={API_KEYS[key_idx[0] % len(API_KEYS)]}")
                res = requests.get(url, timeout=10).json()
                quota_used += 1
                if 'error' in res:
                    key_idx[0] += 1
                    attempts += 1
                    continue
                ids = [i["contentDetails"]["videoId"]
                       for i in res.get("items", [])
                       if i["contentDetails"].get("videoId")]
                channel_video_ids[channel_id] = ids
                break
            except Exception as e:
                print(f"Błąd playlistItems hits {channel_id}: {e}")
                key_idx[0] += 1
                attempts += 1
                time.sleep(0.3)

    all_ids = [vid for ids in channel_video_ids.values() for vid in ids]
    all_videos, q = _fetch_video_details_batch(all_ids, key_idx)
    quota_used += q

    # Zbuduj mapę video -> kanał i zbierz views per kanał
    channel_views = {ch: [] for ch in channels}
    for v in all_videos:
        ch = v.get("channel_id", "")
        if ch in channel_views:
            channel_views[ch].append(v["views"])

    hits = []
    for v in all_videos:
        pub_ts = 0
        try:
            from datetime import datetime, timezone
            pub_ts = datetime.fromisoformat(
                v["published"].replace("Z", "+00:00")
            ).timestamp()
        except Exception:
            pass

        if pub_ts < cutoff_ts:
            continue
        if v["views"] < HITS_MIN_VIEWS:
            continue

        ch = v.get("channel_id", "")
        views_list = channel_views.get(ch, [])
        if len(views_list) < 2:
            continue
        median_views = statistics.median(views_list)
        if median_views == 0:
            continue
        if v["views"] >= median_views * HITS_MULTIPLIER:
            v["multiplier"] = round(v["views"] / median_views, 1)
            hits.append(v)

    hits.sort(key=lambda v: v["views"], reverse=True)
    quota_used += _enrich_with_country(hits)
    payload = {"videos": hits, "quota_used": quota_used, "cached": False}
    _cache["hity"] = (now, payload)
    try:
        db.upsert_video_metadata(all_videos, "hity")
    except Exception as e:
        print(f"⚠️ upsert_video_metadata (hity): {e}")
    print(f"🔥 Hity: {len(hits)} wyników, ~{quota_used} quota")
    return jsonify(payload)


@app.route('/api/categories')
def get_categories():
    region = (request.args.get("region") or "PL").upper()
    cache_key = f"categories_{region}"
    now = time.time()
    cached = _cache.get(cache_key)
    if cached and now - cached[0] < CATEGORIES_CACHE_TTL:
        return jsonify(cached[1])

    if not API_KEYS:
        return jsonify({"categories": []})

    try:
        url = ("https://www.googleapis.com/youtube/v3/videoCategories"
               f"?part=snippet&regionCode={region}&hl=pl"
               f"&key={API_KEYS[0]}")
        res = requests.get(url, timeout=10).json()
        cats = [
            {"id": c["id"], "title": c["snippet"]["title"]}
            for c in res.get("items", [])
            if c["snippet"].get("assignable", False)
        ]
        payload = {"categories": cats}
        _cache[cache_key] = (now, payload)
        return jsonify(payload)
    except Exception as e:
        return jsonify({"categories": [], "error": str(e)})


@app.route('/api/trending')
def get_trending():
    region = (request.args.get("region") or "PL").upper()
    category_id = request.args.get("category_id") or ""
    cache_key = f"trending_{region}_{category_id}"
    now = time.time()
    cached = _cache.get(cache_key)
    if cached and now - cached[0] < HITS_CACHE_TTL:
        payload = dict(cached[1])
        payload["cached"] = True
        return jsonify(payload)

    if not API_KEYS:
        return jsonify({"videos": [], "quota_used": 0, "cached": False})

    key_idx = [0]
    quota_used = 0
    videos = []

    # mostPopular zwraca do 50 wyników, bierzemy 2 strony (100 filmów) żeby mieć szansę na shorty
    page_token = ""
    for _ in range(2):
        attempts = 0
        while attempts < len(API_KEYS):
            try:
                url = ("https://www.googleapis.com/youtube/v3/videos"
                       f"?part=statistics,snippet,contentDetails"
                       f"&chart=mostPopular&regionCode={region}"
                       f"&maxResults=50"
                       + (f"&videoCategoryId={category_id}" if category_id else "")
                       + (f"&pageToken={page_token}" if page_token else "")
                       + f"&key={API_KEYS[key_idx[0] % len(API_KEYS)]}")
                res = requests.get(url, timeout=10).json()
                quota_used += 1
                if 'error' in res:
                    key_idx[0] += 1
                    attempts += 1
                    continue
                videos.extend(_parse_video_details(res.get("items", [])))
                page_token = res.get("nextPageToken", "")
                break
            except Exception as e:
                print(f"Błąd trending: {e}")
                key_idx[0] += 1
                attempts += 1
                time.sleep(0.3)
        if not page_token:
            break

    videos.sort(key=lambda v: v["views"], reverse=True)
    quota_used += _enrich_with_country(videos)
    payload = {"videos": videos, "quota_used": quota_used, "cached": False, "region": region}
    _cache[cache_key] = (now, payload)
    print(f"🌍 Trendy {region}: {len(videos)} shortów, ~{quota_used} quota")
    return jsonify(payload)


@app.route('/api/commentary')
def get_commentary():
    now = time.time()
    cached = _cache.get("commentary")
    if cached and now - cached[0] < COMMENTARY_CACHE_TTL:
        payload = dict(cached[1])
        payload["cached"] = True
        return jsonify(payload)

    if not API_KEYS:
        return jsonify({"videos": [], "quota_used": 0, "cached": False})

    try:
        channels_with_flags = db.get_all_channels_with_flags()
    except Exception as e:
        return jsonify({"videos": [], "quota_used": 0, "cached": False, "error": str(e)})

    key_idx = [0]
    quota_used = 0
    seen_ids = set()
    pool = []

    def add_to_pool(videos_list):
        for v in videos_list:
            vid = v.get("id", v.get("url", ""))
            if vid and vid not in seen_ids:
                seen_ids.add(vid)
                pool.append(v)

    # Źródło 1: moje kanały (ostatnie 20 uploadów jak w hitach)
    commentary_channel_ids = {ch for ch, flag in channels_with_flags if flag}
    all_channel_ids = [ch for ch, _ in channels_with_flags]
    my_channel_ids = set(all_channel_ids)

    channel_video_ids = {}
    for channel_id in all_channel_ids:
        uploads_playlist_id = "UU" + channel_id[2:]
        attempts = 0
        while attempts < len(API_KEYS):
            try:
                url = ("https://www.googleapis.com/youtube/v3/playlistItems"
                       f"?part=contentDetails&playlistId={uploads_playlist_id}"
                       f"&maxResults={COMMENTARY_UPLOADS}"
                       f"&key={API_KEYS[key_idx[0] % len(API_KEYS)]}")
                res = requests.get(url, timeout=10).json()
                quota_used += 1
                if 'error' in res:
                    key_idx[0] += 1
                    attempts += 1
                    continue
                ids = [i["contentDetails"]["videoId"]
                       for i in res.get("items", [])
                       if i["contentDetails"].get("videoId")]
                channel_video_ids[channel_id] = ids
                break
            except Exception as e:
                print(f"Błąd playlistItems commentary {channel_id}: {e}")
                key_idx[0] += 1
                attempts += 1
                time.sleep(0.3)

    all_ids = [vid for ids in channel_video_ids.values() for vid in ids]
    channel_videos, q = _fetch_video_details_batch(all_ids, key_idx)
    quota_used += q
    add_to_pool(channel_videos)

    # Źródła 2+3: trendy per kraj + trendy per kraj × kategoria
    def fetch_trending_page(region, category_id=""):
        nonlocal quota_used
        attempts = 0
        while attempts < len(API_KEYS):
            try:
                url = ("https://www.googleapis.com/youtube/v3/videos"
                       f"?part=statistics,snippet,contentDetails"
                       f"&chart=mostPopular&regionCode={region}&maxResults=50"
                       + (f"&videoCategoryId={category_id}" if category_id else "")
                       + f"&key={API_KEYS[key_idx[0] % len(API_KEYS)]}")
                res = requests.get(url, timeout=10).json()
                quota_used += 1
                if 'error' in res:
                    key_idx[0] += 1
                    attempts += 1
                    continue
                return _parse_video_details(res.get("items", []))
            except Exception as e:
                print(f"Błąd trending commentary {region}/{category_id}: {e}")
                key_idx[0] += 1
                attempts += 1
                time.sleep(0.3)
        return []

    for country in COMMENTARY_COUNTRIES:
        add_to_pool(fetch_trending_page(country))
        for cat_id in COMMENTARY_EXTRA_CATEGORIES:
            add_to_pool(fetch_trending_page(country, cat_id))

    # Scoring
    cutoff_ts = now - 86400 * 90  # odrzucamy filmy starsze niż 90 dni
    from datetime import datetime, timezone

    result = []
    for v in pool:
        pub_ts = 0
        try:
            pub_ts = datetime.fromisoformat(
                v["published"].replace("Z", "+00:00")
            ).timestamp()
        except Exception:
            pass
        if pub_ts and pub_ts < cutoff_ts:
            continue

        is_commentary_ch = v.get("channel_id", "") in commentary_channel_ids
        score, lang = score_commentary(
            v["title"],
            v.get("description", ""),
            v.get("duration_seconds", 0),
            is_commentary_ch,
        )
        # Shorty z moich kanałów zawsze przechodzą — bez tego wypadały te
        # dłuższe niż 50 s bez trafienia w słowo-klucz (0-3 pkt przy progu 10).
        if v.get("channel_id", "") in my_channel_ids:
            score += COMMENTARY_MY_CHANNEL_BONUS
            v["from_my_base"] = True
        if score < COMMENTARY_MIN_SCORE:
            continue

        hours_since = max((now - pub_ts) / 3600, 0.5) if pub_ts else None
        vph = round(v["views"] / hours_since, 1) if hours_since else None
        eng = round((v["likes"] + v["comment_count"]) / v["views"] * 100, 2) if v["views"] > 0 else 0

        v["commentary_score"] = score
        v["lang"] = lang
        v["lang_flag"] = LANG_FLAGS.get(lang, "🌐")
        v["vph"] = vph
        v["engagement_rate"] = eng
        result.append(v)

    result.sort(key=lambda v: v["commentary_score"], reverse=True)
    quota_used += _enrich_with_country(result)
    payload = {"videos": result, "quota_used": quota_used, "cached": False}
    _cache["commentary"] = (now, payload)
    try:
        db.upsert_video_metadata(pool, "commentary")
    except Exception as e:
        print(f"⚠️ upsert_video_metadata (commentary): {e}")
    print(f"🎙️ Commentary: {len(result)} wyników (pula {len(pool)}), ~{quota_used} quota")
    return jsonify(payload)


@app.route('/api/channels/<channel_id>/commentary', methods=['PUT'])
def api_set_commentary(channel_id):
    data = request.get_json(silent=True) or {}
    value = bool(data.get("value", False))
    try:
        updated = db.set_channel_commentary(channel_id, value)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500
    _cache.pop("commentary", None)
    return jsonify({"ok": True, "updated": updated, "is_commentary": value})


@app.route('/api/videos')
def get_all_videos():
    category = _norm_category(request.args.get("category", ""))
    is_viral = category == "viral"
    cache_key = category

    now = time.time()
    cached = _cache.get(cache_key)
    if cached and now - cached[0] < CACHE_TTL:
        payload = dict(cached[1])
        payload["cached"] = True
        return jsonify(payload)

    try:
        if is_viral:
            channels = db.get_all_channels()
        else:
            channels = db.get_channels(category)
    except Exception as e:
        print(f"Błąd odczytu kanałów z bazy: {e}")
        return jsonify({"quota_used": 0, "videos": [], "cached": False, "error": "db"})

    videos, quota_used = fetch_videos_for_channels(channels)
    videos.sort(key=lambda v: v["published"], reverse=True)
    quota_used += _enrich_with_country(videos)

    payload = {"quota_used": quota_used, "videos": videos, "cached": False}
    _cache[cache_key] = (now, payload)
    try:
        db.upsert_video_metadata(videos, cache_key)
    except Exception as e:
        print(f"⚠️ upsert_video_metadata (feed): {e}")
    print(f"🔢 Zużyto ~{quota_used} jednostek quota (kategoria: {cache_key})")
    return jsonify(payload)


@app.route('/api/channels')
def api_list_channels():
    category = _norm_category(request.args.get("category", ""))
    try:
        return jsonify({"channels": db.list_channels(category)})
    except Exception as e:
        return jsonify({"channels": [], "error": str(e)}), 500


@app.route('/api/channels', methods=['POST'])
def api_add_channel():
    data = request.get_json(silent=True) or {}
    category = _norm_category(data.get("category", ""))
    link = (data.get("link") or "").strip()

    if category not in CATEGORIES:
        return jsonify({"ok": False, "error": "Nieprawidłowa kategoria"}), 400
    if not link:
        return jsonify({"ok": False, "error": "Wklej link"}), 400
    if len(link) > MAX_LINK_LEN:
        return jsonify({"ok": False, "error": "Link za długi"}), 400

    api_key = API_KEYS[0] if API_KEYS else None
    channel_id, info = db.resolve_channel_id(link, api_key)
    if not channel_id:
        return jsonify({"ok": False, "error": info or "Nie rozpoznano linku"}), 400

    title = info if isinstance(info, str) else None
    try:
        added = db.add_channel(category, channel_id, title)
    except Exception as e:
        return jsonify({"ok": False, "error": f"Błąd bazy: {e}"}), 500

    _cache.pop(category, None)
    _cache.pop("viral", None)
    return jsonify({
        "ok": True,
        "added": added,
        "channel_id": channel_id,
        "title": title,
        "message": "Dodano" if added else "Ten kanał już jest w tej kategorii",
    })


@app.route('/api/channels/<int:row_id>', methods=['DELETE'])
def api_delete_channel(row_id):
    try:
        ok = db.delete_channel(row_id)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500
    _cache.clear()
    return jsonify({"ok": ok})


def _ai_hard_reject(title):
    t = title.lower()
    return any(p in t for p in _AI_HARD_REJECT)


@app.route('/api/ai/refresh', methods=['POST'])
def ai_refresh():
    """Czyści cache endpointu AI, żeby następne GET /api/ai pobrało świeże dane."""
    _cache.pop("ai", None)
    return jsonify({"ok": True})


def _commentary_candidates(days):
    """Zwraca kandydatów z /commentary — zero quota YouTube.

    Najpierw świeży cache /commentary (filmy mają już policzony score, język,
    vph i kraj). Gdy cache wygasł, sięgamy do trwałej tabeli video_metadata
    i przeliczamy score za darmo tym samym scoringiem co /commentary.
    Zwraca (lista, skąd).
    """
    now = time.time()
    cutoff = (now - days * 86400) if days > 0 else 0

    def _fresh_enough(v):
        if not cutoff or not v.get("published"):
            return True
        try:
            from datetime import datetime
            ts = datetime.fromisoformat(v["published"].replace("Z", "+00:00")).timestamp()
            return ts >= cutoff
        except Exception:
            return True

    cached = _cache.get("commentary")
    if cached and now - cached[0] < COMMENTARY_CACHE_TTL:
        return [v for v in (cached[1].get("videos") or []) if _fresh_enough(v)], "cache /commentary"

    # Fallback: trwała baza metadanych — przetrwa restart i kumuluje się w czasie.
    # Strumieniujemy, bo pełny odczyt tabeli zjadał setki MB i wywalał workera.
    try:
        rows = db.iter_video_metadata()
    except Exception as e:
        print(f"⚠️ video_metadata read (from-commentary): {e}")
        return [], "brak"

    out = []
    for r in rows:
        dur = r.get("duration") or ""
        try:
            mm, ss = dur.split(":")
            dur_s = int(mm) * 60 + int(ss)
        except Exception:
            dur_s = 0
        v = {
            "id": r["video_id"],
            "title": r.get("title") or "",
            "channel": r.get("channel") or "",
            "channel_id": r.get("channel_id") or "",
            "published": r.get("published") or "",
            "url": f"https://www.youtube.com/shorts/{r['video_id']}",
            "thumbnail": r.get("thumbnail") or f"https://i.ytimg.com/vi/{r['video_id']}/mqdefault.jpg",
            "views": int(r.get("views") or 0),
            "likes": int(r.get("likes") or 0),
            "comment_count": 0,
            "duration": dur,
            "duration_seconds": dur_s,
            "description": (r.get("description") or "")[:500],
        }
        if not _fresh_enough(v):
            continue
        score, lang = score_commentary(v["title"], v["description"], dur_s, False)
        if score < COMMENTARY_MIN_SCORE:
            continue  # ten sam próg co /commentary
        v["commentary_score"] = score
        v["lang"] = lang
        v["lang_flag"] = LANG_FLAGS.get(lang, "🌐")
        out.append(v)
    return out, "baza video_metadata"


@app.route('/api/ai/from-commentary', methods=['POST'])
def ai_from_commentary():
    """Przepuszcza filmy z /commentary przez Gemini i dorzuca je do puli /ai.

    Zero quota YouTube — korzystamy z danych, które już mamy.
    """
    body = request.get_json(silent=True) or {}
    days = float(body.get("days") if body.get("days") is not None else 3)
    limit = min(int(body.get("limit") or AI_FROM_COMMENTARY_LIMIT),
                AI_FROM_COMMENTARY_MAX)
    sort_by = body.get("sort") or "views"

    candidates, source = _commentary_candidates(days)
    if not candidates:
        return jsonify({
            "ok": False,
            "error": "Brak kandydatów — otwórz najpierw zakładkę 🎙️ Commentary, "
                     "żeby zbudować pulę, albo poszerz okres.",
        })

    # Pomiń te, które Gemini już ocenił (ocena jest trwała w ai_ratings)
    try:
        known = db.get_ai_ratings([v["id"] for v in candidates])
    except Exception as e:
        print(f"⚠️ DB ai_ratings read (from-commentary): {e}")
        known = {}
    fresh = [v for v in candidates if v["id"] not in known]

    if sort_by == "commentary_score":
        fresh.sort(key=lambda v: v.get("commentary_score", 0), reverse=True)
    elif sort_by == "published":
        fresh.sort(key=lambda v: v.get("published") or "", reverse=True)
    else:
        fresh.sort(key=lambda v: v.get("views", 0), reverse=True)

    to_gemini = fresh[:limit]
    if not to_gemini:
        return jsonify({
            "ok": True, "added": 0, "rated": 0, "source": source,
            "message": f"Wszystkie {len(candidates)} filmów z tego okresu ma już ocenę Gemini.",
        })
    if not GEMINI_API_KEY:
        return jsonify({"ok": False, "error": "Brak GEMINI_API_KEY"})

    ratings = _rate_with_gemini(to_gemini)
    try:
        db.save_ai_ratings([{"video_id": vid, **r} for vid, r in ratings.items()])
    except Exception as e:
        print(f"⚠️ DB ai_ratings write (from-commentary): {e}")

    # Zbierz te, które Gemini uznał za commentary
    accepted = []
    for v in to_gemini:
        r = ratings.get(v["id"])
        if not r or not r["is_commentary"] or r["confidence"] < AI_MIN_CONFIDENCE:
            continue
        v["ai_confidence"] = r["confidence"]
        v["ai_reason"] = r["reason"]
        v["from_commentary"] = True
        accepted.append(v)

    # Uzupełnij metryki i flagi krajów tak, żeby karty wyglądały jak reszta /ai
    now = time.time()
    for v in accepted:
        if v.get("vph") is None or "vph" not in v:
            pub_ts = 0
            try:
                from datetime import datetime
                pub_ts = datetime.fromisoformat(
                    v["published"].replace("Z", "+00:00")).timestamp()
            except Exception:
                pass
            hours = max((now - pub_ts) / 3600, 0.5) if pub_ts else None
            v["vph"] = round(v["views"] / hours, 1) if hours else None
    missing_country = [v for v in accepted if not v.get("country_flag")]
    if missing_country:
        _enrich_with_country(missing_country)

    # Dorzuć do cache /ai, żeby pojawiły się bez pełnego (płatnego) odświeżenia
    cached_ai = _cache.get("ai")
    base_payload = dict(cached_ai[1]) if cached_ai else {
        "videos": [], "quota_used": 0, "cached": False,
        "gemini_new": 0, "gemini_cached": 0,
    }
    existing = list(base_payload.get("videos") or [])
    have = {v["id"] for v in existing}
    added = [v for v in accepted if v["id"] not in have]
    merged = existing + added
    merged.sort(key=lambda v: v.get("ai_confidence", 0), reverse=True)
    base_payload["videos"] = merged
    _cache["ai"] = (cached_ai[0] if cached_ai else now, base_payload)

    print(f"➕ AI z Commentary [{source}]: ocenionych {len(to_gemini)}, "
          f"commentary {len(accepted)}, nowych w puli {len(added)}, "
          f"nieocenionych zostało {max(len(fresh) - len(to_gemini), 0)}")

    return jsonify({
        "ok": True,
        "source": source,
        "rated": len(to_gemini),
        "commentary": len(accepted),
        "added": len(added),
        "remaining": max(len(fresh) - len(to_gemini), 0),
        "videos": merged,
    })


@app.route('/api/ai/models')
def list_gemini_models():
    """Diagnostyka — zwraca modele dostępne dla klucza, które wspierają generateContent."""
    if not GEMINI_API_KEY:
        return jsonify({"error": "Brak GEMINI_API_KEY"})
    try:
        url = ("https://generativelanguage.googleapis.com/v1beta/models"
               f"?key={GEMINI_API_KEY}&pageSize=200")
        res = requests.get(url, timeout=20).json()
        if "models" not in res:
            return jsonify({"error": (res.get("error", {}) or {}).get("message", "brak odpowiedzi")})

        gen, emb, other = [], [], []
        for m in res.get("models", []):
            methods = m.get("supportedGenerationMethods") or []
            entry = {
                "name": (m.get("name") or "").replace("models/", ""),
                "displayName": m.get("displayName"),
                "inputTokenLimit": m.get("inputTokenLimit"),
            }
            if "embedContent" in methods or "batchEmbedContents" in methods:
                emb.append(entry)
            elif "generateContent" in methods:
                gen.append(entry)
            else:
                other.append({**entry, "methods": methods})

        used_gen = [m["name"] for m in gen if m["name"].startswith(GEMINI_MODEL)]
        return jsonify({
            "uzywany_do_klasyfikacji": GEMINI_MODEL,
            "klasyfikacja_dostepna": bool(used_gen) or any(
                GEMINI_MODEL in m["name"] for m in gen),
            "uzywany_do_osadzania": _embed_model_resolved or "(jeszcze nie wykryty)",
            "preferencje_osadzania": EMBED_MODEL_HINTS,
            "liczby": {"generowanie": len(gen), "osadzanie": len(emb),
                       "inne": len(other)},
            "modele_generowania": gen,
            "modele_osadzania": emb,
            "pozostale": other,
        })
    except Exception as e:
        return jsonify({"error": str(e)})


def _rate_with_gemini(candidates):
    """Wysyła kandydatów do Gemini w paczkach po 50. Zwraca dict video_id -> rating.

    Retry do 3 razy per paczka przy 503 (model przeciążony), z rosnącym opóźnieniem.
    """
    if not GEMINI_API_KEY or not candidates:
        return {}

    results = {}
    url = ("https://generativelanguage.googleapis.com/v1beta/models/"
           f"{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}")

    for batch_idx, batch in enumerate(_chunk(candidates, 25)):
        if batch_idx > 0:
            time.sleep(1)
        items = [
            {
                "video_id": v["id"],
                "title": v["title"],
                "channel": v["channel"],
                "description": (v.get("description") or "")[:AI_DESC_CHARS],
            }
            for v in batch
        ]
        payload = {
            "system_instruction": {"parts": [{"text": _GEMINI_SYSTEM_PROMPT}]},
            "contents": [{"parts": [{"text": json.dumps(items, ensure_ascii=False)}]}],
            "generationConfig": {"temperature": 0.1},
        }
        for attempt in range(3):
            try:
                res = requests.post(url, json=payload, timeout=25).json()
                if "candidates" not in res:
                    code = res.get("error", {}).get("code", 0)
                    print(f"⚠️ Gemini brak 'candidates' (próba {attempt+1}): {json.dumps(res)[:200]}")
                    if code in (503, 429) and attempt < 2:
                        time.sleep(3 * (attempt + 1))
                        continue
                    break
                text = res["candidates"][0]["content"]["parts"][0]["text"].strip()
                if text.startswith("```"):
                    text = text.split("\n", 1)[1]
                    text = text.rsplit("```", 1)[0].strip()
                for r in json.loads(text):
                    vid = r.get("video_id")
                    if vid:
                        results[vid] = {
                            "is_commentary": bool(r.get("is_commentary", False)),
                            "confidence": int(r.get("confidence", 0)),
                            "reason": r.get("reason", ""),
                        }
                break
            except Exception as e:
                print(f"⚠️ Gemini batch error ({len(batch)} filmów, próba {attempt+1}): {e}")
                if attempt < 2:
                    time.sleep(3 * (attempt + 1))

    return results


@app.route('/api/ai')
def get_ai():
    now = time.time()
    cached = _cache.get("ai")
    if cached and now - cached[0] < AI_CACHE_TTL:
        payload = dict(cached[1])
        payload["cached"] = True
        return jsonify(payload)

    if not API_KEYS:
        return jsonify({"videos": [], "quota_used": 0, "cached": False})

    try:
        channels_with_flags = db.get_all_channels_with_flags()
    except Exception as e:
        return jsonify({"videos": [], "quota_used": 0, "cached": False, "error": str(e)})

    key_idx = [0]
    quota_used = 0
    seen_ids = set()
    pool = []
    commentary_channel_ids = {ch for ch, flag in channels_with_flags if flag}

    def add_to_pool(videos_list):
        for v in videos_list:
            vid = v.get("id", "")
            if vid and vid not in seen_ids:
                seen_ids.add(vid)
                pool.append(v)

    # Źródło 1: kanały (te same co commentary)
    all_channel_ids = [ch for ch, _ in channels_with_flags]
    channel_video_ids = {}
    for channel_id in all_channel_ids:
        uploads_playlist_id = "UU" + channel_id[2:]
        attempts = 0
        while attempts < len(API_KEYS):
            try:
                url = ("https://www.googleapis.com/youtube/v3/playlistItems"
                       f"?part=contentDetails&playlistId={uploads_playlist_id}"
                       f"&maxResults={COMMENTARY_UPLOADS}"
                       f"&key={API_KEYS[key_idx[0] % len(API_KEYS)]}")
                res = requests.get(url, timeout=10).json()
                quota_used += 1
                if 'error' in res:
                    key_idx[0] += 1
                    attempts += 1
                    continue
                ids = [i["contentDetails"]["videoId"]
                       for i in res.get("items", [])
                       if i["contentDetails"].get("videoId")]
                channel_video_ids[channel_id] = ids
                break
            except Exception as e:
                print(f"Błąd playlistItems ai {channel_id}: {e}")
                key_idx[0] += 1
                attempts += 1
                time.sleep(0.3)

    all_ids = [vid for ids in channel_video_ids.values() for vid in ids]
    channel_videos, q = _fetch_video_details_batch(all_ids, key_idx)
    quota_used += q
    add_to_pool(channel_videos)

    # Źródła 2+3: trendy per kraj + kategoria (identycznie jak commentary)
    def fetch_trending_ai(region, category_id=""):
        nonlocal quota_used
        attempts = 0
        while attempts < len(API_KEYS):
            try:
                url = ("https://www.googleapis.com/youtube/v3/videos"
                       f"?part=statistics,snippet,contentDetails"
                       f"&chart=mostPopular&regionCode={region}&maxResults=50"
                       + (f"&videoCategoryId={category_id}" if category_id else "")
                       + f"&key={API_KEYS[key_idx[0] % len(API_KEYS)]}")
                res = requests.get(url, timeout=10).json()
                quota_used += 1
                if 'error' in res:
                    key_idx[0] += 1
                    attempts += 1
                    continue
                return _parse_video_details(res.get("items", []))
            except Exception as e:
                print(f"Błąd trending ai {region}/{category_id}: {e}")
                key_idx[0] += 1
                attempts += 1
                time.sleep(0.3)
        return []

    for country in COMMENTARY_COUNTRIES:
        add_to_pool(fetch_trending_ai(country))
        for cat_id in COMMENTARY_EXTRA_CATEGORIES:
            add_to_pool(fetch_trending_ai(country, cat_id))

    # Preselekcja: tylko wiek i twardy odrzut tytułu
    from datetime import datetime, timezone
    cutoff_ts = now - 86400 * 90

    auto_pass = []
    to_rate = []

    for v in pool:
        pub_ts = 0
        try:
            pub_ts = datetime.fromisoformat(v["published"].replace("Z", "+00:00")).timestamp()
        except Exception:
            pass
        if pub_ts and pub_ts < cutoff_ts:
            continue
        if _ai_hard_reject(v["title"]):
            continue

        if v.get("channel_id", "") in commentary_channel_ids:
            v["ai_confidence"] = 100
            v["ai_reason"] = "Ręcznie oznaczony kanał commentary"
            auto_pass.append(v)
        else:
            to_rate.append(v)

    # Sprawdź cache ocen w DB
    candidate_ids = [v["id"] for v in to_rate]
    try:
        cached_ratings = db.get_ai_ratings(candidate_ids)
    except Exception as e:
        print(f"⚠️ DB ai_ratings read: {e}")
        cached_ratings = {}

    uncached = [v for v in to_rate if v["id"] not in cached_ratings]

    # --- Wybór kandydatów dla Gemini ---
    # Zamiast brać pierwsze 150 w kolejności puli (kanały, potem trendy od USA —
    # przez co dalsze kraje nigdy nie dostawały oceny), rankujemy DARMOWYM
    # scoringiem z commentary_patterns i dzielimy budżet: większość na trendy
    # spoza bazy, reszta na moje kanały.
    my_channel_ids = set(all_channel_ids)
    ranked_trend, ranked_mine = [], []
    for v in uncached:
        prescore, _ = score_commentary(
            v["title"], v.get("description", ""), v.get("duration_seconds", 0), False
        )
        if prescore < AI_PRESCORE_MIN:
            continue  # bez szans na commentary — nie marnuj tokenów
        v["prescore"] = prescore
        if v.get("channel_id", "") in my_channel_ids:
            ranked_mine.append(v)
        else:
            ranked_trend.append(v)

    ranked_trend.sort(key=lambda v: v["prescore"], reverse=True)
    ranked_mine.sort(key=lambda v: v["prescore"], reverse=True)

    # Podział budżetu; jeśli jedna grupa ma mniej kandydatów, druga dobiera resztę
    trend_budget = int(AI_MAX_NEW_PER_REQUEST * AI_TREND_SHARE)
    to_gemini = ranked_trend[:trend_budget]
    to_gemini += ranked_mine[:AI_MAX_NEW_PER_REQUEST - len(to_gemini)]
    if len(to_gemini) < AI_MAX_NEW_PER_REQUEST:
        already = {v["id"] for v in to_gemini}
        leftovers = [v for v in ranked_trend if v["id"] not in already]
        to_gemini += leftovers[:AI_MAX_NEW_PER_REQUEST - len(to_gemini)]

    n_skipped = len(uncached) - len(ranked_trend) - len(ranked_mine)
    new_ratings = {}
    print(f"ℹ️ AI: {len(uncached)} nowych kandydatów "
          f"({n_skipped} odsianych darmowym scoringiem), do Gemini idzie "
          f"{len(to_gemini)} — w tym {len([v for v in to_gemini if v.get('channel_id','') not in my_channel_ids])} spoza bazy")
    if to_gemini and GEMINI_API_KEY:
        new_ratings = _rate_with_gemini(to_gemini)
        try:
            db.save_ai_ratings([{"video_id": vid, **r} for vid, r in new_ratings.items()])
        except Exception as e:
            print(f"⚠️ DB ai_ratings write: {e}")
    elif to_gemini:
        print("⚠️ Brak GEMINI_API_KEY — ocena AI pominięta")

    all_ratings = {**cached_ratings, **new_ratings}

    # Złóż wyniki
    result = list(auto_pass)
    for v in to_rate:
        rating = all_ratings.get(v["id"])
        if not rating or not rating["is_commentary"] or rating["confidence"] < AI_MIN_CONFIDENCE:
            continue
        v["ai_confidence"] = rating["confidence"]
        v["ai_reason"] = rating["reason"]
        result.append(v)

    # Detekcja języka i metryki
    for v in result:
        _, lang = score_commentary(v["title"], v.get("description", ""),
                                   v.get("duration_seconds", 0), False)
        v["lang"] = lang
        v["lang_flag"] = LANG_FLAGS.get(lang, "🌐")
        pub_ts = 0
        try:
            pub_ts = datetime.fromisoformat(v["published"].replace("Z", "+00:00")).timestamp()
        except Exception:
            pass
        hours_since = max((now - pub_ts) / 3600, 0.5) if pub_ts else None
        v["vph"] = round(v["views"] / hours_since, 1) if hours_since else None
        v["engagement_rate"] = (round((v["likes"] + v["comment_count"]) / v["views"] * 100, 2)
                                if v["views"] > 0 else 0)

    result.sort(key=lambda v: v.get("ai_confidence", 0), reverse=True)
    quota_used += _enrich_with_country(result)

    n_new = len(new_ratings)
    n_cached = len(candidate_ids) - len(uncached)
    print(f"🤖 AI: {len(result)} wyników (pula {len(pool)}, "
          f"Gemini nowych: {n_new}, z cache: {n_cached}), ~{quota_used} quota")

    payload = {
        "videos": result,
        "quota_used": quota_used,
        "cached": False,
        "gemini_new": n_new,
        "gemini_cached": n_cached,
    }
    _cache["ai"] = (now, payload)
    try:
        db.upsert_video_metadata(pool, "ai")
    except Exception as e:
        print(f"⚠️ upsert_video_metadata (ai): {e}")
    return jsonify(payload)


# ---------- Zapisane shorty ----------

# ---------- Parametry podstrony Odkrywaj (YouTube search.list) ----------
# search.list ma WŁASNY worek quota (zmiana z 1 czerwca 2026): 1 jednostka za
# wywołanie, domyślnie 100 wywołań na dobę na projekt, niezależnie od głównych
# 10 000. Statystyki dociągamy przez videos:batchGetStats, który ma kolejny
# osobny worek — więc odkrywanie nie zjada quoty potrzebnej na trendy.
ODKRYWAJ_CACHE_TTL = 21600                # 6h — cache per (fraza + filtry)
ODKRYWAJ_MAX_PHRASES = 5                  # max fraz na jedno wyszukanie
ODKRYWAJ_DAYS = 7                         # domyślny okres (dni)
ODKRYWAJ_MAX_DUR = 180                    # tylko shorty (sekundy)
ODKRYWAJ_RESULTS_PER_PHRASE = 50          # maksimum, jakie daje search.list
# Weryfikacja "czy to naprawdę Short" przez przekierowanie /shorts/ID.
# Sam czas trwania nie wystarcza: zwykły 2-minutowy film też ma <=180 s.
ODKRYWAJ_VERIFY_SHORTS = True
ODKRYWAJ_VERIFY_WORKERS = 8               # równoległe sprawdzenia

# ---------- Parametry dashboardu (moje kanały) ----------
# Kanały, które podsumowuje strona główna
MY_CHANNEL_IDS = [
    "UCxYvSVyFsAGOMzRfFhTOndQ",
    "UCmGBQ8fr5g1sL1jCIybUf5Q",
]
# Jak często najwcześniej robimy nowy snapshot przy wejściu na dashboard (sekundy).
# Przy 15 min i hojnym kliknięciu to i tak grosze: ~5 jednostek quota na pomiar.
DASH_SNAPSHOT_MIN_INTERVAL = 900
# Ile ostatnich uploadów z każdego kanału mierzymy (do "top movers").
# Statystyki idą przez videos:batchGetStats z własnego worka quota, a
# playlistItems kosztuje 1 jednostkę niezależnie od maxResults — więc
# podniesienie z 30 na 50 nie kosztuje nic z głównego limitu.
DASH_VIDEOS_PER_CHANNEL = 50
# Jak długo trzymamy pomiary w bazie
DASH_SNAPSHOT_KEEP_DAYS = 30
# TTL cache odpowiedzi dashboardu (krótki — to ma być widok "na teraz")
DASH_CACHE_TTL = 120

# ---------- Parametry endpointu Hashtagi ----------
# Tagi generyczne — dominują, zaśmiecają; edytowalna lista
HASHTAGI_GENERYCZNE = frozenset({
    "shorts", "short", "viral", "fyp", "foryou", "foryoupage", "trending",
    "youtubeshorts", "video", "reels", "tiktok", "youtube", "shortvideo",
    "shortsvideo", "viralvideo", "virals", "explore", "trend",
    "subscribe", "like", "share", "follow", "comment", "yt", "ytshorts",
    "новое", "хайп", "repost",
})
# TTL cache wyników hashtagów (1h — analiza jest szybka, nie zużywa quota)
HASHTAGI_CACHE_TTL = 3600
# Maksymalna liczba tagów w odpowiedzi. Chmura rysuje 80, tabela 300, więc
# wyżej nie ma co zwracać — a każdy nadmiarowy tag puchł w cache'u.
HASHTAGI_MAX_TAGS = 1000
# Regex do wyciągania hashtagów z tekstu (obsługuje unicode: ą,ę,ü,ñ, cyrylicę)
_HASHTAG_RE = re.compile(r'#(\w+)', re.UNICODE)

VALID_STATUSES = {"todo", "doing", "done"}


@app.route('/api/saved', methods=['GET'])
def api_saved_list():
    status = request.args.get("status") or None
    if status and status not in VALID_STATUSES:
        return jsonify({"ok": False, "error": "Nieprawidłowy status"}), 400
    try:
        rows = db.get_saved_shorts(status)
        for r in rows:
            if r.get("saved_at"):
                r["saved_at"] = r["saved_at"].isoformat()
        return jsonify({"shorts": rows})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route('/api/saved/ids', methods=['GET'])
def api_saved_ids():
    try:
        return jsonify({"ids": db.get_saved_ids()})
    except Exception as e:
        return jsonify({"ids": [], "error": str(e)}), 500


@app.route('/api/saved', methods=['POST'])
def api_save_short():
    data = request.get_json(silent=True) or {}
    video_id = (data.get("video_id") or "").strip()
    if not video_id:
        return jsonify({"ok": False, "error": "Brak video_id"}), 400
    try:
        added, row_id = db.save_short(data)
        return jsonify({"ok": True, "added": added, "id": row_id})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route('/api/saved/<video_id>', methods=['DELETE'])
def api_delete_short(video_id):
    try:
        ok = db.delete_short(video_id)
        return jsonify({"ok": ok})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route('/api/saved/<video_id>', methods=['PATCH'])
def api_patch_short(video_id):
    data = request.get_json(silent=True) or {}
    status = data.get("status")
    note = data.get("note")
    if status is not None and status not in VALID_STATUSES:
        return jsonify({"ok": False, "error": "Nieprawidłowy status"}), 400
    try:
        ok = db.patch_short(video_id, status=status, note=note)
        return jsonify({"ok": ok})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


# ---------- Funkcja "podobne" (embeddingi tytułów) ----------

_embed_model_resolved = None   # None = jeszcze nie sprawdzone, False = brak


def _resolve_embed_model():
    """Wykrywa dostępny model osadzania przez ListModels.

    Nazwy modeli Google zmienia (przeszliśmy to już przy gemini-flash-lite),
    więc zamiast zgadywać pytamy API, które modele wspierają embedContent,
    i wybieramy pierwszy z listy preferencji. Wynik pamiętamy w procesie.
    """
    global _embed_model_resolved
    if _embed_model_resolved is not None:
        return _embed_model_resolved
    if not GEMINI_API_KEY:
        _embed_model_resolved = False
        return False
    try:
        url = ("https://generativelanguage.googleapis.com/v1beta/models"
               f"?key={GEMINI_API_KEY}&pageSize=200")
        res = requests.get(url, timeout=EMBED_TIMEOUT).json()
        available = []
        for m in res.get("models", []):
            methods = m.get("supportedGenerationMethods") or []
            if "embedContent" in methods or "batchEmbedContents" in methods:
                available.append(m["name"].replace("models/", ""))
        if not available:
            print("⚠️ Żaden model Gemini nie wspiera embedContent")
            _embed_model_resolved = False
            return False
        for hint in EMBED_MODEL_HINTS:
            for name in available:
                if name.startswith(hint):
                    _embed_model_resolved = name
                    print(f"✅ Model osadzania: {name}")
                    return name
        _embed_model_resolved = available[0]
        print(f"✅ Model osadzania (pierwszy dostępny): {available[0]}")
        return available[0]
    except Exception as e:
        print(f"⚠️ ListModels (embedding): {e}")
        _embed_model_resolved = False
        return False


def _normalize(vec):
    """Normalizuje wektor do długości 1, żeby iloczyn skalarny był cosinusem."""
    s = sum(x * x for x in vec) ** 0.5
    if s == 0:
        return None
    return [x / s for x in vec]


def _embed_texts(texts, model):
    """Osadza listę tekstów przez batchEmbedContents.

    Zwraca (lista znormalizowanych wektorów w tej samej kolejności, błąd).
    Element jest None, gdy danego tekstu nie udało się osadzić.
    """
    if not texts:
        return [], None
    url = ("https://generativelanguage.googleapis.com/v1beta/models/"
           f"{model}:batchEmbedContents?key={GEMINI_API_KEY}")
    payload = {
        "requests": [{
            "model": f"models/{model}",
            "content": {"parts": [{"text": t[:400]}]},
            "taskType": "SEMANTIC_SIMILARITY",
            "outputDimensionality": EMBED_DIM,
        } for t in texts]
    }
    try:
        res = requests.post(url, json=payload, timeout=EMBED_TIMEOUT)
        data = res.json()
        if "embeddings" not in data:
            msg = (data.get("error", {}) or {}).get("message", res.status_code)
            return None, f"batchEmbedContents: {str(msg)[:200]}"
        out = []
        for emb in data["embeddings"]:
            vals = emb.get("values") or []
            out.append(_normalize(vals) if vals else None)
        return out, None
    except Exception as e:
        return None, f"batchEmbedContents: {e}"


@app.route('/api/embeddings/status')
def embeddings_status():
    """Ile filmów ma już wektor — do pokazania postępu w UI."""
    try:
        total = db.count_video_metadata()
        done = db.count_video_embeddings()
    except Exception as e:
        return jsonify({"error": str(e)}), 200
    return jsonify({
        "total_videos": total,
        "embedded": done,
        "remaining": max(total - done, 0),
        "model": _embed_model_resolved or None,
        "configured": bool(GEMINI_API_KEY),
    })


@app.route('/api/embeddings/backfill', methods=['POST'])
def embeddings_backfill():
    """Osadza porcję filmów, które jeszcze nie mają wektora. Zero quota YouTube."""
    body = request.get_json(silent=True) or {}
    limit = min(int(body.get("limit") or EMBED_BACKFILL_DEFAULT),
                EMBED_BACKFILL_MAX)
    if not GEMINI_API_KEY:
        return jsonify({"ok": False, "error": "Brak GEMINI_API_KEY"}), 200

    model = _resolve_embed_model()
    if not model:
        return jsonify({"ok": False,
                        "error": "Twój klucz Gemini nie ma dostępu do żadnego "
                                 "modelu osadzania (sprawdź limity w AI Studio)"}), 200

    try:
        todo = db.get_videos_needing_embedding(limit)
    except Exception as e:
        return jsonify({"ok": False, "error": f"Baza: {e}"}), 200
    if not todo:
        return jsonify({"ok": True, "embedded": 0, "model": model,
                        "message": "Wszystkie filmy w bazie mają już wektor."})

    saved, errors, chars = 0, [], 0
    for batch in _chunk(todo, EMBED_BATCH):
        titles = [r["title"] for r in batch]
        chars += sum(len(t) for t in titles)
        vecs, err = _embed_texts(titles, model)
        if err:
            errors.append(err)
            break
        rows = [{"video_id": r["video_id"], "vec": v}
                for r, v in zip(batch, vecs) if v]
        try:
            db.save_video_embeddings(rows, model)
            saved += len(rows)
        except Exception as e:
            errors.append(f"Zapis: {e}")
            break

    try:
        done, total = db.count_video_embeddings(), db.count_video_metadata()
    except Exception:
        done = total = None

    print(f"🔗 Embeddingi: osadzono {saved} tytułów ({chars} znaków) "
          f"modelem {model}" + (f", błędy: {errors}" if errors else ""))
    return jsonify({
        "ok": not errors or saved > 0,
        "embedded": saved,
        "chars": chars,
        "model": model,
        "dim": EMBED_DIM,
        "total_embedded": done,
        "total_videos": total,
        "remaining": (max(total - done, 0) if done is not None else None),
        "errors": errors,
    })


@app.route('/api/similar')
def get_similar():
    """Filmy najbliższe semantycznie wskazanemu. Zero quota, zero kosztu AI."""
    video_id = (request.args.get("video_id") or "").strip()
    if not video_id:
        return jsonify({"videos": [], "error": "Brak video_id"}), 200
    limit = min(int(request.args.get("limit") or 24), 60)
    # exclude_channel=1 => szukaj CUDZYCH podobnych treści, nie reszty kanału
    same_channel = False if request.args.get("exclude_channel") == "1" else None
    # Próg da się podać z UI — pozwala skalibrować go na żywym modelu bez deployu
    try:
        min_sim = float(request.args.get("min_sim", EMBED_MIN_SIM))
    except ValueError:
        min_sim = EMBED_MIN_SIM
    min_sim = max(0.0, min(min_sim, 1.0))

    # Rozróżnij "film nie ma jeszcze wektora" od "brak dopasowań powyżej progu"
    try:
        has_vec = db.has_embedding(video_id)
    except Exception as e:
        return jsonify({"videos": [], "error": f"Baza: {e}"}), 200
    if not has_vec:
        return jsonify({"videos": [], "source_embedded": False,
                        "source_id": video_id, "min_sim": min_sim})

    try:
        rows = db.find_similar_videos(video_id, limit=limit,
                                      min_sim=min_sim,
                                      same_channel=same_channel)
    except Exception as e:
        return jsonify({"videos": [], "error": f"Baza: {e}"}), 200

    out = []
    for r in rows:
        out.append({
            "id": r["video_id"],
            "title": r.get("title") or "",
            "channel": r.get("channel") or "",
            "channel_id": r.get("channel_id") or "",
            "thumbnail": (r.get("thumbnail")
                          or f"https://i.ytimg.com/vi/{r['video_id']}/mqdefault.jpg"),
            "url": f"https://www.youtube.com/shorts/{r['video_id']}",
            "duration": r.get("duration") or "",
            "published": r.get("published") or "",
            "views": int(r.get("views") or 0),
            "likes": int(r.get("likes") or 0),
            "similarity": r["similarity"],
        })
    return jsonify({"videos": out, "source_id": video_id,
                    "source_embedded": True, "min_sim": min_sim})


# ---------- Wspólne dla odkrywania ----------

@app.route('/api/known-channels')
def known_channels():
    """Zwraca channel_id już śledzone w bazie — do badge 'już śledzę'."""
    try:
        return jsonify({"ids": db.get_all_channels()})
    except Exception as e:
        return jsonify({"ids": [], "error": str(e)}), 500


def _gemini_annotate(videos):
    """Ocenia filmy Gemini z cache w ai_ratings (reużycie mechanizmu z /ai).

    Dodaje ai_is_commentary / ai_confidence / ai_reason do każdego filmu.
    Zwraca (n_new, n_cached).
    """
    ids = [v["id"] for v in videos]
    try:
        cached_ratings = db.get_ai_ratings(ids)
    except Exception as e:
        print(f"⚠️ DB ai_ratings read: {e}")
        cached_ratings = {}
    uncached = [v for v in videos if v["id"] not in cached_ratings]
    new_ratings = {}
    if uncached and GEMINI_API_KEY:
        new_ratings = _rate_with_gemini(uncached)
        try:
            db.save_ai_ratings([{"video_id": vid, **r} for vid, r in new_ratings.items()])
        except Exception as e:
            print(f"⚠️ DB ai_ratings write: {e}")
    all_ratings = {**cached_ratings, **new_ratings}
    for v in videos:
        r = all_ratings.get(v["id"])
        v["ai_is_commentary"] = bool(r["is_commentary"]) if r else None
        v["ai_confidence"] = r["confidence"] if r else None
        v["ai_reason"] = r["reason"] if r else None
    return len(new_ratings), len(ids) - len(uncached)


# ---------- Endpointy Odkrywaj (Algrow: cały YouTube + virale) ----------

@app.route('/api/odkrywaj/keywords')
def odkrywaj_keywords():
    """Słownik fraz-hooków per język/kategoria dla UI."""
    return jsonify({
        "keywords": DISCOVERY_KEYWORDS,
        "categories": KEYWORD_CATEGORIES,
        "lang_names": KEYWORD_LANG_NAMES,
    })


# Cache weryfikacji "czy to naprawdę short" (per proces; film nie zmienia typu)
_shorts_verify_cache = {}


def _is_real_short(video_id):
    """True jeśli film jest prawdziwym shortem.

    YouTube przekierowuje /shorts/ID na /watch dla zwykłych filmów —
    status 200 = short, 30x = longform. Wynik cache'owany na stałe.
    """
    if video_id in _shorts_verify_cache:
        return _shorts_verify_cache[video_id]
    try:
        res = requests.head(
            f"https://www.youtube.com/shorts/{video_id}",
            allow_redirects=False, timeout=5,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        is_short = res.status_code == 200
    except Exception:
        is_short = True  # przy błędzie nie wycinaj — lepiej pokazać za dużo niż zgubić
    # Ten słownik rósł bez ograniczeń przy każdym wyszukiwaniu w /odkrywaj
    if len(_shorts_verify_cache) > 20000:
        _shorts_verify_cache.clear()
    _shorts_verify_cache[video_id] = is_short
    return is_short


def _iso_duration_seconds(iso):
    """'PT1M5S' -> 65. Zwraca 0 gdy nie da się sparsować."""
    if not iso:
        return 0
    try:
        return int(isodate.parse_duration(iso).total_seconds())
    except Exception:
        return 0


def _yt_search(phrase, days, region="", lang="", order="viewCount",
               key_index_ref=None):
    """YouTube search.list — szuka shortów po frazie w CAŁYM YouTube.

    To zastępuje dawne odkrywanie przez Algrow. Od 1 czerwca 2026 search.list
    ma własny worek quota: 1 jednostka za wywołanie, domyślnie 100 wywołań na
    dobę, niezależnie od głównych 10 000 — więc szukanie nie konkuruje już
    z trendami ani z pobieraniem kanałów.

    search.list NIE zwraca statystyk ani czasu trwania, tylko snippet.
    Dlatego ID lecą potem do _batch_get_stats (też osobny worek quota).

    Zwraca (lista_surowych_trafien, zuzyta_quota_search, blad).
    """
    if not API_KEYS:
        return None, 0, "Brak klucza YouTube API"
    key_index_ref = key_index_ref or [0]

    from datetime import datetime, timezone, timedelta
    params = [
        "part=snippet", "type=video",
        "videoDuration=short",              # <4 min; dokładne cięcie po duration
        f"maxResults={ODKRYWAJ_RESULTS_PER_PHRASE}",
        f"order={order}",
        f"q={requests.utils.quote(phrase)}",
    ]
    if days and days > 0:
        after = (datetime.now(timezone.utc) - timedelta(days=days)
                 ).strftime("%Y-%m-%dT%H:%M:%SZ")
        params.append(f"publishedAfter={after}")
    if region:
        params.append(f"regionCode={region}")
    if lang:
        params.append(f"relevanceLanguage={lang}")

    quota = 0
    last_err = None
    for _ in range(len(API_KEYS)):
        key = API_KEYS[key_index_ref[0] % len(API_KEYS)]
        try:
            url = ("https://www.googleapis.com/youtube/v3/search?"
                   + "&".join(params) + f"&key={key}")
            res = requests.get(url, timeout=15)
            payload = res.json()
            quota += 1
            if "error" in payload:
                err = payload["error"]
                msg = err.get("message", "")
                reason = ""
                for d in err.get("errors", []) or []:
                    reason = d.get("reason", "") or reason
                if reason in ("quotaExceeded", "dailyLimitExceeded",
                              "rateLimitExceeded"):
                    last_err = ("Wyczerpany dzienny limit wyszukiwań "
                                "(search.list ma osobny limit, domyślnie 100/dobę "
                                "na projekt). Spróbuj jutro albo poproś Google "
                                "o zwiększenie.")
                    key_index_ref[0] += 1
                    continue
                last_err = f"search.list: {msg[:160]}"
                key_index_ref[0] += 1
                continue
            return payload.get("items", []), quota, None
        except Exception as e:
            last_err = f"search.list: {e}"
            key_index_ref[0] += 1
    return None, quota, last_err


def _verify_shorts_parallel(video_ids):
    """Sprawdza równolegle, które ID to prawdziwe Shorty. Zwraca zbiór ID."""
    if not ODKRYWAJ_VERIFY_SHORTS:
        return set(video_ids)
    todo = [v for v in video_ids if v not in _shorts_verify_cache]
    if todo:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=ODKRYWAJ_VERIFY_WORKERS) as ex:
            list(ex.map(_is_real_short, todo))
    return {v for v in video_ids if _shorts_verify_cache.get(v, True)}


def _odkrywaj_search(phrase, days, region, lang, order, key_index_ref):
    """Jedna fraza: search.list -> batchGetStats -> odsiew do shortów.

    Zwraca (lista_kart, {"search": n, "stats": n}, blad).
    """
    items, q_search, err = _yt_search(phrase, days, region, lang, order,
                                      key_index_ref)
    if err:
        return None, {"search": q_search, "stats": 0}, err
    if not items:
        return [], {"search": q_search, "stats": 0}, None

    by_id = {}
    for it in items:
        vid = (it.get("id") or {}).get("videoId")
        if not vid:
            continue
        sn = it.get("snippet") or {}
        thumbs = sn.get("thumbnails") or {}
        thumb = ((thumbs.get("medium") or thumbs.get("high")
                  or thumbs.get("default") or {}).get("url")
                 or f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg")
        by_id[vid] = {
            "id": vid,
            "title": sn.get("title") or "",
            "channel": sn.get("channelTitle") or "",
            "channel_id": sn.get("channelId") or "",
            "published": sn.get("publishedAt") or "",
            "url": f"https://www.youtube.com/shorts/{vid}",
            "thumbnail": thumb,
            "description": (sn.get("description") or "")[:500],
            "tags": [],
            "category_id": "",
            "outlier_score": None,
            "channel_subs": 0,
            "phrase": phrase,
        }

    # Statystyki i dokładny czas trwania — osobny worek quota
    stats, q_stats, _ = _batch_get_stats(list(by_id), key_index_ref)

    out = []
    for vid, v in by_id.items():
        s = stats.get(vid)
        if not s:
            continue
        dur_s = _iso_duration_seconds(s.get("duration") or "")
        if dur_s == 0 or dur_s > ODKRYWAJ_MAX_DUR:
            continue
        mm, ss = dur_s // 60, dur_s % 60
        v["duration"] = f"{mm}:{str(ss).zfill(2)}"
        v["duration_seconds"] = dur_s
        v["views"] = s["views"]
        v["likes"] = s["likes"]
        v["comment_count"] = s["comments"]
        out.append(v)

    # Dopiero teraz weryfikacja Shorta — na krótkiej liście, równolegle
    real = _verify_shorts_parallel([v["id"] for v in out])
    out = [v for v in out if v["id"] in real]
    out.sort(key=lambda v: v["views"], reverse=True)
    return out, {"search": q_search, "stats": q_stats}, None


@app.route('/api/odkrywaj', methods=['GET', 'POST'])
def odkrywaj_search():
    """GET = ostatni wynik z cache (zero zapytań). POST = nowe wyszukiwanie.

    Quota: 1 jednostka z worka search.list na frazę + ~1 z worka batchGetStats.
    Główne 10 000 jednostek nie jest ruszane.
    """
    now = time.time()

    if request.method == 'GET':
        cached = _cache.get("odkrywaj_last")
        if cached and now - cached[0] < ODKRYWAJ_CACHE_TTL:
            payload = dict(cached[1])
            payload["cached"] = True
            return jsonify(payload)
        return jsonify({"videos": [], "cached": False, "empty": True,
                        "configured": bool(API_KEYS)})

    body = request.get_json(silent=True) or {}
    phrases = [str(p).strip()[:200] for p in (body.get("phrases") or [])
               if str(p).strip()]
    phrases = phrases[:ODKRYWAJ_MAX_PHRASES]
    if not phrases:
        return jsonify({"videos": [], "error": "Podaj przynajmniej jedną frazę"}), 200
    if not API_KEYS:
        return jsonify({"videos": [], "error": "Brak klucza YouTube API",
                        "configured": False}), 200

    days = int(body.get("days") or ODKRYWAJ_DAYS)
    region = (body.get("region") or "").upper()[:2]
    lang = (body.get("lang") or "")[:5]
    order = body.get("order") if body.get("order") in (
        "viewCount", "date", "relevance", "rating") else "viewCount"

    key_idx = [0]
    merged, seen, errors = [], set(), []
    q_search = q_stats = 0
    from_cache = 0

    for phrase in phrases:
        cache_key = f"odkrywaj_{phrase}_{days}_{region}_{lang}_{order}"
        cached = _cache.get(cache_key)
        if cached and now - cached[0] < ODKRYWAJ_CACHE_TTL:
            videos = cached[1]
            from_cache += 1
        else:
            videos, quota, err = _odkrywaj_search(phrase, days, region, lang,
                                                  order, key_idx)
            q_search += quota["search"]
            q_stats += quota["stats"]
            if err:
                errors.append(f"„{phrase}”: {err}")
                continue
            _cache[cache_key] = (now, videos)
        for v in videos:
            if v["id"] not in seen:
                seen.add(v["id"])
                merged.append(v)

    if not merged and errors:
        # Raportuj zużycie także przy błędzie — nieudane wywołania też kosztują
        return jsonify({"videos": [], "error": " | ".join(errors),
                        "quota_search": q_search, "quota_stats": q_stats,
                        "from_cache": from_cache, "configured": True}), 200

    # Ocena commentary przez istniejący mechanizm Gemini (cache w ai_ratings)
    n_new, n_cached = _gemini_annotate(merged)

    # Język + flaga kraju (fallback po języku)
    for v in merged:
        _, det = score_commentary(v["title"], v.get("description", ""),
                                  v.get("duration_seconds", 0), False)
        v["lang"] = det
        v["lang_flag"] = LANG_FLAGS.get(det, "🌐")
    _enrich_with_country(merged)

    merged.sort(key=lambda v: v.get("views", 0), reverse=True)

    # Znalezione filmy trafiają do trwałej bazy metadanych — zasilają /hashtagi
    try:
        db.upsert_video_metadata(merged, "odkrywaj")
    except Exception as e:
        print(f"⚠️ upsert_video_metadata (odkrywaj): {e}")

    payload = {
        "videos": merged,
        "cached": False,
        "phrases": phrases,
        "quota_search": q_search,
        "quota_stats": q_stats,
        "from_cache": from_cache,
        "gemini_new": n_new,
        "gemini_cached": n_cached,
        "errors": errors,
    }
    _cache["odkrywaj_last"] = (now, payload)
    print(f"🌐 Odkrywaj: {len(merged)} shortów z {len(phrases)} fraz "
          f"({from_cache} z cache, quota search={q_search} stats={q_stats}, "
          f"Gemini nowych: {n_new})")
    return jsonify(payload)


# ---------- Dashboard moich kanałów ----------

def _dash_take_snapshot():
    """Mierzy stan moich kanałów i ich ostatnich filmów. Zwraca (ok, quota, błąd).

    Koszt: 1 jednostka na oba kanały (channels.list przyjmuje wiele ID),
    1 na kanał za listę uploadów, 1 na każde 50 filmów. Razem ~5.
    """
    if not API_KEYS:
        return False, 0, "Brak klucza YouTube API"

    key_idx = [0]
    quota = 0

    # Stan kanałów — oba ID w jednym zapytaniu
    ch_rows = []
    try:
        url = ("https://www.googleapis.com/youtube/v3/channels"
               f"?part=snippet,statistics&id={','.join(MY_CHANNEL_IDS)}"
               f"&key={API_KEYS[0]}")
        res = requests.get(url, timeout=10).json()
        quota += 1
        if "error" in res:
            return False, quota, res["error"].get("message", "Błąd channels.list")
        # Kanał może ukrywać licznik subskrypcji, a wtedy API nie zwraca
        # subscriberCount. Zapisanie 0 psułoby sumy i dawało absurdalne ujemne
        # przyrosty, więc w takim razie przepisujemy ostatnią znaną wartość.
        try:
            prev = db.get_latest_channel_snapshots(MY_CHANNEL_IDS)
        except Exception:
            prev = {}
        for item in res.get("items", []):
            st = item.get("statistics", {})
            ch_id = item["id"]
            if "subscriberCount" in st:
                subs = int(st["subscriberCount"])
            else:
                subs = int(prev.get(ch_id, {}).get("subs") or 0)
                print(f"ℹ️ {ch_id} ukrywa liczbę subskrypcji — przepisuję {subs}")
            ch_rows.append({
                "channel_id": ch_id,
                "title": item["snippet"].get("title", ""),
                "subs": subs,
                "total_views": int(st.get("viewCount", 0)),
                "video_count": int(st.get("videoCount", 0)),
            })
    except Exception as e:
        return False, quota, f"channels.list: {e}"

    if not ch_rows:
        return False, quota, "Nie znaleziono kanałów — sprawdź ID"

    # Ostatnie uploady każdego kanału (do przyrostów per film)
    vid_ids_by_channel = {}
    for ch in MY_CHANNEL_IDS:
        try:
            url = ("https://www.googleapis.com/youtube/v3/playlistItems"
                   f"?part=contentDetails&playlistId=UU{ch[2:]}"
                   f"&maxResults={DASH_VIDEOS_PER_CHANNEL}"
                   f"&key={API_KEYS[key_idx[0] % len(API_KEYS)]}")
            res = requests.get(url, timeout=10).json()
            quota += 1
            if "error" not in res:
                vid_ids_by_channel[ch] = [
                    i["contentDetails"]["videoId"] for i in res.get("items", [])
                    if i["contentDetails"].get("videoId")
                ]
        except Exception as e:
            print(f"⚠️ dashboard playlistItems {ch}: {e}")

    all_vid_ids = [v for ids in vid_ids_by_channel.values() for v in ids]
    vid_rows = []
    stats_bucket = None
    if all_vid_ids:
        owner_of = {v: ch for ch, ids in vid_ids_by_channel.items() for v in ids}
        # Dedykowany worek quota — nie rusza limitu potrzebnego na szukanie filmów
        stats, q, used_new = _batch_get_stats(all_vid_ids, key_idx)
        quota += q
        stats_bucket = "batchGetStats" if used_new else "videos.list"
        for vid, s in stats.items():
            vid_rows.append({
                "video_id": vid,
                "channel_id": owner_of.get(vid, ""),
                "views": s["views"],
                "likes": s["likes"],
                "comments": s["comments"],
            })

    try:
        db.save_channel_snapshots(ch_rows)
        db.save_video_snapshots(vid_rows)
    except Exception as e:
        return False, quota, f"Zapis snapshotu: {e}"

    print(f"📊 Dashboard snapshot: {len(ch_rows)} kanałów, "
          f"{len(vid_rows)} filmów, ~{quota} quota"
          + (f" (statystyki: {stats_bucket})" if stats_bucket else ""))
    return True, quota, None


_dash_snap_lock = threading.Lock()


def _dash_snapshot_async():
    """Zleca pomiar w wątku w tle, żeby request nie czekał na YouTube.

    Blokada gwarantuje jeden pomiar naraz — bez niej kilka równoległych wejść
    na dashboard odpaliłoby kilka pomiarów i niepotrzebnie zjadło quota.
    """
    if _dash_snap_lock.locked():
        return False

    def _run():
        with _dash_snap_lock:
            try:
                ok, quota, err = _dash_take_snapshot()
                if ok:
                    db.prune_snapshots(DASH_SNAPSHOT_KEEP_DAYS)
                    _cache.pop("dashboard", None)
                else:
                    print(f"⚠️ Pomiar w tle nieudany: {err}")
            except Exception as e:
                print(f"⚠️ Pomiar w tle wyjątek: {e}")

    threading.Thread(target=_run, daemon=True).start()
    return True


@app.route('/api/dashboard/snapshot', methods=['POST'])
def dashboard_snapshot():
    """Wymusza pomiar. Wskaż tu zewnętrzny cron (np. co godzinę), żeby wykres rósł."""
    ok, quota, err = _dash_take_snapshot()
    _cache.pop("dashboard", None)
    if not ok:
        return jsonify({"ok": False, "error": err, "quota_used": quota}), 200
    try:
        db.prune_snapshots(DASH_SNAPSHOT_KEEP_DAYS)
    except Exception as e:
        print(f"⚠️ prune_snapshots: {e}")
    return jsonify({"ok": True, "quota_used": quota})


def _dash_window(latest, minutes, field):
    """Przyrost danego pola względem pomiaru sprzed 'minutes' minut.

    Zwraca None gdy nie ma jeszcze pomiaru z tamtego momentu — wtedy UI
    pokazuje "zbieram dane" zamiast kłamać zerem.
    """
    then = db.get_snapshot_at(MY_CHANNEL_IDS, minutes)
    if not then:
        return None
    total = 0
    matched = 0
    for ch_id, now_snap in latest.items():
        prev = then.get(ch_id)
        if not prev:
            continue
        total += int(now_snap[field]) - int(prev[field])
        matched += 1
    return total if matched else None


@app.route('/api/dashboard')
def get_dashboard():
    now = time.time()
    force = request.args.get("force") == "1"

    cached = _cache.get("dashboard")
    if cached and not force and now - cached[0] < DASH_CACHE_TTL:
        payload = dict(cached[1])
        payload["cached"] = True
        return jsonify(payload)

    quota_used = 0
    snap_error = None

    try:
        age = db.last_snapshot_age(MY_CHANNEL_IDS)
    except Exception as e:
        return jsonify({"error": f"Baza: {e}", "channels": []}), 200

    # Pomiar robi 4+ wywołań do YouTube po kolei. Gdy API odpowiada wolno,
    # blokowanie na nim przekraczało limit czasu workera i strona zwracała błąd.
    # Dlatego ładowanie dashboardu NIGDY nie czeka na pomiar — zleca go w tle
    # i rysuje to, co jest już w bazie. Nowy pomiar widać przy kolejnym wejściu.
    # Jedyny wyjątek: pierwsze uruchomienie, gdy w bazie nie ma jeszcze nic.
    is_first_run = age is None
    if is_first_run or force:
        ok, quota_used, snap_error = _dash_take_snapshot()
        if ok:
            try:
                db.prune_snapshots(DASH_SNAPSHOT_KEEP_DAYS)
            except Exception as e:
                print(f"⚠️ prune_snapshots: {e}")
    elif age > DASH_SNAPSHOT_MIN_INTERVAL:
        _dash_snapshot_async()

    try:
        latest = db.get_latest_channel_snapshots(MY_CHANNEL_IDS)
        series = db.get_channel_snapshot_series(MY_CHANNEL_IDS, hours=48)
        hourly = db.get_hourly_view_series(MY_CHANNEL_IDS, hours=48)
        vid_deltas_24h = db.get_video_deltas(MY_CHANNEL_IDS, 1440)
        age = db.last_snapshot_age(MY_CHANNEL_IDS)
    except Exception as e:
        return jsonify({"error": f"Baza: {e}", "channels": []}), 200

    if not latest:
        return jsonify({
            "channels": [], "snapshot_count": 0, "quota_used": quota_used,
            "error": snap_error,
            "message": "Brak pomiarów. Pierwszy snapshot powinien zrobić się sam — "
                       "odśwież stronę albo kliknij Zmierz teraz.",
        })

    # Przyrosty w oknach czasowych
    windows = {}
    for label, minutes in (("60m", 60), ("24h", 1440), ("48h", 2880), ("7d", 10080)):
        windows[label] = {
            "views": _dash_window(latest, minutes, "total_views"),
            "subs": _dash_window(latest, minutes, "subs"),
        }

    # Przyrost per godzina — różnice kolejnych punktów z serii godzinowej
    hourly_delta = []
    for i in range(1, len(hourly)):
        hourly_delta.append({
            "hour": hourly[i]["hour"],
            "views": max(hourly[i]["total_views"] - hourly[i - 1]["total_views"], 0),
        })

    # Per kanał: stan + przyrosty 24h
    then_24h = db.get_snapshot_at(MY_CHANNEL_IDS, 1440)
    channels = []
    for ch_id in MY_CHANNEL_IDS:
        snap = latest.get(ch_id)
        if not snap:
            continue
        prev = then_24h.get(ch_id)
        channels.append({
            "channel_id": ch_id,
            "title": snap.get("title") or ch_id,
            "url": f"https://www.youtube.com/channel/{ch_id}",
            "subs": int(snap["subs"]),
            "total_views": int(snap["total_views"]),
            "video_count": int(snap["video_count"]),
            "views_24h": (int(snap["total_views"]) - int(prev["total_views"])) if prev else None,
            "subs_24h": (int(snap["subs"]) - int(prev["subs"])) if prev else None,
            "taken_at": snap["taken_at"],
        })

    # Top movers — filmy z największym przyrostem wyświetleń w 24h
    movers = []
    if vid_deltas_24h:
        top_ids = sorted(vid_deltas_24h, key=lambda k: vid_deltas_24h[k]["delta"],
                         reverse=True)[:12]
        meta = {}
        try:
            meta = db.get_video_metadata_by_ids(top_ids)
        except Exception as e:
            print(f"⚠️ dashboard movers metadata: {e}")
        missing = [v for v in top_ids if v not in meta]
        if missing and API_KEYS:
            # Dociągnij tytuły/miniatury tych, których nie mamy w metadanych
            key_idx = [0]
            fetched, q = _fetch_video_details_batch(missing, key_idx)
            quota_used += q
            for v in fetched:
                meta[v["id"]] = {
                    "video_id": v["id"], "title": v["title"],
                    "thumbnail": v["thumbnail"], "duration": v["duration"],
                    "channel": v["channel"], "published": v["published"],
                }
            try:
                db.upsert_video_metadata(fetched, "dashboard")
            except Exception as e:
                print(f"⚠️ upsert dashboard movers: {e}")
        for vid in top_ids:
            d = vid_deltas_24h[vid]
            if d["delta"] <= 0:
                continue
            m = meta.get(vid) or {}
            movers.append({
                "id": vid,
                "title": m.get("title") or "(brak tytułu)",
                "channel": m.get("channel") or "",
                "thumbnail": m.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
                "url": f"https://www.youtube.com/shorts/{vid}",
                "duration": m.get("duration") or "",
                "published": m.get("published") or "",
                "views": d["views_now"],
                "delta_24h": d["delta"],
            })

    payload = {
        "channels": channels,
        "totals": {
            "subs": sum(c["subs"] for c in channels),
            "views": sum(c["total_views"] for c in channels),
            "videos": sum(c["video_count"] for c in channels),
        },
        "windows": windows,
        "hourly": hourly_delta,
        "series": series,
        "movers": movers,
        "snapshot_count": len(series),
        "snapshot_age_sec": int(age) if age is not None else None,
        "quota_used": quota_used,
        "error": snap_error,
        "cached": False,
    }
    _cache["dashboard"] = (now, payload)
    return jsonify(payload)


# ---------- Endpoint Hashtagi ----------

@app.route('/api/hashtagi')
def get_hashtagi():
    sort_by = request.args.get("sort", "viral_score")
    if sort_by not in ("count", "reach", "viral_score", "channels"):
        sort_by = "viral_score"
    min_count = max(1, int(request.args.get("min_count", 2) or 2))
    source_filter = request.args.get("source", "")   # "hashtag" / "tag" / ""
    pula_filter = request.args.get("pula", "")        # "commentary" / "ai" / "hity" / ""

    # sort_by nie wchodzi do klucza — serwer zwraca jedną kolejność, a frontend
    # sortuje u siebie. To tnie liczbę wariantów w cache'u czterokrotnie.
    cache_key = f"hashtagi_{min_count}_{source_filter}_{pula_filter}"
    now = time.time()
    cached = _cache.get(cache_key)
    if cached and now - cached[0] < HASHTAGI_CACHE_TTL:
        payload = dict(cached[1])
        payload["cached"] = True
        return jsonify(payload)

    # Strumieniowanie: agregujemy wiersz po wierszu, nigdy nie trzymając
    # całej tabeli w pamięci (pełny odczyt to było ~255 MB przy 50 tys. filmów).
    try:
        rows = db.iter_video_metadata()
    except Exception as e:
        return jsonify({"tags": [], "error": str(e), "cached": False}), 500

    if pula_filter:
        rows = (r for r in rows if r.get("source") == pula_filter)

    from collections import defaultdict

    # term_lower -> {display_variants, hashtag_vids, tag_vids, channels}
    term_data = {}

    def _get_td(lower):
        if lower not in term_data:
            term_data[lower] = {
                "dv": defaultdict(int),  # display variant -> count
                "h": {},                  # video_id -> views (hashtag source)
                "t": {},                  # video_id -> views (tag source)
                "ch": set(),
            }
        return term_data[lower]

    n_rows = 0
    for row in rows:
        n_rows += 1
        vid_id = row["video_id"]
        views = int(row.get("views") or 0)
        channel_id = row.get("channel_id") or ""
        text = (row.get("title") or "") + " " + (row.get("description") or "")

        # Źródło 1: hashtagi z title+description
        for m in _HASHTAG_RE.finditer(text):
            raw = m.group(1)
            lower = raw.lower()
            td = _get_td(lower)
            td["dv"][raw] += 1
            td["h"][vid_id] = views
            td["ch"].add(channel_id)

        # Źródło 2: tagi-metadane
        tags_raw = row.get("tags")
        if tags_raw:
            try:
                tags_list = json.loads(tags_raw) if isinstance(tags_raw, str) else (tags_raw or [])
            except Exception:
                tags_list = []
            for tag in tags_list:
                raw = (tag or "").strip()
                if not raw:
                    continue
                lower = raw.lower()
                td = _get_td(lower)
                td["dv"][raw] += 1
                td["t"][vid_id] = views
                td["ch"].add(channel_id)

    # Złóż wyniki
    results = []
    for lower, td in term_data.items():
        h_count = len(td["h"])
        t_count = len(td["t"])

        if h_count > 0 and t_count > 0:
            src = "oba"
        elif h_count > 0:
            src = "hashtag"
        else:
            src = "tag"

        if source_filter and src != source_filter:
            continue

        total_count = len({**td["h"], **td["t"]})
        if total_count < min_count:
            continue

        display = max(td["dv"], key=td["dv"].__getitem__)
        all_views = list({**td["h"], **td["t"]}.values())
        reach = sum(all_views)
        med_views = int(statistics.median(all_views)) if all_views else 0

        results.append({
            "term": lower,
            "display": display,
            "source": src,
            "count": total_count,
            "hashtag_count": h_count,
            "tag_count": t_count,
            "reach": reach,
            "median_views": med_views,
            "viral_score": med_views,
            "channels": len(td["ch"]),
            "is_generic": lower in HASHTAGI_GENERYCZNE,
        })

    # Frontend i tak sortuje po swojemu (nagłówki tabeli, metryka chmury),
    # więc serwer sortuje raz po viral_score i nie trzyma wariantu per sort.
    results.sort(key=lambda r: r["viral_score"], reverse=True)

    # Chmura pokazuje 80 tagów, tabela 300 — zwracanie wszystkich 8 tys.
    # tylko puchło w cache'u (40 wpisów × 8 tys. tagów = ~160 MB RSS).
    total_tags = len(results)
    results = results[:HASHTAGI_MAX_TAGS]

    payload = {
        "tags": results,
        "total_videos": n_rows,
        "total_tags": total_tags,
        "truncated": total_tags > len(results),
        "cached": False,
        "generyczne": sorted(HASHTAGI_GENERYCZNE),
    }
    _cache[cache_key] = (now, payload)
    return jsonify(payload)


@app.route('/api/hashtagi/videos')
def get_hashtagi_videos():
    term = (request.args.get("term") or "").lower()
    source_filter = request.args.get("source", "")  # "hashtag" / "tag" / ""
    if not term:
        return jsonify({"videos": [], "total": 0})

    try:
        rows = db.iter_video_metadata()
    except Exception as e:
        return jsonify({"videos": [], "error": str(e)}), 500

    matching = []
    for row in rows:
        text = (row.get("title") or "") + " " + (row.get("description") or "")
        found_hashtag = any(m.group(1).lower() == term for m in _HASHTAG_RE.finditer(text))

        found_tag = False
        tags_raw = row.get("tags")
        if tags_raw:
            try:
                tags_list = json.loads(tags_raw) if isinstance(tags_raw, str) else (tags_raw or [])
                found_tag = any((t or "").lower().strip() == term for t in tags_list)
            except Exception:
                pass

        if source_filter == "hashtag" and not found_hashtag:
            continue
        if source_filter == "tag" and not found_tag:
            continue
        if not source_filter and not (found_hashtag or found_tag):
            continue

        matching.append({
            "id": row["video_id"],
            "title": row.get("title") or "",
            "channel": row.get("channel") or "",
            "channel_id": row.get("channel_id") or "",
            "thumbnail": row.get("thumbnail") or f"https://i.ytimg.com/vi/{row['video_id']}/mqdefault.jpg",
            "url": f"https://www.youtube.com/shorts/{row['video_id']}",
            "views": int(row.get("views") or 0),
            "likes": int(row.get("likes") or 0),
            "published": row.get("published") or "",
            "duration": row.get("duration") or "",
            "source": row.get("source") or "",
        })

    matching.sort(key=lambda v: v["views"], reverse=True)
    return jsonify({"videos": matching[:60], "total": len(matching)})


if __name__ == '__main__':
    app.run()
