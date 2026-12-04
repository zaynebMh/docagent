"""Configuration par variables d'environnement (voir .env.example)."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    env = BASE_DIR / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()

LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "gpt-4o-mini")
EMBED_MODEL = os.getenv("EMBED_MODEL", "")  # vide = embeddings locaux
LLM_TIMEOUT = float(os.getenv("LLM_TIMEOUT", "60"))

# Mode démo si aucune clé (Ollama local : mettre LLM_API_KEY=ollama).
DEMO_MODE = os.getenv("DOCAGENT_DEMO", "").lower() in ("1", "true", "oui") or not LLM_API_KEY
DEMO_DELAY = float(os.getenv("DEMO_DELAY", "0.5"))  # pause visuelle entre agents en mode démo

DATA_DIR = Path(os.getenv("DOCAGENT_DATA", BASE_DIR / "data"))
UPLOAD_DIR = DATA_DIR / "uploads"
DB_PATH = DATA_DIR / "docagent.db"
KB_DIR = Path(os.getenv("DOCAGENT_KB", BASE_DIR / "kb"))
STATIC_DIR = BASE_DIR / "static"

MAX_UPLOAD_MB = float(os.getenv("MAX_UPLOAD_MB", "10"))
ALLOWED_EXT = {".pdf", ".docx", ".txt", ".md"}

for d in (DATA_DIR, UPLOAD_DIR, KB_DIR):
    d.mkdir(parents=True, exist_ok=True)
