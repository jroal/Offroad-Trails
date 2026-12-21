import json
from pathlib import Path
import requests

from http_retry import get_with_retry

# Southern Nevada / SW Utah test bounding box (WGS84: xmin, ymin, xmax, ymax)
BBOX = (-118.7, 33.3, -111.6, 39.1)
OUT_FILE = Path("etl/out/blm_gtlf.geojson")

# BLM National Ground Transportation Linear Features (/natl/ endpoint)
BLM_GTLF_URL = (
    "https://gis.blm.gov/arcgis/rest/services/transportation/BLM_Natl_GTLF_Public_Display/MapServer/0/query"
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


def classify_blm_gtlf(props: dict) -> str | None:
    """Map BLM GTLF designation/restriction attributes into canonical vehicle_tier."""
    desig = str(props.get("PLAN_OHV_ROUTE_DSGNTN") or props.get("OHV_DSGNTN") or "").lower()
    mode = str(props.get("PLAN_MODE_TRNSPRT") or props.get("MODE_TRNSPRT") or "").lower()
    access = str(props.get("PLAN_ACCESS_RSTRCT") or "").lower()
    combined = f"{desig} {mode} {access}"

    # Skip explicitly closed or non-motorized-only routes
    if "closed" in desig and "open" not in desig:
        return None
    if "non-motorized" in combined or "pedestrian" in combined:
        if "motorized" not in mode and "ohv" not in mode:
            return None

    # Map motorized tiers from most restrictive to most permissive
    if "motorcycle" in combined or "singletrack" in combined or "single track" in combined:
        return "motorcycle"
    if "50" in combined or "atv" in combined or "utv" in combined:
        return "atv_50"
    if "highway legal" in combined or "highway-legal" in combined or "street legal" in combined:
        return "highway_legal"
    if "open" in desig or "motorized" in combined or "ohv" in combined or "4wd" in combined:
        return "all_vehicles"

    # Undesignated BLM routes (typically primitive roads) default to null until verified
    return None


def normalize_feature(feature: dict, tier: str) -> dict:
    props = feature.get("properties") or {}
    name = (
        props.get("ROUTE_PRMRY_NM")
        or props.get("ROUTE_ID")
        or props.get("ADMIN_RT_NO")
        or "BLM Route"
    )
    season = (
        props.get("PLAN_SEASON_RSTRCT")
        or props.get("OHV_SEASON")
        or "Year-round / Check TMP"
    )
    return {
        "type": "Feature",
        "geometry": feature["geometry"],
        "properties": {
            "OBJECTID": props.get("OBJECTID") or props.get("FID"),
            "name": str(name).strip(),
            "source": "blm_gtlf",
            "vehicle_tier": tier,
            "season_open": str(season).strip(),
        },
    }


def main() -> None:
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    normalized = []

    print(f"Fetching BLM GTLF for bbox {BBOX}...")
    for feat in fetch_paginated_geojson(BLM_GTLF_URL, BBOX):
        tier = classify_blm_gtlf(feat.get("properties") or {})
        if tier and feat.get("geometry"):
            normalized.append(normalize_feature(feat, tier))

    collection = {"type": "FeatureCollection", "features": normalized}
    OUT_FILE.write_text(json.dumps(collection), encoding="utf-8")
    print(f"Saved {len(normalized)} BLM features to {OUT_FILE}")


if __name__ == "__main__":
    main()
