"""
Prueba NBA: textos de Telegram (alerta corta, explicación "más", resumen diario) e informes
(revisión a las 4 semanas, mensual y final) con la comparación contra la cuota de cierre.

Comparación con la cuota de cierre (la medida más importante de esta prueba):
- "Cierre" = el último precio justo (sin margen) que tenía Pinnacle para esa misma apuesta
  antes de que empezara el partido.
- "Ventaja contra el cierre" = cuota de la alerta ÷ precio justo de cierre − 1. Si es
  positiva, la alerta pagaba más de lo que el mercado terminó creyendo que valía: es la
  mejor señal de ventaja real, y se nota con muchas menos apuestas que la ganancia.
"""
import math
import statistics
from collections import Counter
from datetime import datetime

import nba_config as C

PRUEBA = "PRUEBA — no apostar"
VERIFICA = "Verifica la cuota real en la casa antes de apostar: puede cambiar."
MARCA = {"ganada": "✅", "perdida": "❌", "nula": "↩️", "por revisar": "🔎"}


def col(ts):
    return datetime.fromtimestamp(ts, C.HORA_LOCAL)


def hora(ts):
    h = col(ts)
    return f"{h.hour % 12 or 12}:{h.minute:02d} {'a. m.' if h.hour < 12 else 'p. m.'}"


def pct(x, signo=True):
    return f"{x * 100:+.1f} %" if signo else f"{x * 100:.1f} %"


def marca(a):
    r = a.get("resultado")
    return MARCA.get(r["estado"], "⏳") if r else "⏳"


# --------------------------------------------------------------------------- alerta
def texto_alerta(a, casa="la casa"):
    """Alerta corta."""
    lineas = [
        f"🏀 NBA · {PRUEBA}",
        f"{a['partido']} · {col(a['inicio_ts']).strftime('%d/%m')} {hora(a['inicio_ts'])}",
        f"👉 {a['apuesta']}",
        f"Cuota en {casa}: {a['cuota']:.2f} (leída {hora(a['lectura_ts'])}, hora Colombia)",
        f"Precio justo Pinnacle: {a['pin_justa']:.2f} → ventaja {pct(a['ventaja'])}",
    ]
    if a.get("ventaja_alta"):
        lineas.append(C.AVISO_VENTAJA_ALTA)
    lineas.append(VERIFICA)
    lineas.append("Responde \"más\" para la explicación completa.")
    return "\n".join(lineas)


def texto_resultado(a):
    r = a.get("resultado")
    if not r:
        return ""
    if r["estado"] == "por revisar":
        return f"🔎 Por revisar: {r.get('detalle', '')}"
    u = r.get("unidades", 0)
    nombre = {"ganada": "Ganada", "perdida": "Perdida", "nula": "Nula"}[r["estado"]]
    fuentes = " y ".join(r.get("fuentes") or [])
    return f"{MARCA[r['estado']]} {nombre} ({u:+.2f} u) · {r.get('detalle', '')}" + (f" ({fuentes})" if fuentes else "")


def texto_cierre(a):
    c = a.get("cierre")
    if not c:
        return "Cierre de Pinnacle: no se alcanzó a leer antes del inicio."
    v = a["cuota"] / c["justa"] - 1
    return (f"Cierre de Pinnacle: precio justo {c['justa']:.2f} (leído {hora(c['ts'])}). "
            f"Ventaja contra el cierre: {pct(v)} → {'mejor' if v > 0 else 'no mejor'} que el cierre.")


def texto_mas(a, casa="la casa"):
    """Explicación completa de una alerta, en español sencillo."""
    seg = a.get("seguimiento") or []
    seg_txt = ", ".join(f"a los {s['min']} min {s['cuota']:.2f} ({s['estado']})" if s.get("cuota")
                        else f"a los {s['min']} min {s['estado']}" for s in seg) or "todavía no hay relecturas"
    lineas = [
        PRUEBA, "",
        f"{a['partido']} (NBA), empieza el {col(a['inicio_ts']).strftime('%d/%m')} a las {hora(a['inicio_ts'])}",
        f"Apuesta: {a['apuesta']}.",
        f"Qué se encontró: {casa} paga {a['cuota']:.2f}. Pinnacle, la casa más afinada del mercado y que no usa "
        f"la plataforma Kambi, la tiene en {a['pin_cuota']:.2f}; quitándole su margen, el precio justo es "
        f"{a['pin_justa']:.2f}. {casa} paga {pct(a['ventaja'], False)} más de lo que vale la apuesta.",
        f"Contra qué se comparó: solo Pinnacle (leído a las {hora(a['pin_ts'])})",
        f"Cuota releída justo antes de enviar: {a['cuota']:.2f} a las {hora(a['lectura_ts'])}"
        + (f" (antes {a['cuota_detectada']:.2f}; se recalculó con la nueva)" if a.get("cuota_detectada") else ""),
        f"Después del aviso: {seg_txt}.",
        "Reglas: cuota de la casa dentro del rango, ventaja de al menos "
        f"{C.VENTAJA_MIN:.0%} y no más de {C.VENTAJA_MAX:.0%}; una sola alerta por partido (la de mayor ventaja).",
        "Qué la respalda: en la prueba de 14 días las alertas de NBA contra Pinnacle ganaron 47 y perdieron 18, "
        "pero en la comprobación con datos nuevos salieron 5 ganadas y 4 perdidas: es una pista SIN confirmar. "
        "Esta prueba sirve justamente para comprobarla.",
        "Confianza: baja (pocos casos todavía).",
    ]
    if a.get("ventaja_alta"):
        lineas.append(C.AVISO_VENTAJA_ALTA)
    if a.get("cierre") or a.get("resultado"):
        lineas.append(texto_cierre(a))
    if a.get("resultado"):
        lineas.append(texto_resultado(a))
    lineas += ["", VERIFICA]
    return "\n".join(lineas)


# --------------------------------------------------------------------------- estadísticas
def liquidadas(alertas):
    return [a for a in alertas if a.get("resultado") and a["resultado"]["estado"] in ("ganada", "perdida", "nula")]


def racha_max(alertas):
    peor = actual = 0
    for a in sorted(alertas, key=lambda x: x["enviada_ts"]):
        if a["resultado"]["estado"] == "perdida":
            actual += 1
            peor = max(peor, actual)
        elif a["resultado"]["estado"] == "ganada":
            actual = 0
    return peor


def racha_esperable(n, p_perder):
    """Racha de pérdidas seguidas más larga que es normal ver en n apuestas."""
    if n < 2 or not 0 < p_perder < 1:
        return 0
    return max(1, round(math.log(n * (1 - p_perder)) / -math.log(p_perder)))


def resumen_numeros(alertas):
    liq = liquidadas(alertas)
    c = Counter(a["resultado"]["estado"] for a in alertas if a.get("resultado"))
    u = [a["resultado"]["unidades"] for a in liq]
    n = len(u)
    d = {"enviadas": len(alertas), "ganadas": c["ganada"], "perdidas": c["perdida"], "nulas": c["nula"],
         "revisar": c["por revisar"], "pendientes": sum(1 for a in alertas if not a.get("resultado")),
         "n": n, "unidades": round(sum(u), 2), "rend": sum(u) / n if n else 0.0,
         "margen": 1.96 * statistics.pstdev(u) / math.sqrt(n) if n > 1 else None,
         "racha": racha_max(liq) if liq else 0}
    decid = c["ganada"] + c["perdida"]
    d["acierto"] = c["ganada"] / decid if decid else None
    d["racha_esp"] = racha_esperable(decid, c["perdida"] / decid) if decid else 0
    # Comparación con el cierre de Pinnacle
    cv = [a["cuota"] / a["cierre"]["justa"] - 1 for a in alertas if a.get("cierre")]
    d["con_cierre"] = len(cv)
    d["clv"] = statistics.mean(cv) if cv else None
    d["clv_margen"] = 1.96 * statistics.pstdev(cv) / math.sqrt(len(cv)) if len(cv) > 1 else None
    d["mejor_cierre"] = sum(1 for v in cv if v > 0)
    mov = [a["pin_justa"] / a["cierre"]["justa"] - 1 for a in alertas if a.get("cierre")]
    d["pin_a_favor"] = sum(1 for v in mov if v > 0)
    return d


def texto_numeros(d):
    if not d["enviadas"]:
        return ["Sin alertas enviadas en este periodo."]
    out = [f"Alertas enviadas: {d['enviadas']} · ✅ {d['ganadas']} · ❌ {d['perdidas']} · ↩️ {d['nulas']} · "
           f"🔎 por revisar {d['revisar']} · ⏳ pendientes {d['pendientes']}"]
    if d["n"]:
        m = f" (margen ±{d['margen'] * 100:.0f} %)" if d["margen"] is not None else ""
        out.append(f"Ganancia: {d['unidades']:+.2f} unidades en {d['n']} liquidadas · por apuesta {pct(d['rend'])}{m}")
        if d["acierto"] is not None:
            out.append(f"Acierto: {d['acierto']:.0%} · peor racha de pérdidas: {d['racha']}"
                       + (f" (lo normal con esta muestra es hasta {d['racha_esp']})" if d["racha_esp"] else ""))
        if d["margen"] is not None and abs(d["rend"]) <= d["margen"]:
            out.append("Con esta muestra la ganancia no se distingue de la suerte.")
    if d["con_cierre"]:
        m = f" (margen ±{d['clv_margen'] * 100:.1f} %)" if d["clv_margen"] is not None else ""
        out.append(f"Contra el cierre de Pinnacle: {d['mejor_cierre']} de {d['con_cierre']} alertas fueron mejores "
                   f"que el cierre · promedio {pct(d['clv'])}{m}")
        out.append(f"Pinnacle se movió hacia el lado de la alerta en {d['pin_a_favor']} de {d['con_cierre']}.")
    return out


def tabla_por_apuesta(alertas):
    """Una fila por alerta, con la comparación contra el cierre (Markdown)."""
    filas = ["| Enviada | Partido | Apuesta | Cuota | Pinnacle justo (alerta) | Pinnacle justo (cierre) | "
             "Contra el cierre | Resultado | Unidades |", "|---|---|---|---|---|---|---|---|---|"]
    for a in sorted(alertas, key=lambda x: x["enviada_ts"]):
        c = a.get("cierre")
        r = a.get("resultado")
        cierre = f"{c['justa']:.2f} | {pct(a['cuota'] / c['justa'] - 1)}" if c else "— | —"
        res = f"{marca(a)} {r['estado']} | {r.get('unidades', 0):+.2f}" if r else "⏳ pendiente | —"
        filas.append(f"| {col(a['enviada_ts']).strftime('%d/%m %H:%M')} | {a['partido']} | {a['apuesta']} | "
                     f"{a['cuota']:.2f} | {a['pin_justa']:.2f} | {cierre} | {res} |")
    return filas


def lineas_telegram_por_apuesta(alertas):
    out = []
    for a in sorted(alertas, key=lambda x: x["enviada_ts"]):
        c = a.get("cierre")
        cc = f"cierre {c['justa']:.2f} ({pct(a['cuota'] / c['justa'] - 1)})" if c else "sin cierre"
        out.append(f"{marca(a)} {col(a['enviada_ts']).strftime('%d/%m')} {a['partido']}: {a['apuesta']} @ "
                   f"{a['cuota']:.2f} · {cc}")
    return out


# --------------------------------------------------------------------------- resumen e informes
def resumen_diario(dia, tandas, partidos, alertas):
    """Resumen de la noche: tandas que corrieron, partidos vigilados y alertas del día."""
    t_dia = [t for t in tandas if col(t["inicio"]).date() == dia]
    completas = [t for t in t_dia if not t.get("rapida")]
    horas = sum(max(0, t.get("fin", t["inicio"]) - t["inicio"]) for t in completas) / 3600
    p_dia = [p for p in partidos.values() if col(p["inicio_ts"]).date() == dia]
    vig = [p for p in p_dia if cobertura(p) >= C.VIGILADO_MIN]
    al = [a for a in alertas if col(a["enviada_ts"]).date() == dia]
    lineas = [f"{PRUEBA}", "", f"🌙 Resumen NBA del {dia.strftime('%d/%m/%Y')}",
              f"Tandas que corrieron: {len(t_dia)} ({len(completas)} vigilando, {len(t_dia) - len(completas)} "
              f"rápidas sin partidos cerca) · {horas:.1f} h vigilando",
              f"Partidos NBA del día: {len(p_dia)} · vigilados en las 3 h previas: {len(vig)}"
              + (f" (cobertura media {statistics.mean(cobertura(p) for p in p_dia):.0%})" if p_dia else "")]
    sin = [p["nombre"] for p in p_dia if cobertura(p) < C.VIGILADO_MIN and p["inicio_ts"] < max(
        [t.get("fin", t["inicio"]) for t in tandas] or [0])]
    if sin:
        lineas.append("Sin vigilar bien: " + "; ".join(sin[:6]))
    lineas.append(f"Alertas del día: {len(al)}")
    for a in sorted(al, key=lambda x: x["enviada_ts"]):
        lineas.append(f"{marca(a)} {a['partido']}: {a['apuesta']} @ {a['cuota']:.2f} ({pct(a['ventaja'])})")
    if any(not a.get("resultado") for a in al):
        lineas.append("⏳ = todavía sin resultado; el mensaje de la alerta se actualiza solo cuando termine.")
    lineas += ["", VERIFICA]
    return "\n".join(lineas)


def cobertura(p):
    return min(1.0, len(set(p.get("bloques", []))) / (C.VENTANA_HORAS * 3600 / C.BLOQUE_SEG))


def informe(titulo, alertas, partidos, tandas, desde, hasta):
    """(texto para Telegram, Markdown completo) de un periodo [desde, hasta)."""
    al = [a for a in alertas if desde <= a["enviada_ts"] < hasta]
    ps = [p for p in partidos.values() if desde <= p["inicio_ts"] < hasta]
    vig = [p for p in ps if cobertura(p) >= C.VIGILADO_MIN]
    d = resumen_numeros(al)
    cab = [PRUEBA, "", f"📊 {titulo}",
           f"Periodo: {col(desde).strftime('%d/%m/%Y')} a {col(hasta - 1).strftime('%d/%m/%Y')}",
           f"Partidos NBA: {len(ps)} · vigilados en las 3 h previas: {len(vig)}"]
    cuerpo = texto_numeros(d)
    tg = cab + cuerpo + ["", "Por apuesta:"] + lineas_telegram_por_apuesta(al)[-40:] + [
        "", "Confianza: baja mientras haya pocas alertas. Nada de esto es seguro.", VERIFICA]
    md = [f"# {titulo}", "", *[f"- {x}" for x in cab[3:] + cuerpo], "", *tabla_por_apuesta(al), "",
          "Ventaja contra el cierre = cuota de la alerta ÷ precio justo de Pinnacle al cierre − 1.", "",
          "Recuerda: verifica siempre la cuota real en la casa antes de apostar."]
    return "\n".join(tg), "\n".join(md) + "\n"
