"""SQLite persistence layer for Smart Spool Guardian."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from typing import Any, Iterator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "spool_guardian.db"
DEFAULT_TIER_METHOD = "Tier 1 Auto-Tare"


@contextmanager
def _get_connection() -> Iterator[sqlite3.Connection]:
    """Open a SQLite connection with Row mapping and automatic commit/close."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _utc_now_iso() -> str:
    """Return the current UTC timestamp formatted as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _compute_net_filament(current_gross_g: float, tare_weight_g: float) -> float:
    """Compute non-negative remaining net filament mass in grams."""
    return max(0.0, round(float(current_gross_g) - float(tare_weight_g), 2))


def init_db() -> None:
    """Create the spools table in SQLite if it does not already exist."""
    with _get_connection() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS spools (
                spool_id TEXT PRIMARY KEY,
                brand TEXT NOT NULL,
                material TEXT NOT NULL,
                tier_method TEXT DEFAULT 'Tier 1 Auto-Tare',
                tare_weight_g REAL NOT NULL,
                current_gross_g REAL NOT NULL,
                net_filament_g REAL NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )


def upsert_spool(
    spool_id: str,
    brand: str,
    material: str,
    tare_weight_g: float,
    current_gross_g: float,
    tier_method: str = DEFAULT_TIER_METHOD,
) -> dict[str, Any]:
    """Insert a new spool or update an existing spool record in SQLite."""
    tare_g = float(tare_weight_g)
    gross_g = float(current_gross_g)
    net_g = _compute_net_filament(gross_g, tare_g)
    updated_at = _utc_now_iso()

    with _get_connection() as conn:
        conn.execute(
            """
            INSERT INTO spools (
                spool_id,
                brand,
                material,
                tier_method,
                tare_weight_g,
                current_gross_g,
                net_filament_g,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(spool_id) DO UPDATE SET
                brand = excluded.brand,
                material = excluded.material,
                tier_method = excluded.tier_method,
                tare_weight_g = excluded.tare_weight_g,
                current_gross_g = excluded.current_gross_g,
                net_filament_g = excluded.net_filament_g,
                updated_at = excluded.updated_at
            """,
            (
                spool_id,
                brand,
                material,
                tier_method,
                tare_g,
                gross_g,
                net_g,
                updated_at,
            ),
        )
        row = conn.execute(
            "SELECT * FROM spools WHERE spool_id = ?",
            (spool_id,),
        ).fetchone()
    return dict(row)


def get_all_spools() -> list[dict[str, Any]]:
    """Return all saved spools ordered by most recently updated first."""
    with _get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM spools ORDER BY updated_at DESC"
        ).fetchall()
    return [dict(row) for row in rows]


def get_spool(spool_id: str) -> dict[str, Any] | None:
    """Fetch a single spool record by spool_id, or None if it does not exist."""
    with _get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM spools WHERE spool_id = ?",
            (spool_id,),
        ).fetchone()
    return dict(row) if row is not None else None


def update_spool_weight(
    spool_id: str,
    new_gross_g: float,
) -> dict[str, Any] | None:
    """Update gross and net filament weights for an existing spool record."""
    # === [HARDWARE HOOK: LIVE WEIGHT PERSISTENCE FROM ESP32] ===
    # Live weight telemetry packets arriving from the ESP32 + HX711 load-cell node
    # trigger this update so remaining net filament stays persisted across server
    # and power restarts.
    with _get_connection() as conn:
        row = conn.execute(
            "SELECT tare_weight_g FROM spools WHERE spool_id = ?",
            (spool_id,),
        ).fetchone()
        if row is None:
            return None

        gross_g = float(new_gross_g)
        net_g = _compute_net_filament(gross_g, row["tare_weight_g"])
        updated_at = _utc_now_iso()

        conn.execute(
            """
            UPDATE spools
            SET current_gross_g = ?, net_filament_g = ?, updated_at = ?
            WHERE spool_id = ?
            """,
            (gross_g, net_g, updated_at, spool_id),
        )
        updated_row = conn.execute(
            "SELECT * FROM spools WHERE spool_id = ?",
            (spool_id,),
        ).fetchone()
    return dict(updated_row) if updated_row is not None else None


def delete_spool(spool_id: str) -> bool:
    """Delete a spool record by spool_id and return True if a row was removed."""
    with _get_connection() as conn:
        cursor = conn.execute(
            "DELETE FROM spools WHERE spool_id = ?",
            (spool_id,),
        )
    return cursor.rowcount > 0


init_db()
