#!/usr/bin/env python3
"""P0 baseline para el gate de relevancia (zeromem-gate).

Reproduce EXACTAMENTE lo que el plugin inyectaba por auto-inject
(`_recall_block`): query del turno -> exclude_session -> floor 0.6 -> top 3,
sobre los N turnos de usuario más recientes (excluyendo la sesión actual).

El dueño marca cada evidencia [R]elevantes / [I]rrelevantes en el markdown
generado. La tasa de irrelevante es la métrica de partida del gate.

Uso:
  <venv-con-zeromem>/bin/python scripts/gate/p0_baseline.py [--n 40] [--db ...]
Salida: ~/.hermes/memory/zeromem-gate/p0-baseline-<fecha>.md (fuera del repo;
contiene turnos reales)
"""
import argparse
import datetime as dt
import json
import sqlite3
from pathlib import Path

import zeromem

REPO = Path(__file__).resolve().parents[2]
# La salida (baseline con turnos reales) vive FUERA del repo:
DATA_DIR = Path.home() / ".hermes" / "memory" / "zeromem-gate"
DEFAULT_DB = Path.home() / ".hermes" / "memory" / "zeromem.db"
DEFAULT_MODELS = Path.home() / ".hermes" / "memory" / "zeromem-models"
CFG = Path.home() / ".hermes" / "memory" / "zeromem.json"


def load_cfg() -> dict:
    if CFG.exists():
        try:
            return json.loads(CFG.read_text())
        except ValueError:
            pass
    return {}


def clip(text: str, n: int) -> str:
    text = (text or "").replace("\n", " ")
    return text if len(text) <= n else text[:n] + "…"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--models", default=str(DEFAULT_MODELS))
    ap.add_argument("--exclude-session", default="", help="sesión a excluir (la actual)")
    args = ap.parse_args()

    cfg = load_cfg()
    floor = float(cfg.get("recall_min_score", 0.6))
    max_items = int(cfg.get("recall_max_items", 3))

    # turnos de usuario recientes (la query de prefetch es el texto del turno)
    con = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    q = "SELECT session_id, session_turn, speaker, text, ts FROM turns WHERE speaker='user'"
    if args.exclude_session:
        q += " AND session_id != ?"
    rows = con.execute(q + " ORDER BY ts DESC LIMIT ?", (args.exclude_session, args.n)
                       if args.exclude_session else (args.n,)).fetchall()
    con.close()
    rows = list(reversed(rows))  # orden cronológico para leer como historial

    mem = zeromem.ZeroMem(args.db, use_model=True, model_cache_dir=args.models)
    stats = mem.stats()

    out = []
    out.append("# P0 baseline — recall de zeromem (pre-gate)\n")
    out.append(f"- Generado: {dt.date.today()}")
    out.append(f"- DB: {args.db} (embedder {stats.get('embedder')}, "
               f"{stats.get('turns')} turns / {stats.get('sessions')} sessions)")
    out.append(f"- Regla de inyección replicada: floor {floor}, top {max_items}, "
               f"exclude_session activo")
    out.append("- Marca cada evidencia: `[R]` relevante, `[I]` irrelevante. "
               "Si no hubo inyección, marca `[N]` en la línea de inyección.\n")
    out.append("---\n")

    n_items = 0
    n_injected = 0
    for i, (sid, sturn, speaker, text, ts) in enumerate(rows, 1):
        # misma limpieza que hace el wrapper al ingest (aprox: el texto ya está limpio en la DB)
        try:
            res = mem.query(text, None, sid)
        except Exception as e:  # noqa: BLE001
            out.append(f"### Turno {i}/{len(rows)} — {sid} #{sturn} — ERROR: {e}\n")
            continue
        ev = [e for e in res.get("evidence", []) if float(e.get("score", 0.0)) >= floor]
        ev = ev[:max_items]
        when = dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
        out.append(f"### Turno {i}/{len(rows)} — {sid} #{sturn} ({when})")
        out.append(f"> {clip(text, 250)}\n")
        if not ev:
            out.append(f"- [N] Inyección: **ninguna** (nada pasaba el floor {floor})\n")
            out.append("---\n")
            continue
        n_injected += 1
        out.append(f"- [ ] Inyección: {len(ev)} evidencia(s)")
        for j, e in enumerate(ev, 1):
            n_items += 1
            out.append(
                f"  - [ ] E{j} (score {float(e.get('score', 0)):.3f}, {e.get('role')}, "
                f"sesión {e.get('session_id')} #{e.get('session_turn')}, "
                f"{e.get('speaker')}): {clip(e.get('text', ''), 300)}"
            )
        out.append("\n---\n")

    out.append(f"## Resumen\n- Turnos analizados: {len(rows)}")
    out.append(f"- Turnos con inyección: {n_injected} ({100 * n_injected // max(len(rows), 1)}%)")
    out.append(f"- Evidencias a marcar: {n_items}\n")

    dest = DATA_DIR / f"p0-baseline-{dt.date.today()}.md"
    dest.write_text("\n".join(out))
    print(f"OK: {dest} ({len(rows)} turnos, {n_items} evidencias, {n_injected} inyecciones)")


if __name__ == "__main__":
    main()
