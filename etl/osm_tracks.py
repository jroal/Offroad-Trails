import json
import time
from pathlib import Path
import requests

# Southern Nevada / SW Utah test bounding box (WGS84: xmin, ymin, xmax, ymax)
BBOX = (-115.8, 35.8, -113.0, 37.4)
OUT_FILE = Path("etl/out/osm_tracks.geojson")

# Overpass API endpoints (primary + fallback if rate-limited)
OVERPASS_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
]


def build_overpass_query(bbox: tuple[float, float, float, float]) -> str:
    """Build Overpass QL query using (south, west, north, east) bbox order."""
    xmin, ymin, xmax, ymax = bbox
    s, w, n, e = ymin, xmin, ymax, xmax
    return f"""
[out:json][timeout:120];
(
  way["highway"="track"]({s},{w},{n},{e});
  way["highway"="path"]["motorcycle"~"yes|designated|permissive"]({s},{w},{n},{e});
  way["highway"="path"]["atv"~"yes|designated|permissive"]({s},{w},{n},{e});
  way["highway"="path"]["motor_vehicle"~"yes|designated|permissive"]({s},{w},{n},{e});
  way["highway"="unclassified"]["4wd_only"="yes"]({s},{w},{n},{e});
);
out geom;
""".strip()


OVERPASS_HEADERS = {
    "User-Agent": "Offroad-Trails-ETL/1.0 (https://github.com/jroal/Offroad-Trails)",
    "Accept": "application/json",
}


def fetch_overpass(query: str, attempts_per_url: int = 4) -> list[dict]:
    """Post query to Overpass API, retrying with backoff and falling back to mirrors."""
    last_error = None
    for url in OVERPASS_URLS:
        for attempt in range(1, attempts_per_url + 1):
            try:
                resp = requests.post(
                    url, data={"data": query}, headers=OVERPASS_HEADERS, timeout=150
                )
                resp.raise_for_status()
                return resp.json().get("elements", [])
            except (requests.RequestException, ValueError) as err:
                print(f"Overpass endpoint failed ({url}, attempt {attempt}): {err}")
                last_error = err
                time.sleep(15 * attempt)
    raise RuntimeError(f"All Overpass endpoints failed: {last_error}")


def classify_osm_way(tags: dict) -> str | None:
    """Map OSM motorized tags into canonical vehicle_tier values."""
    access = str(tags.get("access", "")).lower()
    motor_vehicle = str(tags.get("motor_vehicle", "")).lower()
    atv = str(tags.get("atv", "")).lower()
    motorcycle = str(tags.get("motorcycle", "")).lower()
    four_wd = str(tags.get("4wd_only", "")).lower()
    ohv = str(tags.get("ohv", "")).lower()
    highway = str(tags.get("highway", "")).lower()

    # Skip explicitly prohibited or private ways
    if motor_vehicle in ("no", "private") or access in ("no", "private"):
        return None

    # 1. Motorcycle singletrack (narrow paths designated for motorcycles, not ATVs/4WDs)
    if (
        motorcycle in ("yes", "designated", "permissive")
        and atv not in ("yes", "designated", "permissive")
        and motor_vehicle not in ("yes", "designated", "permissive")
    ):
        return "motorcycle"

    # 2. ATV / <=50" wide
    if atv in ("yes", "designated", "permissive") and four_wd != "yes":
        return "atv_50"

    # 3. All vehicles / OHV / 4WD
    if (
        ohv in ("yes", "designated", "permissive")
        or four_wd in ("yes", "recommended")
        or (motor_vehicle in ("yes", "designated") and atv in ("yes", "designated"))
    ):
        return "all_vehicles"

    # 4. Highway-legal only (general tracks & unclassified roads without OHV/ATV allowance)
    if highway in ("track", "unclassified") and atv != "yes":
        return "highway_legal"

    return None


def normalize_element(element: dict, tier: str) -> dict | None:
    geom = element.get("geometry")
    if not geom or len(geom) < 2:
        return None

    coords = [[pt["lon"], pt["lat"]] for pt in geom]
    tags = element.get("tags") or {}
    name = (
        tags.get("name")
        or tags.get("ref")
        or tags.get("description")
        or f"OSM Way {element['id']}"
    )
    surface = tags.get("surface") or "unverified"
    season = tags.get("opening_hours") or "Unverified — check agency map"

    return {
        "type": "Feature",
        "geometry": {
            "type": "LineString",
            "coordinates": coords,
        },
        "properties": {
            "osm_id": element["id"],
            "name": str(name).strip(),
            "source": "osm_tracks",
            "vehicle_tier": tier,
            "season_open": str(season).strip(),
            "surface": str(surface).strip(),
        },
    }


def main() -> None:
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    query = build_overpass_query(BBOX)

    print(f"Querying Overpass API for bbox {BBOX}...")
    elements = fetch_overpass(query)

    normalized = []
    for elem in elements:
        if elem.get("type") != "way":
            continue
        tier = classify_osm_way(elem.get("tags") or {})
        if not tier:
            continue
        feat = normalize_element(elem, tier)
        if feat:
            normalized.append(feat)

    collection = {"type": "FeatureCollection", "features": normalized}
    OUT_FILE.write_text(json.dumps(collection), encoding="utf-8")
    print(f"Saved {len(normalized)} OSM features to {OUT_FILE}")


if __name__ == "__main__":
    main()
