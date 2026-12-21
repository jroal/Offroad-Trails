import json
from pathlib import Path
import re
import requests

from http_retry import get_with_retry

# Las Vegas ~200 mile radius (WGS84: xmin, ymin, xmax, ymax)
BBOX = (-118.7, 33.3, -111.6, 39.1)
OUT_FILE = Path("etl/out/usgs_roads.geojson")

# USGS The National Map - Transportation (MapServer)
USGS_TRANSPORT_URL = "https://carto.nationalmap.gov/arcgis/rest/services/transportation/MapServer"
# Road layers: 3 Interstate, 4 US Route, 5 State Route, 7 Local Road
USGS_ROAD_LAYER_IDS = [3, 4, 5, 7]
# Layer 8: Trails (recreational trails incl. National Scenic Trails)
USGS_TRAIL_LAYER_IDS = [8]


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


def _attr_text(props: dict) -> str:
    """Lowercased concatenation of all non-empty string attribute values."""
    return " ".join(str(v) for v in props.values() if v is not None).lower()


def _first_value(props: dict, candidates: list[str]):
    """Look up an attribute by normalized name (case, spaces and underscores ignored)."""
    norm = {re.sub(r"[^a-z0-9]", "", k.lower()): v for k, v in props.items()}
    for cand in candidates:
        val = norm.get(re.sub(r"[^a-z0-9]", "", cand.lower()))
        if val not in (None, ""):
            return val
    return None


def classify_usgs_road(props: dict) -> str | None:
    """USGS roads default to highway_legal; explicit OHV/unplated routes are all_vehicles."""
    text = _attr_text(props)
    if re.search(r"\bclosed\b", text) and not re.search(r"\bopen\b", text):
        return None
    if "motorcycle" in text or "singletrack" in text or "single track" in text:
        return "motorcycle"
    if "atv" in text or "utv" in text:
        return "atv_50"
    if "ohv" in text or "unplated" in text or "4wd" in text or "high clearance" in text:
        return "all_vehicles"
    return "highway_legal"


def classify_usgs_trail(props: dict) -> str | None:
    """USGS trails are mostly non-motorized; only explicitly motorized trails are kept."""
    text = _attr_text(props)
    if re.search(r"\bclosed\b", text) and not re.search(r"\bopen\b", text):
        return None
    if "motorcycle" in text or "singletrack" in text or "single track" in text:
        return "motorcycle"
    if "atv" in text or "utv" in text:
        return "atv_50"
    if "ohv" in text or "unplated" in text or "4wd" in text or "motorized" in text:
        return "all_vehicles"
    return None


def normalize_feature(feature: dict, tier: str, source: str) -> dict:
    props = feature.get("properties") or {}
    name = (
        _first_value(props, ["name", "INTERSTATE", "US_ROUTE", "STATE_ROUTE", "Route Name", "Trail Name", "TrailName"])
        or _first_value(props, ["OBJECTID", "FID"])
        or ("USGS Road" if source == "usgs_roads" else "USGS Trail")
    )
    season = _first_value(props, ["Season", "SEASON_RSTRCT", "Seasonal Restriction"]) or "Year-round / Check TMP"
    return {
        "type": "Feature",
        "geometry": feature["geometry"],
        "properties": {
            "OBJECTID": props.get("OBJECTID") or props.get("FID"),
            "name": str(name).strip(),
            "source": source,
            "vehicle_tier": tier,
            "season_open": str(season).strip(),
        },
    }


def main() -> None:
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    normalized = []

    sources = [
        ("usgs_roads", USGS_ROAD_LAYER_IDS, classify_usgs_road),
        ("usgs_trails", USGS_TRAIL_LAYER_IDS, classify_usgs_trail),
    ]
    for source, layer_ids, classify in sources:
        count = 0
        for layer_id in layer_ids:
            url = f"{USGS_TRANSPORT_URL}/{layer_id}/query"
            print(f"Fetching {source} layer {layer_id} for bbox {BBOX}...")
            for feat in fetch_paginated_geojson(url, BBOX):
                tier = classify(feat.get("properties") or {})
                if tier and feat.get("geometry"):
                    normalized.append(normalize_feature(feat, tier, source))
                    count += 1
        print(f"  kept {count} {source} features")

    collection = {"type": "FeatureCollection", "features": normalized}
    OUT_FILE.write_text(json.dumps(collection), encoding="utf-8")
    print(f"Saved {len(normalized)} USGS features to {OUT_FILE}")


if __name__ == "__main__":
    main()
