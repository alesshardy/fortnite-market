"""Client asynchrone pour la Fortnite Data API (publique, sans authentification).

Documentation : https://dev.epicgames.com/documentation/fortnite/using-fortnite-data-api-in-fortnite
Points d'accès utilisés :
  GET /islands                          liste des îles, des plus récentes aux plus anciennes
  GET /islands/{code}/metrics/day       métriques journalières (7 derniers jours au maximum)
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import httpx

log = logging.getLogger(__name__)

METRIC_KEYS = {
    "uniquePlayers": "unique_players",
    "plays": "plays",
    "minutesPlayed": "minutes_played",
    "peakCCU": "peak_ccu",
    "averageMinutesPerPlayer": "avg_minutes",
    "favorites": "favorites",
    "recommendations": "recommendations",
}


class FortniteAPI:
    def __init__(self, client: httpx.AsyncClient, concurrency: int = 8):
        self.client = client
        self.sem = asyncio.Semaphore(concurrency)
        self.max_page_size: int | None = None  # réduit si l'API refuse la taille demandée
        self._pause_until = 0.0  # pause commune à tous les appels après un 429
        self.stats = {"requests": 0, "rate_limited": 0, "errors": 0, "not_found": 0}

    async def _get(self, path: str, params: dict | None = None):
        """Renvoie (statut, json). Réessaie sur 429, 5xx et erreurs réseau."""
        for attempt in range(7):
            wait = self._pause_until - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            async with self.sem:
                try:
                    self.stats["requests"] += 1
                    r = await self.client.get(path, params=params)
                except httpx.TransportError as e:
                    log.debug("Erreur réseau sur %s : %s", path, e)
                    await asyncio.sleep(min(60, 2 ** attempt) + random.random())
                    continue
            if r.status_code == 429:
                self.stats["rate_limited"] += 1
                retry_after = r.headers.get("Retry-After")
                delay = float(retry_after) if retry_after and retry_after.isdigit() else min(120, 5 * 2 ** attempt)
                self._pause_until = max(self._pause_until, time.monotonic() + delay)
                log.warning("Limite de requêtes atteinte (429), pause de %.0f s", delay)
                continue
            if r.status_code >= 500:
                await asyncio.sleep(min(60, 2 ** attempt) + random.random())
                continue
            if r.status_code == 404:
                self.stats["not_found"] += 1
                return 404, None
            if r.status_code >= 400:
                self.stats["errors"] += 1
                log.warning("HTTP %s sur %s : %s", r.status_code, path, r.text[:200])
                return r.status_code, None
            try:
                return r.status_code, r.json()
            except ValueError:
                self.stats["errors"] += 1
                return r.status_code, None
        self.stats["errors"] += 1
        return None, None

    async def list_islands(self, cursor: str | None = None, size: int = 1000):
        """Une page de la liste des îles. Renvoie (îles, curseur suivant ou None)."""
        size = min(size, self.max_page_size or size)
        path, params = "/islands", {"size": size}
        if cursor and cursor.startswith(("/", "http")):
            path, params = cursor, None  # lien complet fourni par l'API
        elif cursor:
            params["after"] = cursor
        status, body = await self._get(path, params)
        if body is None and status == 400 and params and size > 100:
            # Taille de page refusée : on retente avec une taille plus prudente.
            log.warning("Taille de page %d refusée, passage à 100", size)
            self.max_page_size = 100
            return await self.list_islands(cursor, 100)
        if body is None:
            raise RuntimeError(f"Impossible de lire la liste des îles (HTTP {status})")
        items = body.get("data") or []
        return items, next_cursor(body)

    async def daily_metrics(self, code: str, today: date | None = None):
        """Métriques journalières des 7 derniers jours. Renvoie une liste de lignes (une par jour)."""
        today = today or datetime.now(timezone.utc).date()
        params = {
            "startDate": f"{today - timedelta(days=7)}T00:00:00Z",
            "endDate": f"{today}T00:00:00Z",
        }
        status, body = await self._get(f"/islands/{code}/metrics/day", params)
        if body is None:
            return []
        return [r for r in parse_metrics(code, body) if r["date"] < str(today)]  # jour en cours = partiel


def next_cursor(body: dict) -> str | None:
    """Trouve le curseur de la page suivante, quel que soit le format renvoyé."""
    page = (body.get("meta") or {}).get("page") or {}
    for key in ("nextCursor", "next", "after"):
        if page.get(key):
            return str(page[key])
    nxt = (body.get("links") or {}).get("next")
    if nxt:
        qs = parse_qs(urlparse(nxt).query)
        if qs.get("after"):
            return qs["after"][0]
        return nxt  # chemin complet : on le garde tel quel
    return None


def _day(ts: str | None) -> str | None:
    return ts[:10] if ts else None


def parse_metrics(code: str, body: dict) -> list[dict]:
    """Transforme la réponse de l'API (une liste par métrique) en lignes par jour."""
    rows: dict[str, dict] = {}
    for api_key, col in METRIC_KEYS.items():
        for item in body.get(api_key) or []:
            d = _day(item.get("timestamp"))
            if d:
                rows.setdefault(d, {})[col] = item.get("value")
    for item in body.get("retention") or []:
        d = _day(item.get("timestamp"))
        if d:
            rows.setdefault(d, {})["d1"] = item.get("d1")
            rows.setdefault(d, {})["d7"] = item.get("d7")
    out = []
    for d, vals in sorted(rows.items()):
        # L'API renvoie null sous 5 joueurs uniques : une journée entièrement vide n'apporte rien.
        if all(v is None for v in vals.values()):
            continue
        out.append({"code": code, "date": d, **vals})
    return out
