"""Validacao retroativa do simulador e cenarios de capacidade ate 2030.

Fontes: ANAC (voos e tarifas domesticas), IBGE (PIB, SIDRA 6784/5932),
BCB (IPCA, SGS 433). Produz data/backtest.json, que alimenta a secao de
validacao do painel e as figuras do artigo.
"""
import json
import os
import sys
import urllib.request

PAINEL = sys.argv[1] if len(sys.argv) > 1 else "data/painel.json"
TARIFAS = sys.argv[2] if len(sys.argv) > 2 else "data/tarifas.json"
OUT = sys.argv[3] if len(sys.argv) > 3 else "data/backtest.json"
IPCA_BASE = (2024, 12)
ANO_MIN_TARIFA = 2011
DENSIDADE_MIN = 100_000
MIN_TREINO = 10
HORIZONTES = (1, 2, 3, 4, 5)
JANELA_TENDENCIA = 5
PANDEMIA = (2020, 2021, 2022)
EY_GRADE = [round(0.4 + 0.05 * i, 2) for i in range(53)]
EP_GRADE = [round(-2.5 + 0.05 * i, 2) for i in range(49)]
LIT = {"ey": 1.5, "ep": -1.0}
PAINEL_ATUAL = {"ey": 1.68, "ep": -1.0}


def baixa(url):
    with urllib.request.urlopen(url, timeout=120) as r:
        return json.loads(r.read())


def pib_nivel():
    """Indice de volume do PIB real, encadeado a partir das variacoes anuais."""
    d = baixa("https://apisidra.ibge.gov.br/values/t/6784/n1/all/v/9810/p/all")
    var = {}
    for r in d[1:]:
        try:
            var[int(r["D3C"])] = float(r["V"])
        except (ValueError, TypeError, KeyError):
            continue
    t = baixa("https://apisidra.ibge.gov.br/values/t/5932/n1/all/v/6562/p/all/c11255/90707")
    for r in t[1:]:
        rot, v = r.get("D3N", ""), r.get("V")
        if not rot.startswith("4º trimestre") or v in (None, "...", "-"):
            continue
        ano = int(rot.split()[-1])
        if ano not in var:
            var[ano] = float(v)
    nivel, acum = {}, 100.0
    for a in sorted(var):
        acum *= 1 + var[a] / 100
        nivel[a] = acum
    return nivel, var


def ipca_indice():
    d = baixa("https://api.bcb.gov.br/dados/serie/bcdata.sgs.433/dados"
              "?formato=json&dataInicial=01/01/1999")
    idx, acum = {}, 100.0
    for o in d:
        acum *= 1 + float(o["valor"]) / 100
        idx[(int(o["data"][6:]), int(o["data"][3:5]))] = acum
    return idx


def serie_anual(painel):
    ag = {}
    for r in painel["serie"]:
        if r["n"] != "DOM":
            continue
        y = ag.setdefault(r["a"], {"rpk": 0.0, "ask": 0.0, "pax": 0.0, "meses": 0})
        y["rpk"] += r["rpk"]
        y["ask"] += r["ask"]
        y["pax"] += r["pax"]
        y["meses"] += 1
    return ag


def preco_anual(tarifas, ipca, anual):
    """Tarifa media real e yield real (tarifa por km), por ano, com cobertura."""
    base = ipca[IPCA_BASE]
    ag = {}
    for r in tarifas:
        if "tarifa" not in r or (r["a"], r["m"]) not in ipca:
            continue
        real = r["tarifa"] * base / ipca[(r["a"], r["m"])]
        y = ag.setdefault(r["a"], {"soma": 0.0, "ass": 0.0, "meses": 0})
        y["soma"] += real * r["assentos"]
        y["ass"] += r["assentos"]
        y["meses"] += 1
    out = {}
    for a, y in ag.items():
        if not y["ass"] or a not in anual or not anual[a]["pax"]:
            continue
        etapa = anual[a]["rpk"] / anual[a]["pax"]
        tarifa = y["soma"] / y["ass"]
        out[a] = {"tarifa": tarifa, "yield": tarifa / etapa, "etapa": etapa,
                  "cobertura": y["ass"] / anual[a]["pax"], "meses": y["meses"]}
    return out


def densidade(tarifas):
    ag = {}
    for r in tarifas:
        if "tarifa" not in r:
            continue
        y = ag.setdefault(r["a"], [0, 0])
        y[0] += r["linhas"]
        y[1] += 1
    return {a: round(v[0] / v[1]) for a, v in sorted(ag.items())}


def pares_validos(anual, pib, preco, origens):
    """Pares (origem, horizonte) que todo modelo e benchmark consegue avaliar."""
    out = []
    for a0 in sorted(origens):
        if a0 - JANELA_TENDENCIA not in anual or not anual[a0 - JANELA_TENDENCIA]["rpk"]:
            continue
        for h in HORIZONTES:
            a1 = a0 + h
            if a1 not in anual or anual[a1]["meses"] != 12:
                continue
            if a0 not in pib or a1 not in pib or a0 not in preco or a1 not in preco:
                continue
            out.append((a0, h))
    return out


def erros_modelo(anual, pib, preco, pares, ey, ep):
    out = []
    for a0, h in pares:
        proj = anual[a0]["rpk"] * (pib[a0 + h] / pib[a0]) ** ey
        if ep:
            proj *= (preco[a0 + h]["yield"] / preco[a0]["yield"]) ** ep
        obs = anual[a0 + h]["rpk"]
        out.append({"a0": a0, "h": h, "e": (proj - obs) / obs})
    return out


def erros_naive(anual, pares):
    return [{"a0": a0, "h": h,
             "e": (anual[a0]["rpk"] - anual[a0 + h]["rpk"]) / anual[a0 + h]["rpk"]}
            for a0, h in pares]


def erros_tendencia(anual, pares):
    out = []
    for a0, h in pares:
        cagr = (anual[a0]["rpk"] / anual[a0 - JANELA_TENDENCIA]["rpk"]) ** (1 / JANELA_TENDENCIA)
        proj = anual[a0]["rpk"] * cagr ** h
        obs = anual[a0 + h]["rpk"]
        out.append({"a0": a0, "h": h, "e": (proj - obs) / obs})
    return out


def resume(es):
    if not es:
        return None
    r = {"n": len(es),
         "mape": sum(abs(e["e"]) for e in es) / len(es),
         "vies": sum(e["e"] for e in es) / len(es), "h": {}}
    for h in HORIZONTES:
        g = [e for e in es if e["h"] == h]
        if g:
            r["h"][h] = {"n": len(g),
                         "mape": sum(abs(e["e"]) for e in g) / len(g),
                         "vies": sum(e["e"] for e in g) / len(g)}
    return r


def calibra(anual, pib, preco, pares, com_grade=False):
    melhor, grade = None, []
    for ey in EY_GRADE:
        for ep in EP_GRADE:
            es = erros_modelo(anual, pib, preco, pares, ey, ep)
            if not es:
                continue
            m = sum(abs(e["e"]) for e in es) / len(es)
            if com_grade:
                grade.append({"ey": ey, "ep": ep, "mape": round(m, 5)})
            if melhor is None or m < melhor["mape"]:
                melhor = {"ey": ey, "ep": ep, "mape": m, "n": len(es)}
    if melhor:
        melhor["borda"] = (melhor["ey"] in (EY_GRADE[0], EY_GRADE[-1])
                           or melhor["ep"] in (EP_GRADE[0], EP_GRADE[-1]))
    return melhor, grade


def valida_loo(anual, pib, preco, pares):
    """Calibra sem uma origem e avalia nela: separa previsao de ajuste."""
    out = []
    origens = sorted({a0 for a0, _ in pares})
    for alvo in origens:
        treino = [p for p in pares if p[0] != alvo]
        teste = [p for p in pares if p[0] == alvo]
        if len(treino) < MIN_TREINO or not teste:
            continue
        cal, _ = calibra(anual, pib, preco, treino)
        if not cal:
            continue
        for e in erros_modelo(anual, pib, preco, teste, cal["ey"], cal["ep"]):
            e["ey"] = cal["ey"]
            e["ep"] = cal["ep"]
            out.append(e)
    return out


def valida_expanding(anual, pib, preco, pares):
    """Calibra so com o que ja tinha acontecido na data da origem."""
    out = []
    for alvo in sorted({a0 for a0, _ in pares}):
        treino = [(b0, h) for b0, h in pares if b0 + h <= alvo]
        teste = [p for p in pares if p[0] == alvo]
        if len(treino) < MIN_TREINO or not teste:
            continue
        cal, _ = calibra(anual, pib, preco, treino)
        if not cal:
            continue
        for e in erros_modelo(anual, pib, preco, teste, cal["ey"], cal["ep"]):
            e["ey"] = cal["ey"]
            e["ep"] = cal["ep"]
            out.append(e)
    return out


def calibra_so_renda(anual, pib, preco, pares):
    melhor = None
    for ey in EY_GRADE:
        es = erros_modelo(anual, pib, preco, pares, ey, 0)
        if not es:
            continue
        m = sum(abs(e["e"]) for e in es) / len(es)
        if melhor is None or m < melhor["mape"]:
            melhor = {"ey": ey, "mape": m, "n": len(es)}
    if melhor:
        melhor["borda"] = melhor["ey"] in (EY_GRADE[0], EY_GRADE[-1])
    return melhor


def base12(painel):
    dom = sorted((r for r in painel["serie"] if r["n"] == "DOM"),
                 key=lambda r: (r["a"], r["m"]))
    return dom[-12:]


def cenario(base, ey, ep, pib_g, ask_g, tar_g, lfm, ate):
    """Projecao do simulador, com a oferta limitada pela frota e pelo teto."""
    ult = base[-1]
    n = (ate - ult["a"]) * 12 + (12 - ult["m"])
    anos = {}
    for t in range(1, n + 1):
        b = base[(t - 1) % 12]
        k = (t - 1) // 12 + 1
        a = ult["a"] + (ult["m"] - 1 + t) // 12
        dem = (b["rpk"] * (1 + pib_g / 100) ** (ey * k)
               * ((1 + tar_g / 100) ** k) ** ep)
        disp = b["ask"] * (1 + ask_g / 100) ** k
        lf_base = min(b["rpk"] / b["ask"], lfm / 100)
        y = anos.setdefault(a, {"dem": 0.0, "serv": 0.0, "spill": 0.0,
                                "ask": 0.0, "meses": 0})
        y["dem"] += dem
        y["serv"] += min(dem, disp * lfm / 100)
        y["spill"] += max(0.0, dem - disp * lfm / 100)
        y["ask"] += min(disp, dem / lf_base)
        y["meses"] += 1
    for y in anos.values():
        y["lf"] = y["serv"] / y["ask"] if y["ask"] else 0.0
    return anos


def grade_cenarios(painel, ey, ep, lfm, ate=2030, tar_g=0.0):
    base = base12(painel)
    out = []
    for pib_g in (0.5, 1.5, 2.5):
        for ask_g in (0.0, 2.0, 4.0, 6.0):
            anos = cenario(base, ey, ep, pib_g, ask_g, tar_g, lfm, ate)
            cheios = {a: y for a, y in anos.items() if y["meses"] == 12}
            sat = sorted(a for a, y in cheios.items() if y["spill"] > 0.001 * y["dem"])
            fim = cheios.get(ate)
            out.append({
                "pib": pib_g, "ask": ask_g, "lfm": lfm,
                "saturacao": sat[0] if sat else None,
                "spill_acum": round(sum(y["spill"] for y in cheios.values()) / 1e9, 2),
                "dem_2030": round(fim["dem"] / 1e9, 1) if fim else None,
                "serv_2030": round(fim["serv"] / 1e9, 1) if fim else None,
                "spill_2030": round(fim["spill"] / 1e9, 2) if fim else None,
                "lf_2030": round(fim["lf"], 4) if fim else None,
            })
    return out


def lerner(hhi, ep, thetas=(1.0, 0.5, 0.25, 0.1)):
    """L = theta*HHI/|eps|; valores >= 1 nao sao compativeis com o modelo."""
    out = []
    for t in thetas:
        L = t * hhi / 1e4 / abs(ep)
        out.append({"theta": t, "L": round(L, 4), "valido": L < 1})
    return out


def lf_pico(painel):
    return max(r["rpk"] / r["ask"] for r in painel["serie"]
               if r["n"] == "DOM" and r["ask"] > 0)


def main():
    painel = json.load(open(PAINEL, encoding="utf-8"))
    tarifas = json.load(open(TARIFAS, encoding="utf-8"))
    pib, pib_var = pib_nivel()
    ipca = ipca_indice()
    anual = serie_anual(painel)
    preco = preco_anual(tarifas, ipca, anual)

    cobertura = {a: round(p["cobertura"], 4) for a, p in sorted(preco.items())}
    dens = densidade(tarifas)
    validos = {a for a, p in preco.items()
               if a >= ANO_MIN_TARIFA and p["meses"] == 12
               and dens.get(a, 0) >= DENSIDADE_MIN}
    cheios = {a for a, y in anual.items() if y["meses"] == 12}
    origens = sorted(cheios & validos & set(pib))

    pares = pares_validos(anual, pib, preco, origens)
    pares_sp = [(a0, h) for a0, h in pares
                if a0 not in PANDEMIA and a0 + h not in PANDEMIA]

    melhor, grade = calibra(anual, pib, preco, pares, com_grade=True)
    melhor_sp, _ = calibra(anual, pib, preco, pares_sp)
    so_renda = calibra_so_renda(anual, pib, preco, pares)
    so_renda_sp = calibra_so_renda(anual, pib, preco, pares_sp)
    loo = resume(valida_loo(anual, pib, preco, pares))
    loo_sp = resume(valida_loo(anual, pib, preco, pares_sp))
    expand = resume(valida_expanding(anual, pib, preco, pares))

    def jogo(ps, cal, sr):
        return {
            "ajuste_in_sample": resume(erros_modelo(anual, pib, preco, ps,
                                                    cal["ey"], cal["ep"])),
            "literatura": resume(erros_modelo(anual, pib, preco, ps, LIT["ey"], LIT["ep"])),
            "painel_atual": resume(erros_modelo(anual, pib, preco, ps,
                                                PAINEL_ATUAL["ey"], PAINEL_ATUAL["ep"])),
            "so_renda": resume(erros_modelo(anual, pib, preco, ps, sr["ey"], 0)),
            "naive": resume(erros_naive(anual, ps)),
            "tendencia": resume(erros_tendencia(anual, ps)),
        }

    modelos = jogo(pares, melhor, so_renda)
    modelos["validado_loo"] = loo
    modelos["validado_expanding"] = expand
    modelos_sp = jogo(pares_sp, melhor_sp, so_renda_sp)
    modelos_sp["validado_loo"] = loo_sp

    pico = lf_pico(painel)
    hhi_ult = max((m for m in painel["mercado"] if m["n"] == "DOM"), key=lambda m: m["a"])
    cal = melhor_sp
    cen = {f"lfm{int(round(l))}": grade_cenarios(painel, cal["ey"], cal["ep"], l)
           for l in (88.0, round(pico * 100, 1))}
    cen_lit = grade_cenarios(painel, LIT["ey"], LIT["ep"], 88.0)

    os.makedirs(os.path.dirname(OUT) or ".", exist_ok=True)
    json.dump({
        "meta": {"ipca_base": list(IPCA_BASE), "min_treino": MIN_TREINO,
                 "horizontes": list(HORIZONTES), "janela_tendencia": JANELA_TENDENCIA,
                 "origens": origens, "n_pares": len(pares), "n_pares_sem_pandemia": len(pares_sp),
                 "lf_pico_observado": round(pico, 4),
                 "ano_min_tarifa": ANO_MIN_TARIFA, "densidade_min": DENSIDADE_MIN},
        "cobertura": cobertura,
        "densidade": dens,
        "preco": {a: {k: round(v, 4) for k, v in p.items()} for a, p in sorted(preco.items())},
        "pib_var": pib_var,
        "anual": {a: {k: round(v, 2) for k, v in y.items()} for a, y in sorted(anual.items())},
        "calibracao": {"completa": melhor, "sem_pandemia": melhor_sp,
                       "so_renda": so_renda, "so_renda_sem_pandemia": so_renda_sp,
                       "usada_nos_cenarios": cal},
        "grade": grade,
        "modelos": modelos,
        "modelos_sem_pandemia": modelos_sp,
        "cenarios": cen,
        "cenarios_literatura": cen_lit,
        "mercado": {"hhi": hhi_ult, "lerner": lerner(hhi_ult["hhi"], cal["ep"]),
                    "lerner_lit": lerner(hhi_ult["hhi"], LIT["ep"])},
    }, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))

    print(f"origens: {origens}")
    print(f"pares avaliados: {len(pares)} (sem pandemia: {len(pares_sp)})")
    print(f"densidade (registros/mes): {dens}")
    print(f"cobertura: {cobertura}")
    print(f"\ncalibrado:    ey={melhor['ey']:5.2f} ep={melhor['ep']:5.2f} "
          f"MAPE={melhor['mape']:.2%}{'  <- NA BORDA DA GRADE' if melhor['borda'] else ''}")
    print(f"sem pandemia: ey={melhor_sp['ey']:5.2f} ep={melhor_sp['ep']:5.2f} "
          f"MAPE={melhor_sp['mape']:.2%}{'  <- NA BORDA DA GRADE' if melhor_sp['borda'] else ''}")
    print(f"so renda:     ey={so_renda['ey']:5.2f}            MAPE={so_renda['mape']:.2%}")
    if loo:
        eys = sorted({e["ey"] for e in valida_loo(anual, pib, preco, pares)})
        print(f"\nVALIDACAO HONESTA (calibra fora, avalia dentro)")
        print(f"  leave-one-origin-out: MAPE={loo['mape']:.2%} vies={loo['vies']:+.2%} (n={loo['n']})")
        print(f"  ey escolhidos nas dobras: {eys}")
    if expand:
        print(f"  expanding window:     MAPE={expand['mape']:.2%} vies={expand['vies']:+.2%} (n={expand['n']})")
    for titulo, ms in (("TODAS AS ORIGENS", modelos), ("SEM PANDEMIA", modelos_sp)):
        print(f"\n{titulo}")
        print("modelo          MAPE    vies  " + "".join(f"   h={h}" for h in HORIZONTES))
        for nome, r in ms.items():
            if not r:
                continue
            hs = "".join(f"  {r['h'][h]['mape']:5.1%}" if h in r["h"] else "       "
                         for h in HORIZONTES)
            print(f"{nome:14s} {r['mape']:6.2%} {r['vies']:+6.2%} {hs}")
    print(f"\ncenarios usam ey={cal['ey']} ep={cal['ep']} (calibracao sem pandemia)")
    for teto, linhas in cen.items():
        print(f"\n  teto {teto[3:]}%  (saturacao | spill acum bi RPK | LF 2030)")
        for c in linhas:
            print(f"    PIB {c['pib']}% ASK {c['ask']}%  ->  {str(c['saturacao'] or '-'):>4}"
                  f"  {c['spill_acum']:7.2f}  {c['lf_2030']:.1%}")
    if False:
        pass
    print(f"\nHHI {hhi_ult['a']}: {hhi_ult['hhi']:.0f} | pico de ocupacao observado: {pico:.1%}")
    print(f"Lerner (ep={cal['ep']}): " + ", ".join(
        f"th={x['theta']} L={x['L']:.1%}{'' if x['valido'] else ' (invalido)'}"
        for x in lerner(hhi_ult["hhi"], cal["ep"])))
    print(f"\nOK {OUT} {os.path.getsize(OUT)//1024} KB")


main()
