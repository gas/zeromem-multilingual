"""P1 — Núcleo del gate léxico (esqueleto, Python; se portará a Rust en P2).

Componentes:
  1. Extracción de "formas superficiales" de un texto (tokens, propiops,
     @handles, rutas, session IDs) + expansión por glosario (alias -> canonical).
  2. Sidecar SQLite `zeromem-gate.db` (junto a zeromem.db): índice invertido
     form -> trace, glosario y meta. NUNCA toca zeromem.db (solo lectura).
  3. gate_check(): dado un texto de consulta, puntúa las trazas por formas
     compartidas (peso de clase / rareza df) y devuelve top_k.

El gate (P2) se colocará entre el floor vectorial y el formateo de
`_recall_block()`: si score_vectorial < ESCAPE (0.85) y la traza no pasa el
gate léxico -> se descarta. Aquí solo preparamos el índice y el puntaje.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from pathlib import Path


def _strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s)
                   if unicodedata.category(c) != "Mn")


# ---------------------------------------------------------------------------
# Stopwords (es + en), suficientes para texto conversacional.
# ---------------------------------------------------------------------------
STOPWORDS = frozenset(_strip_accents(w) for w in """
a al algo alguno alguna algunas algunos así también tanto tan te ten tenga tengo
tiene tienen toda todas todo todos tras tres tu tus una unas uno unos usted uso muy
más me mi mis modo mucho muchos nada ni no nos nosotros nuestra nuestras nuestro
nuestros o os otra otras otro otros para parte poco puedes pueden por porque puede
pero que quien quienes cual se sea somos son soy su sus tal tales ti tiempo tras
de del la las lo le les es era eran está están estaba estaban estamos estuvo
esta este estas estos estoy estar está estás están estando sido
hace hacer hecha hecho hago haga haber hay haya había hasta hacia cada cosa cosas
vez veces tipo forma misma mismo mismas mismos solo sólo misma misma
cuando ahora eso dos cuatro cinco seis primera primero segunda segundo antes
después luego siempre nunca jamás aquí allí ahí donde dentro fuera bajo menos
entre misma misma muchas mucha
the and for with this that from have has had was were are is be been being you your
they them their what when where which who how not but all can could would should may
might will just like get got one two also about into over after before between out
off up down very too so then than there here now yes no ok okay yeah please pls
it its this that these those then still even ever never always since until while
during without within upon among against although though both each few more most
some such only own same well back do does did done having he her hers him his i if
in under we whom why or nor yet as at by
""".split())

RE_TOKEN = re.compile(r"[a-z0-9][a-z0-9._\-]{1,}")
RE_PROP = re.compile(r"\b[A-Z][a-zA-Z0-9._\-]{2,}")
RE_HANDLE = re.compile(r"@([A-Za-z][A-Za-z0-9_\-]{1,})")
RE_PATH = re.compile(r"(?<![\w/])/[A-Za-z0-9_\-./]{3,}")
RE_SESSION = re.compile(r"\b(\d{8}_\d{6}_[0-9a-f]{6})\b")

CLASS_HIGH, CLASS_MED, CLASS_LOW = 3, 2, 1
CLASS_BY_NAME = {"high": CLASS_HIGH, "med": CLASS_MED, "low": CLASS_LOW}

# Política de ánclaje (P2): qué formas compartidas cuentan para el score del gate.
# Las trazas-imán (textos enormes) acumulan decenas de tokens comunes y cruzan
# cualquier umbral por suma. Una forma cuenta si tiene señal (HIGH/MED) Y es
# RARA (df <= ANCHOR_DF_MAX). El cap de rareza se aplica a HIGH y MED: los
# términos HIGH del glosario pueden ser comunes (r9700 df=57, qwen3.8-27b
# df=84, radiance df=288) y no son discriminativos — una sola áncla común ya
# cruzaba el umbral sola. Las formas estructurales (session IDs, rutas,
# @handles) son HIGH con df~1, así que pasan el cap sin problema.
#   - HIGH/MED con df <= ANCHOR_DF_MAX: cuentan (peso = clase / log(2+df)).
#   - HIGH/MED con df >  ANCHOR_DF_MAX: no cuentan (término de dominio común).
#   - LOW (tokens ordinarios, incluidas palabras comunes capitalizadas por
#     inicio de frase o por texto pegado: "Siguiente", "Name"): no cuentan.
ANCHOR_DF_MAX = 50
# P3 — Promoción por asimetría de mayúsculas: si la query tiene una forma en
# LOW pero la traza la indexó como MED/HIGH (mismo término, otro caso:
# "k7zul" vs "K7ZUL"), se promueve a la clase de la traza... pero SOLO para
# formas raras (df <= PROMOTE_DF_MAX). Los términos técnicos comunes que
# aparecen en casos mixtos por el corpus (Qwen3.8 df=23 en el imán
# 7a1847#13) son vectores de imán: promoverlos resucitaba el turno T15.
PROMOTE_DF_MAX = 10


def is_anchor(cls: int, df: int) -> bool:
    """Una forma compartida cuenta para el score del gate si es áncla.

    Señal (clase HIGH/MED) Y rareza (df <= ANCHOR_DF_MAX). Ver la política de
    ánclaje arriba: el cap de rareza aplica a HIGH y MED por igual, porque los
    términos del glosario (HIGH) pueden ser tan comunes como los MED.
    """
    if cls >= CLASS_MED:
        return df <= ANCHOR_DF_MAX
    return False


def anchor_weight(cls_query: int, cls_trace: int, df: int,
                  max_class: bool = True,
                  promote_df_max: int = PROMOTE_DF_MAX) -> int | None:
    """Clase efectiva de una forma compartida, o None si no es áncla.

    P3 (clase máxima): la clase de señal es la MÁXIMA entre la forma en la
    query y la forma indexada en la traza — el score no debe depender del caso
    con que el usuario escriba el término ("k7zul" minúscula debe anclar contra
    la traza "K7ZUL"). La promoción (query LOW -> clase de la traza) solo vale
    para formas raras (df <= promote_df_max): los términos comunes en casos
    mixtos son vectores de imán (ver PROMOTE_DF_MAX).
    """
    cls_eff = cls_query
    if max_class and cls_trace > cls_query and df <= promote_df_max:
        cls_eff = cls_trace
    if not is_anchor(cls_eff, df):
        return None
    return cls_eff


def _is_technical_prop(word: str) -> bool:
    """Propietario técnico real vs palabra común capitalizada.

    TÉCNICO (med): GPU (mayúsculas), R9700/Qwen3.8-27B (dígitos),
    llama.cpp/TASKS.md (punto/guion).
    ORDINARIO (low): Siguiente, Name, Run — capitalizadas por frase o por
    texto pegado, sin rasgo técnico. Los nombres propios importantes del
    usuario van por glosario (alias -> canonical, clase high).
    """
    return (any(ch.isdigit() for ch in word)
            or any(ch in ".-_" for ch in word)
            or (len(word) >= 3 and word.isupper()))


@dataclass
class Form:
    value: str  # normalizada (lowercase)
    cls: int = CLASS_LOW  # peso por clase de señal


def _add(forms: dict[str, Form], value: str, cls: int) -> None:
    value = value.lower().strip("._-")
    if not value or len(value) < 3 or value in STOPWORDS:
        return
    if value in forms:
        forms[value].cls = max(forms[value].cls, cls)
    else:
        forms[value] = Form(value, cls)


def extract_forms(text: str, glossary: dict[str, str] | None = None) -> dict[str, Form]:
    """Extrae formas superficiales de un texto.

    glossary: alias(lowercase) -> canonical(lowercase). Cada forma encontrada
    que sea alias añade también su canonical (clase med).
    """
    forms: dict[str, Form] = {}
    low = _strip_accents(text.lower())

    for m in RE_SESSION.finditer(low):
        _add(forms, m.group(1), CLASS_HIGH)
    for m in RE_HANDLE.finditer(low):
        _add(forms, m.group(1), CLASS_HIGH)
    for m in RE_PATH.finditer(low):
        parts = [p for p in m.group(0).strip("/").split("/") if p and p != "~"]
        if len(parts) >= 2:
            _add(forms, f"{parts[-2]}/{parts[-1]}", CLASS_HIGH)
            _add(forms, parts[-1],
                 CLASS_MED if _is_technical_prop(parts[-1]) else CLASS_LOW)
        elif parts:
            _add(forms, parts[0],
                 CLASS_MED if _is_technical_prop(parts[0]) else CLASS_LOW)
    for m in RE_PROP.finditer(text):  # sobre el original: solo spans capitalizados
        # técnico (GPU, R9700, llama.cpp) -> med; palabra común capitalizada
        # (Siguiente, Name) -> low: no debe servir de áncla (ver is_anchor).
        _add(forms, m.group(0), CLASS_MED if _is_technical_prop(m.group(0)) else CLASS_LOW)
    for m in RE_TOKEN.finditer(low):
        _add(forms, m.group(0), CLASS_LOW)

    if glossary:
        for value in list(forms):
            canon = glossary.get(value)
            if canon and canon != value:
                _add(forms, canon, CLASS_HIGH)  # alias personales: señal máxima
    return forms


# ---------------------------------------------------------------------------
# Sidecar
# ---------------------------------------------------------------------------
SCHEMA_VERSION = 2
SCHEMA = """
CREATE TABLE IF NOT EXISTS traces (
  trace_id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  session_turn INTEGER NOT NULL,
  n_forms INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS traces_session ON traces(session_id);
CREATE TABLE IF NOT EXISTS forms (
  form TEXT NOT NULL,
  trace_id TEXT NOT NULL,
  cls INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY (form, trace_id)
);
CREATE INDEX IF NOT EXISTS forms_form ON forms(form);
CREATE TABLE IF NOT EXISTS glossary (
  alias TEXT PRIMARY KEY,
  canonical TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def open_sidecar(path: str | Path, check_same_thread: bool = False) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), check_same_thread=check_same_thread)
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Migración por versión (idempotente).

    v1 -> v2: la tabla forms gana la columna cls (clase de la forma EN ESA
    traza; P3, clase máxima query/traza). El sidecar es una cache
    reconstruible (zeromem.db es la fuente, nunca se toca): se descartan
    traces+forms y se reindexa (sync_from / p1_backfill.py).
    """
    row = conn.execute(
        "SELECT value FROM meta WHERE key='schema_version'").fetchone()
    version = int(row[0]) if row else 0
    if version >= SCHEMA_VERSION:
        return
    conn.execute("DROP TABLE IF EXISTS forms")
    conn.execute("DROP TABLE IF EXISTS traces")
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT INTO meta (key, value) VALUES ('schema_version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(SCHEMA_VERSION),))
    conn.commit()


def load_glossary(conn: sqlite3.Connection, glossary_path: str | Path) -> dict[str, str]:
    data = json.loads(Path(glossary_path).read_text(encoding="utf-8"))
    rows: list[tuple[str, str]] = []
    for canonical, aliases in data["glossary"].items():
        for alias in {canonical, *aliases}:
            alias = _strip_accents(alias.lower().strip())
            if len(alias) >= 3:
                rows.append((alias, _strip_accents(canonical.lower().strip())))
    conn.executemany(
        "INSERT INTO glossary (alias, canonical) VALUES (?, ?) "
        "ON CONFLICT(alias) DO UPDATE SET canonical=excluded.canonical",
        rows,
    )
    conn.commit()
    return {a: c for a, c in rows}


def upsert_trace(conn: sqlite3.Connection, session_id: str, session_turn: int,
                 forms: dict[str, Form]) -> None:
    trace_id = f"{session_id}#{session_turn}"
    conn.execute("DELETE FROM forms WHERE trace_id = ?", (trace_id,))
    conn.execute("DELETE FROM traces WHERE trace_id = ?", (trace_id,))
    conn.execute(
        "INSERT INTO traces (trace_id, session_id, session_turn, n_forms) VALUES (?,?,?,?)",
        (trace_id, session_id, session_turn, len(forms)),
    )
    conn.executemany(
        "INSERT INTO forms (form, trace_id, cls) VALUES (?, ?, ?)",
        [(f.value, trace_id, f.cls) for f in forms.values()],
    )


# ---------------------------------------------------------------------------
# Consulta
# ---------------------------------------------------------------------------
@dataclass
class GateHit:
    trace_id: str
    score: float
    matched: list[str]


def gate_check(conn: sqlite3.Connection, query_text: str,
               top_k: int = 3, max_class: bool = True,
               promote_df_max: int = PROMOTE_DF_MAX) -> list[GateHit]:
    """Puntúa trazas por formas-áncla compartidas con la consulta.

    score = sum over formas compartidas que sean ÁNCLE (ver is_anchor) de
    (peso_clase / log(2 + df)). df = nº de trazas que contienen la forma
    (rareza: cuanto más rara, más pesa). La clase de señal es la máxima entre
    la forma en la query y la indexada en la traza (P3, ver anchor_weight).
    Devuelve top_k con score > 0.
    """
    glossary = dict(conn.execute("SELECT alias, canonical FROM glossary"))
    qforms = extract_forms(query_text, glossary)
    df: dict[str, int] = {}
    rows = conn.execute(
        "SELECT f.form, COUNT(*) FROM forms f GROUP BY f.form"
    ).fetchall()
    for form, n in rows:
        df[form] = n

    scores: dict[str, float] = {}
    matched: dict[str, list[str]] = {}
    for value in qforms:
        r = conn.execute(
            "SELECT trace_id, cls FROM forms WHERE form = ?", (value,)
        ).fetchall()
        if not r:
            continue
        n = df[value]
        for trace_id, cls_trace in r:
            w_cls = anchor_weight(qforms[value].cls, cls_trace, n,
                                  max_class, promote_df_max)
            if w_cls is None:
                continue
            scores[trace_id] = scores.get(trace_id, 0.0) + w_cls / math.log(2 + n)
            matched.setdefault(trace_id, []).append(value)
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])[:top_k]
    return [GateHit(tid, sc, matched.get(tid, [])) for tid, sc in ranked]


# ---------------------------------------------------------------------------
# P2 — GateIndex: sidecar en vivo para la ruta de recall del plugin
# ---------------------------------------------------------------------------
class GateIndex:
    """Sidecar para la ruta live (P2).

    - ``sync_from(db)``: reconciliación incremental con zeromem.db (SIEMPRE
      solo lectura): indexa los turns nuevos y elimina las trazas de sesiones
      olvidadas / borradas. Barato cuando no hay turns nuevos.
    - ``score_candidates(query, trace_ids)``: score de las trazas candidatas
      concretas (las que devolvió el recall), misma fórmula que ``gate_check``.
    - Glosario: el JSON es la fuente de verdad; la tabla del sidecar se
      re-sincroniza cuando el mtime del archivo cambia.

    Hilo: una sola conexión con ``check_same_thread=False``; el plugin serializa
    el acceso con su propio lock.
    """

    def __init__(self, sidecar_path: str | Path,
                 glossary_path: str | Path | None = None,
                 max_class: bool = True,
                 promote_df_max: int = PROMOTE_DF_MAX) -> None:
        self._sidecar = Path(sidecar_path)
        self._glossary_path = Path(glossary_path) if glossary_path else None
        self._max_class = max_class
        self._promote_df_max = promote_df_max
        self._conn: sqlite3.Connection | None = None
        self._glossary: dict[str, str] = {}
        self._df: dict[str, int] | None = None
        self._df_count = -1

    def _connect(self) -> sqlite3.Connection:
        if self._conn is None:
            self._sidecar.parent.mkdir(parents=True, exist_ok=True)
            self._conn = open_sidecar(self._sidecar, check_same_thread=False)
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._glossary = dict(self._conn.execute(
                "SELECT alias, canonical FROM glossary"))
        return self._conn

    def sync_glossary(self) -> None:
        """Re-sincroniza la tabla glossary si el JSON cambió (mtime)."""
        conn = self._connect()
        if self._glossary_path is None or not self._glossary_path.exists():
            return
        mtime = f"{self._glossary_path.stat().st_mtime:.6f}"
        row = conn.execute(
            "SELECT value FROM meta WHERE key='glossary_mtime'").fetchone()
        if row is None or row[0] != mtime:
            self._glossary = load_glossary(conn, self._glossary_path)
            conn.execute(
                "INSERT INTO meta (key, value) VALUES ('glossary_mtime', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (mtime,))
            conn.commit()

    def sync_from(self, db_path: str | Path, max_new: int = 500) -> tuple[int, int]:
        """Reconcilia el sidecar con zeromem.db (solo lectura).

        Devuelve ``(nuevas_indexadas, stale_eliminadas)``. Con ``max_new`` se
        limita el coste de cada llamada (converge: lo pendiente se indexa en
        llamadas sucesivas).
        """
        import time as _time
        conn = self._connect()
        self.sync_glossary()
        try:
            src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        except sqlite3.OperationalError:
            _time.sleep(0.05)  # zeromem.db en write: reintentar una vez
            src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            rows = src.execute(
                "SELECT session_id, session_turn, text FROM turns "
                "ORDER BY session_id, session_turn").fetchall()
        finally:
            src.close()
        have = set(conn.execute("SELECT session_id, session_turn FROM traces"))
        n_new = 0
        for sid, turn, text in rows:
            if (sid, turn) in have or n_new >= max_new:
                continue
            forms = extract_forms(text or "", self._glossary)
            if forms:
                upsert_trace(conn, sid, turn, forms)
                n_new += 1
        src_set = {(sid, turn) for sid, turn, _ in rows}
        n_stale = 0
        for sid, turn in have - src_set:
            tid = f"{sid}#{turn}"
            conn.execute("DELETE FROM forms WHERE trace_id = ?", (tid,))
            conn.execute("DELETE FROM traces WHERE trace_id = ?", (tid,))
            n_stale += 1
        conn.commit()
        return n_new, n_stale

    def score_candidates(self, query: str,
                         trace_ids: list[str]) -> dict[str, float]:
        """Score del gate para trazas candidatas concretas (ver gate_check)."""
        return {tid: info[0]
                for tid, info in self.explain_candidates(query, trace_ids).items()}

    def explain_candidates(self, query: str,
                           trace_ids: list[str]) -> dict[str, tuple[float, list]]:
        """Score + desglose de ánclas por traza candidata (P4: telemetría).

        Devuelve `{tid: (score, [(form, cls_query, cls_trace, df, peso), ...])}`
        con las ánclas ordenadas por peso descendente. Mismo criterio de
        puntuación que `score_candidates` (una sola implementación).
        """
        if not trace_ids:
            return {}
        conn = self._connect()
        qforms = extract_forms(query, self._glossary)
        if not qforms:
            return {tid: (0.0, []) for tid in trace_ids}
        df = self._df_cached()
        by_trace: dict[str, dict[str, int]] = {}
        ph = ",".join("?" * len(trace_ids))
        for tid, form, cls_trace in conn.execute(
                f"SELECT trace_id, form, cls FROM forms WHERE trace_id IN ({ph})",
                trace_ids):
            by_trace.setdefault(tid, {})[form] = cls_trace
        out: dict[str, tuple[float, list]] = {}
        for tid in trace_ids:
            s = 0.0
            anchors: list = []
            fmap = by_trace.get(tid)
            if fmap:
                for value, f in qforms.items():
                    cls_trace = fmap.get(value)
                    if cls_trace is None:
                        continue
                    n = df.get(value)
                    if not n:
                        continue
                    w_cls = anchor_weight(f.cls, cls_trace, n, self._max_class,
                                          self._promote_df_max)
                    if w_cls is not None:
                        w = w_cls / math.log(2 + n)
                        s += w
                        anchors.append((value, f.cls, cls_trace, n, w))
            anchors.sort(key=lambda a: -a[4])
            out[tid] = (s, anchors)
        return out

    def _df_cached(self) -> dict[str, int]:
        conn = self._connect()
        count = conn.execute("SELECT COUNT(*) FROM forms").fetchone()[0]
        if self._df is None or count != self._df_count:
            self._df = dict(conn.execute(
                "SELECT form, COUNT(*) FROM forms GROUP BY form"))
            self._df_count = count
        return self._df
