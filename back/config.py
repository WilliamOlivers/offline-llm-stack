"""Back-end settings, read from environment variables when the app is created."""
import json
import os
from pathlib import Path


class Settings:
    def __init__(self) -> None:
        self.database_url = os.getenv("DATABASE_URL", "sqlite:///./data/app.db")
        self.files_dir = Path(os.getenv("FILES_DIR", "./data/files"))
        self.audit_log = Path(os.getenv("AUDIT_LOG", "./data/audit.jsonl"))
        self.llm_base_url = os.getenv("LLM_BASE_URL", "http://localhost:8001")
        self.llm_model = os.getenv("LLM_MODEL", "local-model")  # "auto" = first model the server lists
        self.llm_timeout = float(os.getenv("LLM_TIMEOUT", "120"))
        self.llm_temperature = float(os.getenv("LLM_TEMPERATURE", "0.2"))
        # Extra JSON merged into each request, for server-specific options, e.g.
        # {"chat_template_kwargs": {"enable_thinking": false}} (vLLM / llama.cpp, Qwen3).
        self.llm_extra_body = json.loads(os.getenv("LLM_EXTRA_BODY", "") or "{}")
        self.max_tool_rounds = int(os.getenv("MAX_TOOL_ROUNDS", "5"))
        self.front_dir = os.getenv("FRONT_DIR", "")
        # Ingestion pipelines (worker). Models default to the chat model; extraction runs at temperature 0.
        self.uploads_dir = Path(os.getenv("UPLOADS_DIR", "./data/uploads"))
        self.max_upload_mb = int(os.getenv("MAX_UPLOAD_MB", "50"))
        self.extract_model = os.getenv("EXTRACT_MODEL", "") or self.llm_model
        self.vision_model = os.getenv("VISION_MODEL", "") or self.llm_model
        self.extract_extra_body = json.loads(os.getenv("EXTRACT_EXTRA_BODY", "") or "null") or self.llm_extra_body
        self.presets_dir =Path(os.getenv("PRESETS_DIR", str(Path(__file__).parent.parent / "presets")))
        default_prompt = Path(__file__).parent / "prompts" / "system_fr.txt"
        self.system_prompt_file = Path(os.getenv("SYSTEM_PROMPT_FILE", str(default_prompt)))
