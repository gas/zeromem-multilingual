# Gate de relevancia (P3 — activo en la ruta de recall)

Índice léxico sidecar para cortar las inyecciones irrelevantes de zeromem
(baseline P0: 76.7% de tasa irrelevante, ~86% causada por 2 trazas-"imán" a
score 0.600). El detalle del baseline está en un fichero local con datos
personales (ver "Datos locales" abajo), no en este repo.

**Resultado (A/B sobre 40 turnos reales, baseline P0):** imanes 14 → 0,
inyecciones 23 → 8, evidencias R perdidas 1 (ver "Limitaciones"). Con P3 la
self-query "proyecto k7zul" ancla contra la traza "K7ZUL" (score 1.82; antes 0).

## Archivos (repo — genéricos, sin datos personales)

| archivo | qué hace |
|---|---|
| `p0_baseline.py` | Replica la inyección actual (floor 0.6, top 3, exclude_session) sobre la DB real y volca el baseline a un fichero local |
| `glossary.example.json` | Plantilla del glosario (sin datos personales) |
| `gate_core.py` | Extracción de formas + política de ánclaje (`is_anchor`) + esquema sidecar + `gate_check()` + `GateIndex` (ruta live) |
| `p1_backfill.py` | Backfill one-shot: indexa todos los turns de `zeromem.db` (SOLO LECTURA) en el sidecar. Idempotente |
| `p1_spotcheck.py` | Verifica el gate contra casos de un fichero JSON local (con turnos reales) |

## Datos locales (fuera del repo, gitignored)

Todo lo que contiene conversación o alias personales vive en
`~/.hermes/memory/zeromem-gate/`:

| fichero | qué es |
|---|---|
| `glossary.json` | Glosario real (alias → canonical); se crea copiando `glossary.example.json` |
| `p0-baseline-<fecha>.md` | Baseline con turnos reales (salida de `p0_baseline.py`) + marcado R/I con criterio |
| `mark_p0.py` | Script de marcado R/I sobre el baseline |
| `spotcheck-cases.json` | Casos del spot-check (turnos reales + expectativa) |

Sidecar: `~/.hermes/memory/zeromem-gate.db` (WAL; zeromem.db ~18 MB). Tablas:
`traces`, `forms` (inverted index form→trace, **con la clase de la forma en
esa traza**, schema v2), `glossary`, `meta` (incluye `schema_version`).
Migraciones: `open_sidecar` detecta la versión y, si es antigua, descarta
`traces`+`forms` (el sidecar es cache; `zeromem.db` es la fuente) y
`p1_backfill.py` lo reconstruye. **Nunca escribe en zeromem.db** (abre
`?mode=ro`).

## Formas superficiales

Tokens minúsculas (acentos normalizados, stopwords es+en), spans
capitalizados, `@handles`, rutas (dir+basename), session IDs
(`YYYYMMDD_HHMMSS_xxxxxx`). Cada forma tiene clase de señal:

- **high (3):** session IDs, `@handles`, rutas (dir/basename), y el
  *canonical* del glosario (alias personales: señal máxima).
- **med (2):** solo props técnicos — mayúsculas (`GPU`), dígitos
  (`R9700`, `qwen3.8`) o punto/guion (`llama.cpp`, `TASKS.md`).
- **low (1):** tokens ordinarios, **incluidas** palabras comunes
  capitalizadas por frase o por texto pegado (`Siguiente`, `Name`, `Run`) —
  no sirven de áncla.

El glosario expande alias→canonical (variantes con/sin guión, erratas
frecuentes, sinónimos cortos).

## Política de ánclaje (P2 + P3) — qué forma cuenta para el score

Las trazas-imán (textos enormes) acumulan decenas de tokens comunes y cruzan
cualquier umbral por suma. **Una forma compartida cuenta solo si es ÁNCLE**
(`is_anchor`): tiene señal (HIGH/MED) **Y** es rara (`df <= ANCHOR_DF_MAX=50`).

El cap de rareza aplica a HIGH y MED por igual: los términos del glosario
(HIGH) pueden ser tan comunes como los MED (`r9700` df=57, `qwen3.8-27b`
df=84, `radiance` df=288) y no son discriminativos — una sola áncla común ya
cruzaba el umbral sola. Las formas estructurales (session IDs, rutas,
`@handles`) son HIGH con df~1, así que pasan el cap sin problema.

### Clase máxima query/traza (P3)

La clase de señal de una forma compartida es la **máxima** entre la forma en
la query y la indexada en la traza (`anchor_weight`): el score no debe
depender del caso con que el usuario escriba el término. Sin esto, la
self-query "proyecto k7zul" (minúscula → LOW) no anclaba contra la traza
"K7ZUL" (MED) y el score quedaba 0 — el índice guarda la clase por forma en
cada traza (columna `cls`, schema v2) precisamente para poder compararlas.

La promoción (query LOW → clase de la traza) **solo vale para formas raras**
(`df <= PROMOTE_DF_MAX=10`): los términos técnicos comunes que aparecen en
casos mixtos por el corpus (`Qwen3.8` df=23 en el imán `7a1847#13`) son
vectores de imán — con promoción sin límite, la clase máxima resucitaba 3 de
los 14 turnos-imán (T6, T15, T27) sin ganar nada en R. Con el cap: imanes 0,
R-loss invariante, self-query arreglada.

```
score(traza) = Σ formas_áncla_compartidas (clase_máxima / log(2 + df))
```

donde `df` = nº de trazas que contienen la forma (rareza: cuanto más rara,
más pesa). **Umbral de corte: `gate_score < 0.5` → descartar.**

## Integración en el plugin (P2)

En `hermes/zeromem/__init__.py`, entre el floor vectorial y el formateo:
`_apply_gate()` descarta un candidato si `gate_score < gate_threshold` (0.5)
**y** `score_vectorial < gate_escape_score` (0.85, escape suave para no
sobre-bloquear un match fuerte). El gate es **opt-in** (`gate_enabled`) y
**degrada a off ante cualquier fallo**: nunca rompe el recall. La sync del
sidecar es incremental (`GateIndex.sync_from`) y solo-lectura sobre
`zeromem.db`; el glosario se re-sincroniza cuando cambia el mtime del JSON.
La conexión del sidecar se abre con `check_same_thread=False`: el recall vivo
corre en el hilo daemon de prefetch (`zeromem-prefetch`), que reutiliza la
conexión creada en el hilo principal al arrancar; el acceso se serializa con
el lock del plugin (`_gate_lock`).

Config (`~/.hermes/memory/zeromem.json`):

| clave | default | qué hace |
|---|---|---|
| `gate_enabled` | `false` | activa/desactiva el gate |
| `gate_threshold` | `0.5` | umbral de corte (gate_score) |
| `gate_escape_score` | `0.85` | escape vectorial (si el match es fuerte, pasa sin gate) |
| `gate_db` | `<dir>/zeromem-gate.db` | sidecar |
| `gate_glossary` | `<dir>/glossary.json` | glosario |
| `gate_no_evidence` | `false` | si el gate corta todo, devolver un mensaje explícito |
| `gate_max_class` | `true` | P3: clase máxima query/traza (asimetría de mayúsculas). `false` = comportamiento P2 |
| `gate_promote_df_max` | `10` | P3: df máximo para promover la clase por diferencia de caso |
| `gate_log` | `true` | P4: telemetría por recall en `gate-log.jsonl` (revisión posterior de efectividad) |
| `gate_log_path` | `<dir>/gate-log.jsonl` | P4: ruta del log de telemetría |

## Limitaciones

1. **Paráfrasis (1 caso, T20):** "OPCIÓN2" (query) → forma `opci`, que no
   coincide con "opciones" (evidencia). Palabra común (LOW) y sin áncla rara
   compartida: **irreparable léxicamente** — el gate es un filtro de
   superficie, no semántico. Se acepta y se reporta como AVISO.
   El NER español no la cierra ("opciones" es un sustantivo común, no una
   entidad): solo una capa semántica (VSA/hibridación vectorial en el gate)
   la resolvería.

## Estado y siguiente paso

- [x] P0: baseline + marcado (tasa irrelevante 76.7%)
- [x] P1: esqueleto — extracción, glosario, sidecar, backfill, spot-check
- [x] P2: integración en `_recall_block()` (opt-in, escape vectorial, sync
      incremental), cap de rareza en HIGH/MED, `GateIndex` en vivo. A/B:
      imanes 14→0, inyecciones 23→8, R perdidas 1.
- [x] P3: clase máxima query/traza (asimetría de mayúsculas): columna `cls`
      en `forms` (schema v2 + migración), `anchor_weight` con promoción solo
      en formas raras (cap 10). A/B 40 turnos: imanes 0 (sin cap resucitaban
      T6/T15/T27), R-loss invariante (1), self-query real 0.00 → 1.82.
      Reversible: `gate_max_class: false`.
- [x] P4: re-medición sobre un batch NUEVO de 40 turnos (fuera del sample P0,
      dominado por una sesión larga del dominio real). 30 candidatas
      (3 R / 27 I): inyectadas 6 (2 R / 4 I) → tasa irrelevante post-gate
      66.7% (P0: 76.7%), inyecciones/turno 0.15 (P0: 0.75), falso-bloqueo 1.
      Los 2 imanes siguen apareciendo en 27 candidatas y el gate los corta a
      todos. Las 4 I restantes son una sola áncla MED común cruzando el
      umbral a solas (df 6–39: `llm`, `oom`, `clip`, `amd`); el único falso-
      bloqueo es `stilldeadcode` (df=30) clasificada LOW → candidata a
      glosario. Opción P4a (sin aplicar; exige re-medir ambos batch):
      `ANCHOR_DF_MAX` 50→25 cortaría 2 de las 4 I sin tocar las 2 R.
- [x] P4b: telemetría live — `explain_candidates` (score + desglose de
      ánclas, misma implementación que `score_candidates`) y `_gate_log`:
      una línea JSONL por recall real en `gate-log.jsonl` (query recortada a
      400c, sesión de origen, y por candidata vec/gate/ánclas/pasó). Nunca
      rompe el recall (cualquier fallo se traga); desactivable con
      `gate_log: false`. Para decidir P4a con tráfico real en vez de replays:
      usar hilos normales, y después generar el reporte revisable
      ([R]/[I] vacíos) con `gate_report.py` (vive fuera del repo: el log
      contiene texto de las queries).
- [x] FIX (01-11): conexión del sidecar con `check_same_thread=False` (era
      `True`). El prefetch corre en un hilo daemon y compartía la conexión
      creada en el hilo principal → `sqlite3.ProgrammingError` en cada recall
      vivo: el gate caía a passthrough (sin filtrar) y no dejaba telemetría
      (el crash precedía a `_gate_log`). El plugin ya serializa con `_gate_lock`;
      se alinea con el docstring de `GateIndex`.
- [ ] Valorar `gate_no_evidence` por defecto (hoy no hay código que lo
      necesite: se decide por observación en uso real).
- [ ] (Diferido) Capa semántica para la paráfrasis T20: VSA en el gate.

## Ejecución

```bash
PY=<venv-con-zeromem>/bin/python
$PY p1_backfill.py     # reindexa todo (idempotente)
$PY p1_spotcheck.py    # verifica con los casos locales
```
