import os
from pathlib import Path

CARTELLA = Path(__file__).resolve().parent
FILE_ENV = CARTELLA / ".env"

def _leggi_env():
    valori = dict(os.environ)
    if FILE_ENV.exists():
        for riga in FILE_ENV.read_text(encoding="utf-8").splitlines():
            riga = riga.strip()
            if "=" in riga and not riga.startswith("#"):
                chiave, valore = riga.split("=", 1)
                valore = valore.split(" #", 1)[0].strip().strip('"').strip("'")
                valori[chiave.strip()] = valore.strip()
    return valori

env = _leggi_env()
