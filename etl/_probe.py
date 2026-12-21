import json
import requests

ENV = "https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_MVUM_01/MapServer"
for base in [ENV]:
    d = requests.get(base, params={"f": "json"}, timeout=60).json()
    for l in d.get("layers", []):
        print("USFS layer", l.get("id"), l.get("name"), l.get("geometryType"))

for url in [
    "https://gis.blm.gov/arcgis/rest/services/transportation?f=json",
    "https://gis.blm.gov/arcgis/rest/services?f=json",
    "https://gis.blm.gov/arcgis/rest/services/Recreation?f=json",
]:
    try:
        r = requests.get(url, timeout=60)
        d = r.json()
        names = [s.get("name") for s in d.get("services", [])] + d.get("folders", [])
        print(f"[{r.status_code}] {url} -> {len(names)} entries")
        print([n for n in names if n and ("trans" in n.lower() or "gtlf" in n.lower() or "trail" in n.lower() or "rec" in n.lower())] or names[:40])
    except Exception as e:
        print(f"[EXC] {url}: {e}")
