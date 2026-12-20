"""Stockage : fichiers parquet par jour (faciles à versionner dans git) et état JSON."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from . import config

METRIC_COLS = [
    "code", "date", "unique_players", "plays", "minutes_played", "peak_ccu",
    "avg_minutes", "favorites", "recommendations", "d1", "d7", "fetched_at",
]
CATALOG_COLS = ["code", "title", "creator", "category", "created_in", "tags", "first_seen", "source"]


def _read_dir(path: Path, columns: list[str]) -> pd.DataFrame:
    files = sorted(path.glob("*.parquet"))
    if not files:
        return pd.DataFrame(columns=columns)
    return pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)


def _write_part(path: Path, name: str, df: pd.DataFrame, key: list[str]):
    """Écrit (ou complète, si on relance le même jour) la partition du jour."""
    path.mkdir(parents=True, exist_ok=True)
    f = path / f"{name}.parquet"
    if f.exists():
        df = pd.concat([pd.read_parquet(f), df], ignore_index=True)
    df = df.drop_duplicates(subset=key, keep="last")
    df.to_parquet(f, index=False, compression="zstd")


def load_catalog() -> pd.DataFrame:
    df = _read_dir(config.CATALOG_DIR, CATALOG_COLS)
    if df.empty:
        return df
    # Garde la première date de découverte, mais les métadonnées les plus récentes.
    first = df.groupby("code")["first_seen"].min()
    source = df.sort_values("first_seen").groupby("code")["source"].first()
    df = df.drop_duplicates("code", keep="last").set_index("code")
    df["first_seen"] = first
    df["source"] = source
    return df.reset_index()


def append_catalog(rows: list[dict], day: str):
    if rows:
        df = pd.DataFrame(rows).reindex(columns=CATALOG_COLS)
        _write_part(config.CATALOG_DIR, f"catalog-{day}", df, ["code"])


def load_metrics() -> pd.DataFrame:
    """Toutes les métriques, une ligne par (île, jour) : la valeur la plus récemment collectée."""
    df = _read_dir(config.METRICS_DIR, METRIC_COLS)
    if df.empty:
        return df
    df = df.sort_values("fetched_at").drop_duplicates(["code", "date"], keep="last")
    return df.reset_index(drop=True)


def recent_metric_keys(days: int = 10) -> set[tuple[str, str]]:
    files = sorted(config.METRICS_DIR.glob("*.parquet"))[-days:]
    keys: set[tuple[str, str]] = set()
    for f in files:
        d = pd.read_parquet(f, columns=["code", "date"])
        keys.update(zip(d["code"], d["date"]))
    return keys


def append_metrics(rows: list[dict], day: str):
    if rows:
        df = pd.DataFrame(rows).reindex(columns=METRIC_COLS)
        _write_part(config.METRICS_DIR, f"metrics-{day}", df, ["code", "date"])


def load_state() -> dict:
    if config.STATE_FILE.exists():
        return json.loads(config.STATE_FILE.read_text())
    return {"backfill_cursor": None, "backfill_done": False, "sweep_offset": 0}


def save_state(state: dict):
    config.STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False))


def read_list(path: Path) -> list[str]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(line)
    return out
