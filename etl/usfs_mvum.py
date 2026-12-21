import json
from pathlib import Path
import requests

from http_retry import get_with_retry

# Southern Nevada / SW Utah test bounding box (WGS84: xmin, ymin, xmax, ymax)
BBOX = (-118.7, 33.3, -111.6, 39.1)
OUT_FILE = Path("etl/out/usfs_mvum.geojson")

# USFS EDW MVUM ArcGIS REST MapServer endpoints
USFS_MVUM_ROADS_URL = (
    "https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_MVUM_01/MapServer/1/query"
)
USFS_MVUM_TRAILS_URL = (
    "https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_MVUM_01/MapServer/2/query"
)


def esri_features_to_geojson(data: dict) -> list[dict]:
    """Convert ArcGIS JSON features (paths/x,y geometry) into GeoJSON features."""
    features = []
    for feat in data.get("features", []):
        geom = feat.get("geometry") or {}
        geojson_geom = None
        if geom.get("paths"):
            paths = geom["paths"]
            if len(paths) == 1:
                geojson_geom = {"type": "LineString", "coordinates": paths[0]}
            else:
                geojson_geom = {"type": "MultiLineString", "coordinates": paths}
        elif "x" in geom and "y" in geom:
            geojson_geom = {"type": "Point", "coordinates": [geom["x"], geom["y"]]}
        features.append(
            {"type": "Feature", "geometry": geojson_geom, "properties": feat.get("attributes") or {}}
        )
    return features


def fetch_paginated_geojson(url: str, bbox: tuple[float, float, float, float]) -> list[dict]:
    """Fetch all features within a WGS84 bounding box using resultOffset pagination."""
    xmin, ymin, xmax, ymax = bbox
    features = []
    offset = 0
    page_size = 1000

    while True:
        params = {
            "where": "1=1",
            "geometry": json.dumps(
                {"xmin": xmin, "ymin": ymin, "xmax": xmax, "ymax": ymax,
                 "spatialReference": {"wkid": 4326}}
            ),
            "geometryType": "esriGeometryEnvelope",
            "inSR": "4326",
            "spatialRel": "esriSpatialRelIntersects",
            "outFields": "*",
            "outSR": "4326",
            "f": "json",
            "resultOffset": offset,
            "resultRecordCount": page_size,
        }
        resp = get_with_retry(url, params=params, timeout=60)
        resp.raise_for_status()
        data = resp.json()
        if "error" in data:
            raise RuntimeError(f"ArcGIS query error: {data['error']}")

        batch = esri_features_to_geojson(data)
        if not batch:
            break

        features.extend(batch)
        if len(batch) < page_size:
            break
        offset += page_size

    return features


def _upper_keys(props: dict) -> dict:
    """ArcGIS field casing differs across layers; normalize to uppercase keys."""
    return {str(k).upper(): v for k, v in props.items()}


def classify_usfs_road(props: dict) -> str | None:
    """Map USFS MVUM Road symbol text (preferred) or SYMBOL code into vehicle_tier."""
    p = _upper_keys(props)
    desc = str(p.get("MVUM_SYMBOL_NAME") or p.get("SYMBOL_NAME") or p.get("VEHICLE_TYPE") or "").lower()
    if "highway legal" in desc or "highway-legal" in desc:
        return "highway_legal"
    if "all vehicle" in desc:
        return "all_vehicles"

    # Numeric fallback if text is missing
    symbol = p.get("SYMBOL")
    if symbol in (1, 2, 11, "1", "2", "11"):
        return "highway_legal"
    if symbol in (3, 4, 12, "3", "4", "12"):
        return "all_vehicles"
    return None


def classify_usfs_trail(props: dict) -> str | None:
    """Map USFS MVUM Trail attributes into canonical vehicle_tier."""
    p = _upper_keys(props)
    moto = str(p.get("MOTORCYCLE") or "").lower()
    atv = str(p.get("ATV") or "").lower()
    four_wd = str(p.get("FOURWD_GT50INCHES") or p.get("FOURWD_GT50") or "").lower()
    desc = str(p.get("MVUM_SYMBOL_NAME") or p.get("SYMBOL_NAME") or p.get("TRAIL_CLASS") or "").lower()

    if four_wd in ("open", "yes", "y", "true") or "all vehicle" in desc or "high clearance" in desc:
        return "all_vehicles"
    if atv in ("open", "yes", "y", "true") or "50 inches" in desc or "<=50" in desc:
        return "atv_50"
    if moto in ("open", "yes", "y", "true") or "motorcycle" in desc:
        return "motorcycle"
    return None


def normalize_feature(feature: dict, tier: str, route_kind: str) -> dict:
    props = feature.get("properties") or {}
    name = (
        props.get("NAME")
        or props.get("ID")
        or props.get("ROUTE_ID")
        or f"USFS {route_kind}"
    )
    season = (
        props.get("SEASONAL")
        or props.get("OPER_MAINT_LEVEL")
        or props.get("OPEN_DATES")
        or "Check MVUM"
    )
    return {
        "type": "Feature",
        "geometry": feature["geometry"],
        "properties": {
            "OBJECTID": props.get("OBJECTID") or props.get("FID"),
            "name": str(name).strip(),
            "source": "usfs_mvum",
            "vehicle_tier": tier,
            "season_open": str(season).strip(),
        },
    }


def main() -> None:
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    normalized = []

    print(f"Fetching USFS MVUM Roads for bbox {BBOX}...")
    roads_raw = fetch_paginated_geojson(USFS_MVUM_ROADS_URL, BBOX)
    print(f"DEBUG roads raw={len(roads_raw)}")
    if roads_raw:
        print(f"DEBUG road keys={sorted((roads_raw[0].get('properties') or {}).keys())}")
        print(f"DEBUG road sample props={roads_raw[0].get('properties')}")
        print(f"DEBUG road symbols={__import__('collections').Counter(str((f.get('properties') or {}).get('SYMBOL')) for f in roads_raw).most_common(20)}")
    for feat in roads_raw:
        tier = classify_usfs_road(feat.get("properties") or {})
        if tier and feat.get("geometry"):
            normalized.append(normalize_feature(feat, tier, "Road"))

    print(f"DEBUG roads symbols={__import__('collections').Counter(str((f.get('properties') or {}).get('mvum_symbol_name')) for f in roads_raw).most_common(20)}")
    print(f"Fetching USFS MVUM Trails for bbox {BBOX}...")
    trails_raw = fetch_paginated_geojson(USFS_MVUM_TRAILS_URL, BBOX)
    print(f"DEBUG trails raw={len(trails_raw)}")
    if trails_raw:
        print(f"DEBUG trail sample props={trails_raw[0].get('properties')}")
        print(f"DEBUG trail symbols={__import__('collections').Counter(str((f.get('properties') or {}).get('mvum_symbol_name')) for f in trails_raw).most_common(20)}")
    for feat in trails_raw:
        tier = classify_usfs_trail(feat.get("properties") or {})
        if tier and feat.get("geometry"):
            normalized.append(normalize_feature(feat, tier, "Trail"))

    collection = {"type": "FeatureCollection", "features": normalized}
    OUT_FILE.write_text(json.dumps(collection), encoding="utf-8")
    print(f"Saved {len(normalized)} USFS features to {OUT_FILE}")


if __name__ == "__main__":
    main()
