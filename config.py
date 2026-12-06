"""Central configuration.

All defaults live here rather than scattered across modules. Per rule 5 in CLAUDE.md,
experiment flags (DBSF fusion, Chonkie chunker, miniCOIL) are added here as config,
not as code branches.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict

# Folders and files skipped during ingestion for every repo. Per-repo additions
# live in the SQLite repo list, not here.
DEFAULT_SKIP_DIRS: tuple[str, ...] = (
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "dist",
    "build",
    "target",
    "__pycache__",
    ".ruff_cache",
    ".pytest_cache",
)

DEFAULT_SKIP_FILES: tuple[str, ...] = (
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "poetry.lock",
    "uv.lock",
    "Cargo.lock",
    "Gemfile.lock",
    "composer.lock",
)

# Binary / non-text extensions. Files are also sniffed for null bytes as a backstop.
DEFAULT_SKIP_EXTENSIONS: tuple[str, ...] = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
    ".svg",
    ".pdf",
    ".zip",
    ".tar",
    ".gz",
    ".bz2",
    ".7z",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
    ".mp3",
    ".mp4",
    ".mov",
    ".wav",
    ".so",
    ".dylib",
    ".dll",
    ".exe",
    ".bin",
    ".pyc",
    ".pyd",
    ".o",
    ".a",
    ".class",
    ".jar",
    ".wasm",
    ".db",
    ".sqlite",
    ".sqlite3",
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Qdrant ---
    qdrant_url: str = "http://localhost:6333"
    collection_name: str = "code_docs"

    # --- State (repo list, last indexed SHA, file hashes, LangGraph checkpoints) ---
    sqlite_path: str = "./data/state.db"

    # --- Embeddings ---
    # Check the model card for the required query vs document prefixes before use.
    embed_model: str = "jinaai/jina-code-embeddings-0.5b"
    embed_dim: int = 896
    sparse_model: str = "Qdrant/bm25"

    # --- Sync worker ---
    sync_interval_minutes: int = 5

    # --- Skip lists (defaults above; per-repo extras come from SQLite) ---
    skip_dirs: tuple[str, ...] = DEFAULT_SKIP_DIRS
    skip_files: tuple[str, ...] = DEFAULT_SKIP_FILES
    skip_extensions: tuple[str, ...] = DEFAULT_SKIP_EXTENSIONS


settings = Settings()
