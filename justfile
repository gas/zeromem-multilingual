set quiet

default: test

test:
    cargo test --no-default-features

test-model:
    cargo test

build:
    cargo build --release

demo db="/tmp/zeromem-demo.db":
    rm -f {{db}}
    cargo run -q --no-default-features --bin zm -- --db {{db}} --no-model ingest examples/dungeon-books.jsonl
    cargo run -q --no-default-features --bin zm -- --db {{db}} --no-model query "What is Carrie handling at the store?"
    cargo run -q --no-default-features --bin zm -- --db {{db}} --no-model query "When did I move to Jersey City?"
    cargo run -q --no-default-features --bin zm -- --db {{db}} --no-model stats

venv:
    uv venv --allow-existing .venv
    uv pip install --python .venv maturin

dev: venv
    VIRTUAL_ENV=$PWD/.venv .venv/bin/maturin develop -m crates/zeromem-py/Cargo.toml --release

# NOTE: maturin's manylinux repair patches the built .so IN PLACE, and it is
# hardlinked to target/release/deps/libzeromem.so — a second `just wheel` then
# fails with "libssl-<hash>.so.3 could not be located". Fix before rebuilding:
#   rm -f target/maturin/libzeromem.so target/release/deps/libzeromem.so
# RUSTFLAGS remap: Rust embeds build-machine paths (panic file:line) in the .so
# even in release — remap $HOME so published wheels leak no username/paths.
# (The SBOM in dist-info still carries the local workspace path; the wheel
# actually PUBLISHED is the CI build, where paths are the generic runner's.)
wheel: venv
    VIRTUAL_ENV=$PWD/.venv PATH=$PWD/.venv/bin:$PATH RUSTFLAGS="--remap-path-prefix=/home/gas=/build --remap-path-prefix=$PWD=/build" .venv/bin/maturin build -m crates/zeromem-py/Cargo.toml --release

pysmoke: dev
    .venv/bin/python hermes/zeromem/smoke.py

versions:
    scripts/check-versions.sh

ccsmoke:
    cargo build -q --no-default-features
    scripts/ccsmoke.sh target/debug/zm
