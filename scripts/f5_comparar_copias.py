"""
Fase 5: comprueba que el código del agente sea igual en las dos copias.

El agente vive en dos repositorios:
- agente-apuestas (privado): copia maestra.
- PA (público): copia para correr gratis en GitHub Actions.

Cualquier cambio se hace en los dos. Este script compara byte a byte los
archivos compartidos. La única diferencia permitida es el bloque "schedule"
de .github/workflows/fase5-agente.yml (apagado en la copia maestra).

    python f5_comparar_copias.py /ruta/a/agente-apuestas /ruta/a/PA
"""
import sys
from pathlib import Path

COMPARTIDOS = [
    # Agente de la prueba NBA
    "scripts/nba_agente.py", "scripts/nba_config.py", "scripts/nba_informe.py", "scripts/nba_resultados.py",
    "scripts/nba_prueba.py",
    # Piezas compartidas (lectura de cuotas, emparejamiento, registro, Telegram, liquidación)
    "scripts/f5_config.py", "scripts/f5_detector.py", "scripts/f5_emparejar.py",
    "scripts/f5_estimacion.py", "scripts/f5_fuentes.py", "scripts/f5_probar_guardado.py",
    "scripts/f5_prueba_detector.py", "scripts/f5_prueba_liquidacion.py", "scripts/f5_registro.py",
    "scripts/f5_resultados.py", "scripts/f5_telegram.py", "scripts/f5_comparar_copias.py",
    "scripts/requirements-fase5.txt",
    ".github/workflows/fase5-agente.yml", ".github/workflows/fase5-mi-chat.yml",
    ".github/workflows/fase5-probar-guardado.yml",
    # Prueba separada de cuotas reales (no es el agente; solo se corre a mano).
    "scripts/prueba_cuotas_casa.py", "scripts/requirements-prueba-casa.txt",
    ".github/workflows/prueba-cuotas-casa.yml",
]
HORARIO_PUBLICA = 'on:\n  schedule:\n    - cron: "17 0-4,16-23 * * *"\n  workflow_dispatch:'
HORARIO_MAESTRA = ('on:\n  # schedule:                   # APAGADO en la copia maestra: el agente corre en la copia pública.\n'
                   '  #   - cron: "17 0-4,16-23 * * *"\n  workflow_dispatch:')


def main(maestra, publica):
    maestra, publica = Path(maestra), Path(publica)
    errores = []
    for rel in COMPARTIDOS:
        a, b = maestra / rel, publica / rel
        if not a.exists() or not b.exists():
            errores.append(f"falta {rel} en {'la maestra' if not a.exists() else 'la pública'}")
            continue
        ta, tb = a.read_text(), b.read_text()
        if rel.endswith("fase5-agente.yml"):
            if HORARIO_MAESTRA not in ta or HORARIO_PUBLICA not in tb:
                errores.append(f"{rel}: el horario no está como debe (apagado en la maestra, prendido en la pública)")
            ta = ta.replace(HORARIO_MAESTRA, HORARIO_PUBLICA)
        if ta != tb:
            errores.append(f"{rel}: distinto")
    extra = sorted(str(p.relative_to(publica)) for p in (publica / "scripts").glob("*")
                   if str(p.relative_to(publica)) not in COMPARTIDOS and p.name != "__pycache__")
    if extra:
        errores.append(f"archivos en la pública que no están en la lista: {extra}")
    for e in errores:
        print("DIFERENCIA:", e)
    print("Las dos copias son iguales." if not errores else f"{len(errores)} diferencias.")
    return 1 if errores else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:3]))
