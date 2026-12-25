#!/usr/bin/env python3
"""P1 — Spot-check del gate contra casos locales.

Los casos (texto real de turnos + expectativa) NO viven en el repo: van en
`~/.hermes/memory/zeromem-gate/spotcheck-cases.json` (junto al glosario y al
baseline, todos gitignored). Formato:

    {"cases": [{"name": "...", "text": "texto del turno", "expect": "esperativa"}]}

Uso:
    p1_spotcheck.py [--sidecar ...] [--cases ...] [--top 3]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gate_core import gate_check, open_sidecar  # noqa: E402

DEFAULT_SIDECAR = Path.home() / ".hermes/memory/zeromem-gate.db"
DEFAULT_CASES = Path.home() / ".hermes/memory/zeromem-gate/spotcheck-cases.json"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sidecar", default=str(DEFAULT_SIDECAR))
    ap.add_argument("--cases", default=str(DEFAULT_CASES))
    ap.add_argument("--top", type=int, default=3)
    args = ap.parse_args()

    cases_path = Path(args.cases)
    if not cases_path.exists():
        print(
            f"Sin casos en {cases_path}. Crea el fichero (formato en el docstring) "
            "con los turnos reales a verificar y re-ejecuta.",
            file=sys.stderr,
        )
        return 1
    cases = json.loads(cases_path.read_text(encoding="utf-8"))["cases"]

    conn = open_sidecar(args.sidecar)
    for case in cases:
        name, text, expect = case["name"], case["text"], case.get("expect", "")
        print(f"\n=== {name}\n    {expect}")
        print(f"    Q: {text[:100]}{'…' if len(text) > 100 else ''}")
        hits = gate_check(conn, text, top_k=args.top)
        if not hits:
            print("    -> sin hits (gate: nada que inyectar)")
        for h in hits:
            print(f"    -> {h.score:7.3f}  {h.trace_id}  match: {', '.join(h.matched[:6])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
