"""The worker's architectural boundaries: no database, no Case API internals, no ports."""

import subprocess
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "src" / "recoup_worker"

_CHECK = """
import sys
import recoup_worker.__main__  # everything the worker loads at startup
forbidden = {"sqlalchemy", "psycopg", "recoup_cases", "recoup_gateway", "fastapi", "uvicorn"}
bad = sorted(m for m in sys.modules if m.split(".")[0] in forbidden)
print(",".join(bad))
"""


def test_worker_imports_no_database_or_server_code() -> None:
    # A fresh interpreter: this test process has the Case API loaded for its own tests.
    out = subprocess.run(
        [sys.executable, "-c", _CHECK], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert out == ""


def test_worker_reads_no_database_settings_and_opens_no_ports() -> None:
    source = "\n".join(p.read_text() for p in SOURCE.glob("*.py"))
    for forbidden in ("database_url", "start_server", "serve(", ".bind(", "listen("):
        assert forbidden not in source, forbidden


# Provider SDKs live behind the adapter layer (`recoup_worker.llm`), so models can be swapped.
_LLM_SDKS = ("openai", "anthropic", "google.genai", "google.generativeai", "mistralai", "cohere")


def test_llm_sdks_are_imported_only_by_the_adapter_layer() -> None:
    adapters = SOURCE / "llm"
    for path in SOURCE.rglob("*.py"):
        if adapters in path.parents:
            continue
        for line in path.read_text().splitlines():
            words = line.strip().split()
            if len(words) >= 2 and words[0] in ("import", "from"):
                module = words[1]
                assert not any(module == s or module.startswith(f"{s}.") for s in _LLM_SDKS), (
                    f"{path.relative_to(SOURCE)} imports {module}; go through recoup_worker.llm"
                )
