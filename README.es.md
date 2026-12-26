> **🌐 Fork multilingüe** — usa por defecto el embedder `intfloat/multilingual-e5-small`
> (ES/EN + ~100 idiomas) en lugar del `bge-small-en-v1.5` (solo inglés) del upstream.
> Release actual: **v0.4.4** · Docs: [English](README.md) · [Español](README.es.md) ·
> Fork de [ptaranat/zeromem](https://github.com/ptaranat/zeromem)
>
> **Además del upstream (0.4.3):**
> - **Gate de relevancia léxica (opt-in)** — un índice léxico sidecar que corta
>   las inyecciones de prefetch poco relevantes antes de que consuman tokens
>   (A/B de 40 turnos: 23 → 8 inyecciones, 1 acierto relevante perdido).
> - **Publicado como `zeromem-multilingual` en PyPI** — el plugin de Hermes
>   instala la dependencia automáticamente; el uso Python standalone es un
>   `uv add zeromem-multilingual`.
> - **`zeromem.Embedder` standalone** — `id()` / `dim()` / `embed()` con el
>   modelo y la normalización exactos del store, para herramientas que deben
>   emitir vectores compatibles sin handle del store.
> - **Migración in situ de stores** — `scripts/strip_room_context_backfill.py`
>   limpia bloques de room-context legacy y re-embedea stores existentes al
>   embedder actual, sin pasos manuales.

# zeromem

Implementación en Rust de Zero-Mem (Xiao et al., [arXiv:2607.29377](https://arxiv.org/abs/2607.29377)):
memoria de agente donde cada operación fuera de la respuesta final hace cero
llamadas LLM y consume cero tokens. Los turnos de conversación crudos son la fuente
de verdad; la recuperación es una búsqueda estructurada sobre ellos, no resúmenes generados.

Se distribuye como crate de Rust, un CLI `zm`, un módulo Python (PyO3) y un plugin de
proveedor de memoria para [Hermes Agent](https://github.com/NousResearch/hermes-agent).

> **Embedder por defecto (esta build):** `intfloat/multilingual-e5-small`
> (384-dim, ES/EN + ~100 idiomas), en lugar del `bge-small-en-v1.5` (solo inglés) del
> upstream — así las conversaciones en otros idiomas se embebden y recuerdan correctamente.
> También se expone un `zeromem.Embedder` independiente para herramientas que deben
> producir vectores compatibles con el store.

## Cómo funciona

La ingesta indexa cada turno de tres formas: un grafo de contexto-entidades (NER heurístico,
aristas de co-ocurrencia ponderadas según eq 4), una jerarquía temporal (turnos, ventanas,
episodios divididos por cambio de sesión, hueco temporal o deriva de tema), y BM25 más
embeddings densos. Una query construye un perfil determinista (sujeto, palabras clave, tipo
de respuesta, indicios temporales, frontera de sesión), enruta a una vista primaria, ejecuta
ambas recuperaciones, fusiona con normalización min-max, cierra sobre puentes del grafo y
vecinos locales, y calibra el conjunto de evidencia. Opcionalmente el host puede calibrar la
respuesta del reader contra candidatos de evidencia tipados.

| paper | módulo |
|---|---|
| eq 3-4 grafo de contexto-entidades | `graph.rs`, `ner.rs` |
| eq 5 jerarquía de trazas | `hierarchy.rs` |
| eq 6 perfil de query | `profile.rs` |
| eq 7 enrutado | `route.rs` |
| eq 8-10 vista de grafo (PPR) | `graph_view.rs` |
| eq 11 vista jerárquica | `hier_view.rs` |
| eq 12-13 fusión | `fuse.rs` |
| eq 14 cierre de evidencia | `closure.rs` |
| eq 15-16 calibración | `calibrate.rs` |

Los valores por defecto siguen el paper: gamma 0.6, rho 0.6, top-5 de evidencia.

La persistencia es un único fichero SQLite (turnos más caché de embeddings). El grafo, la
jerarquía y BM25 se reconstruyen desde los turnos al abrir, así que el store no puede
desviarse de los índices.

Desviaciones respecto al paper: el NER de spaCy se sustituye por un extractor heurístico
detrás de un trait, y BGE-M3 por un embedder denso multilingüe —
[intfloat/multilingual-e5-small](https://huggingface.co/intfloat/multilingual-e5-small)
(384-dim, ES/EN + ~100 idiomas) a través de
[fastembed](https://github.com/Anush008/fastembed-rs) (un embedder hash determinista es el
fallback offline y lo que usan los tests). Ambos son intercambiables.

## Build

Núcleo Rust:

```
just test        # offline, embedder hash
just demo        # ingesta examples/dungeon-books.jsonl, ejecuta queries
cargo build --release
```

El feature `fastembed` (por defecto) trae onnxruntime y descarga el modelo ONNX
multilingual-e5-small al primer uso. `--no-default-features` elimina ambos.

CLI:

```
zm --db mem.db ingest turns.jsonl     # {"session_id","speaker","text","ts"}
zm --db mem.db query "What did Carrie handle at the store?"
zm --db mem.db stats
```

Python:

```
just dev         # maturin develop en .venv
```

```python
import zeromem
m = zeromem.ZeroMem("mem.db")
m.ingest_turn("s1", "user", "I moved to Jersey City on February 14, 2022.", 1644796800)
m.query("When did I move?")
m.calibrate_answer("When did I move?", "June 2021", ["I moved to Jersey City on February 14, 2022."])
```

Embedder independiente (sin handle de store) — el mismo modelo y normalización que usa el
store, para herramientas que deben emitir vectores compatibles (p. ej. re-embedear un batch
tras una limpieza de texto):

```python
emb = zeromem.Embedder("path/to/model-cache")  # refleja el embedder por defecto del core
emb.id()     # p. ej. "multilingual-e5-small"
emb.dim()    # 384
emb.embed(["hola", "hello"])  # lista de vectores l2-normalizados
```

## Hermes Agent

```
ln -s $(pwd)/hermes/zeromem ~/.hermes/plugins/zeromem
uv pip install --python <hermes-python> target/wheels/zeromem_py-*.whl
```

En `~/.hermes/config.yaml`:

```yaml
memory:
  provider: zeromem
```

El provider sincroniza turnos en un hilo en segundo plano, hace prefetch de evidencia antes
de cada turno, y expone las herramientas `zeromem_recall` y `zeromem_stats`. Verifica con
`just pysmoke`.

## Scripts

`scripts/strip_room_context_backfill.py` es una migración one-shot e idempotente para el caso
del chat grupal de Hermes: elimina el bloque de "Historical room context" inyectado de los
turnos ya ingeridos antes del strip en ingesta, y re-embedea el texto limpiado usando el
embedder propio del core (así sigue el modelo que use el store). Valida contra los vectores
almacenados de turnos intactos antes de escribir nada y aborta por-DB ante cualquier
desajuste. Ejecútalo con un venv que tenga la wheel `zeromem`:

```
python scripts/strip_room_context_backfill.py --dry-run   # y luego sin --dry-run
```

## Claude Code

Un store compartido entre todos los proyectos, por defecto `~/.zeromem` (sobreescríbelo con
`ZEROMEM_HOME`). Un hook de Stop/SessionEnd (`zm hook`) parsea el transcript de cada sesión
de forma incremental y spoola turnos limpios sin abrir nunca la DB; un servidor MCP por stdio
(`zm mcp`) mantiene el índice abierto para la sesión, drena el spool antes de cada llamada, y
sirve `zeromem_recall`, `zeromem_stats` y `zeromem_forget_session`.

```
cargo install --path crates/zeromem     # zm en PATH
claude plugin marketplace add ptaranat/zeromem
claude plugin install zeromem@zeromem
```

Sin el plugin: añade los dos hooks a `~/.claude/settings.json` (comando `zm hook` en `Stop` y
`SessionEnd`) y registra el servidor con `claude mcp add --scope user zeromem -- zm mcp`.
Verifica con `just ccsmoke`.

Aclaraciones: Claude Code no da identidad de sesión a los servidores MCP, así que el recall
puede ecoar turnos de la sesión actual (el argumento `exclude_session` existe para hosts que
la conocen). Olvidar una sesión que sigue abierta en otra ventana la resucita parcialmente
mientras esa sesión siga hablando. No hay prefetch en tiempo de prompt; el recall es
conducido por herramienta.

## Créditos

Método del paper Zero-Mem de Yilin Xiao, Zhehan Zhu, Yujing Zhang, Jin Chen, Zijin Hong,
Luyao Zhuang, Qinggang Zhang, Shengyuan Chen, Xiaocao Ouyang, Lingfei Ren y Xiao Huang.
Esta es una implementación clean-room independiente a partir del texto del paper; el código
de referencia de los autores no estaba publicado a fecha de escritura. La forma de
integración sigue a [mnemosyne](https://github.com/mnemosyne-oss/mnemosyne).

Licencia MIT.
