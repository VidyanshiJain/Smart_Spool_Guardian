"""Core engineering calculations, tare estimators, and G-code verification logic."""

from __future__ import annotations

import math
import re
from typing import Any

# Filament densities in g/cm^3 (aligned with index.html + TPU support).
MATERIAL_DENSITIES: dict[str, float] = {
    "PLA": 1.24,
    "PETG": 1.27,
    "ABS": 1.04,
    "TPU": 1.21,
}

# Tier 2 pre-loaded empty spool tare weights (grams) from index.html #presetSelect.
BRANDED_SPOOL_PRESETS: dict[str, float] = {
    "eSun - Black Solid Plastic": 225.0,
    "eSun - Clear Transparent Plastic": 185.0,
    "eSun - Cardboard Spool": 142.0,
    "Wol3D - Black Cutout Plastic": 210.0,
    "Creality - Standard Plastic": 200.0,
    "Numakers - Cardboard Spool": 150.0,
}

# Tier 3 quick-select visual spool tare weights (grams) from index.html .visual-option.
VISUAL_SPOOL_PRESETS: dict[str, float] = {
    "Cardboard": 145.0,
    "Cutout Plastic": 185.0,
    "Clear Plastic": 205.0,
    "Solid Black Plastic": 235.0,
}

DEFAULT_FILAMENT_DIAMETER_MM = 1.75
WIRE_PACKING_FACTOR = 0.78
STARTUP_BUFFER_G = 10.0
TOLERANCE_BUFFER_RATIO = 0.03

_PRUSA_GRAMS_RE = re.compile(
    r"^[ \t]*;[ \t]*filament[ \t]+used[ \t]*\[[ \t]*g[ \t]*\][ \t]*=[ \t]*([^\r\n]*)",
    re.IGNORECASE | re.MULTILINE,
)
_PRUSA_MM3_RE = re.compile(
    r"^[ \t]*;[ \t]*filament[ \t]+used[ \t]*\[[ \t]*mm3[ \t]*\][ \t]*=[ \t]*([^\r\n]*)",
    re.IGNORECASE | re.MULTILINE,
)
_PRUSA_CM3_RE = re.compile(
    r"^[ \t]*;[ \t]*filament[ \t]+used[ \t]*\[[ \t]*cm3[ \t]*\][ \t]*=[ \t]*([^\r\n]*)",
    re.IGNORECASE | re.MULTILINE,
)
_CURA_USED_RE = re.compile(
    r"^[ \t]*;[ \t]*filament[ \t]+used[ \t]*:[ \t]*([^\r\n]*)",
    re.IGNORECASE | re.MULTILINE,
)
_NUMBER_TOKEN_RE = re.compile(
    r"^(?P<value>(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)(?:[ \t]*g)?$",
    re.IGNORECASE,
)
_CURA_TOKEN_RE = re.compile(
    r"^(?P<meters>(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)[ \t]*m"
    r"(?:[ \t]+(?P<grams>(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)[ \t]*g)?$",
    re.IGNORECASE,
)


def _normalize_material(material: str) -> tuple[str, float]:
    """Validate and resolve a filament material name to (KEY, density_g_cm3)."""
    key = material.strip().upper()
    if key not in MATERIAL_DENSITIES:
        supported = ", ".join(MATERIAL_DENSITIES)
        raise ValueError(f"Unsupported material '{material}'. Choose from: {supported}.")
    return key, MATERIAL_DENSITIES[key]


def _validate_non_negative_weight(value: float, label: str) -> float:
    """Validate that a weight value is finite and non-negative."""
    weight = float(value)
    if not math.isfinite(weight) or weight < 0:
        raise ValueError(f"{label} must be a non-negative finite number.")
    return weight


def _compute_net_filament(gross_weight_g: float, tare_weight_g: float) -> float:
    """Compute clamped net remaining filament mass in grams."""
    return max(0.0, round(gross_weight_g - tare_weight_g, 2))


def _grams_per_meter(density_g_cm3: float, diameter_mm: float = DEFAULT_FILAMENT_DIAMETER_MM) -> float:
    """Return filament mass in grams per linear meter for a given density and diameter."""
    # Area(cm^2) * 100 cm/m cancels 1/100 from mm->cm radius conversion.
    return math.pi * ((diameter_mm / 2.0) ** 2) * density_g_cm3


def calculate_tier1_auto_tare(gross_weight_g: float) -> dict[str, Any]:
    """Calculate empty spool tare assuming a fresh 1,000 g filament spool."""
    gross_g = _validate_non_negative_weight(gross_weight_g, "gross_weight_g")
    tare_weight_g = max(0.0, round(gross_g - 1000.0, 2))
    net_filament_g = _compute_net_filament(gross_g, tare_weight_g)
    return {
        "tare_weight_g": tare_weight_g,
        "net_filament_g": net_filament_g,
        "tier_method": "Tier 1 Auto-Tare",
    }


def _resolve_branded_preset(brand: str, spool_type: str) -> tuple[str, float]:
    """Match a brand and spool type against BRANDED_SPOOL_PRESETS case-insensitively."""
    brand_clean = brand.strip()
    type_clean = spool_type.strip()
    candidates = {k.lower(): (k, v) for k, v in BRANDED_SPOOL_PRESETS.items()}

    if brand_clean.lower() in candidates:
        return candidates[brand_clean.lower()]

    combined = f"{brand_clean} - {type_clean}".lower()
    if combined in candidates:
        return candidates[combined]

    brand_lower = brand_clean.lower()
    type_tokens = [tok for tok in type_clean.lower().split() if tok]
    for preset_name, tare_g in BRANDED_SPOOL_PRESETS.items():
        preset_brand, _, preset_type = preset_name.partition(" - ")
        if preset_brand.lower() == brand_lower and all(
            tok in preset_type.lower() for tok in type_tokens
        ):
            return preset_name, tare_g

    raise ValueError(
        f"No Tier 2 branded preset found for brand='{brand}' and spool_type='{spool_type}'."
    )


def get_tier2_branded_tare(
    brand: str,
    spool_type: str,
    gross_weight_g: float,
) -> dict[str, Any]:
    """Look up a branded spool tare preset and compute remaining net filament."""
    gross_g = _validate_non_negative_weight(gross_weight_g, "gross_weight_g")
    preset_name, tare_weight_g = _resolve_branded_preset(brand, spool_type)
    net_filament_g = _compute_net_filament(gross_g, tare_weight_g)
    return {
        "preset_name": preset_name,
        "brand": preset_name.partition(" - ")[0],
        "spool_type": preset_name.partition(" - ")[2],
        "tare_weight_g": tare_weight_g,
        "net_filament_g": net_filament_g,
        "tier_method": "Tier 2 Branded Lookup",
    }


def calculate_tier3_geometric_tare(
    gross_weight_g: float,
    outer_radius_cm: float,
    inner_radius_cm: float,
    inner_width_cm: float,
    material: str = "PLA",
) -> dict[str, Any]:
    """Estimate unbranded spool tare via ruler-measured annular filament volume."""
    gross_g = _validate_non_negative_weight(gross_weight_g, "gross_weight_g")
    material_key, rho = _normalize_material(material)

    for name, val in (
        ("outer_radius_cm", outer_radius_cm),
        ("inner_radius_cm", inner_radius_cm),
        ("inner_width_cm", inner_width_cm),
    ):
        if not math.isfinite(val) or val <= 0:
            raise ValueError(f"{name} must be a positive finite number.")

    if outer_radius_cm < inner_radius_cm:
        raise ValueError("outer_radius_cm must be greater than or equal to inner_radius_cm.")

    filament_weight_g = (
        math.pi
        * (outer_radius_cm**2 - inner_radius_cm**2)
        * inner_width_cm
        * WIRE_PACKING_FACTOR
        * rho
    )
    estimated_filament_g = round(filament_weight_g, 2)
    tare_weight_g = max(0.0, round(gross_g - filament_weight_g, 2))
    net_filament_g = _compute_net_filament(gross_g, tare_weight_g)

    return {
        "tare_weight_g": tare_weight_g,
        "estimated_filament_g": estimated_filament_g,
        "net_filament_g": net_filament_g,
        "material": material_key,
        "tier_method": "Tier 3 Geometric",
    }


def get_tier3_visual_tare(
    visual_category: str,
    gross_weight_g: float,
) -> dict[str, Any]:
    """Return approximate tare and net filament weight for a visual spool category."""
    gross_g = _validate_non_negative_weight(gross_weight_g, "gross_weight_g")
    lookup = {k.lower(): (k, v) for k, v in VISUAL_SPOOL_PRESETS.items()}
    key = visual_category.strip().lower()
    if key not in lookup:
        supported = ", ".join(VISUAL_SPOOL_PRESETS)
        raise ValueError(
            f"Unsupported visual_category '{visual_category}'. Choose from: {supported}."
        )

    canonical_category, tare_weight_g = lookup[key]
    net_filament_g = _compute_net_filament(gross_g, tare_weight_g)
    return {
        "visual_category": canonical_category,
        "tare_weight_g": tare_weight_g,
        "net_filament_g": net_filament_g,
        "tier_method": "Tier 3 Visual Fallback",
    }


def calculate_remaining_length_m(
    net_filament_g: float,
    material: str = "PLA",
    diameter_mm: float = DEFAULT_FILAMENT_DIAMETER_MM,
) -> float:
    """Convert remaining net filament grams into meters of filament."""
    net_g = _validate_non_negative_weight(net_filament_g, "net_filament_g")
    if not math.isfinite(diameter_mm) or diameter_mm <= 0:
        raise ValueError("diameter_mm must be a positive finite number.")
    _, rho = _normalize_material(material)
    g_per_m = _grams_per_meter(rho, diameter_mm)
    return round(net_g / g_per_m, 2)


def _sum_numeric_csv(raw_value: str) -> float | None:
    """Sum comma-separated numeric values (optionally suffixed with 'g')."""
    parts = [part.strip() for part in raw_value.split(";")[0].strip().split(",")]
    if not parts or any(not part for part in parts):
        return None
    total = 0.0
    for part in parts:
        match = _NUMBER_TOKEN_RE.match(part)
        if not match:
            return None
        total += float(match.group("value"))
    return total if math.isfinite(total) and total > 0 else None


def parse_gcode_weight(gcode_content: str, material: str = "PLA") -> float:
    """Extract required filament weight (g) from PrusaSlicer, OrcaSlicer, or Cura G-code."""
    if not gcode_content or not gcode_content.strip():
        raise ValueError("G-code content is empty.")

    _, rho = _normalize_material(material)
    cleaned = gcode_content.lstrip("\ufeff")

    # 1. PrusaSlicer / OrcaSlicer explicit grams: `; filament used [g] = ...`
    for match in _PRUSA_GRAMS_RE.finditer(cleaned):
        total_g = _sum_numeric_csv(match.group(1))
        if total_g is not None:
            return round(total_g, 2)

    # 2. Cura length (or length + grams): `;Filament used: 1.23m`
    for match in _CURA_USED_RE.finditer(cleaned):
        parts = [part.strip() for part in match.group(1).split(";")[0].strip().split(",")]
        if not parts:
            continue
        parsed_matches = [_CURA_TOKEN_RE.match(part) for part in parts]
        if all(parsed_matches):
            explicit_grams = [m.group("grams") for m in parsed_matches if m]
            if all(g is not None for g in explicit_grams):
                total_g = sum(float(g) for g in explicit_grams)
                if math.isfinite(total_g) and total_g > 0:
                    return round(total_g, 2)
            total_meters = sum(float(m.group("meters")) for m in parsed_matches if m)
            if math.isfinite(total_meters) and total_meters > 0:
                return round(total_meters * _grams_per_meter(rho), 2)

    # 3. PrusaSlicer / OrcaSlicer volume fallback: `; filament used [mm3] = ...` or `[cm3]`
    for match in _PRUSA_MM3_RE.finditer(cleaned):
        total_mm3 = _sum_numeric_csv(match.group(1))
        if total_mm3 is not None:
            return round((total_mm3 / 1000.0) * rho, 2)

    for match in _PRUSA_CM3_RE.finditer(cleaned):
        total_cm3 = _sum_numeric_csv(match.group(1))
        if total_cm3 is not None:
            return round(total_cm3 * rho, 2)

    raise ValueError(
        "No supported filament usage metadata found in G-code "
        "(expected PrusaSlicer, OrcaSlicer, or Cura header/footer)."
    )


def verify_gcode_print(net_available_g: float, print_weight_g: float) -> dict[str, Any]:
    """Verify print readiness using the Dynamic Hybrid Safety Buffer."""
    # === [HARDWARE HOOK: REAL-TIME NET FILAMENT COMPARISON] ===
    # `net_available_g` comes directly from the live ESP32 + HX711 Load Cell
    # gross reading minus the resolved empty spool tare weight.
    available_g = _validate_non_negative_weight(net_available_g, "net_available_g")
    required_print_g = _validate_non_negative_weight(print_weight_g, "print_weight_g")

    buffer_g = round(STARTUP_BUFFER_G + (TOLERANCE_BUFFER_RATIO * required_print_g), 2)
    total_required_g = round(required_print_g + buffer_g, 2)
    margin_g = round(available_g - total_required_g, 2)
    status = "SAFE" if available_g >= total_required_g else "INSUFFICIENT"

    return {
        "print_weight_g": round(required_print_g, 2),
        "buffer_g": buffer_g,
        "total_required_g": total_required_g,
        "net_available_g": round(available_g, 2),
        "margin_g": margin_g,
        "status": status,
    }
