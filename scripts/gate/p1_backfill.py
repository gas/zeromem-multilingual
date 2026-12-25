#!/usr/bin/env python3
"""P1 — Backfill one-shot: indexa todos los turns de zeromem.db en el sidecar.

- zeromem.db se abre SOLO LECTURA (uri mode=ro).
- Sidecar: ~/.hermes/memory/zeromem-gate.db (o --sidecar para tests).
- Idempotente: re-ejecutar reindexa todo (DELETE+INSERT por traza).
- Carga el glosario semilla en la tabla glossary.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gate_core import (  # noqa: E402
    extract_forms, gate_check, load_glossary, open_sidecar, upsert_trace,
)

DEFAULT_DB = Path.home() / ".hermes/memory/zeromem.db"
DEFAULT_SIDECAR = Path.home() / ".hermes/memory/zeromem-gate.db"
# El glosario con alias personales vive FUERA del repo (gitignored);
# `glossary.example.json` es la plantilla sin datos.
DEFAULT_GLOSSARY = Path.home() / ".hermes/memory/zeromem-gate/glossary.json"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--sidecar", default=str(DEFAULT_SIDECAR))
    ap.add_argument("--glossary", default=str(DEFAULT_GLOSSARY))
    ap.add_argument("--limit", type=int, default=0, help="solo N turns (tests)")
    args = ap.parse_args()

    src = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    conn = open_sidecar(args.sidecar)
    glossary = load_glossary(conn, args.glossary)
    print(f"glosario: {len(glossary)} alias -> canonical")

    rows = src.execute(
        "SELECT session_id, session_turn, speaker, text FROM turns "
        "ORDER BY session_id, session_turn"
    ).fetchall()
    if args.limit:
        rows = rows[: args.limit]
    n = 0
    for session_id, session_turn, _speaker, text in rows:
        forms = extract_forms(text or "", glossary)
        if forms:
            upsert_trace(conn, session_id, session_turn, forms)
            n += 1
    conn.commit()

    stats = conn.execute("SELECT COUNT(*), SUM(n_forms) FROM traces").fetchone()
    top = conn.execute(
        "SELECT f.form, COUNT(*) FROM forms f GROUP BY f.form ORDER BY 2 DESC LIMIT 15"
    ).fetchall()
    print(f"trazas indexadas: {stats[0]} (de {len(rows)} turns), formas totales: {stats[1]}")
    print("top formas por df (las más comunes — el gate las ignora por rareza):")
    for form, n_df in top:
        print(f"  {n_df:4d}  {form}")
    src.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
