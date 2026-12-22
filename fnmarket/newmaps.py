"""Rapport « nouveautés » : quelles chances a une map qui vient de sortir, par thème ?

La cohorte = les îles apparues APRÈS la construction du catalogue initial (source == "new").
C'est une approximation de la date de sortie : la date à laquelle l'outil a repéré l'île.
Toutes les îles de la cohorte comptent, y compris celles qui n'ont jamais eu de joueurs.
"""
from __future__ import annotations

from datetime import timedelta

import pandas as pd

from . import config

HOLD_AGE = 14        # âge (jours) à partir duquel on regarde si une map « tient »
HOLD_CCU = 50        # connectés moyens sur les 3 derniers jours pour dire qu'elle tient
MIN_PLAYERS = 100    # palier « a trouvé un début de public »
MIN_LAUNCHES = 10    # un thème n'est affiché qu'à partir de ce nombre de sorties


def cohort(metrics: pd.DataFrame, islands: pd.DataFrame, catalog: pd.DataFrame, ref: str) -> pd.DataFrame:
    new = catalog[(catalog["source"] == "new") & (catalog["first_seen"] <= ref)].set_index("code")
    creator = new["creator"].fillna("").str.lower()
    new = new[~creator.isin(["epic", "epic games", "epicgames"])]
    c = new[["title", "creator", "tags", "first_seen"]].copy()
    c["title"] = c["title"].fillna(c.index.to_series())
    c["tags"] = c["tags"].fillna("")

    m = metrics[metrics["date"] <= ref].copy()
    for col in ["unique_players", "minutes_played", "avg_minutes", "d1"]:
        m[col] = pd.to_numeric(m[col], errors="coerce")
    m["ccu"] = m["minutes_played"] / 1440
    g = m.groupby("code")
    c["best_players"] = g["unique_players"].max().reindex(c.index).fillna(0)
    c["best_ccu"] = g["ccu"].max().reindex(c.index).fillna(0)
    c["avg_minutes"] = g["avg_minutes"].mean().reindex(c.index)
    c["d1"] = g["d1"].mean().reindex(c.index)
    last3 = str((pd.Timestamp(ref) - timedelta(days=2)).date())
    # un jour sans donnée compte pour zéro
    c["recent_ccu"] = (m[m["date"] >= last3].groupby("code")["ccu"].sum() / 3).reindex(c.index).fillna(0)
    c["age"] = (pd.Timestamp(ref) - pd.to_datetime(c["first_seen"])).dt.days
    return c


def theme_row(name: str, g: pd.DataFrame) -> list:
    n = len(g)
    found = g[g["best_players"] >= MIN_PLAYERS]
    viable = int((g["best_ccu"] >= config.VIABLE_AVG_CCU).sum())
    old = g[g["age"] >= HOLD_AGE]
    hold = int((old["recent_ccu"] >= HOLD_CCU).sum())
    med_min, med_d1 = found["avg_minutes"].median(), found["d1"].median()
    return [name, n, f"{len(found)} ({100 * len(found) / n:.0f} %)", f"{viable} ({100 * viable / n:.1f} %)",
            "–" if pd.isna(med_min) else f"{med_min:.0f} min",
            "–" if pd.isna(med_d1) else f"{100 * med_d1:.0f} %",
            f"{hold} / {len(old)}" if len(old) else "trop tôt"]


def write(metrics, islands, catalog, ref, keywords, watch_mask, md_table):
    c = cohort(metrics, islands, catalog, ref)
    out = [f"# Nouvelles maps — rapport du {ref}", "",
           f"**{len(c)}** maps de créateurs repérées depuis la construction du catalogue "
           f"(la plus ancienne : {c['first_seen'].min() if len(c) else '–'}).", "",
           f"- **Début de public** : au moins {MIN_PLAYERS} joueurs sur une journée.",
           f"- **Viable** : au moins {config.VIABLE_AVG_CCU} connectés en moyenne sur une journée.",
           f"- **Tient** : parmi les maps repérées depuis {HOLD_AGE} jours ou plus, encore {HOLD_CCU} connectés "
           "en moyenne sur les 3 derniers jours.",
           "- Temps et retour (J1) : médianes des maps qui ont un début de public.",
           "- En dessous d'environ 100 sorties, les pourcentages d'un thème sont très fragiles.", ""]
    headers = ["Thème", "Sorties", "Début de public", "Viables", "Temps", "Retour J1", "Tiennent"]

    def table(title, groups):
        rows = [theme_row(name, g) for name, g in groups if len(g) >= MIN_LAUNCHES]
        rows.sort(key=lambda r: float(r[3].split("(")[1].split()[0]), reverse=True)
        out.extend([f"## {title}", "", md_table(rows, headers) if rows else "_Pas encore assez de sorties._", ""])

    if len(c):
        table("Ensemble", [("toutes les maps", c)])
        table("Par mot-clé suivi (config/watchlist.txt)",
              [(k, c[watch_mask(c, k.lower())]) for k in keywords])
        ex = c.assign(tag=c["tags"].str.split("|")).explode("tag")
        table("Par tag", list(ex[ex["tag"].fillna("") != ""].groupby(ex["tag"].str.lower())))

        best = c[c["best_players"] >= MIN_PLAYERS].sort_values("best_ccu", ascending=False).head(30)
        out.extend(["## Les 30 nouvelles maps les plus fortes", "", md_table(
            [[str(r.title)[:45], code, r.first_seen, f"{r.best_ccu:.0f}", f"{r.recent_ccu:.0f}",
              "–" if pd.isna(r.avg_minutes) else f"{r.avg_minutes:.0f} min",
              "–" if pd.isna(r.d1) else f"{100 * r.d1:.0f} %"] for code, r in best.iterrows()],
            ["Map", "Code", "Repérée le", "Meilleur jour (connectés)", "3 derniers jours", "Temps", "Retour J1"]), ""])

    config.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    (config.REPORTS_DIR / "nouveautes.md").write_text("\n".join(out))
