"""
Prueba NBA: liquidación automática de cada alerta con DOS fuentes gratis de resultados.

Fuentes (sin clave):
- ESPN (marcador final y por cuartos).
- LiveScore (marcador final y por cuartos; trae el mismo número de partido de Kambi, así
  que casi siempre el emparejamiento es exacto).
- 365Scores, solo como respaldo: si a las 6 horas del inicio una de las dos primeras no
  tiene el marcador, se usa esta como segunda fuente.

Reglas:
- Se liquida solo cuando DOS fuentes dan el mismo marcador ("confirmado").
- Si dos fuentes no coinciden: "por revisar" (no se cuenta como ganada ni perdida).
- Si a las 48 horas no hay dos fuentes: "por revisar (falta una segunda fuente)".
- Partido aplazado o cancelado (según las fuentes) a las 48 horas: "nula".
- Marcador final con prórroga; primera mitad = suma de los dos primeros cuartos.
- 1 unidad por alerta, a la cuota con que se envió la alerta.
"""
import time
from datetime import datetime, timedelta, timezone

import requests

import f5_emparejar as EM
import nba_config as C
from f5_resultados import valor_apuesta

S = requests.Session()
S.headers["User-Agent"] = "Mozilla/5.0 (compatible; prueba en papel)"
_cache = {}


def _get(url, params=None, cache_seg=600):
    clave = (url, tuple(sorted((params or {}).items())))
    hit = _cache.get(clave)
    if hit and time.time() - hit[0] < cache_seg:
        return hit[1]
    for intento in range(3):
        try:
            r = S.get(url, params=params, timeout=30)
            if r.status_code == 200:
                d = r.json()
                _cache[clave] = (time.time(), d)
                return d
            if r.status_code == 404:
                return None
        except (requests.RequestException, ValueError):
            pass
        time.sleep(2 * (intento + 1))
    return None


def _ts(txt, fmt):
    try:
        return datetime.strptime(txt, fmt).replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def _n(x):
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- fuentes
def espn(fecha):
    """Partidos de ESPN de un día (fecha AAAAMMDD, hora de EE. UU.)."""
    d = _get(C.ESPN_URL, {"dates": fecha, "limit": 100})
    out = []
    for e in (d or {}).get("events", []):
        comp = (e.get("competitions") or [{}])[0]
        eq = {c.get("homeAway"): c for c in comp.get("competitors", [])}
        if "home" not in eq or "away" not in eq:
            continue
        tipo = (e.get("status") or {}).get("type") or {}
        nombre = tipo.get("name", "")
        estado = {"STATUS_POSTPONED": "aplazado", "STATUS_CANCELED": "cancelado"}.get(
            nombre, "final" if tipo.get("completed") else "en curso")
        p = {"fuente": "ESPN", "ts": _ts((e.get("date") or "")[:16], "%Y-%m-%dT%H:%M"),
             "local": eq["home"]["team"].get("displayName", ""), "visitante": eq["away"]["team"].get("displayName", ""),
             "estado": estado, "full": None, "h1": None, "kambi": None}
        if estado == "final":
            p["full"] = (_n(eq["home"].get("score")), _n(eq["away"].get("score")))
            lh = [_n(x.get("value")) or 0 for x in eq["home"].get("linescores", [])]
            la = [_n(x.get("value")) or 0 for x in eq["away"].get("linescores", [])]
            if len(lh) >= 2 and len(la) >= 2:
                p["h1"] = (lh[0] + lh[1], la[0] + la[1])
        out.append(p)
    return out


def livescore(fecha):
    """Partidos de NBA en LiveScore de un día (fecha AAAAMMDD, hora Colombia)."""
    d = _get(C.LIVESCORE_URL.format(fecha=fecha), {"MD": "1"})
    out = []
    for s in (d or {}).get("Stages", []):
        if (s.get("Ccd") or "").lower() != "nba":
            continue
        for e in s.get("Events", []):
            kambi = None
            for v in (e.get("Pids") or {}).values():
                if str(v).startswith("SBTE_"):
                    kambi = _n(str(v).split("_")[-1])
            eps = e.get("Eps") or ""
            estado = "final" if eps in ("FT", "AOT", "AET", "OT") else (
                "aplazado" if eps in ("Postp.", "Postp", "PST") else ("cancelado" if eps in ("Canc.", "CANC") else "en curso"))
            ts = _ts(str(e.get("Esd", "")), "%Y%m%d%H%M%S")  # viene en hora Colombia (la pedida con -5)
            p = {"fuente": "LiveScore", "ts": ts + 5 * 3600 if ts else None,
                 "local": e["T1"][0]["Nm"], "visitante": e["T2"][0]["Nm"], "estado": estado,
                 "full": None, "h1": None, "kambi": kambi}
            if estado == "final" and "Tr1" in e:
                p["full"] = (_n(e["Tr1"]), _n(e["Tr2"]))
                if all(k in e for k in ("Tr1Q1", "Tr1Q2", "Tr2Q1", "Tr2Q2")):
                    p["h1"] = (_n(e["Tr1Q1"]) + _n(e["Tr1Q2"]), _n(e["Tr2Q1"]) + _n(e["Tr2Q2"]))
            out.append(p)
    return out


def s365(fecha_dmy):
    """Partidos de NBA en 365Scores de un día (fecha DD/MM/AAAA, hora UTC). Solo el final."""
    d = _get(C.S365_URL, {"appTypeId": 5, "langId": 1, "timezoneName": "UTC", "sports": 2,
                          "startDate": fecha_dmy, "endDate": fecha_dmy})
    out = []
    for g in (d or {}).get("games", []):
        if g.get("competitionDisplayName") != "NBA":
            continue
        h, a = g.get("homeCompetitor", {}), g.get("awayCompetitor", {})
        st = g.get("statusText") or ""
        estado = "final" if st in ("Final", "Ended", "After OT", "Final (OT)", "Final/OT") else (
            "aplazado" if "Postp" in st else ("cancelado" if "Cancel" in st else "en curso"))
        p = {"fuente": "365Scores", "ts": _ts((g.get("startTime") or "")[:16], "%Y-%m-%dT%H:%M"),
             "local": h.get("name", ""), "visitante": a.get("name", ""), "estado": estado,
             "full": None, "h1": None, "kambi": None}
        if estado == "final" and (h.get("score") or -1) >= 0:
            p["full"] = (_n(h["score"]), _n(a["score"]))
        out.append(p)
    return out


def _fechas(ts):
    """Días a consultar para un partido: el de Colombia/EE. UU. y el de UTC."""
    col = datetime.fromtimestamp(ts, C.HORA_LOCAL)
    utc = datetime.fromtimestamp(ts, timezone.utc)
    return sorted({col.strftime("%Y%m%d"), (col - timedelta(hours=1)).strftime("%Y%m%d")}), \
        sorted({utc.strftime("%d/%m/%Y"), col.strftime("%d/%m/%Y")})


def buscar(info, candidatos):
    """El mismo partido de Kambi en una fuente: por número de Kambi si lo trae; si no, por los
    nombres de los dos equipos (local con local) y la hora de inicio (margen corto)."""
    por_id = [c for c in candidatos if c.get("kambi") and c["kambi"] == info["id"]]
    if por_id:
        return por_id[0]
    cands = [c for c in candidatos if c.get("ts")]
    return EM.mejor(info, cands, C.LIQ_MARGEN_INICIO, revisar_competencia=False)


def marcadores(info, con_tercera=False):
    """Marcador del partido según cada fuente: lista de dicts {fuente, estado, full, h1}."""
    dias_us, dias_dmy = _fechas(info["_ts"])
    salida = []
    for fuente, leer, dias in (("ESPN", espn, dias_us), ("LiveScore", livescore, dias_us)):
        cands = [c for d in dias for c in leer(d)]
        m = buscar(info, cands)
        if m:
            salida.append(m)
    if con_tercera:
        m = buscar(info, [c for d in dias_dmy for c in s365(d)])
        if m:
            salida.append(m)
    return salida


def acordar(marcs, periodo):
    """
    (marcador, fuentes, estado) a partir de los marcadores de las fuentes:
    - dos o más fuentes con el mismo marcador del periodo: (marcador, fuentes, "confirmado")
    - fuentes en desacuerdo: (None, fuentes, "por revisar")
    - menos de dos fuentes: (None, fuentes, "falta")
    """
    vals = [(m["fuente"], tuple(m[periodo])) for m in marcs if m.get("estado") == "final" and m.get(periodo)
            and None not in m[periodo]]
    if len({v for _, v in vals}) > 1:
        return None, [f for f, _ in vals], "por revisar"
    if len(vals) >= 2:
        return vals[0][1], [f for f, _ in vals], "confirmado"
    return None, [f for f, _ in vals], "falta"


def periodo_alerta(a):
    return "h1" if "1st Half" in (a.get("fila") or {}).get("crit", "") else "full"


def resultado_de(a, marcador, fuentes):
    """Resultado final de una alerta dado el marcador acordado."""
    info = {"local": a["local"], "visitante": a["visitante"]}
    per = periodo_alerta(a)
    factor, detalle = valor_apuesta(a["fila"], info, {per: marcador})
    if factor is None:
        return {"estado": "por revisar", "detalle": detalle, "fuentes": fuentes}
    cuota = a["cuota"]
    unidades = round((cuota - 1) * factor, 3) if factor > 0 else round(factor, 3)
    estado = "ganada" if factor > 0 else ("perdida" if factor < 0 else "nula")
    return {"estado": estado, "unidades": unidades, "detalle": detalle,
            "marcador": f"{marcador[0]}-{marcador[1]}", "fuentes": fuentes}


def liquidar_una(a, ahora=None, leer=marcadores):
    """
    Intenta liquidar una alerta enviada. Devuelve el resultado (dict con "estado") o None si
    todavía hay que esperar. `leer` permite simular las fuentes en las pruebas.
    """
    ahora = ahora or time.time()
    inicio = a["inicio_ts"]
    if ahora < inicio + C.LIQ_ESPERA_MIN * 60:
        return None
    horas = (ahora - inicio) / 3600
    info = {"id": a["ev"], "local": a["local"], "visitante": a["visitante"], "_ts": inicio}
    marcs = leer(info, con_tercera=horas >= C.LIQ_TERCERA_HORAS)
    per = periodo_alerta(a)
    marc, fuentes, estado = acordar(marcs, per)
    if estado == "confirmado":
        return resultado_de(a, marc, fuentes)
    if estado == "por revisar":
        return {"estado": "por revisar", "detalle": "las fuentes no coinciden: " + ", ".join(
            f"{m['fuente']} {m[per][0]}-{m[per][1]}" for m in marcs if m.get(per)), "fuentes": fuentes}
    if horas >= C.LIQ_MAX_HORAS:
        if sum(1 for m in marcs if m.get("estado") in ("aplazado", "cancelado")) >= 1 and \
                not any(m.get("estado") == "final" for m in marcs):
            return {"estado": "nula", "unidades": 0, "detalle": "partido aplazado o cancelado", "fuentes": fuentes}
        return {"estado": "por revisar", "detalle": "falta una segunda fuente con el marcador", "fuentes": fuentes}
    return None
