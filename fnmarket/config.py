"""Réglages communs. Chaque valeur peut être surchargée par une variable d'environnement."""
import os
from pathlib import Path

ROOT = Path(os.environ.get("FNM_ROOT", Path(__file__).resolve().parent.parent))
DATA_DIR = ROOT / "data"
CATALOG_DIR = DATA_DIR / "catalog"
METRICS_DIR = DATA_DIR / "metrics"
STATE_FILE = ROOT / "state" / "state.json"
REPORTS_DIR = ROOT / "reports"
SEEDS_FILE = ROOT / "config" / "seeds.txt"
WATCHLIST_FILE = ROOT / "config" / "watchlist.txt"

API_BASE = os.environ.get("FNM_API_BASE", "https://api.fortnite.com/ecosystem/v1")


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


# Requêtes simultanées vers l'API (baissé automatiquement en cas de 429).
CONCURRENCY = _int("FNM_CONCURRENCY", 8)
# Taille de page demandée pour la liste des îles.
PAGE_SIZE = _int("FNM_PAGE_SIZE", 1000)
# Une île est « active » si elle a eu au moins ce nombre de joueurs uniques sur un jour.
ACTIVE_MIN_PLAYERS = _int("FNM_ACTIVE_MIN_PLAYERS", 50)
# Une île active reste suivie chaque jour pendant ce nombre de jours après sa dernière activité.
TRACK_DAYS = _int("FNM_TRACK_DAYS", 21)
# Une île nouvelle (repérée après la construction du catalogue) est suivie pendant ce nombre de jours.
NEW_ISLAND_DAYS = _int("FNM_NEW_ISLAND_DAYS", 14)
# Nombre d'îles du catalogue scannées chaque jour pour repérer les nouvelles îles actives.
SWEEP_SIZE = _int("FNM_SWEEP_SIZE", 20000)
# Temps maximal de la collecte, en minutes (garder une marge sous la limite du workflow).
TIME_BUDGET_MIN = _int("FNM_TIME_BUDGET_MIN", 55)
# Part du temps réservée à la construction du catalogue tant qu'il n'est pas complet.
CATALOG_BUDGET_SHARE = float(os.environ.get("FNM_CATALOG_BUDGET_SHARE", 0.4))

# Seuil de « map viable » : joueurs connectés en moyenne sur la journée (temps de jeu total / 1 440 min).
VIABLE_AVG_CCU = _int("FNM_VIABLE_AVG_CCU", 200)

# Pour les tests uniquement : force la date du jour (AAAA-MM-JJ).
TODAY_OVERRIDE = os.environ.get("FNM_TODAY")
