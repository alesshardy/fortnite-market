"""Analyse du marché à partir des données collectées.

Produit :
  reports/AAAA-MM-JJ.md   rapport du jour (et reports/latest.md)
  reports/latest.json     les mêmes données en JSON (pour un tableau de bord ou une analyse par Claude)
  reports/watchlist_daily.csv   joueurs par jour pour chaque mot-clé suivi

Usage : python -m fnmarket.analyze
"""
from __future__ import annotations

import json
import logging
import math
import re
import unicodedata
from datetime import timedelta

import numpy as np
import pandas as pd

from . import config, newmaps, store

log = logging.getLogger("analyze")

NUM_COLS = ["unique_players", "plays", "minutes_played", "peak_ccu", "avg_minutes",
            "favorites", "recommendations", "d1", "d7"]
CODE_RE = re.compile(r"^\d{4}-\d{4}-\d{4}$")
STOPWORDS = set("""
the and for with you your are can all new best map maps game games mode play fortnite edition version
les des une pour avec dans sur est pas plus jeu carte the of to in on by at or vs a an
""".split())
SPARK = "▁▂▃▄▅▆▇█"


# ---------------------------------------------------------------- utilitaires

def fmt_num(x) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "–"
    x = float(x)
    if abs(x) >= 1e6:
        return f"{x / 1e6:.1f} M".replace(".", ",")
    if abs(x) >= 1e3:
        return f"{x / 1e3:.1f} k".replace(".", ",")
    return f"{x:.0f}"


def fmt_pct(x, signed=True) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "–"
    s = f"{x * 100:+.0f} %" if signed else f"{x * 100:.0f} %"
    return s


def fmt_ret(x) -> str:
    """La rétention peut être renvoyée en fraction (0-1) ou en pourcentage : on affiche en %."""
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "–"
    return f"{x * 100:.0f} %" if x <= 1 else f"{x:.0f} %"


def sparkline(values) -> str:
    vals = [v for v in values if v is not None and not math.isnan(v)]
    if not vals:
        return ""
    lo, hi = min(vals), max(vals)
    out = []
    for v in values:
        if v is None or math.isnan(v):
            out.append(" ")
        else:
            out.append(SPARK[0] if hi == lo else SPARK[int((v - lo) / (hi - lo) * (len(SPARK) - 1))])
    return "".join(out)


def md_table(rows: list[list[str]], headers: list[str]) -> str:
    def esc(s):
        return str(s).replace("|", "/").replace("\n", " ")
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(esc(c) for c in r) + " |" for r in rows]
    return "\n".join(lines)


def tokens(title: str) -> set[str]:
    t = unicodedata.normalize("NFKD", str(title or "")).encode("ascii", "ignore").decode().lower()
    words = re.findall(r"[a-z0-9]+", t)
    return {w for w in words if (len(w) >= 3 and not w.isdigit() and w not in STOPWORDS) or re.fullmatch(r"\dv\d", w)}


# ---------------------------------------------------------------- tableau par île

def reference_date(m: pd.DataFrame) -> str:
    """Dernier jour suffisamment complet (le jour en cours est souvent partiel)."""
    counts = m.groupby("date")["code"].nunique().sort_index()
    tail = counts.iloc[-8:]
    ok = tail[tail >= 0.8 * tail.max()]
    return ok.index.max()


def island_table(metrics: pd.DataFrame, catalog: pd.DataFrame):
    m = metrics.copy()
    for c in NUM_COLS:
        m[c] = pd.to_numeric(m[c], errors="coerce")
    ref = reference_date(m)
    ref_d = pd.Timestamp(ref)
    last3 = [str((ref_d - timedelta(days=i)).date()) for i in range(0, 3)]
    prev4 = [str((ref_d - timedelta(days=i)).date()) for i in range(3, 7)]
    window = [str((ref_d - timedelta(days=i)).date()) for i in range(13, -1, -1)]

    piv = m.pivot_table(index="code", columns="date", values="unique_players", aggfunc="last")
    for d in set(last3 + prev4 + window) - set(piv.columns):
        piv[d] = np.nan
    t = pd.DataFrame(index=piv.index)
    t["players"] = piv[ref]
    t["last3"] = piv[last3].mean(axis=1)
    t["prev4"] = piv[prev4].mean(axis=1)
    t["growth"] = np.where(t["prev4"] >= 20, t["last3"] / t["prev4"] - 1, np.nan)
    t["series"] = piv[window].values.tolist()

    at_ref = m[m["date"] == ref].set_index("code")
    for c in ["plays", "peak_ccu", "avg_minutes", "favorites", "recommendations", "minutes_played"]:
        t[c] = at_ref[c]
    # Joueurs connectés en moyenne sur la journée = minutes jouées / minutes dans une journée.
    t["avg_ccu"] = t["minutes_played"] / 1440
    upto = m[m["date"] <= ref].sort_values("date")
    t["d1"] = upto.dropna(subset=["d1"]).groupby("code")["d1"].last()
    t["d7"] = upto.dropna(subset=["d7"]).groupby("code")["d7"].last()

    if not catalog.empty:
        t = t.join(catalog.set_index("code")[["title", "creator", "tags", "first_seen", "source"]], how="left")
    for c in ["title", "creator", "tags", "first_seen", "source"]:
        if c not in t:
            t[c] = None
    t["title"] = t["title"].fillna(t.index.to_series())
    t["tags"] = t["tags"].fillna("")
    creator = t["creator"].fillna("").str.lower()
    t["is_epic"] = creator.isin(["epic", "epic games", "epicgames"]) | ~t.index.to_series().str.match(CODE_RE)
    return t.reset_index(), ref, window


# ---------------------------------------------------------------- niches

def niche_stats(groups: dict[str, pd.DataFrame], ref: str, global_d1: float) -> pd.DataFrame:
    rows = []
    new_since = str((pd.Timestamp(ref) - timedelta(days=30)).date())
    for name, g in groups.items():
        g = g[g["players"].fillna(0) >= config.ACTIVE_MIN_PLAYERS]
        if len(g) < 3:
            continue
        total = g["players"].sum()
        last3, prev4 = g["last3"].sum(), g["prev4"].sum()
        growth = last3 / prev4 - 1 if prev4 > 0 else np.nan
        top = g.sort_values("players", ascending=False)
        top1_share = top["players"].iloc[0] / total if total else 1.0
        med_d1 = g["d1"].median()
        med_min = g["avg_minutes"].median()
        viable = g[g["avg_ccu"].fillna(0) >= config.VIABLE_AVG_CCU]
        n_viable = len(viable)
        viable_wo_leader = max(0, n_viable - 1)
        new_hits = int(((g["source"] == "new") & (g["first_seen"].fillna("") >= new_since) & (g["players"] >= 1000)).sum())

        demand = math.log10(1 + total)
        growth_f = 1 + float(np.clip(growth, -0.5, 1.0)) if not math.isnan(growth) else 1.0
        openness = 1 - 0.7 * top1_share
        ret_f = float(np.clip(med_d1 / global_d1, 0.5, 2.0)) if global_d1 and not math.isnan(med_d1) else 1.0
        crowd = math.log10(10 + len(g))
        rows.append({
            "niche": name, "n_active": len(g), "players": total, "growth": growth,
            "top1_share": top1_share, "leader": top["title"].iloc[0], "median_d1": med_d1,
            "median_minutes": med_min, "new_hits": new_hits,
            "score": demand * growth_f * openness * ret_f / crowd,
            "n_viable": n_viable,
            "viable_wo_leader": viable_wo_leader,
            "viable_share": n_viable / len(g),
            "median_viable_ccu": viable["avg_ccu"].median() if n_viable else np.nan,
            "viable_examples": list(viable.sort_values("avg_ccu")["title"].head(3)),
            "top3": list(top["title"].head(3)),
        })
    return pd.DataFrame(rows).sort_values("score", ascending=False) if rows else pd.DataFrame()


def by_tag(t: pd.DataFrame) -> dict[str, pd.DataFrame]:
    ex = t.assign(tag=t["tags"].str.split("|")).explode("tag")
    ex = ex[ex["tag"].fillna("") != ""]
    return {k: v for k, v in ex.groupby(ex["tag"].str.lower())}


def by_keyword(t: pd.DataFrame) -> dict[str, pd.DataFrame]:
    rows = [(kw, i) for i, title in zip(t.index, t["title"]) for kw in tokens(title)]
    if not rows:
        return {}
    kw = pd.DataFrame(rows, columns=["kw", "idx"])
    return {k: t.loc[v["idx"]] for k, v in kw.groupby("kw")}


def watch_mask(t: pd.DataFrame, kw: str) -> pd.Series:
    title = t["title"].fillna("").str.lower()
    tags = t["tags"].fillna("").str.lower().str.split("|")
    return title.str.contains(kw, regex=False) | tags.apply(lambda ts: kw in ts)


# ---------------------------------------------------------------- rapport

def build_report():
    metrics = store.load_metrics()
    catalog = store.load_catalog()
    state = store.load_state()
    if metrics.empty:
        log.warning("Aucune métrique collectée pour l'instant : rien à analyser.")
        return None

    t, ref, window = island_table(metrics, catalog)
    creators = t[~t["is_epic"]]
    active = creators[creators["players"].fillna(0) >= config.ACTIVE_MIN_PLAYERS]
    global_d1 = active["d1"].median()

    tags = niche_stats(by_tag(creators), ref, global_d1)
    kws = niche_stats(by_keyword(creators), ref, global_d1)

    rising = creators[(creators["players"] >= 500) & (creators["prev4"] >= 100)].sort_values("growth", ascending=False).head(20)
    new_since = str((pd.Timestamp(ref) - timedelta(days=30)).date())
    breakout = creators[(creators["source"] == "new") & (creators["first_seen"].fillna("") >= new_since)
                        & (creators["players"] >= 300)].sort_values("players", ascending=False).head(15)
    top = t.sort_values("players", ascending=False).head(25)

    # Suivi des mots-clés : joueurs par jour sur 14 jours.
    m = metrics.copy()
    m["unique_players"] = pd.to_numeric(m["unique_players"], errors="coerce")
    daily = m.pivot_table(index="code", columns="date", values="unique_players", aggfunc="last").reindex(columns=window)
    watch_rows, watch_csv = [], []
    for kw in store.read_list(config.WATCHLIST_FILE):
        codes = creators.loc[watch_mask(creators, kw.lower()), "code"]
        series = daily.reindex(codes).sum(min_count=1).tolist() if len(codes) else [np.nan] * len(window)
        g = creators[creators["code"].isin(codes)]
        g_act = g[g["players"].fillna(0) >= config.ACTIVE_MIN_PLAYERS]
        growth = g["last3"].sum() / g["prev4"].sum() - 1 if g["prev4"].sum() > 0 else np.nan
        n_viable = int((g["avg_ccu"].fillna(0) >= config.VIABLE_AVG_CCU).sum())
        watch_rows.append([kw, str(len(g_act)), str(n_viable), fmt_num(g["players"].sum()), fmt_pct(growth), sparkline(series)])
        watch_csv += [{"keyword": kw, "date": d, "players": v} for d, v in zip(window, series)]

    # ------------------------------------------------ texte
    lr = state.get("last_run", {})
    out = [f"# Marché Fortnite — rapport du {ref}", ""]
    out += ["## Couverture des données", "",
            f"- Îles connues dans le catalogue : **{fmt_num(len(catalog))}**"
            + ("" if state.get("backfill_done") else " (catalogue encore en construction : les niches sont incomplètes)"),
            f"- Îles avec des données ce jour-là : **{t['players'].notna().sum()}**, dont **{len(active)}** îles de créateurs actives (≥ {config.ACTIVE_MIN_PLAYERS} joueurs)",
            f"- Dernière collecte : {lr.get('date', '–')}, {lr.get('islands_queried', '–')} îles interrogées en {lr.get('minutes', '–')} min",
            "- *Hausse* = moyenne des 3 derniers jours comparée aux 4 jours d'avant. *Rétention J1* = part des joueurs revenus le lendemain.",
            ""]

    out += ["## Top 25 des îles (joueurs uniques sur la journée)", ""]
    out.append(md_table([[i + 1, ("🅴 " if r.is_epic else "") + str(r.title), r.code, fmt_num(r.players), fmt_num(r.avg_ccu), fmt_pct(r.growth),
                          fmt_num(r.avg_minutes) + " min", fmt_ret(r.d1)] for i, r in enumerate(top.itertuples())],
                        ["#", "Île", "Code", "Joueurs", "Connectés (moy.)", "Hausse", "Temps moyen", "Rétention J1"]))
    out += ["", "🅴 = mode officiel Epic", ""]

    out += ["## Îles en forte hausse (≥ 500 joueurs)", ""]
    out.append(md_table([[str(r.title), r.code, fmt_num(r.players), fmt_pct(r.growth), fmt_num(r.avg_minutes) + " min",
                          fmt_ret(r.d1), sparkline(r.series)] for r in rising.itertuples()],
                        ["Île", "Code", "Joueurs", "Hausse", "Temps moyen", "Rétention J1", "14 jours"]) if len(rising) else "_Pas encore assez d'historique._")
    out.append("")

    out += ["## Nouvelles îles qui percent (publiées depuis moins de 30 jours)", ""]
    out.append(md_table([[str(r.title), r.code, r.first_seen, fmt_num(r.players), fmt_pct(r.growth), fmt_ret(r.d1)]
                         for r in breakout.itertuples()],
                        ["Île", "Code", "Repérée le", "Joueurs", "Hausse", "Rétention J1"]) if len(breakout) else
               "_Rien pour l'instant (les nouvelles îles ne sont repérées qu'une fois le catalogue initial construit)._")
    out.append("")

    def niche_md(df: pd.DataFrame, title: str, n=25):
        nonlocal out
        out += [f"## {title}", ""]
        if df.empty:
            out += ["_Pas assez de données._", ""]
            return
        out.append(md_table([[i + 1, r.niche, r.n_active, fmt_num(r.players), fmt_pct(r.growth), fmt_pct(r.top1_share, False),
                              str(r.leader)[:40], fmt_ret(r.median_d1), fmt_num(r.median_minutes) + " min", r.new_hits, f"{r.score:.2f}"]
                             for i, r in enumerate(df.head(n).itertuples())],
                            ["#", "Niche", "Îles actives", "Joueurs", "Hausse", "Part du n°1", "Leader",
                             "Rétention J1 médiane", "Temps médian", "Nouvelles qui percent", "Score"]))
        out.append("")

    def viable_md(df: pd.DataFrame, title: str, n=25):
        nonlocal out
        out += [f"## {title}", ""]
        if df.empty or "n_viable" not in df:
            out += ["_Pas assez de données._", ""]
            return
        d = df[df["n_viable"] >= 2].sort_values(["viable_wo_leader", "viable_share"], ascending=False)
        if d.empty:
            out += ["_Aucune niche avec au moins 2 maps viables pour l'instant._", ""]
            return
        out.append(md_table([[i + 1, r.niche, r.n_viable, r.n_active, fmt_pct(r.viable_share, False),
                              fmt_num(r.median_viable_ccu), fmt_pct(r.top1_share, False), fmt_ret(r.median_d1),
                              fmt_num(r.median_minutes) + " min", " / ".join(str(x)[:28] for x in r.viable_examples)]
                             for i, r in enumerate(d.head(n).itertuples())],
                            ["#", "Niche", f"Maps ≥ {config.VIABLE_AVG_CCU} connectés", "Îles actives", "Part viable",
                             "Connectés médians (viables)", "Part du n°1", "Rétention J1 médiane", "Temps médian",
                             "Plus petites maps viables"]))
        out.append("")

    out += ["## Où une map « moyenne » peut vivre", "",
            f"Une map est dite **viable** si elle a eu en moyenne **≥ {config.VIABLE_AVG_CCU} joueurs connectés** sur la journée "
            "(temps de jeu total ÷ 1 440 minutes). Les niches sont classées par **nombre de maps viables hors leader** : "
            "plus il y en a, plus le public se répartit entre plusieurs maps au lieu d'aller tout entier au n°1. "
            "La dernière colonne montre les maps viables les plus modestes : c'est le niveau à atteindre.", ""]
    viable_md(kws, "Maps viables par mot-clé du titre")
    viable_md(tags, "Maps viables par tag")

    out += ["## Comment lire le score d'opportunité", "",
            "Le score monte quand il y a **beaucoup de joueurs**, que la niche **progresse**, que le leader "
            "**ne capte pas tout** et que la **rétention** est meilleure que la moyenne. Il baisse quand la niche "
            "compte **beaucoup d'îles concurrentes**. C'est un tri de départ, pas une vérité : regarde toujours "
            "le leader et la difficulté à construire ce type de map.", ""]
    niche_md(kws, "Niches par mot-clé du titre")
    niche_md(tags, "Niches par tag")

    out += ["## Mots-clés suivis (config/watchlist.txt)", ""]
    out.append(md_table(watch_rows, ["Mot-clé", "Îles actives", f"Maps ≥ {config.VIABLE_AVG_CCU} connectés", "Joueurs", "Hausse", "14 derniers jours"]))
    out += ["", "_Au début, les courbes montent aussi parce que la couverture s'élargit chaque jour._", ""]
    report = "\n".join(out)

    config.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    (config.REPORTS_DIR / f"{ref}.md").write_text(report)
    (config.REPORTS_DIR / "latest.md").write_text(report)

    def records(df, cols):
        return json.loads(df[cols].to_json(orient="records", force_ascii=False)) if len(df) else []

    island_cols = ["code", "title", "creator", "players", "avg_ccu", "growth", "avg_minutes", "d1", "d7", "tags", "first_seen"]
    payload = {
        "date": ref,
        "coverage": {"catalog": len(catalog), "backfill_done": bool(state.get("backfill_done")),
                     "islands_with_data": int(t["players"].notna().sum()), "active_creator_islands": len(active)},
        "top": records(top, island_cols + ["is_epic"]),
        "rising": records(rising, island_cols),
        "breakout": records(breakout, island_cols),
        "niches_keyword": records(kws.head(60), list(kws.columns)) if len(kws) else [],
        "niches_tag": records(tags.head(60), list(tags.columns)) if len(tags) else [],
    }
    (config.REPORTS_DIR / "latest.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1))
    pd.DataFrame(watch_csv).to_csv(config.REPORTS_DIR / "watchlist_daily.csv", index=False)
    newmaps.write(metrics, t, catalog, ref, store.read_list(config.WATCHLIST_FILE), watch_mask, md_table)
    log.info("Rapport écrit : reports/%s.md", ref)
    return report


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    build_report()


if __name__ == "__main__":
    main()
