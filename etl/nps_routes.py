import json
from pathlib import Path
import re
import requests

from http_retry import get_with_retry

# Las Vegas ~200 mile radius (WGS84: xmin, ymin, xmax, ymax)
BBOX = (-118.7, 33.3, -111.6, 39.1)
OUT_FILE = Path("etl/out/nps_routes.geojson")

# NPS Public Roads (Geographic, layer 0)
NPS_ROADS_URLS = [
    "https://mapservices.nps.gov/arcgis/rest/services/NationalDatasets/NPS_Public_Roads_Geographic/FeatureServer/0/query",
]
# NPS Public Trails: primary, then alternate service if the primary fails
NPS_TRAILS_URLS = [
    "https://mapservices.nps.gov/arcgis/rest/services/NationalDatasets/NPS_Public_Trails_Geographic/FeatureServer/0/query",
    "https://services2.arcgis.com/FiaPA4ga0iQKduv3/arcgis/rest/services/National_Park_Service_Trails/FeatureServer/0/query",
]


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


def fetch_with_fallback(urls: list[str], bbox: tuple[float, float, float, float]) -> list[dict]:
    """Try each service URL in order, returning the first that completes."""
    last_error = None
    for url in urls:
        try:
            return fetch_paginated_geojson(url, bbox)
        except (requests.RequestException, RuntimeError, ValueError) as err:
            print(f"Service failed ({url}): {err}")
            last_error = err
    raise RuntimeError(f"All NPS endpoints failed: {last_error}")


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


def classify_nps_road(props: dict) -> str | None:
    """Public NPS roads default to highway_legal; explicit OHV/unplated routes are all_vehicles."""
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


def classify_nps_trail(props: dict) -> str | None:
    """NPS trails are mostly non-motorized; only explicitly motorized trails are kept."""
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
        _first_value(props, ["RDNAME", "TRLNAME", "Route Name", "RouteName", "Trail Name", "TrailName", "Name"])
        or _first_value(props, ["ROUTE_ID", "OBJECTID"])
        or ("NPS Road" if source == "nps_roads" else "NPS Trail")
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
        ("nps_roads", NPS_ROADS_URLS, classify_nps_road),
        ("nps_trails", NPS_TRAILS_URLS, classify_nps_trail),
    ]
    for source, urls, classify in sources:
        print(f"Fetching {source} for bbox {BBOX}...")
        count = 0
        for feat in fetch_with_fallback(urls, BBOX):
            tier = classify(feat.get("properties") or {})
            if tier and feat.get("geometry"):
                normalized.append(normalize_feature(feat, tier, source))
                count += 1
        print(f"  kept {count} {source} features")

    collection = {"type": "FeatureCollection", "features": normalized}
    OUT_FILE.write_text(json.dumps(collection), encoding="utf-8")
    print(f"Saved {len(normalized)} NPS features to {OUT_FILE}")


if __name__ == "__main__":
    main()
