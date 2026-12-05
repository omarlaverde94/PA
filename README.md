# PA

Agente experimental (prueba en papel, no apuesta) que lee cuotas públicas de
partidos de la NBA, las compara con el precio justo de un mercado de referencia y
envía avisos por Telegram. Ningún aviso es seguro.

- Código: `scripts/` (Python 3.11).
- Se ejecuta con GitHub Actions (`.github/workflows/`).
- No guarda datos en este repositorio.
- Las claves se configuran solo como secretos del repositorio.

Pruebas:

```
cd scripts
python nba_prueba.py
python f5_prueba_detector.py
python f5_prueba_liquidacion.py
```
