"""Check the Gemini API key (GEMINI_API_KEY in .env) and list the image models it can use.
Free: only lists models, generates nothing.

    .venv/Scripts/python.exe pipeline/check_gemini.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402,F401  (loads .env)


def main() -> None:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        sys.exit("Falta GEMINI_API_KEY: crie o arquivo .env na raiz com a linha GEMINI_API_KEY=sua_chave")
    from google import genai
    try:
        models = list(genai.Client(api_key=key).models.list())
    except Exception as e:  # noqa: BLE001
        sys.exit(f"A chave não funcionou: {str(e).splitlines()[0][:200]}")
    img = [m.name.removeprefix("models/") for m in models if "image" in m.name and "gemini" in m.name]
    print(f"Chave OK ({len(models)} modelos).")
    print("Modelos de imagem disponíveis:", ", ".join(img) or "nenhum (veja se a conta tem faturamento ativo)")


if __name__ == "__main__":
    main()
