"""
Prueba NBA: agente simplificado de prueba en papel (NO se apuesta dinero real).

Qué hace:
- Solo NBA. Lee las cuotas REALES de tu casa (su API pública de Kambi, mercado CO;
  dirección en el secreto CASA_API_URL) y las compara con el precio justo de Pinnacle.
- Avisa por Telegram cuando la cuota de tu casa está en el rango (1.40 a 2.00 por defecto)
  y paga al menos 6 % más que el precio justo de Pinnacle, sin pasar de 15 % (de 10 % a 15 %
  va con la advertencia de revisar noticias). Una sola alerta por partido: la de mayor ventaja.
- Mercados: ganador, hándicap y totales del partido o de un equipo (partido completo o primera
  mitad). Nada de apuestas de jugadores ni de Pago Anticipado.
- Verificación automática: relee la cuota justo antes de enviar (si cambió, recalcula y envía
  solo si sigue cumpliendo todo), muestra la hora de lectura y la relee a los 2, 5 y 15 min.
- Guarda la cuota de Pinnacle de cada alerta y la última antes del inicio (cierre).
- Liquida cada alerta con dos fuentes de resultados; si no coinciden queda "por revisar".
- Resumen diario en la noche, informe de revisión a las 4 semanas, informe mensual e informe
  final el día que termina la prueba (15/02/2027).

Memoria entre tandas: todo se guarda en la carpeta de datos (rama datos-nba del repositorio
privado), incluido control.json.gz con el inicio, el fin, "apagar", "pausa" y el rango.

Tandas: las lanza un servicio externo cada 30 minutos. Cada tanda dura como máximo
NBA_DURACION segundos; si no hay partido NBA cerca, termina rápido.

Variables de entorno: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, CASA_API_URL (obligatoria),
NBA_DATA, NBA_DURACION, NBA_GIT_CADA, NBA_GIT_DIR, NBA_AJUSTE (nombre de la casa y enlace).
"""
import gzip
import json
import os
import re
import signal
import subprocess
import sys
import time
import traceback
import unicodedata
from datetime import datetime, timedelta, timezone

import nba_config as C  # primero: fija la carpeta de datos del registro compartido
import f5_config as F5C
import f5_emparejar as EM
import f5_fuentes as F
import f5_telegram as T
import nba_informe as INF
import nba_resultados as R
from f5_detector import _indice_pinnacle, _pinnacle_de, contra_mercado, describir
from f5_registro import Registro, ahora_iso

F5C.UMBRAL_MERCADO = C.VENTAJA_MIN
F5C.CUOTA_MAX_ALERTA = C.RANGO_LIMITES[1]

AYUDA = (
    f"{INF.PRUEBA}\n\n"
    "Pedidos que entiendo (escríbelos tal cual):\n"
    "• ayuda: esta lista.\n"
    "• estado: cómo va el agente y la prueba.\n"
    "• detalle: los partidos NBA de hoy y las alertas del día con su resultado.\n"
    "• más (respondiendo a una alerta): la explicación completa de esa alerta. Solo \"más\": la última.\n"
    "• rango 1.40 2.00: cambiar el rango de cuota de la casa (dos números entre 1.20 y 3.00, "
    "el primero menor). \"rango\" solo muestra el vigente.\n"
    "• pausa / seguir: dejar de avisar o volver a avisar (el registro sigue).\n"
    "• apagar / encender: APAGADO DE EMERGENCIA (deja de leer cuotas y de avisar, también en las "
    "tandas siguientes) y volver a prender.\n"
    "Los pedidos se atienden en la tanda siguiente (como máximo unos 30 min entre 11 a. m. y 12 a. m.).")
NO_ENTENDI = f"{INF.PRUEBA}\n\nNo es un pedido que yo conozca. Escribe \"ayuda\" para ver la lista."
_FIJOS = {"ayuda": "ayuda", "start": "ayuda", "help": "ayuda", "estado": "estado", "detalle": "detalle",
          "mas": "mas", "pausa": "pausa", "seguir": "seguir", "apagar": "apagar", "encender": "encender"}
_RE_RANGO = re.compile(r"^rango\s+(\d(?:[.,]\d{1,2})?)\s+(\d(?:[.,]\d{1,2})?)$")


def rango_valido(a, b):
    return isinstance(a, float) and isinstance(b, float) and C.RANGO_LIMITES[0] <= a < b <= C.RANGO_LIMITES[1]


def interpretar_pedido(texto):
    """Traduce un mensaje a (comando, dato) o None. Nunca se ejecuta nada del texto."""
    if not isinstance(texto, str) or len(texto) > 60:
        return None
    t = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()
    t = " ".join(t.strip().lstrip("/").strip(" .!?¡¿").split())
    if t in _FIJOS:
        return _FIJOS[t], None
    m = _RE_RANGO.match(t)
    if m:
        a, b = (float(x.replace(",", ".")) for x in m.groups())
        return ("rango", (a, b)) if rango_valido(a, b) else ("rango_invalido", None)
    if t == "rango":
        return "rango_ver", None
    if t.startswith("rango"):
        return "rango_invalido", None
    return None


def error_corto():
    """Tipo de error y dónde pasó, SIN el mensaje (podría traer direcciones; los registros son públicos)."""
    tipo, _, tb = sys.exc_info()
    pasos = [f"{os.path.basename(f.filename)}:{f.lineno}" for f in traceback.extract_tb(tb)[-3:]]
    return f"{tipo.__name__ if tipo else '?'} en {' > '.join(pasos)}"


def ocultar_en_registros():
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    for v in [os.environ.get("TELEGRAM_BOT_TOKEN", ""), F5C.CASA_API_URL] + T.chats():
        if v:
            print(f"::add-mask::{v}", flush=True)


def col(ts=None):
    return datetime.fromtimestamp(ts or time.time(), C.HORA_LOCAL)


# --------------------------------------------------------------------------- archivos de la prueba
def leer_json(nombre, defecto):
    ruta = C.DATA / nombre
    try:
        with gzip.open(ruta, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError, EOFError):
        return defecto


def escribir_json(nombre, obj):
    C.DATA.mkdir(parents=True, exist_ok=True)
    tmp = C.DATA / (nombre + ".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, C.DATA / nombre)


def control_defecto():
    return {"inicio": None, "fin": C.FIN_PRUEBA, "apagado": False, "pausa": False,
            "rango": list(C.RANGO_DEFECTO), "tg_offset": None, "resumen_hecho": "", "informes": {}}


def cargar_control():
    c = control_defecto()
    c.update(leer_json("control.json.gz", {}))
    a, b = (c.get("rango") or C.RANGO_DEFECTO)[:2]
    if not rango_valido(float(a), float(b)):
        c["rango"] = list(C.RANGO_DEFECTO)
    c["fin"] = C.FIN_PRUEBA  # la fecha final es fija (no se cambia por Telegram)
    return c


def leer_ajuste():
    """Nombre de la casa y enlace para abrir el partido (archivo del repositorio privado)."""
    ruta = os.environ.get("NBA_AJUSTE") or str(C.DATA / "ajuste_cuotas.json.gz")
    try:
        with gzip.open(ruta, "rt", encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError, EOFError):
        return "la casa", None
    enlace = d.get("enlace")
    ok = isinstance(enlace, str) and enlace.startswith("https://") and "{id}" in enlace
    return d.get("casa") or "la casa", enlace if ok else None


# --------------------------------------------------------------------------- el agente
class Agente:
    def __init__(self, duracion=None):
        self.ctl = cargar_control()
        self.reg = Registro()
        self.partidos = leer_json("partidos.json.gz", {})     # id (texto) -> partido
        self.alertas = leer_json("alertas.json.gz", {})       # id -> alerta enviada
        self.descartes = leer_json("descartes.json.gz", [])   # señales que no se enviaron y por qué
        self.tandas = leer_json("tandas.json.gz", [])
        self.casa, self.enlace = leer_ajuste()
        F5C.NOMBRE_CASA[0] = self.casa
        self.inicio = time.time()
        dur = duracion if duracion is not None else C.DURACION_TANDA
        self.fin = self.inicio + dur
        self.tanda = {"inicio": self.inicio, "fin": self.inicio, "rapida": False,
                      "run": os.environ.get("GITHUB_RUN_ID")}
        self.tandas.append(self.tanda)
        self.filas, self.proxima, self.lista_cuando = {}, {}, 0
        self.pin_mu, self.pin_mu_cuando, self.pin_mk = [], 0, (0, [])
        self.pareja = {}
        self.pedidos = T.Pedidos()
        self.pedidos.offset = self.ctl.get("tg_offset")
        self.ultimo_pedido = self.ultimo_guardado = self.ultimo_git = self.liq_cuando = 0
        self.ultimo_log = time.time()
        self.git_fallos = 0
        self.salir = False
        signal.signal(signal.SIGTERM, lambda *_: setattr(self, "salir", True))
        signal.signal(signal.SIGINT, lambda *_: setattr(self, "salir", True))

    def log(self, *a):
        print(col().strftime("%m-%d %H:%M:%S"), *a, flush=True)

    # ------------------------------------------------------------------ fechas de la prueba
    def iniciar_prueba(self):
        if not self.ctl.get("inicio"):
            self.ctl["inicio"] = ahora_iso()
            self.log("primera tanda: la prueba empieza ahora")

    def inicio_ts(self):
        self.iniciar_prueba()
        return datetime.strptime(self.ctl["inicio"], "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc).timestamp()

    def terminada(self, ahora=None):
        return (ahora or time.time()) >= C.fin_ts()

    def rango(self):
        return tuple(self.ctl["rango"])

    def texto_rango(self):
        a, b = self.rango()
        return f"{a:.2f} y {b:.2f}"

    # ------------------------------------------------------------------ lectura de tu casa
    def leer_lista(self, forzar=False):
        """Partidos NBA de tu casa. Devuelve False si la API no respondió."""
        if not forzar and time.time() - self.lista_cuando < C.LISTA_CADA:
            return True
        self.lista_cuando = time.time()
        d = F.kambi(F5C.KAMBI_PRINCIPAL, f"listView/{F5C.DEPORTES['nba']['kambi']}.json")
        if d is None:
            return False
        filas = []
        for e in d.get("events", []):
            ev = e["event"]
            info = F.info_evento(ev, "nba")
            if info["estado"] != "NOT_STARTED" or not info["inicio"]:
                if ev["id"] in self.reg.eventos:
                    self.partido_empezo(ev["id"])
                continue
            self.reg.evento(info)
            info = self.reg.eventos[ev["id"]]
            p = self.partidos.setdefault(str(ev["id"]), {"bloques": [], "alerta": None, "emparejado": False})
            p.update({"nombre": info["nombre"], "local": info["local"], "visitante": info["visitante"],
                      "inicio_ts": info["_ts"]})
            self.proxima.setdefault(ev["id"], time.time())
            filas += F.filas_kambi([dict(b, eventId=ev["id"]) for b in e.get("betOffers", [])])
        self.reg.cuotas_leidas(filas, F5C.KAMBI_PRINCIPAL, completo=False)
        return True

    def proximos(self, horas):
        """Partidos NBA que no han empezado y empiezan en menos de `horas`."""
        ahora = time.time()
        return [int(k) for k, p in self.partidos.items()
                if 0 < p.get("inicio_ts", 0) - ahora <= horas * 3600 and not self.reg.empezo(int(k))]

    def cada_cuanto(self, info):
        falta_min = (info["_ts"] - time.time()) / 60
        for limite, seg in C.FRECUENCIA:
            if falta_min <= limite:
                return seg
        return None

    def lecturas_completas(self, tope_seg=20):
        ahora = time.time()
        pend = []
        for evid, cuando in self.proxima.items():
            info = self.reg.eventos.get(evid)
            if not info or self.reg.empezo(evid) or cuando > ahora:
                continue
            cada = self.cada_cuanto(info)
            if cada is not None:
                pend.append((info["_ts"], evid, cada))
        pend.sort()
        t0 = time.time()
        for i in range(0, len(pend), F5C.KAMBI_LOTE):
            if time.time() - t0 > tope_seg or self.salir:
                break
            lote = pend[i:i + F5C.KAMBI_LOTE]
            ids = [e for _, e, _ in lote]
            bos, eventos = F.kambi_mercados(ids)
            if bos is None:
                for _, e, _ in lote:
                    self.proxima[e] = time.time() + 60
                continue
            filas = F.filas_kambi(bos)
            for e in ids:
                ev = (eventos or {}).get(e)
                if ev and ev.get("state") != "NOT_STARTED":
                    self.partido_empezo(e)
            self.reg.cuotas_leidas(filas, F5C.KAMBI_PRINCIPAL, completo=True,
                                   ids_eventos=[e for e in ids if e in (eventos or {})])
            por_ev = {}
            for f in filas:
                por_ev.setdefault(f["ev"], {})[f["k"]] = f
            for _, e, cada in lote:
                self.proxima[e] = time.time() + cada
                if e in (eventos or {}) and not self.reg.empezo(e):
                    self.filas[e] = por_ev.get(e, {})
                    self.anotar_bloque(e)
                    self.detectar(e)

    def anotar_bloque(self, evid, ahora=None):
        """Cobertura: bloque de 10 min en que se leyeron las cuotas de un partido en sus 3 h previas."""
        ahora = ahora or time.time()
        p = self.partidos.get(str(evid))
        if p and 0 < p["inicio_ts"] - ahora <= C.VENTANA_HORAS * 3600:
            b = int(ahora // C.BLOQUE_SEG)
            if b not in p["bloques"]:
                p["bloques"].append(b)

    def releer(self, evid):
        """Vuelve a leer en ese instante todas las cuotas del partido. ({k: fila} o None, hora)."""
        if self.reg.empezo(evid):
            return None, time.time()
        bos, eventos = F.kambi_mercados([evid])
        hora = time.time()
        if bos is None:
            return None, hora
        ev = (eventos or {}).get(evid)
        if not ev or ev.get("state") != "NOT_STARTED":
            if ev:
                self.partido_empezo(evid)
            return None, hora
        filas = F.filas_kambi(bos)
        self.reg.cuotas_leidas(filas, F5C.KAMBI_PRINCIPAL, completo=True, ids_eventos=[evid])
        fresca = {f["k"]: f for f in filas}
        self.filas[evid] = fresca
        self.anotar_bloque(evid, hora)
        return fresca, hora

    def partido_empezo(self, evid):
        if evid in self.reg.cerrados:
            return
        self.reg.cerrar_evento(evid)
        self.filas.pop(evid, None)
        self.proxima.pop(evid, None)

    # ------------------------------------------------------------------ Pinnacle
    def refrescar_pinnacle(self):
        ahora = time.time()
        if ahora - self.pin_mu_cuando >= C.PIN_PARTIDOS_CADA:
            mu = F.pin(f"/leagues/{C.PIN_LIGA}/matchups")
            if mu is not None:
                self.pin_mu = mu
            self.pin_mu_cuando = ahora
        cerca = bool(self.proximos(1.5))
        hora, _ = self.pin_mk
        if self.pareja and ahora - hora >= (C.PIN_CUOTAS_CERCA if cerca else C.PIN_CUOTAS_LEJOS):
            mk = F.pin(f"/leagues/{C.PIN_LIGA}/markets/straight")
            if mk is not None:
                self.pin_mk = (time.time(), F.pinnacle_proposiciones(self.pin_mu, mk))

    def emparejar(self, evid):
        if evid in self.pareja:
            return self.pareja[evid]
        info = self.reg.eventos.get(evid)
        if not info:
            return None
        cands = []
        for m in self.pin_mu:
            if m.get("type") != "matchup" or m.get("parentId"):
                continue
            try:
                ini = datetime.strptime(m["startTime"][:19], "%Y-%m-%dT%H:%M:%S").replace(
                    tzinfo=timezone.utc).timestamp()
            except (KeyError, ValueError):
                continue
            h = next((p["name"] for p in m["participants"] if p["alignment"] == "home"), "")
            a = next((p["name"] for p in m["participants"] if p["alignment"] == "away"), "")
            if "(" in h or "(" in a:
                continue
            cands.append({"local": h, "visitante": a, "ts": ini, "liga": "NBA", "m": m})
        elegido = EM.mejor(info, cands, C.PIN_MARGEN_INICIO, revisar_competencia=False)
        if elegido:
            self.pareja[evid] = elegido["m"]["id"]
            p = self.partidos.get(str(evid))
            if p:
                p["emparejado"] = True
                p["pin_partido"] = f"{elegido['local']} - {elegido['visitante']}"
            return self.pareja[evid]
        return None

    def props_pinnacle(self, evid):
        """Cuotas de Pinnacle del partido (lista vacía si no hay o son viejas) y su hora."""
        pm = self.emparejar(evid)
        hora, props = self.pin_mk
        if not pm or not props or time.time() - hora > C.PIN_VIEJA:
            return [], hora
        return [p for p in props if p["pm"] == pm], hora

    # ------------------------------------------------------------------ detección
    def candidatas(self, filas, info, props):
        """Señales que cumplen todas las reglas, de mayor a menor ventaja, y las descartadas por el tope."""
        a, b = self.rango()
        permitidas = [f for f in filas if C.mercado_permitido(f) and f["st"] == "OPEN"]
        buenas, excesivas = [], []
        for h in contra_mercado(permitidas, info, props):
            if not a <= h["cuota"] <= b:
                continue
            if h["ventaja"] > C.VENTAJA_MAX:
                excesivas.append(h)
            elif h["ventaja"] >= C.VENTAJA_MIN:
                buenas.append(h)
        buenas.sort(key=lambda h: -h["ventaja"])
        return buenas, excesivas

    def detectar(self, evid):
        info = self.reg.eventos.get(evid)
        filas = list(self.filas.get(evid, {}).values())
        p = self.partidos.get(str(evid))
        if not info or not filas or not p or self.reg.empezo(evid):
            return
        props, hora_pin = self.props_pinnacle(evid)
        if p.get("alerta"):
            self.anotar_cierre(p["alerta"], info, props, hora_pin)
            return  # máximo una alerta por partido
        if not props or self.ctl.get("apagado") or self.terminada():
            return
        buenas, excesivas = self.candidatas(filas, info, props)
        for h in excesivas:
            self.descartar(evid, h, f"ventaja de {h['ventaja']:.1%}: pasa del tope del 15 %")
        if not buenas:
            return
        if self.ctl.get("pausa"):
            self.descartar(evid, buenas[0], "en pausa (no se avisa)")
            return
        self.enviar(evid, info, buenas[0])

    def descartar(self, evid, h, motivo):
        """Se anota una sola vez por apuesta y motivo, para el informe."""
        clave = f"{h['k']}|{motivo.split(':')[0]}"
        if any(d.get("clave") == clave for d in self.descartes[-500:]):
            return
        self.descartes.append({"clave": clave, "ev": evid, "partido": self.partidos[str(evid)]["nombre"],
                               "apuesta": h["apuesta"], "cuota": h["cuota"], "ventaja": h["ventaja"],
                               "motivo": motivo, "ts": time.time()})

    def enviar(self, evid, info, h):
        """Relee la cuota justo antes de enviar y envía la alerta si sigue cumpliendo todo."""
        fresca, hora = self.releer(evid)
        if fresca is None:
            self.descartar(evid, h, "no se pudo releer la cuota antes de enviar (o ya empezó)")
            return False
        props, hora_pin = self.props_pinnacle(evid)
        if not props:
            self.descartar(evid, h, "la cuota de Pinnacle ya no estaba al día al releer")
            return False
        buenas, _ = self.candidatas(list(fresca.values()), info, props)
        if not buenas:
            f = fresca.get(h["k"])
            motivo = ("la apuesta ya no estaba abierta al releerla" if not f or f["st"] != "OPEN" else
                      f"la cuota cambió al releerla ({h['cuota']:.2f} → {f['odds']:.2f}) y ya no cumple las reglas")
            self.descartar(evid, h, motivo)
            return False
        h2 = buenas[0]  # la de mayor ventaja con las cuotas releídas
        fila = fresca[h2["k"]]
        pin = _pinnacle_de(fila, info, props, _indice_pinnacle(props))
        a = {
            "id": f"{int(hora)}-{h2['k']}", "ev": evid, "k": h2["k"], "partido": info["nombre"],
            "local": info["local"], "visitante": info["visitante"], "inicio_ts": info["_ts"],
            "apuesta": describir(fila), "fila": {x: fila.get(x) for x in
                                                 ("k", "ev", "crit", "crit_es", "tipo", "lbl", "lbl_es", "otype", "line", "nsal", "part")},
            "cuota": fila["odds"], "pin_justa": h2["justa"], "pin_cuota": h2.get("pin_cuota") or (pin or {}).get("cuota"),
            "pin_ts": hora_pin, "ventaja": h2["ventaja"], "ventaja_alta": h2["ventaja"] >= C.VENTAJA_ALTA,
            "lectura_ts": hora, "detectada_ts": time.time(), "seguimiento": [], "faltan": list(C.SEGUIMIENTO_MIN),
            "resultado": None, "cierre": None, "ultimo_pin": None,
        }
        if h2["k"] == h["k"] and abs(h["cuota"] - fila["odds"]) > 1e-9:
            a["cuota_detectada"] = h["cuota"]
        boton = (f"Abrir en {self.casa}", self.enlace.replace("{id}", str(int(evid)))) if self.enlace else None
        envios = T.enviar_alerta(INF.texto_alerta(a, self.casa), None, boton)
        if not envios:
            self.descartar(evid, h2, "Telegram no aceptó el mensaje")
            return False
        a["enviada_ts"] = time.time()
        a["envios"] = envios
        self.alertas[a["id"]] = a
        self.partidos[str(evid)]["alerta"] = a["id"]
        self.ctl.setdefault("mensajes", {})
        for e in envios:
            self.ctl["mensajes"][str(e["id"])] = a["id"]
        self.ctl["ultima_alerta"] = a["id"]
        self.log(f"alerta enviada: {info['nombre']} (ventaja {a['ventaja']:.1%})")
        self.ultimo_guardado = self.ultimo_git = 0  # guardar y subir enseguida
        return True

    def anotar_cierre(self, aid, info, props, hora_pin):
        """Última cuota de Pinnacle de la apuesta de la alerta antes del inicio (cierre)."""
        a = self.alertas.get(aid)
        if not a or not props or time.time() >= a["inicio_ts"]:
            return
        p = _pinnacle_de(a["fila"], info, props, _indice_pinnacle(props))
        if not p or hora_pin <= a["enviada_ts"]:
            return
        a["ultimo_pin"] = {"justa": round(1 / p["p"], 3), "cuota": round(p["cuota"], 3), "ts": hora_pin}
        if hora_pin >= a["inicio_ts"] - 30 * 60:
            a["cierre"] = a["ultimo_pin"]

    # ------------------------------------------------------------------ seguimiento (2, 5 y 15 min)
    def seguimiento(self):
        ahora = time.time()
        for a in self.alertas.values():
            if not a.get("faltan") or ahora < a["enviada_ts"] + a["faltan"][0] * 60:
                continue
            minuto = a["faltan"].pop(0)
            if self.reg.empezo(a["ev"]) or ahora >= a["inicio_ts"]:
                a["seguimiento"].append({"min": minuto, "estado": "empezó el partido", "cuota": None})
                a["faltan"] = []
                continue
            fresca, hora = self.releer(a["ev"])
            f = (fresca or {}).get(a["k"])
            if fresca is None:
                est, cuota = "no se pudo leer", None
            elif not f:
                est, cuota = "quitada", None
            elif f["st"] != "OPEN":
                est, cuota = "suspendida", f["odds"]
            else:
                cuota = f["odds"]
                est = "igual" if abs(cuota - a["cuota"]) < 1e-9 else ("subió" if cuota > a["cuota"] else "bajó")
            a["seguimiento"].append({"min": minuto, "estado": est, "cuota": cuota, "hora": hora,
                                     "se_mantuvo": est in ("igual", "subió")})

    # ------------------------------------------------------------------ liquidación
    def liquidar(self, forzar=False):
        ahora = time.time()
        if not forzar and ahora - self.liq_cuando < 120:
            return
        self.liq_cuando = ahora
        for a in self.alertas.values():
            if a.get("resultado") or (not forzar and ahora - a.get("liq_intento", 0) < C.LIQ_REINTENTO):
                continue
            a["liq_intento"] = ahora
            try:
                r = R.liquidar_una(a, ahora)
            except Exception:
                self.log("error al liquidar:", error_corto())
                continue
            if r:
                r["ts"] = ahora
                a["resultado"] = r
                self.editar_mensaje(a)
                self.ultimo_guardado = 0

    def editar_mensaje(self, a):
        texto = INF.texto_alerta(a, self.casa) + "\n\n" + INF.texto_resultado(a)
        boton = (f"Abrir en {self.casa}", self.enlace.replace("{id}", str(int(a["ev"])))) if self.enlace else None
        for e in a.get("envios", []):
            T.editar_alerta(e, texto, boton)

    # ------------------------------------------------------------------ resumen e informes
    def dia_resumen(self, ahora=None):
        """Día del que toca el resumen: hoy desde las 11:30 p. m.; de madrugada, el de ayer."""
        h = col(ahora)
        if (h.hour, h.minute) >= C.RESUMEN_HORA:
            return h.date()
        if h.hour < 11:
            return h.date() - timedelta(days=1)
        return None

    def resumen_si_toca(self, ahora=None):
        dia = self.dia_resumen(ahora)
        if not dia or self.ctl.get("resumen_hecho", "") >= dia.isoformat():
            return False
        if dia < col(self.inicio_ts()).date() or dia >= col(C.fin_ts()).date():
            return False
        self.liquidar(forzar=True)
        self.tanda["fin"] = time.time()
        T.enviar(INF.resumen_diario(dia, self.tandas, self.partidos, list(self.alertas.values())))
        self.ctl["resumen_hecho"] = dia.isoformat()
        self.log("resumen diario enviado")
        self.ultimo_guardado = 0
        return True

    def _informe(self, clave, titulo, desde, hasta):
        self.liquidar(forzar=True)
        tg, md = INF.informe(titulo, list(self.alertas.values()), self.partidos, self.tandas, desde, hasta)
        T.enviar(tg)
        (C.DATA / "informes").mkdir(parents=True, exist_ok=True)
        with gzip.open(C.DATA / "informes" / f"{clave}.md.gz", "wt", encoding="utf-8") as fh:
            fh.write(md)
        self.ctl["informes"][clave] = ahora_iso()
        self.log(f"informe enviado: {titulo}")
        self.ultimo_guardado = 0

    def informes_si_toca(self, ahora=None):
        ahora = ahora or time.time()
        ini = self.inicio_ts()
        hechos = self.ctl["informes"]
        if "revision" not in hechos and ahora >= ini + C.DIAS_REVISION * 86400 and ini + C.DIAS_REVISION * 86400 < C.fin_ts():
            self._informe("revision", "Informe de revisión (4 semanas)", ini, ahora)
        # Mensual: el primer día de cada mes, el del mes anterior (solo la parte dentro de la prueba)
        h = col(ahora)
        mes_ini = h.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        ant_ini = (mes_ini - timedelta(days=1)).replace(day=1)
        clave = f"mensual-{ant_ini.strftime('%Y-%m')}"
        desde, hasta = max(ini, ant_ini.timestamp()), min(mes_ini.timestamp(), C.fin_ts())
        if clave not in hechos and desde < hasta:
            self._informe(clave, f"Informe mensual ({ant_ini.strftime('%m/%Y')})", desde, hasta)

    def cierre_de_prueba(self, ahora=None):
        """La prueba terminó: se liquida lo pendiente y se envía el informe final (una vez)."""
        ahora = ahora or time.time()
        if "final" in self.ctl["informes"]:
            return True
        self.liquidar(forzar=True)
        pendientes = [a for a in self.alertas.values() if not a.get("resultado")]
        if pendientes and ahora < C.fin_ts() + C.HORAS_ESPERA_FINAL * 3600:
            self.log(f"prueba terminada: faltan {len(pendientes)} resultados para el informe final")
            return False
        self._informe("final", f"Informe final de la prueba NBA (termina el {col(C.fin_ts()).strftime('%d/%m/%Y')})",
                      self.inicio_ts(), C.fin_ts())
        T.enviar(f"{INF.PRUEBA}\n\nLa prueba NBA terminó. Dejé de vigilar cuotas y no enviaré más alertas.")
        return True

    # ------------------------------------------------------------------ pedidos por Telegram
    def atender_pedidos(self, forzar=False):
        if not T.activo() or (not forzar and time.time() - self.ultimo_pedido < 10):
            return
        self.ultimo_pedido = time.time()
        for chat, texto, responde_a in self.pedidos.nuevos():
            self.ctl["tg_offset"] = self.pedidos.offset
            pedido = interpretar_pedido(texto)
            if pedido is None:
                T.enviar(NO_ENTENDI, chat=chat)
                continue
            cmd, dato = pedido
            self.log("pedido recibido:", cmd)  # solo el nombre, nunca el texto
            if cmd == "ayuda":
                T.enviar(AYUDA, chat=chat)
            elif cmd == "estado":
                T.enviar(self.texto_estado(), chat=chat)
            elif cmd == "detalle":
                T.enviar(self.texto_detalle(), chat=chat)
            elif cmd == "mas":
                T.enviar(self.texto_mas(responde_a), chat=chat)
            elif cmd == "apagar":
                self.ctl["apagado"] = True
                T.enviar(f"{INF.PRUEBA}\n\nAPAGADO. Dejé de leer cuotas y de avisar, también en las tandas "
                         "siguientes. Escribe \"encender\" para volver a prenderlo.", chat=chat)
            elif cmd == "encender":
                self.ctl["apagado"] = False
                T.enviar(f"{INF.PRUEBA}\n\nEncendido: vuelvo a leer cuotas y a avisar.", chat=chat)
            elif cmd == "pausa":
                self.ctl["pausa"] = True
                T.enviar(f"{INF.PRUEBA}\n\nListo: dejo de avisar (sigo registrando), también en las tandas "
                         "siguientes. Escribe \"seguir\" para volver.", chat=chat)
            elif cmd == "seguir":
                self.ctl["pausa"] = False
                T.enviar(f"{INF.PRUEBA}\n\nListo: vuelvo a avisar.", chat=chat)
            elif cmd == "rango_ver":
                T.enviar(f"{INF.PRUEBA}\n\nRango vigente: cuota de la casa entre {self.texto_rango()}. "
                         "Para cambiarlo escribe, por ejemplo, \"rango 1.40 2.00\".", chat=chat)
            elif cmd == "rango_invalido":
                T.enviar(f"{INF.PRUEBA}\n\nNo cambié el rango. Escribe \"rango\" y dos números entre "
                         f"{C.RANGO_LIMITES[0]:.2f} y {C.RANGO_LIMITES[1]:.2f}, el primero menor. "
                         f"Rango vigente: {self.texto_rango()}.", chat=chat)
            elif cmd == "rango":
                self.ctl["rango"] = list(dato)
                T.enviar(f"{INF.PRUEBA}\n\nListo: desde ahora solo aviso si la cuota de la casa está entre "
                         f"{self.texto_rango()}. Se mantiene en las tandas siguientes.", chat=chat)
            self.ultimo_guardado = self.ultimo_git = 0  # guardar el cambio enseguida
        if self.pedidos.offset is not None:
            self.ctl["tg_offset"] = self.pedidos.offset

    def texto_estado(self):
        ahora = time.time()
        prox = sorted((p["inicio_ts"], p["nombre"]) for p in self.partidos.values() if p.get("inicio_ts", 0) > ahora)
        hoy = col().date()
        al_hoy = [a for a in self.alertas.values() if col(a["enviada_ts"]).date() == hoy]
        pend = sum(1 for a in self.alertas.values() if not a.get("resultado"))
        estado = "APAGADO (escribe encender)" if self.ctl.get("apagado") else (
            "en pausa (escribe seguir)" if self.ctl.get("pausa") else "avisando")
        return "\n".join([
            INF.PRUEBA, "", "Estado del agente NBA",
            f"• Tanda corriendo hace {(ahora - self.inicio) / 60:.0f} min (hora: {col().strftime('%H:%M')}).",
            f"• Prueba desde el {col(self.inicio_ts()).strftime('%d/%m/%Y')} hasta el "
            f"{col(C.fin_ts()).strftime('%d/%m/%Y')}.",
            f"• Estado: {estado}. Rango: cuota de la casa entre {self.texto_rango()}.",
            f"• Próximo partido: {prox[0][1]} a las {INF.hora(prox[0][0])}" if prox else "• Sin partidos NBA próximos.",
            f"• Alertas hoy: {len(al_hoy)} · en total: {len(self.alertas)} · sin resultado: {pend}.",
            f"• Cuotas leídas en esta tanda: {F.KAMBI.consultas} de la casa y {F.PIN.consultas} de Pinnacle "
            f"(fallidas {F.KAMBI.fallos + F.PIN.fallos})."])

    def texto_detalle(self):
        hoy = col().date()
        ps = sorted((p for p in self.partidos.values() if col(p.get("inicio_ts", 0)).date() == hoy),
                    key=lambda p: p["inicio_ts"])
        lineas = [INF.PRUEBA, "", f"Partidos NBA de hoy: {len(ps)}"]
        for p in ps:
            a = self.alertas.get(p.get("alerta") or "")
            extra = f" · alerta {INF.marca(a)} {a['apuesta']} @ {a['cuota']:.2f}" if a else ""
            lineas.append(f"• {INF.hora(p['inicio_ts'])} {p['nombre']} · vigilado {INF.cobertura(p):.0%}{extra}")
        return "\n".join(lineas + ["", INF.VERIFICA])

    def texto_mas(self, responde_a):
        aid = None
        if responde_a:
            aid = self.ctl.get("mensajes", {}).get(str(responde_a.get("id")))
            if not aid:
                return f"{INF.PRUEBA}\n\nNo encontré esa alerta. Escribe \"más\" solo para ver la última."
        aid = aid or self.ctl.get("ultima_alerta")
        a = self.alertas.get(aid or "")
        if not a:
            return f"{INF.PRUEBA}\n\nTodavía no hay alertas enviadas."
        return INF.texto_mas(a, self.casa)

    # ------------------------------------------------------------------ guardado
    def guardar(self, forzar=False):
        if not forzar and time.time() - self.ultimo_guardado < C.GUARDAR_CADA:
            return
        self.ultimo_guardado = time.time()
        self.tanda["fin"] = time.time()
        self.reg.guardar()
        limite = time.time() - 120 * 86400
        self.ctl["mensajes"] = dict(list(self.ctl.get("mensajes", {}).items())[-500:])
        escribir_json("control.json.gz", self.ctl)
        escribir_json("partidos.json.gz", {k: p for k, p in self.partidos.items() if p.get("inicio_ts", 0) > limite})
        escribir_json("alertas.json.gz", self.alertas)
        escribir_json("descartes.json.gz", self.descartes[-5000:])
        escribir_json("tandas.json.gz", self.tandas[-3000:])
        if C.GIT_CADA and (forzar or time.time() - self.ultimo_git >= (300 if self.git_fallos else C.GIT_CADA)):
            self.ultimo_git = time.time()
            self.subir_git()

    def _git(self, *args):
        """git sin mostrar su salida (podría traer la dirección del repositorio de datos)."""
        return subprocess.run(["git", "-C", C.GIT_DIR, *args], capture_output=True).returncode == 0

    def subir_git(self):
        ruta = os.path.relpath(C.DATA, C.GIT_DIR)
        self._git("add", "-A", "-f", ruta)  # -f: que ningún .gitignore deje fuera la memoria de la prueba
        hubo = self._git("commit", "-q", "-m", f"Prueba NBA: datos hasta {ahora_iso()}")
        if not hubo and not self.git_fallos:
            return
        for intento in range(4):
            if self._git("push", "-q", "origin", "HEAD"):
                self.git_fallos = 0
                self.log("datos subidos")
                return
            time.sleep(2 ** (intento + 1))
        self.git_fallos += 1
        self.log(f"no se pudieron subir los datos (fallos seguidos: {self.git_fallos})")
        if self.git_fallos in (1, 6):
            T.enviar(f"{INF.PRUEBA}\n\nNo pude guardar los datos en el repositorio privado. Reintento cada 5 "
                     "minutos. Si sigue fallando, revisa que el token del repositorio privado no haya vencido.")

    # ------------------------------------------------------------------ ciclo
    def escuchar(self, segundos):
        """Tanda rápida: solo atiende pedidos un rato."""
        fin = time.time() + segundos
        while time.time() < fin and not self.salir:
            self.atender_pedidos(forzar=True)
            time.sleep(10)

    def terminar_rapido(self, motivo):
        self.tanda["rapida"] = True
        self.tanda["motivo"] = motivo
        self.log("tanda rápida:", motivo)
        self.escuchar(60)
        try:
            self.liquidar(forzar=True)
            if not self.terminada():
                self.resumen_si_toca()
                self.informes_si_toca()
        except Exception:
            self.log("error:", error_corto())
        self.guardar(forzar=True)

    def correr(self):
        ocultar_en_registros()
        self.log("agente NBA iniciado; Telegram", "activo" if T.activo() else "SIN TOKEN",
                 "; chats autorizados:", len(T.chats()))
        self.iniciar_prueba()
        if self.terminada():
            self.tanda["rapida"], self.tanda["motivo"] = True, "prueba terminada"
            self.atender_pedidos(forzar=True)
            if not self.cierre_de_prueba():
                self.log("se reintenta el informe final en la próxima tanda")
            self.guardar(forzar=True)
            return
        if not F5C.casa_configurada():
            self.log("FALTA el secreto CASA_API_URL; el agente no corre")
            T.enviar(f"{INF.PRUEBA}\n\nNo encontré la dirección de la API de cuotas de la casa (secreto "
                     "CASA_API_URL). Sin ella no leo cuotas ni envío alertas.")
            self.guardar(forzar=True)
            return
        if self.ctl.get("apagado"):
            return self.terminar_rapido("apagado de emergencia")
        ok = self.leer_lista(forzar=True)
        if ok and not self.proximos(C.VENTANA_HORAS + 0.5):
            return self.terminar_rapido("ningún partido NBA en las próximas 3 horas")
        if not ok:
            self.log("AVISO: la API de cuotas de la casa no respondió (se sigue intentando)")
        while not self.salir and time.time() < self.fin:
            try:
                self.atender_pedidos()
                if self.ctl.get("apagado") or self.terminada():
                    break
                self.refrescar_pinnacle()
                ok = self.leer_lista() or ok
                for evid in self.proximos(72):
                    self.emparejar(evid)
                self.lecturas_completas()
                self.seguimiento()
                self.liquidar()
                self.resumen_si_toca()
                self.informes_si_toca()
                self.guardar()
                if ok and not self.proximos(C.VENTANA_HORAS + 0.5) and not any(
                        a.get("faltan") for a in self.alertas.values()):
                    self.log("ya no hay partidos NBA en las próximas 3 horas: fin de la tanda")
                    break
                if time.time() - self.ultimo_log >= 600:
                    self.ultimo_log = time.time()
                    self.log(f"vigilando {len(self.proximos(C.VENTANA_HORAS))} partidos en las próximas 3 h; "
                             f"lecturas casa {F.KAMBI.consultas} (fallidas {F.KAMBI.fallos}), "
                             f"Pinnacle {F.PIN.consultas} (fallidas {F.PIN.fallos}); rango {self.texto_rango()}; "
                             f"{'pausa' if self.ctl.get('pausa') else 'avisando'}")
            except Exception:
                self.log("error en el ciclo:", error_corto())
                time.sleep(10)
            time.sleep(1)
        self.log("guardando y saliendo")
        self.guardar(forzar=True)


if __name__ == "__main__":
    Agente().correr()
