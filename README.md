# Smart Spool Guardian

**AICTE IDEA Lab Internship Project** — A standalone, non-invasive 3D-printer filament monitoring and pre-print `.gcode` verification system built with a **headless IoT hardware design** and **zero printer modification**.

---

## 1. Project Overview & Headless IoT Architecture

Smart Spool Guardian tracks remaining filament weight on an external spool stand and verifies whether a sliced `.gcode` print can finish safely before you hit print—without tapping into the printer's mainboard, stepper drivers, or firmware.

- **Zero Printer Modification:** The spool sits on an independent 3D-printed stand equipped with a 5 kg load cell.
- **Headless Hardware Design:** No RFID tags, no OLED screen, and no physical buzzer on the stand. All live telemetry, inventory management, tare calibration, and **Green (`SAFE`) / Red (`INSUFFICIENT`)** print verdicts are presented on the FastAPI-served web dashboard.
- **Automatic Mode Switching:** Runs in **Simulation Mode** out of the box for PC demos, and switches automatically to **Live Hardware Mode** whenever ESP32 weight packets arrive within the last `10.0` seconds.

### System Data Flow

```text
5kg Load Cell + HX711 + Fixed PTFE Guide Tube
        │
        ▼ (DT -> GPIO 4, SCK -> GPIO 5)
ESP32 (EMA Vibration Filter over Wi-Fi, POST /api/sensor/weight every 2000ms)
        │
        ▼
FastAPI + SQLite Backend (backend/main.py, backend/database.py, backend/spool_logic.py)
        │
        ▼ (GET /api/telemetry every 2000ms)
Live Web Dashboard (index.html)
```

---

## 2. Core Engineering Logic

### 3-Tier Tare Weight Resolution

Implemented in `backend/spool_logic.py` and mirrored in `index.html`:

- **Tier 1 — New 1 kg Spool Auto-Tare:**
  `Tare = max(0.0, Gross Weight - 1000g)`
  Automatically subtracts 1,000 g of factory filament and persists the resolved tare permanently in SQLite (`spool_guardian.db`) under the spool's ID.
- **Tier 2 — Half-Used Branded Spool Lookup:**
  Looks up pre-loaded empty spool weights by brand and spool construction (Cardboard vs. Plastic), such as `eSun - Black Solid Plastic (225 g)`, `eSun - Clear Transparent Plastic (185 g)`, `eSun - Cardboard Spool (142 g)`, `Wol3D - Black Cutout Plastic (210 g)`, `Creality - Standard Plastic (200 g)`, and `Numakers - Cardboard Spool (150 g)`.
- **Tier 3 — Unbranded / Local Spool (Geometric Formula + Visual Fallback):**
  - *Ruler Geometric Formula:* Computes wound filament mass from annular volume using a `0.78` wire packing factor and material density $\rho$ (`PLA: 1.24`, `PETG: 1.27`, `ABS: 1.04`, `TPU: 1.21` g/cm³):
    $$\text{Filament Weight} = \pi (R^2 - r^2) \times W \times 0.78 \times \rho$$
    Then derives `Tare = max(0.0, Gross Weight - Filament Weight)`.
  - *Visual Category Fallbacks:* `Cardboard (~145 g)`, `Cutout Plastic (~185 g)`, `Clear Plastic (~205 g)`, and `Solid Black Plastic (~235 g)`.

### Pre-Print `.gcode` Verifier & Dynamic Hybrid Buffer

- Parses **PrusaSlicer**, **OrcaSlicer** (`; filament used [g] = ...`, `[mm3]`, `[cm3]`), and **Cura** (`;Filament used: <m>m`) `.gcode` metadata.
- Applies the **Dynamic Hybrid Safety Buffer**:
  $$\text{Buffer} = 10\text{ g (fixed prime/startup/skirt waste)} + 0.03 \times \text{Print Weight (3\% tolerance)}$$
- Compares `net_available_g` against `total_required_g = print_weight_g + buffer_g` and outputs **SAFE (Green)** when `net_available_g >= total_required_g`, or **INSUFFICIENT (Red)** with the exact shortfall otherwise.

---

## 3. Quick Start — Run & Test on PC (Without Hardware)

Run the full FastAPI backend, SQLite persistence, and web dashboard locally in three steps:

```bash
# 1. Install lightweight backend dependencies (no heavy ML/CV packages)
pip install -r requirements.txt

# 2. Start the FastAPI server
uvicorn backend.main:app --host 0.0.0.0 --port 8000

# 3. Open the dashboard in your browser
# http://127.0.0.1:8000
```

### Testing in Simulation Mode

When no ESP32 node is streaming packets, the dashboard displays **`SIMULATION MODE (NO HARDWARE)`** and unlocks the interactive weight simulator:

1. Drag the **Raw load cell weight** slider (`150 g` – `1,300 g`) to simulate filament consumption (`POST /api/simulate/weight`).
2. Test **Spool setup** (Tier 1 Auto-Tare, Tier 2 Brand Lookup, Tier 3 Visual / Ruler Calculator) and save calibrated spools to the SQLite **Lab inventory** (`POST /api/spools`).
3. Mount any saved spool on the stand (`POST /api/active-spool`) or delete entries (`DELETE /api/spools/{spool_id}`).
4. Drop a `.gcode` file (or click a quick-test print size) in the **Print verifier** to test the `10 g + 3%` Dynamic Hybrid Buffer (`POST /api/verify-gcode`).

---

## 4. Hardware Wiring & Mechanical Isolation

### Finalized Pinout

| Module Connection | Signal / Pin | Target Pin | Notes |
| :--- | :--- | :--- | :--- |
| **5 kg Load Cell → HX711** | Red (`E+`) | `E+` | Excitation positive |
| **5 kg Load Cell → HX711** | Black (`E-`) | `E-` | Excitation ground |
| **5 kg Load Cell → HX711** | White (`A-`) | `A-` | Differential signal negative |
| **5 kg Load Cell → HX711** | Green (`A+`) | `A+` | Differential signal positive |
| **HX711 → ESP32** | `VCC` | `3.3V` | Logic & ADC supply |
| **HX711 → ESP32** | `GND` | `GND` | Common ground |
| **HX711 → ESP32** | `DT` (`DOUT`) | `GPIO 4` | Serial data output |
| **HX711 → ESP32** | `SCK` | `GPIO 5` | Serial clock input |

### Mechanical Tension Isolation

A **fixed PTFE (Teflon) guide tube** is anchored directly to the rigid spool stand frame rather than the load-cell-mounted arm. When the printer's extruder pulls filament upward or sideways, the axial drag is absorbed by the stand frame through the PTFE guide, keeping the 5 kg load cell isolated to vertical gravitational spool mass.

---

## 5. Pending Hardware Integration Checklist (For Supervisor Review)

Once the physical 5 kg Load Cell, HX711, and ESP32 arrive, only configuration and calibration are required—all software hooks are already wired:

| File | Hook / Marker | Action Required on Hardware Arrival |
| :--- | :--- | :--- |
| `firmware/esp32_hx711_node.ino` | `// TODO: [HARDWARE CALIBRATION / CONFIG]` | Set `WIFI_SSID`, `WIFI_PASSWORD`, `SERVER_URL` (`http://<PC_SERVER_IP>:8000/api/sensor/weight`), `DEVICE_ID`, and calibrate `CALIBRATION_FACTOR` using a known reference mass (e.g., `500 g`), then flash via Arduino IDE. |
| `backend/main.py` | `# === [HARDWARE HOOK: ESP32 + HX711 LOAD CELL INPUT] ===` | Ready out of the box. Receives ESP32 HTTP POST packets at `/api/sensor/weight` and flips the dashboard to `LIVE_HARDWARE`. |
| `backend/database.py` | `# === [HARDWARE HOOK: LIVE WEIGHT PERSISTENCE FROM ESP32] ===` | Ready out of the box. `update_spool_weight()` persists `current_gross_g` and `net_filament_g` to `spool_guardian.db` on each live packet. |
| `backend/spool_logic.py` | `# === [HARDWARE HOOK: REAL-TIME NET FILAMENT COMPARISON] ===` | Ready out of the box. Compares live Load Cell net weight against `.gcode` requirements + `10 g + 3%` buffer. |
| `index.html` | `// === [HARDWARE HOOK: LIVE ESP32 TELEMETRY POLLING] ===` | Ready out of the box. Polls `GET /api/telemetry` every `2000 ms`, displays `LIVE HARDWARE (ESP32)`, and locks manual slider overrides while hardware is streaming. |

### `POST /api/sensor/weight` JSON Contract

```json
{
  "weight_g": 842.5,
  "device_id": "esp32_spool_01"
}
```

Optional field: `"active_spool_id": "<spool_id>"` (if omitted, the backend updates whichever spool is currently mounted as active).

---

## 6. Project Directory Structure

```text
Smart_Spool_Guardian/
├── README.md                       # Project documentation & supervisor review guide
├── requirements.txt                # Lightweight Python dependencies (FastAPI, Uvicorn, Pydantic, python-multipart)
├── index.html                      # Standalone + backend-synced web dashboard
├── spool_guardian.db               # SQLite database (auto-initialized in project root on startup)
├── backend/
│   ├── __init__.py                 # Backend package initializer
│   ├── main.py                     # FastAPI server, hardware/simulator endpoints & static frontend serving
│   ├── database.py                 # SQLite persistence layer (spools table & live weight updates)
│   └── spool_logic.py              # 3-Tier tare formulas, length helper, .gcode parser & hybrid buffer verifier
└── firmware/
    └── esp32_hx711_node.ino        # ESP32 + HX711 firmware with EMA filter, Wi-Fi reconnect & HTTP POST
```
