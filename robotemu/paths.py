"""Where things live. Everything fetched, built or generated is under the git-ignored data/."""
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DATA = REPO / 'data'
DOWNLOADS = DATA / 'downloads'
SYSTEM = DATA / 'system'
IMAGES = DATA / 'images'
ROBOTS = DATA / 'robots'
PROFILES = REPO / 'profiles'
