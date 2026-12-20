"""Collecte quotidienne.

1. Catalogue : récupère les nouvelles îles publiées, et construit le catalogue complet
   petit à petit (reprise d'un jour sur l'autre) tant qu'il n'est pas terminé.
2. Métriques : interroge, par ordre de priorité,
   - les îles de référence (config/seeds.txt),
   - les îles actives récemment (suivi quotidien),
   - les nouvelles îles des derniers jours,
   - une tranche du catalogue qui tourne chaque jour (pour découvrir les îles actives).

Usage :
  python -m fnmarket.collect            collecte normale
  python -m fnmarket.collect --probe    affiche des réponses brutes de l'API pour vérifier le format
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import time
from datetime import datetime, timedelta, timezone

import httpx
import pandas as pd

from . import config, store
from .api import FortniteAPI

log = logging.getLogger("collect")


def island_row(item: dict, day: str, source: str) -> dict:
    tags = item.get("tags") or []
    return {
        "code": item.get("code"),
        "title": item.get("title") or item.get("displayName"),
        "creator": item.get("creatorCode") or item.get("displayName"),
        "category": item.get("category"),
        "created_in": item.get("createdIn"),
        "tags": "|".join(str(t) for t in tags),
        "first_seen": day,
        "source": source,
    }


async def crawl_catalog(api: FortniteAPI, state: dict, known: set[str], day: str, deadline: float) -> list[dict]:
    rows: list[dict] = []
    catalog_was_empty = not known

    # a) Nouvelles îles : on part des plus récentes et on s'arrête dès qu'on retombe sur du connu.
    if not catalog_was_empty:
        cursor, pages = None, 0
        while time.monotonic() < deadline and pages < 200:
            items, cursor = await api.list_islands(cursor, config.PAGE_SIZE)
            pages += 1
            fresh = [i for i in items if i.get("code") and i["code"] not in known]
            for i in fresh:
                rows.append(island_row(i, day, "new"))
                known.add(i["code"])
            if not items or not cursor or len(fresh) < 0.1 * len(items):
                break
        log.info("Nouvelles îles : %d (%d pages)", len(rows), pages)

    # b) Construction du catalogue complet, reprise là où on s'était arrêté.
    if not state.get("backfill_done"):
        cursor = state.get("backfill_cursor")
        pages, added = 0, 0
        while time.monotonic() < deadline:
            items, nxt = await api.list_islands(cursor, config.PAGE_SIZE)
            pages += 1
            for i in items:
                if i.get("code") and i["code"] not in known:
                    rows.append(island_row(i, day, "backfill"))
                    known.add(i["code"])
                    added += 1
            if not items or not nxt:
                state["backfill_done"] = True
                state["backfill_cursor"] = None
                break
            cursor = nxt
            state["backfill_cursor"] = cursor
        log.info("Catalogue : +%d îles (%d pages), terminé : %s", added, pages, state["backfill_done"])
    return rows


def pick_candidates(catalog: pd.DataFrame, metrics: pd.DataFrame, state: dict, today) -> list[str]:
    seeds = store.read_list(config.SEEDS_FILE)

    tracked: list[str] = []
    if not metrics.empty:
        since = str(today - timedelta(days=config.TRACK_DAYS))
        recent = metrics[(metrics["date"] >= since) & (metrics["unique_players"].fillna(0) >= config.ACTIVE_MIN_PLAYERS)]
        # Les plus grosses d'abord, au cas où le temps viendrait à manquer.
        tracked = recent.groupby("code")["unique_players"].max().sort_values(ascending=False).index.tolist()

    new: list[str] = []
    sweep: list[str] = []
    if not catalog.empty:
        since = str(today - timedelta(days=config.NEW_ISLAND_DAYS))
        new = catalog[(catalog["source"] == "new") & (catalog["first_seen"] >= since)]["code"].tolist()
        codes = sorted(catalog["code"])
        n = min(config.SWEEP_SIZE, len(codes))
        start = state.get("sweep_offset", 0) % len(codes)
        sweep = (codes[start:] + codes[:start])[:n]
        state["sweep_offset"] = (start + n) % len(codes)

    ordered, seen = [], set()
    for code in seeds + tracked + new + sweep:
        if code not in seen:
            seen.add(code)
            ordered.append(code)
    log.info("Îles à interroger : %d (références %d, suivies %d, nouvelles %d, scan %d)",
             len(ordered), len(seeds), len(tracked), len(new), len(sweep))
    return ordered


async def fetch_metrics(api: FortniteAPI, codes: list[str], deadline: float, today) -> list[dict]:
    rows: list[dict] = []
    done = 0
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    queue: asyncio.Queue[str] = asyncio.Queue()
    for c in codes:
        queue.put_nowait(c)

    async def worker():
        nonlocal done
        while time.monotonic() < deadline:
            try:
                code = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            for r in await api.daily_metrics(code, today):
                r["fetched_at"] = fetched_at
                rows.append(r)
            done += 1
            if done % 2000 == 0:
                log.info("  %d / %d îles interrogées", done, len(codes))

    await asyncio.gather(*(worker() for _ in range(config.CONCURRENCY)))
    log.info("Métriques : %d îles interrogées sur %d, %d lignes", done, len(codes), len(rows))
    return rows


def keep_useful(rows: list[dict], today) -> list[dict]:
    """Garde les jours récents (encore susceptibles d'être corrigés) et les jours jamais enregistrés."""
    known = store.recent_metric_keys()
    recent = str(today - timedelta(days=2))
    return [r for r in rows if r["date"] >= recent or (r["code"], r["date"]) not in known]


async def run(probe: bool = False):
    today = (datetime.strptime(config.TODAY_OVERRIDE, "%Y-%m-%d").date() if config.TODAY_OVERRIDE
             else datetime.now(timezone.utc).date())
    day = str(today)
    start = time.monotonic()
    deadline = start + config.TIME_BUDGET_MIN * 60

    async with httpx.AsyncClient(base_url=config.API_BASE, timeout=30,
                                 headers={"Accept": "application/json",
                                          "User-Agent": "fortnite-market-tracker/1.0"}) as client:
        api = FortniteAPI(client, config.CONCURRENCY)

        if probe:
            status, body = await api._get("/islands", {"size": 3})
            print("=== GET /islands?size=3 → HTTP", status)
            print(json.dumps(body, indent=2, ensure_ascii=False)[:3000])
            seed = (store.read_list(config.SEEDS_FILE) or ["7786-0958-2481"])[0]
            p = {"startDate": f"{today - timedelta(days=7)}T00:00:00Z", "endDate": f"{today}T00:00:00Z"}
            status, body = await api._get(f"/islands/{seed}/metrics/day", p)
            print(f"\n=== GET /islands/{seed}/metrics/day → HTTP", status)
            print(json.dumps(body, indent=2, ensure_ascii=False)[:3000])
            print("\nLignes extraites :", await api.daily_metrics(seed, today))
            return

        state = store.load_state()
        catalog = store.load_catalog()
        known = set(catalog["code"]) if not catalog.empty else set()

        cat_deadline = deadline if state.get("backfill_done") else start + config.TIME_BUDGET_MIN * 60 * config.CATALOG_BUDGET_SHARE
        try:
            new_rows = await crawl_catalog(api, state, known, day, min(cat_deadline, deadline))
        finally:
            store.save_state(state)
        store.append_catalog(new_rows, day)
        if new_rows:
            catalog = store.load_catalog()

        metrics = store.load_metrics()
        codes = pick_candidates(catalog, metrics, state, today)
        rows = await fetch_metrics(api, codes, deadline, today)
        rows = keep_useful(rows, today)
        store.append_metrics(rows, day)
        state["last_run"] = {
            "date": day,
            "catalog_size": len(known),
            "new_islands": sum(r["source"] == "new" for r in new_rows),
            "islands_queried": len(codes),
            "metric_rows_saved": len(rows),
            "api": api.stats,
            "minutes": round((time.monotonic() - start) / 60, 1),
        }
        store.save_state(state)
        log.info("Terminé : %s", state["last_run"])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--probe", action="store_true", help="affiche des réponses brutes de l'API puis s'arrête")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(run(probe=args.probe))


if __name__ == "__main__":
    main()
