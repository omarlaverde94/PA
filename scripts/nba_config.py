"""
Prueba NBA: configuración del agente simplificado (prueba en papel, NO se apuesta).

Solo NBA, solo comparando la cuota REAL de tu casa (su API de Kambi, dirección en el
secreto CASA_API_URL) con el precio justo de Pinnacle. Todo lo que se puede ajustar
sin tocar la lógica está aquí. Las claves NO van aquí: se leen de variables de entorno.
"""
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import f5_config as F5C

RAIZ = Path(__file__).resolve().parent.parent
# Carpeta de datos de esta prueba (en GitHub Actions: la rama datos-nba del repositorio privado).
DATA = Path(os.environ.get("NBA_DATA", RAIZ / "data" / "nba"))
# El registro de cuotas compartido (f5_registro) guarda en la misma carpeta.
F5C.DATA = DATA

HORA_LOCAL = timezone(timedelta(hours=-5))  # hora Colombia

# --- Fechas de la prueba --------------------------------------------------------------
# El inicio es la primera tanda que corre (se guarda en control.json.gz). La prueba termina
# sola al empezar este día (hora Colombia): desde ahí no hay alertas nuevas, solo se liquida
# lo pendiente y se envía el informe final.
FIN_PRUEBA = os.environ.get("NBA_FIN", "2027-02-15")
DIAS_REVISION = 28            # informe de revisión a las 4 semanas del inicio
HORAS_ESPERA_FINAL = 24       # el informe final se envía aunque falte algún resultado tras esto


def fin_ts():
    a, m, d = (int(x) for x in FIN_PRUEBA.split("-"))
    return datetime(a, m, d, tzinfo=HORA_LOCAL).timestamp()


# --- Tandas -----------------------------------------------------------------------------
# Las tandas las lanza un servicio externo cada 30 min (11 a. m. a 12 a. m. hora Colombia).
# Cada una dura un poco más de 30 min para que la siguiente (que espera en la fila de
# GitHub) arranque apenas termina esta y no queden huecos. Nunca corren dos a la vez.
DURACION_TANDA = float(os.environ.get("NBA_DURACION", str(40 * 60)))
# Si no hay partido NBA que empiece en estas horas, la tanda termina rápido sin vigilar.
VENTANA_HORAS = 3
# Un partido cuenta como "vigilado" si el agente leyó sus cuotas en al menos esta parte de
# los bloques de 10 min de las 3 horas previas al inicio.
BLOQUE_SEG = 600
VIGILADO_MIN = 0.5

# --- Cuotas -------------------------------------------------------------------------------
LISTA_CADA = 120              # segundos entre lecturas de la lista de partidos NBA de tu casa
# Cada cuánto se leen todos los mercados de un partido, según cuánto falta para que empiece.
FRECUENCIA = [(90, 60), (6 * 60, 240), (24 * 60, 900), (72 * 60, 3600)]
PIN_LIGA = 487                # NBA en Pinnacle
PIN_PARTIDOS_CADA = 600
PIN_CUOTAS_CERCA = 90         # con partidos en menos de 90 min
PIN_CUOTAS_LEJOS = 360
PIN_VIEJA = 300               # una cuota de Pinnacle más vieja que esto no se usa para avisar
PIN_MARGEN_INICIO = 10 * 60   # la hora de inicio de Kambi y Pinnacle tiene que coincidir

# --- Reglas de alerta -------------------------------------------------------------------
# Ventaja = cuota real de tu casa ÷ precio justo de Pinnacle (sin margen) − 1. Es la misma
# ventaja que muestra el mensaje, y sobre ella se miden el mínimo y el tope.
VENTAJA_MIN = 0.06
VENTAJA_ALTA = 0.10           # de 10 % a 15 %: se envía con la advertencia de revisar noticias
VENTAJA_MAX = 0.15            # más de 15 %: no se envía
AVISO_VENTAJA_ALTA = "⚠️ Ventaja alta (10–15 %): revisa noticias y alineaciones antes de apostar."
RANGO_DEFECTO = (1.40, 2.00)
RANGO_LIMITES = (1.20, 3.00)
MAX_ALERTAS_POR_PARTIDO = 1   # la de mayor ventaja; nada de alertas ligadas al mismo partido
SEGUIMIENTO_MIN = (2, 5, 15)  # relecturas de la cuota después de cada alerta

# Mercados permitidos (los que se pueden liquidar con dos fuentes de marcadores).
# Se excluyen las apuestas de jugadores, el Pago Anticipado y todo lo demás.
MERCADOS = [
    re.compile(r"^Moneyline - Including Overtime$"),
    re.compile(r"^Point Spread - Including Overtime$"),
    re.compile(r"^Total Points - Including Overtime$"),
    re.compile(r"^Total Points by .+ - Including Overtime$"),
    re.compile(r"^Total Points - 1st Half$"),
    re.compile(r"^Handicap - 1st Half$"),
]
PROHIBIDO = re.compile(r"pago anticipado|early payout|early pay out|player|jugador", re.I)


def mercado_permitido(f):
    crit = (f.get("crit") or "").strip()
    if PROHIBIDO.search(crit) or PROHIBIDO.search(f.get("crit_es") or "") or f.get("part") and \
            f.get("tipo", "").startswith("Player"):
        return False
    if f.get("nsal", 2) != 2:
        return False
    return any(p.match(crit) for p in MERCADOS)


# --- Liquidación ---------------------------------------------------------------------------
LIQ_ESPERA_MIN = 150          # se intenta liquidar desde 2 h 30 min después del inicio
LIQ_REINTENTO = 15 * 60
LIQ_TERCERA_HORAS = 6         # si una de las dos fuentes no aparece, se usa una tercera
LIQ_MAX_HORAS = 48            # sin dos fuentes que coincidan a las 48 h: "por revisar"
LIQ_MARGEN_INICIO = 75 * 60
ESPN_URL = "https://site.web.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard"
LIVESCORE_URL = "https://prod-public-api.livescore.com/v1/api/app/date/basketball/{fecha}/-5"
S365_URL = "https://webws.365scores.com/web/games/"

# --- Resumen e informes -----------------------------------------------------------------
RESUMEN_HORA = (23, 30)       # resumen diario desde las 11:30 p. m. hora Colombia
GUARDAR_CADA = 60
GIT_CADA = float(os.environ.get("NBA_GIT_CADA", "0"))
GIT_DIR = os.environ.get("NBA_GIT_DIR", str(RAIZ))
