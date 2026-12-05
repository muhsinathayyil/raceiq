"""Project-wide settings: paths, the races we load, and modelling assumptions."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "raceiq.db"
REGS_DIR = DATA_DIR / "regulations"
REGS_PDF = REGS_DIR / "fia_2024_f1_sporting_regulations.pdf"
REGS_URL = (
    "https://www.fia.com/sites/default/files/"
    "fia_2024_formula_1_sporting_regulations_-_issue_7_-_2024-07-31.pdf"
)

OPENF1_BASE = "https://api.openf1.org/v1"

# 2024 races loaded into the database (OpenF1 session keys).
# A mix of dry one-stoppers, a street circuit and changing weather.
RACES = {
    9472: "Bahrain",
    9523: "Monaco",
    9558: "Great Britain",
    9590: "Italy",
    9636: "Brazil",
    9662: "Abu Dhabi",
}

# --- Modelling assumptions (documented, so they can be questioned) ---

# Cars get lighter as fuel burns, which makes laps faster. We add this back
# so tyre wear isn't hidden by the fuel effect. ~1.8 kg fuel/lap x ~0.03 s/kg.
FUEL_EFFECT_S_PER_LAP = 0.055

# A lap slower than this multiple of the driver's median clean lap is treated
# as an outlier (traffic, mistakes, damage) and left out of the tyre model.
OUTLIER_FACTOR = 1.07

# Pit-loss fallback when in/out laps can't be measured cleanly.
DEFAULT_PIT_LOSS_S = 22.0

DRY_COMPOUNDS = ("SOFT", "MEDIUM", "HARD")
WET_COMPOUNDS = ("INTERMEDIATE", "WET")
