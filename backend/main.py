"""FastAPI application for the Smart Spool Guardian headless IoT backend."""

from __future__ import annotations

import math
from pathlib import Path
import time
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.datastructures import UploadFile

from backend import database, spool_logic

PROJECT_ROOT = Path(__file__).resolve().parent.parent
INDEX_PATH = PROJECT_ROOT / "index.html"
HARDWARE_TIMEOUT_SECONDS = 10.0

app = FastAPI(
    title="Smart Spool Guardian API",
    description=(
        "Headless IoT filament weight monitoring, 3-tier tare estimation, "
        "and G-code pre-print verification backend."
    ),
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# In-memory live telemetry & simulator state.
telemetry_state: dict[str, Any] = {
    "gross_weight_g": 850.0,
    "tare_weight_g": 215.0,
    "material": "PLA",
    "brand": "eSUN",
    "active_spool_id": None,
    "device_id": "simulator",
    "last_hardware_timestamp": None,
}


class SensorWeightPayload(BaseModel):
    """Telemetry weight packet posted by the ESP32 + HX711 hardware node."""

    weight_g: float = Field(..., ge=0.0)
    device_id: str = "esp32_spool_01"
    active_spool_id: str | None = None


class SimulateWeightPayload(BaseModel):
    """Weight adjustment payload from the dashboard simulator slider."""

    weight_g: float = Field(..., ge=0.0)


class ActiveSpoolPayload(BaseModel):
    """Payload to mount or configure the active spool on the scale."""

    spool_id: str | None = None
    tare_weight_g: float = Field(..., ge=0.0)
    material: str = "PLA"
    brand: str = "Generic"


class SpoolUpsertPayload(BaseModel):
    """Payload to create or update a spool in SQLite inventory."""

    spool_id: str = Field(..., min_length=1)
    brand: str = Field(..., min_length=1)
    material: str = "PLA"
    tare_weight_g: float = Field(..., ge=0.0)
    current_gross_g: float | None = Field(default=None, ge=0.0)
    tier_method: str = "Tier 1 Auto-Tare"


class TareCalculationRequest(BaseModel):
    """Request payload for 3-tier empty spool tare estimation."""

    tier: Literal["auto", "branded", "geometric", "visual"]
    gross_weight_g: float | None = Field(default=None, ge=0.0)
    brand: str | None = None
    spool_type: str | None = None
    outer_radius_cm: float | None = None
    inner_radius_cm: float | None = None
    inner_width_cm: float | None = None
    material: str = "PLA"
    visual_category: str | None = None
    apply_to_active: bool = False


class VerifyGcodeRequest(BaseModel):
    """JSON payload for pre-print G-code and hybrid buffer verification."""

    gcode_content: str | None = None
    print_weight_g: float | None = Field(default=None, ge=0.0)
    net_available_g: float | None = Field(default=None, ge=0.0)
    material: str = "PLA"


def _validate_finite(value: float, label: str) -> float:
    """Reject NaN or Inf numeric inputs with HTTP 400."""
    num = float(value)
    if not math.isfinite(num):
        raise HTTPException(status_code=400, detail=f"{label} must be a finite number.")
    return num


def _normalize_material_or_400(material: str) -> str:
    """Validate filament material against MATERIAL_DENSITIES or raise HTTP 400."""
    key = material.strip().upper()
    if key not in spool_logic.MATERIAL_DENSITIES:
        supported = ", ".join(spool_logic.MATERIAL_DENSITIES)
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported material '{material}'. Choose from: {supported}.",
        )
    return key


def _get_mode_and_last_seen() -> tuple[str, float | None]:
    """Return ('LIVE_HARDWARE' | 'SIMULATION_MODE', seconds_since_last_packet)."""
    last_ts = telemetry_state["last_hardware_timestamp"]
    if last_ts is None:
        return "SIMULATION_MODE", None

    elapsed = max(0.0, round(time.time() - float(last_ts), 2))
    mode = "LIVE_HARDWARE" if elapsed <= HARDWARE_TIMEOUT_SECONDS else "SIMULATION_MODE"
    return mode, elapsed


def _current_net_filament_g() -> float:
    """Compute non-negative net filament mass from current telemetry gross and tare."""
    gross = float(telemetry_state["gross_weight_g"])
    tare = float(telemetry_state["tare_weight_g"])
    return max(0.0, round(gross - tare, 2))


def _build_telemetry_response() -> dict[str, Any]:
    """Assemble the unified live telemetry response payload."""
    gross_g = round(float(telemetry_state["gross_weight_g"]), 2)
    tare_g = round(float(telemetry_state["tare_weight_g"]), 2)
    net_g = _current_net_filament_g()
    material = telemetry_state["material"]
    remaining_m = spool_logic.calculate_remaining_length_m(net_g, material=material)
    mode, last_seen_seconds = _get_mode_and_last_seen()

    return {
        "gross_weight_g": gross_g,
        "tare_weight_g": tare_g,
        "net_filament_g": net_g,
        "remaining_length_m": remaining_m,
        "active_spool_id": telemetry_state["active_spool_id"],
        "brand": telemetry_state["brand"],
        "material": material,
        "mode": mode,
        "device_id": telemetry_state["device_id"],
        "last_seen_seconds": last_seen_seconds,
    }


@app.get("/", include_in_schema=False)
async def serve_dashboard() -> FileResponse:
    """Serve the Smart Spool Guardian dashboard HTML from the project root."""
    if not INDEX_PATH.is_file():
        raise HTTPException(status_code=404, detail="index.html not found in project root.")
    return FileResponse(INDEX_PATH)


# === [HARDWARE HOOK: ESP32 + HX711 LOAD CELL INPUT] ===
# Live EMA-filtered weight readings from the ESP32 node (DT -> GPIO 4, SCK -> GPIO 5)
# enter the backend here over Wi-Fi HTTP POST.
@app.post("/api/sensor/weight")
async def receive_sensor_weight(payload: SensorWeightPayload) -> dict[str, Any]:
    """Ingest live weight telemetry from the ESP32 + HX711 load-cell node."""
    # === [HARDWARE HOOK: ESP32 + HX711 LOAD CELL INPUT] ===
    # Live EMA-filtered weight readings from the ESP32 (DT -> GPIO 4, SCK -> GPIO 5)
    # update in-memory telemetry and persist remaining filament for active SQLite spools.
    weight_g = round(_validate_finite(payload.weight_g, "weight_g"), 2)
    telemetry_state["gross_weight_g"] = weight_g
    telemetry_state["device_id"] = payload.device_id
    telemetry_state["last_hardware_timestamp"] = time.time()

    if payload.active_spool_id is not None:
        telemetry_state["active_spool_id"] = payload.active_spool_id

    target_spool_id = telemetry_state["active_spool_id"]
    if target_spool_id:
        updated_spool = database.update_spool_weight(target_spool_id, weight_g)
        if updated_spool is not None:
            telemetry_state["tare_weight_g"] = updated_spool["tare_weight_g"]
            telemetry_state["material"] = updated_spool["material"]
            telemetry_state["brand"] = updated_spool["brand"]

    return _build_telemetry_response()


@app.get("/api/telemetry")
async def get_telemetry() -> dict[str, Any]:
    """Return live or simulated spool weight, net filament, length, and device mode."""
    return _build_telemetry_response()


@app.post("/api/simulate/weight")
async def simulate_weight(payload: SimulateWeightPayload) -> dict[str, Any]:
    """Update gross weight from the dashboard simulator slider in PC demo mode."""
    weight_g = round(_validate_finite(payload.weight_g, "weight_g"), 2)
    telemetry_state["gross_weight_g"] = weight_g
    telemetry_state["device_id"] = "simulator"
    telemetry_state["last_hardware_timestamp"] = None
    return _build_telemetry_response()


@app.post("/api/active-spool")
async def set_active_spool(payload: ActiveSpoolPayload) -> dict[str, Any]:
    """Mount or configure the active spool parameters on the scale."""
    tare_g = round(_validate_finite(payload.tare_weight_g, "tare_weight_g"), 2)
    material = _normalize_material_or_400(payload.material)

    telemetry_state["active_spool_id"] = payload.spool_id
    telemetry_state["tare_weight_g"] = tare_g
    telemetry_state["material"] = material
    telemetry_state["brand"] = payload.brand.strip() or "Generic"
    return _build_telemetry_response()


@app.get("/api/spools")
async def list_spools() -> dict[str, list[dict[str, Any]]]:
    """Return all saved spools from SQLite inventory."""
    return {"spools": database.get_all_spools()}


@app.post("/api/spools")
async def save_spool(payload: SpoolUpsertPayload) -> dict[str, Any]:
    """Insert or update a spool in SQLite inventory and mount it as active."""
    tare_g = round(_validate_finite(payload.tare_weight_g, "tare_weight_g"), 2)
    gross_g = (
        round(_validate_finite(payload.current_gross_g, "current_gross_g"), 2)
        if payload.current_gross_g is not None
        else float(telemetry_state["gross_weight_g"])
    )
    material = _normalize_material_or_400(payload.material)

    saved = database.upsert_spool(
        spool_id=payload.spool_id.strip(),
        brand=payload.brand.strip(),
        material=material,
        tare_weight_g=tare_g,
        current_gross_g=gross_g,
        tier_method=payload.tier_method.strip() or "Tier 1 Auto-Tare",
    )

    telemetry_state["active_spool_id"] = saved["spool_id"]
    telemetry_state["brand"] = saved["brand"]
    telemetry_state["material"] = saved["material"]
    telemetry_state["tare_weight_g"] = saved["tare_weight_g"]
    telemetry_state["gross_weight_g"] = saved["current_gross_g"]

    return {
        "spool": saved,
        "telemetry": _build_telemetry_response(),
    }


@app.delete("/api/spools/{spool_id}")
async def remove_spool(spool_id: str) -> dict[str, Any]:
    """Delete a spool from SQLite inventory by ID."""
    if not database.delete_spool(spool_id):
        raise HTTPException(status_code=404, detail=f"Spool '{spool_id}' not found.")

    if telemetry_state["active_spool_id"] == spool_id:
        telemetry_state["active_spool_id"] = None

    return {"deleted": True, "spool_id": spool_id}


@app.post("/api/calculate/tare")
async def calculate_tare(payload: TareCalculationRequest) -> dict[str, Any]:
    """Compute empty spool tare and net filament across Tier 1, Tier 2, or Tier 3."""
    gross_g = (
        _validate_finite(payload.gross_weight_g, "gross_weight_g")
        if payload.gross_weight_g is not None
        else float(telemetry_state["gross_weight_g"])
    )

    try:
        if payload.tier == "auto":
            result = spool_logic.calculate_tier1_auto_tare(gross_g)
        elif payload.tier == "branded":
            if not payload.brand:
                raise ValueError("brand is required for Tier 2 'branded' lookup.")
            result = spool_logic.get_tier2_branded_tare(
                brand=payload.brand,
                spool_type=payload.spool_type or "",
                gross_weight_g=gross_g,
            )
        elif payload.tier == "geometric":
            if (
                payload.outer_radius_cm is None
                or payload.inner_radius_cm is None
                or payload.inner_width_cm is None
            ):
                raise ValueError(
                    "outer_radius_cm, inner_radius_cm, and inner_width_cm "
                    "are required for Tier 3 'geometric' calculation."
                )
            result = spool_logic.calculate_tier3_geometric_tare(
                gross_weight_g=gross_g,
                outer_radius_cm=payload.outer_radius_cm,
                inner_radius_cm=payload.inner_radius_cm,
                inner_width_cm=payload.inner_width_cm,
                material=payload.material,
            )
        else:
            if not payload.visual_category:
                raise ValueError("visual_category is required for Tier 3 'visual' fallback.")
            result = spool_logic.get_tier3_visual_tare(
                visual_category=payload.visual_category,
                gross_weight_g=gross_g,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if payload.apply_to_active:
        telemetry_state["tare_weight_g"] = result["tare_weight_g"]
        telemetry_state["gross_weight_g"] = round(gross_g, 2)
        if "brand" in result:
            telemetry_state["brand"] = result["brand"]
        if "material" in result:
            telemetry_state["material"] = result["material"]

    return {
        "tier": payload.tier,
        "gross_weight_g": round(gross_g, 2),
        **result,
    }


async def _parse_verify_request(request: Request) -> VerifyGcodeRequest:
    """Support both JSON payloads and multipart/form-data file uploads."""
    content_type = request.headers.get("content-type", "").lower()
    if "multipart/form-data" in content_type or "application/x-www-form-urlencoded" in content_type:
        form = await request.form()
        gcode_content = form.get("gcode_content")
        uploaded = form.get("file")
        if isinstance(uploaded, UploadFile):
            raw_bytes = await uploaded.read()
            gcode_content = raw_bytes.decode("utf-8", errors="replace")

        def _opt_float(key: str) -> float | None:
            val = form.get(key)
            if val is None or val == "":
                return None
            try:
                return float(val)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=f"Invalid float for '{key}'.") from exc

        return VerifyGcodeRequest(
            gcode_content=gcode_content if isinstance(gcode_content, str) else None,
            print_weight_g=_opt_float("print_weight_g"),
            net_available_g=_opt_float("net_available_g"),
            material=str(form.get("material") or "PLA"),
        )

    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON request body.") from exc
    return VerifyGcodeRequest.model_validate(body)


@app.post("/api/verify-gcode")
async def verify_gcode(request: Request) -> dict[str, Any]:
    """Parse G-code (or accept print_weight_g) and verify against Dynamic Hybrid Buffer."""
    payload = await _parse_verify_request(request)
    material = _normalize_material_or_400(payload.material)

    if payload.gcode_content is not None and payload.gcode_content.strip():
        try:
            print_weight_g = spool_logic.parse_gcode_weight(
                payload.gcode_content,
                material=material,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        source = "GCODE_PARSE"
    elif payload.print_weight_g is not None:
        print_weight_g = round(_validate_finite(payload.print_weight_g, "print_weight_g"), 2)
        source = "DIRECT_WEIGHT"
    else:
        raise HTTPException(
            status_code=400,
            detail="Provide either 'gcode_content' (or uploaded 'file') or 'print_weight_g'.",
        )

    net_available_g = (
        _validate_finite(payload.net_available_g, "net_available_g")
        if payload.net_available_g is not None
        else _current_net_filament_g()
    )

    try:
        verdict = spool_logic.verify_gcode_print(
            net_available_g=net_available_g,
            print_weight_g=print_weight_g,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "source": source,
        "material": material,
        **verdict,
    }
