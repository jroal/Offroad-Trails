import json
import requests

ENV = "https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_MVUM_01/MapServer"
BLM = "https://gis.blm.gov/arcgis/rest/services/transportation/BLM_Natl_GTLF/MapServer"
ENV_BBOX = json.dumps({"xmin": -115.8, "ymin": 35.8, "xmax": -113.0, "ymax": 37.4,
                       "spatialReference": {"wkid": 4326}})


def show(label, url, params=None):
    try:
        r = requests.get(url, params=params, timeout=60)
        txt = r.text[:400].replace("\n", " ")
        print(f"[{r.status_code}] {label}: {txt}\n")
    except Exception as e:
        print(f"[EXC] {label}: {e}\n")


show("USFS service info", ENV, {"f": "json"})
show("BLM service info", BLM, {"f": "json"})
for lid in (0, 1, 2):
    show(f"USFS layer {lid} info", f"{ENV}/{lid}", {"f": "json"})
    base = {"where": "1=1", "geometry": ENV_BBOX, "geometryType": "esriGeometryEnvelope",
            "inSR": 4326, "spatialRel": "esriSpatialRelIntersects", "outSR": 4326,
            "returnCountOnly": "true", "f": "json"}
    show(f"USFS layer {lid} count", f"{ENV}/{lid}/query", base)
    show(f"USFS layer {lid} count nogeom", f"{ENV}/{lid}/query",
         {"where": "1=1", "returnCountOnly": "true", "f": "json"})
show("BLM layer 0 count", f"{BLM}/0/query",
     {"where": "1=1", "returnCountOnly": "true", "f": "json"})
