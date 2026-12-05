"""
Prueba NBA: pruebas del agente simplificado (no se conecta a nada: todo se simula).

Comprueba:
1. Solo se entienden los comandos que siguen sirviendo (ayuda, estado, detalle, más, rango,
   pausa/seguir, apagar/encender); "solo NFL", "resumen" y similares ya no.
2. Mercados: solo ganador, hándicap y totales de NBA (sin jugadores ni Pago Anticipado).
3. Reglas: rango 1.40–2.00, ventaja mínima 6 %, tope del 15 % medido sobre la ventaja que
   muestra el mensaje, advertencia de 10 % a 15 %, una sola alerta por partido (la de mayor ventaja).
4. Relectura justo antes de enviar: si la cuota cambió se recalcula y solo se envía si sigue cumpliendo.
5. Memoria entre tandas: inicio, apagar, pausa y rango se conservan en control.json.gz.
6. Cuota de cierre de Pinnacle y comparación contra el cierre.
7. Liquidación con dos fuentes; si no coinciden, "por revisar"; tercera fuente de respaldo.
8. Tanda rápida si no hay partido NBA en las próximas 3 horas; fin de la prueba el 15/02/2027
   con informe final (una sola vez); resumen diario, revisión a las 4 semanas e informe mensual.
9. Seguridad: solo responde a tu chat; los registros y los datos no traen token, chat ni mensajes;
   fecha de vencimiento del token.

    python nba_prueba.py
"""
import contextlib
import gzip
import io
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

TOKEN = "TOKEN-FALSO-DE-PRUEBA-no-es-real"
MI_CHAT = "987654321"
EXTRANO = "555000111"
CASA_URL = "https://api-casa.example/offering/prueba"
tmp = tempfile.mkdtemp()
os.environ.update({"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": MI_CHAT, "NBA_DATA": tmp,
                   "CASA_API_URL": CASA_URL})
os.environ.pop("GITHUB_ACTIONS", None)

import nba_config as C  # noqa: E402
import f5_fuentes as F  # noqa: E402
import f5_telegram as T  # noqa: E402
import nba_agente as A  # noqa: E402
import nba_informe as INF  # noqa: E402
import nba_resultados as R  # noqa: E402

EV = 1028754491
INICIO = time.time() + 2 * 3600  # el partido empieza en 2 horas


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------ casa y Pinnacle simuladas
casa = {"spread": 1.89, "total": 1.95, "ml": 1.70, "jug": 1.95, "pago": 1.95, "st": "OPEN",
        "estado": "NOT_STARTED", "falla": False, "lecturas": 0, "cambio_al_releer": None}


def _bo(i, crit, tipo, outcomes):
    return {"id": i, "eventId": EV, "criterion": {"englishLabel": crit, "label": crit},
            "betOfferType": {"englishName": tipo}, "outcomes": outcomes}


def _o(i, odds, otype, lbl, line=None, part=None, st=None):
    o = {"id": i, "odds": round(odds * 1000), "type": otype, "englishLabel": lbl, "label": lbl,
         "status": st or casa["st"]}
    if line is not None:
        o["line"] = round(line * 1000)
    if part:
        o["participant"] = part
    return o


def falsa_casa(ids, op=None):
    casa["lecturas"] += 1
    if casa["falla"]:
        return None, None
    if casa["cambio_al_releer"] and casa["lecturas"] > 1:
        casa.update(casa["cambio_al_releer"])
        casa["cambio_al_releer"] = None
    bos = [
        _bo(10, "Point Spread - Including Overtime", "Handicap",
            [_o(101, casa["spread"], "OT_ONE", "Miami Heat", -3.5), _o(102, 1.95, "OT_TWO", "Atlanta Hawks", 3.5)]),
        _bo(11, "Total Points - Including Overtime", "Over/Under",
            [_o(111, casa["total"], "OT_OVER", "Over", 230.5), _o(112, 1.85, "OT_UNDER", "Under", 230.5)]),
        _bo(12, "Moneyline - Including Overtime", "Match",
            [_o(121, casa["ml"], "OT_ONE", "1"), _o(122, 2.2, "OT_TWO", "2")]),
        _bo(13, "Points scored by the player - Including Overtime", "Player Occurrence Line",
            [_o(131, casa["jug"], "OT_OVER", "Over", 20.5, "Tyler Herro"), _o(132, 1.8, "OT_UNDER", "Under", 20.5, "Tyler Herro")]),
        _bo(14, "Total Points - Including Overtime (Pago Anticipado)", "Over/Under",
            [_o(141, casa["pago"], "OT_OVER", "Over", 228.5), _o(142, 1.8, "OT_UNDER", "Under", 228.5)]),
    ]
    return bos, {EV: {"id": EV, "state": casa["estado"]}}


def lista_casa(op, ruta):
    return {"events": [{"event": {"id": EV, "name": "Miami Heat - Atlanta Hawks", "homeName": "Miami Heat",
                                  "awayName": "Atlanta Hawks", "start": iso(INICIO), "state": "NOT_STARTED",
                                  "path": [{"englishName": "Basketball"}, {"englishName": "NBA"}]},
                        "betOffers": []}]}


# Precios justos de Pinnacle (sin margen): spread Miami -3.5 → 1.75 (ventaja 1.89/1.75−1 = 8 %),
# más de 230.5 → 1.80 (ventaja 8,3 %), ganador Miami → 1.50 (ventaja 13 %, pero 1.70 está en rango).
pin_justas = {("margen", "ge", 4): 1.75, ("margen", "le", 3): 2.33, ("point", "ge", 231): 1.80,
              ("point", "le", 230): 2.25, ("ganador", "home", None): 1.50, ("ganador", "away", None): 3.0}


def props_pin():
    out = []
    for (stat, d, t), justa in pin_justas.items():
        out.append({"pm": 777, "quien": "partido", "stat": stat, "per": "full", "dir": d, "t": t,
                    "p": 1 / justa, "cuota": round(justa * 0.97, 3)})
    out.append({"pm": 777, "quien": "j:tyler herro", "stat": "point", "per": "full", "dir": "ge", "t": 21,
                "p": 1 / 1.6, "cuota": 1.55})
    return out


F.kambi_mercados = falsa_casa
F.kambi = lista_casa
F.pin = lambda ruta: None


def preparar(ag):
    ag.pin_mu = [{"id": 777, "type": "matchup", "startTime": iso(INICIO).replace("Z", "+00:00"),
                  "participants": [{"name": "Miami Heat", "alignment": "home"},
                                   {"name": "Atlanta Hawks", "alignment": "away"}],
                  "league": {"name": "NBA"}}]
    ag.pin_mk = (time.time(), props_pin())
    ag.pin_mu_cuando = time.time()


# ------------------------------------------------------------------ Telegram simulado
enviados, editados, botones, cola = [], [], [], []
_n = [1000]


def falso_llamar(metodo, datos=None, timeout=40, archivos=None):
    if metodo == "sendMessage":
        enviados.append((str(datos["chat_id"]), datos["text"]))
        botones.append(datos.get("reply_markup"))
        _n[0] += 1
        return {"message_id": _n[0]}
    if metodo in ("editMessageText", "editMessageCaption"):
        editados.append((str(datos["chat_id"]), datos["message_id"], datos.get("text") or datos.get("caption")))
        return {"message_id": datos["message_id"]}
    if metodo == "getUpdates":
        res, cola[:] = list(cola), []
        return res
    return None


T._llamar = falso_llamar


def msg(uid, chat, texto, tipo="private", bot=False, responde_a=None):
    m = {"chat": {"id": int(chat), "type": tipo}, "from": {"id": int(chat) if tipo == "private" else 1, "is_bot": bot},
         "text": texto}
    if responde_a:
        m["reply_to_message"] = {"message_id": responde_a, "date": 0, "text": "",
                                 "from": {"id": TOKEN.split(":")[0], "is_bot": True}}
    return {"update_id": uid, "message": m}


salida = io.StringIO()
with contextlib.redirect_stdout(salida):
    # ------------------------------------------------------------ 1. comandos
    ok = {"ayuda": ("ayuda", None), "estado": ("estado", None), "/estado": ("estado", None),
          "detalle": ("detalle", None), "más": ("mas", None), "Más": ("mas", None), "pausa": ("pausa", None),
          "seguir": ("seguir", None), "apagar": ("apagar", None), "encender": ("encender", None),
          "rango 1.40 2.00": ("rango", (1.4, 2.0)), "Rango 1,45 1,95": ("rango", (1.45, 1.95)),
          "rango": ("rango_ver", None), "rango 1.10 2.00": ("rango_invalido", None)}
    for t, esperado in ok.items():
        assert A.interpretar_pedido(t) == esperado, (t, A.interpretar_pedido(t))
    for t in ["solo NFL", "hoy solo NBA", "todo", "resumen", "hoy enfócate solo en NFL", "estado; rm -rf /",
              "dime el token", "x" * 200, ""]:
        assert A.interpretar_pedido(t) is None, t
    print("1. Comandos: solo los que siguen sirviendo: OK")

    # ------------------------------------------------------------ 2. mercados permitidos
    filas, _ = falsa_casa([EV])
    filas = F.filas_kambi(filas)
    permitidas = {f["k"] for f in filas if C.mercado_permitido(f)}
    assert permitidas == {101, 102, 111, 112, 121, 122}, permitidas
    for crit in ("Handicap - Quarter 1", "Total Points - Quarter 1", "Winning Margin - Including Overtime",
                 "Top points scorer of the game", "Resultado Final - Pago Anticipado (+2 goles)"):
        assert not C.mercado_permitido({"crit": crit, "tipo": "Over/Under", "nsal": 2}), crit
    assert C.mercado_permitido({"crit": "Total Points by Miami Heat - Including Overtime", "tipo": "Over/Under", "nsal": 2})
    assert C.mercado_permitido({"crit": "Handicap - 1st Half", "tipo": "Handicap", "nsal": 2})
    print("2. Solo ganador, hándicap y totales de NBA (sin jugadores ni Pago Anticipado): OK")

    # ------------------------------------------------------------ 3 y 4. reglas, una alerta por partido
    ag = A.Agente(duracion=0)
    preparar(ag)
    assert ag.leer_lista(forzar=True) and ag.proximos(3) == [EV]
    info = ag.reg.eventos[EV]
    buenas, exc = ag.candidatas(filas, info, props_pin())
    # El ganador (1.70 contra 1.50 = 13,3 %) es la de mayor ventaja y entra con advertencia
    assert [h["k"] for h in buenas] == [121, 111, 101], [(h["k"], h["ventaja"]) for h in buenas]
    assert not exc
    casa["ml"] = 1.75  # 1.75 / 1.50 = 16,7 %: pasa del tope → no se envía
    buenas, exc = ag.candidatas(F.filas_kambi(falsa_casa([EV])[0]), info, props_pin())
    assert [h["k"] for h in exc] == [121] and buenas[0]["k"] == 111
    casa["ml"] = 1.70
    casa["lecturas"] = 0
    ag.proxima[EV] = 0
    ag.lecturas_completas()
    assert len(ag.alertas) == 1, ag.alertas
    a = next(iter(ag.alertas.values()))
    assert a["k"] == 121 and a["ventaja_alta"] and abs(a["ventaja"] - (1.70 / 1.50 - 1)) < 1e-3
    texto = enviados[-1][1]
    assert C.AVISO_VENTAJA_ALTA in texto and INF.VERIFICA in texto and "ventaja +13.3 %" in texto, texto
    assert casa["lecturas"] == 2, "no se releyó la cuota justo antes de enviar"
    assert len(texto.split("\n")) <= 9, "la alerta debe ser corta"
    # Segunda pasada: el partido ya tiene su alerta → ninguna más, aunque haya otras señales
    n = len(enviados)
    ag.proxima[EV] = 0
    ag.lecturas_completas()
    ag.detectar(EV)
    assert len(enviados) == n and len(ag.alertas) == 1, "más de una alerta por partido"
    print("3. Rango, ventaja mínima, tope del 15 % sobre la ventaja del mensaje, advertencia 10–15 %, "
          "una alerta por partido (la de mayor ventaja): OK")

    # Relectura: la cuota cambia justo antes de enviar
    ag2 = A.Agente(duracion=0)
    ag2.alertas, ag2.partidos = {}, {}
    preparar(ag2)
    ag2.leer_lista(forzar=True)
    casa.update({"ml": 1.60, "lecturas": 0, "cambio_al_releer": {"total": 1.97}})  # ganador sin ventaja
    ag2.filas[EV] = {f["k"]: f for f in F.filas_kambi(falsa_casa([EV])[0])}
    ag2.detectar(EV)
    a2 = next(iter(ag2.alertas.values()))
    assert a2["k"] == 111 and a2["cuota"] == 1.97 and a2["cuota_detectada"] == 1.95, a2
    casa.update({"total": 1.95})
    ag3 = A.Agente(duracion=0)
    ag3.alertas, ag3.partidos = {}, {}
    preparar(ag3)
    ag3.leer_lista(forzar=True)
    casa.update({"lecturas": 0, "spread": 1.80, "ml": 1.55, "cambio_al_releer": {"total": 1.82}})  # nada llega al 6 %
    ag3.filas[EV] = {f["k"]: f for f in F.filas_kambi(falsa_casa([EV])[0])}
    n = len(enviados)
    ag3.detectar(EV)
    assert len(enviados) == n and not ag3.alertas and "ya no cumple" in ag3.descartes[-1]["motivo"]
    casa.update({"total": 1.95, "spread": 1.89, "ml": 1.70, "st": "SUSPENDED", "lecturas": 0})
    ag3.filas[EV] = {f["k"]: dict(f, st="OPEN") for f in F.filas_kambi(falsa_casa([EV])[0])}
    ag3.detectar(EV)
    assert not ag3.alertas and "ya no estaba abierta" in ag3.descartes[-1]["motivo"]
    casa["st"] = "OPEN"
    print("4. Relectura justo antes de enviar (recalcula con la cuota nueva; no envía si ya no cumple): OK")

    # ------------------------------------------------------------ 5. memoria entre tandas
    cola[:] = [msg(1, EXTRANO, "apagar"), msg(2, MI_CHAT, "rango 1.45 1.95"), msg(3, MI_CHAT, "pausa"),
               msg(4, MI_CHAT, "apagar"), msg(5, MI_CHAT, "estado"), msg(6, MI_CHAT, "solo NFL")]
    ag.atender_pedidos(forzar=True)
    ag.guardar(forzar=True)
    nuevo = A.Agente(duracion=0)
    assert nuevo.ctl["apagado"] and nuevo.ctl["pausa"] and nuevo.rango() == (1.45, 1.95)
    assert nuevo.ctl["inicio"] is None or nuevo.ctl["inicio"] == ag.ctl["inicio"]
    assert nuevo.pedidos.offset == 7, "el último pedido leído no se recordó (se repetiría en la tanda siguiente)"
    assert nuevo.ctl["fin"] == "2027-02-15" and len(nuevo.tandas) >= 2
    cola[:] = [msg(7, MI_CHAT, "encender"), msg(8, MI_CHAT, "seguir"), msg(9, MI_CHAT, "rango 1.40 2.00")]
    nuevo.atender_pedidos(forzar=True)
    nuevo.guardar(forzar=True)
    otro = A.Agente(duracion=0)
    assert not otro.ctl["apagado"] and not otro.ctl["pausa"] and otro.rango() == (1.40, 2.00)
    print("5. Inicio, apagar, pausa, rango y último pedido se conservan entre tandas: OK")

    # ------------------------------------------------------------ 6. cierre de Pinnacle
    a["inicio_ts"] = time.time() + 20 * 60  # faltan 20 min: la lectura cuenta como cierre
    pin_justas[("ganador", "home", None)] = 1.62
    ag.pin_mk = (time.time() + 1, props_pin())
    ag.anotar_cierre(a["id"], info, props_pin(), time.time() + 1)
    assert a["cierre"]["justa"] == 1.62 and abs(a["cuota"] / 1.62 - 1 - 0.049) < 0.01
    assert "mejor que el cierre" in INF.texto_cierre(a)
    print("6. Cuota de Pinnacle de la alerta y de cierre, y comparación contra el cierre: OK")

    # ------------------------------------------------------------ 7. liquidación con dos fuentes
    a["inicio_ts"] = time.time() - 4 * 3600

    def fuentes(*marcs):
        return lambda info, con_tercera=False: [
            {"fuente": f, "estado": "final", "full": m, "h1": None} for f, m in marcs
            if con_tercera or f != "365Scores"]

    r = R.liquidar_una(a, leer=fuentes(("ESPN", (105, 100)), ("LiveScore", (105, 100))))
    assert r["estado"] == "ganada" and r["unidades"] == 0.7 and r["fuentes"] == ["ESPN", "LiveScore"], r
    r = R.liquidar_una(a, leer=fuentes(("ESPN", (105, 100)), ("LiveScore", (100, 105))))
    assert r["estado"] == "por revisar" and "no coinciden" in r["detalle"], r
    assert R.liquidar_una(a, leer=fuentes(("ESPN", (105, 100)))) is None, "con una sola fuente no se liquida"
    a["inicio_ts"] = time.time() - 7 * 3600
    r = R.liquidar_una(a, leer=fuentes(("ESPN", (99, 100)), ("365Scores", (99, 100))))
    assert r["estado"] == "perdida" and r["unidades"] == -1, r
    a["inicio_ts"] = time.time() - 49 * 3600
    r = R.liquidar_una(a, leer=fuentes(("ESPN", (99, 100))))
    assert r["estado"] == "por revisar" and "segunda fuente" in r["detalle"]
    # Otros mercados: hándicap, total, total de equipo y primera mitad
    base = {"local": "Miami Heat", "visitante": "Atlanta Hawks", "cuota": 1.9}
    casos = [({"crit": "Point Spread - Including Overtime", "tipo": "Handicap", "otype": "OT_TWO", "line": 3.5, "nsal": 2},
              (105, 100), "perdida"),
             ({"crit": "Total Points - Including Overtime", "tipo": "Over/Under", "otype": "OT_UNDER", "line": 230.5, "nsal": 2},
              (105, 100), "ganada"),
             ({"crit": "Total Points by Miami Heat - Including Overtime", "tipo": "Over/Under", "otype": "OT_OVER",
               "line": 110.5, "nsal": 2}, (105, 100), "perdida"),
             ({"crit": "Moneyline - Including Overtime", "tipo": "Match", "otype": "OT_TWO", "line": None, "nsal": 2},
              (105, 100), "perdida")]
    for fila, marc, esperado in casos:
        assert R.resultado_de(dict(base, fila=fila), marc, ["ESPN", "LiveScore"])["estado"] == esperado, fila
    h1 = dict(base, fila={"crit": "Handicap - 1st Half", "tipo": "Handicap", "otype": "OT_ONE", "line": -2.5, "nsal": 2},
              inicio_ts=time.time() - 4 * 3600, ev=1)
    r = R.liquidar_una(h1, leer=lambda info, con_tercera=False: [
        {"fuente": "ESPN", "estado": "final", "full": (99, 100), "h1": (55, 50)},
        {"fuente": "LiveScore", "estado": "final", "full": (99, 100), "h1": (55, 50)}])
    assert r["estado"] == "ganada", r
    assert R.acordar([{"fuente": "ESPN", "estado": "final", "full": (1, 2)}], "full")[2] == "falta"
    # Datos reales de una alerta de la comprobación (Miami 105 - Atlanta 100, Atlanta +3.5: perdida)
    print("7. Liquidación con dos fuentes, \"por revisar\" si no coinciden y tercera fuente de respaldo: OK")

    # ------------------------------------------------------------ edición del mensaje con el resultado
    a["resultado"] = None
    a["liq_intento"] = 0
    R_orig = R.liquidar_una
    R.liquidar_una = lambda al, ahora=None: {"estado": "ganada", "unidades": 0.7, "detalle": "marcador 105-100",
                                             "fuentes": ["ESPN", "LiveScore"]}
    ag.liquidar(forzar=True)
    R.liquidar_una = R_orig
    assert editados and "✅ Ganada (+0.70 u)" in editados[-1][2] and editados[-1][0] == MI_CHAT
    cola[:] = [msg(20, MI_CHAT, "más", responde_a=a["envios"][0]["id"])]
    ag.atender_pedidos(forzar=True)
    assert "Pinnacle" in enviados[-1][1] and "SIN confirmar" in enviados[-1][1] and INF.VERIFICA in enviados[-1][1]
    print("   Mensaje editado con ✅/❌ y \"más\" con la explicación completa: OK")

    # ------------------------------------------------------------ 8. tandas, fin, resumen e informes
    os.environ["NBA_DURACION"] = "0"
    for k in list(ag.partidos):
        ag.partidos[k]["inicio_ts"] = time.time() + 6 * 3600
    ag.ctl.update({"apagado": False, "pausa": False, "rango": [1.4, 2.0]})
    ag.guardar(forzar=True)
    F.kambi = lambda op, ruta: {"events": []}
    rap = A.Agente(duracion=0)
    rap.escuchar = lambda s: None
    rap.correr()
    assert rap.tanda["rapida"] and "3 horas" in rap.tanda["motivo"]
    F.kambi = lista_casa

    assert C.fin_ts() == datetime(2027, 2, 15, tzinfo=C.HORA_LOCAL).timestamp()
    assert not ag.terminada(C.fin_ts() - 1) and ag.terminada(C.fin_ts())
    fin = C.fin_ts()
    a["resultado"] = None
    R.liquidar_una = lambda al, ahora=None: None
    n = len(enviados)
    assert not ag.cierre_de_prueba(fin + 3600) and len(enviados) == n, "informe final con resultados pendientes"
    R.liquidar_una = lambda al, ahora=None: {"estado": "perdida", "unidades": -1, "detalle": "x", "fuentes": ["ESPN", "LiveScore"]}
    assert ag.cierre_de_prueba(fin + 7200)
    assert any("Informe final" in t for _, t in enviados[n:]) and (Path(tmp) / "informes" / "final.md.gz").exists()
    n = len(enviados)
    assert ag.cierre_de_prueba(fin + 9000) and len(enviados) == n, "el informe final se envió dos veces"
    R.liquidar_una = R_orig

    ag.ctl["inicio"] = iso(datetime(2026, 12, 10, 12, tzinfo=C.HORA_LOCAL).timestamp())
    ag.ctl["informes"] = {}
    a["resultado"] = {"estado": "ganada", "unidades": 0.7}
    a["enviada_ts"] = datetime(2026, 12, 20, 15, tzinfo=C.HORA_LOCAL).timestamp()
    ag.liquidar = lambda forzar=False: None
    n = len(enviados)
    ag.informes_si_toca(datetime(2027, 1, 1, 11, 5, tzinfo=C.HORA_LOCAL).timestamp())
    assert list(ag.ctl["informes"]) == ["mensual-2026-12"] and "Informe mensual (12/2026)" in enviados[-1][1]
    ag.informes_si_toca(datetime(2027, 1, 1, 11, 35, tzinfo=C.HORA_LOCAL).timestamp())
    assert len(enviados) == n + 1, "el informe mensual se envió dos veces"
    ag.informes_si_toca(datetime(2027, 1, 7, 12, 5, tzinfo=C.HORA_LOCAL).timestamp())
    assert "revision" in ag.ctl["informes"] and "revisión (4 semanas)" in enviados[-1][1]
    assert "Contra el cierre de Pinnacle: 1 de 1" in enviados[-1][1], enviados[-1][1]
    ag.informes_si_toca(datetime(2027, 2, 1, 11, 5, tzinfo=C.HORA_LOCAL).timestamp())
    assert "mensual-2027-01" in ag.ctl["informes"]

    assert ag.dia_resumen(datetime(2026, 12, 20, 23, 40, tzinfo=C.HORA_LOCAL).timestamp()).day == 20
    assert ag.dia_resumen(datetime(2026, 12, 21, 0, 10, tzinfo=C.HORA_LOCAL).timestamp()).day == 20
    assert ag.dia_resumen(datetime(2026, 12, 21, 15, 0, tzinfo=C.HORA_LOCAL).timestamp()) is None
    ag.tandas = [{"inicio": a["enviada_ts"] - 600, "fin": a["enviada_ts"] + 1800, "rapida": False},
                 {"inicio": a["enviada_ts"] - 7200, "fin": a["enviada_ts"] - 7100, "rapida": True}]
    ag.partidos[str(EV)].update({"inicio_ts": a["enviada_ts"] + 3600, "bloques": list(range(12))})
    res = INF.resumen_diario(datetime(2026, 12, 20).date(), ag.tandas, ag.partidos, [a])
    assert "Tandas que corrieron: 2 (1 vigilando, 1 rápidas" in res and "vigilados en las 3 h previas: 1" in res
    assert "✅ Miami Heat - Atlanta Hawks" in res and INF.VERIFICA in res, res
    print("8. Tanda rápida sin partidos cerca, fin el 15/02/2027 con informe final (una vez), resumen diario, "
          "revisión a las 4 semanas e informe mensual: OK")

# ------------------------------------------------------------ 9. seguridad
destinos = {c for c, _ in enviados} | {c for c, _, _ in editados}
assert destinos == {MI_CHAT}, destinos
for _, t in enviados:
    assert TOKEN not in t and CASA_URL not in t and tmp not in t
impreso = "\n".join(x for x in salida.getvalue().splitlines() if not x.startswith("::add-mask::"))
for prohibido in (TOKEN, MI_CHAT, EXTRANO, CASA_URL, "rango 1.45", "api.telegram.org"):
    assert prohibido not in impreso, f"los registros muestran algo que no deben: {prohibido[:10]}"
for ruta in Path(tmp).rglob("*"):
    if ruta.is_file():
        datos = ruta.read_bytes()
        if ruta.suffix == ".gz":
            datos = gzip.decompress(datos)
        for prohibido in (MI_CHAT, EXTRANO, TOKEN, CASA_URL):
            assert prohibido.encode() not in datos, f"{ruta.name} guarda algo que no debe"
NOMBRE = "rush" + "bet"  # armado por partes para que este archivo tampoco lo contenga
import f5_comparar_copias  # noqa: E402

raiz = Path(__file__).resolve().parent.parent
for rel in f5_comparar_copias.COMPARTIDOS:  # todo lo que va a la copia pública
    assert NOMBRE not in (raiz / rel).read_text().lower(), f"{rel} nombra la casa"
print(salida.getvalue().count("OK") and "\n".join(x for x in salida.getvalue().splitlines() if "OK" in x))
print("9. Solo tu chat; registros y datos sin token, chat ni mensajes; sin el nombre de la casa en el código: OK")

import f5_probar_guardado as G  # noqa: E402

with contextlib.redirect_stdout(io.StringIO()) as out:
    assert G.revisar_vencimiento({"github-authentication-token-expiration": "2027-06-30 00:00:00 UTC"}) == "2027-06-30"
    n = len(enviados)
    hora_11 = datetime(2026, 12, 20, 11, 5, tzinfo=C.HORA_LOCAL)
    assert G.revisar_vencimiento({"github-authentication-token-expiration": "2027-01-31 00:00:00 UTC"}, hora_11) == "2027-01-31"
    assert len(enviados) == n + 1 and "vence el 2027-01-31" in enviados[-1][1]
    assert G.revisar_vencimiento({}) == "sin vencimiento"
assert "vence el 2027-06-30" in out.getvalue() and "AVISO" in out.getvalue()
print("   Fecha de vencimiento del token en el registro y aviso si vence antes del final: OK")
print("Todas las pruebas del agente NBA pasaron.")
