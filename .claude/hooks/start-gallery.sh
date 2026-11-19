#!/usr/bin/env bash
# SessionStart: sobe a galeria (http://localhost:8765) se ainda não estiver rodando.
cd "$(dirname "$0")/../.." || exit 0
if curl -s -o /dev/null --max-time 1 http://localhost:8765/; then
  exit 0
fi
# processo destacado (sobrevive ao fim do hook), janela oculta
powershell.exe -NoProfile -Command \
  "Start-Process -WindowStyle Hidden -FilePath '.venv\Scripts\python.exe' -ArgumentList 'pipeline\gallery.py' -WorkingDirectory '$(pwd -W)'" \
  >/dev/null 2>&1
echo '{"systemMessage": "Galeria iniciada em http://localhost:8765"}'
