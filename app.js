import * as maplibregl from 'https://unpkg.com/maplibre-gl@6.22.0/dist/maplibre-gl.mjs';

// 1. Register the PMTiles protocol
const protocol = new pmtiles.Protocol();
maplibregl.addProtocol('pmtiles', protocol.tile);

const config = await fetch('./sources.json').then(r => r.json());
const activeTiers = new Set(config.tiers.map(t => t.id));
const activeSources = new Set(config.sources.filter(s => s.enabled).map(s => s.id));

// 2. Build dynamic MapLibre style sources & line layers
const styleSources = {};
const styleLayers = [];

for (const src of config.sources) {
  styleSources[src.id] = {
    type: 'vector',
    url: `pmtiles://${src.url}`,
    attribution: src.attribution
  };

  for (const tier of config.tiers) {
    styleLayers.push({
      id: `${src.id}__${tier.id}`,
      type: 'line',
      source: src.id,
      'source-layer': src.sourceLayer,
      layout: {
        'line-join': 'round',
        'line-cap': 'round',
        visibility: src.enabled ? 'visible' : 'none'
      },
      filter: ['==', ['get', 'vehicle_tier'], tier.id],
      paint: {
        'line-color': tier.color,
        'line-width': ['interpolate', ['linear'], ['zoom'], 6, 1.2, 12, 3, 15, 4.5],
        ...(tier.dash.length ? { 'line-dasharray': tier.dash } : {})
      }
    });
  }
}

// 3. Initialize map over OpenFreeMap Liberty basemap + our overlay layers
const map = new maplibregl.Map({
  container: 'map',
  style: 'https://tiles.openfreemap.org/styles/liberty',
  center: [-115.25, 36.2],
  zoom: 8
});

map.on('load', () => {
  for (const [id, source] of Object.entries(styleSources)) {
    map.addSource(id, source);
  }
  for (const layer of styleLayers) {
    map.addLayer(layer);
  }
  buildFilterUI();
  bindClickHandlers();
});

// 4. Sync layer visibility whenever checkboxes change
function syncVisibility() {
  for (const src of config.sources) {
    for (const tier of config.tiers) {
      const layerId = `${src.id}__${tier.id}`;
      const visible = activeSources.has(src.id) && activeTiers.has(tier.id);
      if (map.getLayer(layerId)) {
        map.setLayoutProperty(layerId, 'visibility', visible ? 'visible' : 'none');
      }
    }
  }
}

function buildFilterUI() {
  const tierEl = document.getElementById('tier-filters');
  for (const tier of config.tiers) {
    const lbl = document.createElement('label');
    lbl.innerHTML = `
      <input type="checkbox" checked />
      <span class="swatch" style="background:${tier.color}"></span>
      <span>${tier.label}</span>`;
    lbl.querySelector('input').addEventListener('change', (e) => {
      e.target.checked ? activeTiers.add(tier.id) : activeTiers.delete(tier.id);
      syncVisibility();
    });
    tierEl.appendChild(lbl);
  }

  const srcEl = document.getElementById('source-filters');
  for (const src of config.sources) {
    const lbl = document.createElement('label');
    lbl.innerHTML = `
      <input type="checkbox" ${src.enabled ? 'checked' : ''} />
      <span>${src.label}</span>`;
    lbl.querySelector('input').addEventListener('change', (e) => {
      e.target.checked ? activeSources.add(src.id) : activeSources.delete(src.id);
      syncVisibility();
    });
    srcEl.appendChild(lbl);
  }
}

// Helper: map source IDs to clean filename prefixes (scales to new sources automatically)
function getSourcePrefix(srcId) {
  const prefixes = {
    usfs_mvum: 'USFS',
    blm_gtlf: 'BLM',
    osm_tracks: 'OSM'
  };
  return prefixes[srcId] || srcId.split('_')[0].toUpperCase();
}

// 5. Click-to-inspect & download full-precision GPX
function bindClickHandlers() {
  const interactiveLayerIds = styleLayers.map(l => l.id);

  map.on('mouseenter', interactiveLayerIds, () => {
    map.getCanvas().style.cursor = 'pointer';
  });
  map.on('mouseleave', interactiveLayerIds, () => {
    map.getCanvas().style.cursor = '';
  });

  map.on('click', interactiveLayerIds, (e) => {
    const feature = e.features?.[0];
    if (!feature) return;

    const [srcId, tierId] = feature.layer.id.split('__');
    const srcCfg = config.sources.find(s => s.id === srcId);
    const props = feature.properties || {};
    const trailName = props.name || `${srcCfg.label} Route`;
    const season = props.season_open || 'Check agency status';
    const isUnverifiedOsm = srcId === 'osm_tracks';

    const osmWarningHtml = isUnverifiedOsm
      ? `<div style="margin:6px 0;padding:6px 8px;background:#fef3c7;border-left:3px solid #d97706;color:#92400e;font-size:11px;line-height:1.35;">
           <strong>Unverified OSM Track:</strong> Crowd-sourced data. Confirm legal motorized access on official USFS/BLM maps before riding.
         </div>`
      : '';

    const container = document.createElement('div');
    container.style.maxWidth = '240px';
    container.innerHTML = `
      <strong>${trailName}</strong><br/>
      <small>Source: ${srcCfg.label}</small><br/>
      <small>Tier: <code>${tierId}</code></small><br/>
      <small>Season: ${season}</small>
      ${osmWarningHtml}
      <button class="gpx-btn">Download GPX</button>
    `;

    container.querySelector('.gpx-btn').addEventListener('click', async () => {
      let geojsonToExport = { type: 'FeatureCollection', features: [feature] };

      // Fetch unclipped full geometry from ArcGIS REST when configured
      if (srcCfg.restEndpoint && props[srcCfg.idField] != null) {
        const queryUrl =
          `${srcCfg.restEndpoint}/query?where=${encodeURIComponent(`${srcCfg.idField}=${props[srcCfg.idField]}`)}` +
          `&outFields=*&outSR=4326&f=geojson`;
        try {
          const resp = await fetch(queryUrl);
          if (resp.ok) {
            const fullData = await resp.json();
            if (fullData.features?.length) geojsonToExport = fullData;
          }
        } catch {
          console.warn('REST fetch failed; falling back to vector-tile geometry.');
        }
      }

      const prefix = getSourcePrefix(srcId);
      const safeName = trailName
        .replace(new RegExp(`^${prefix}_`, 'i'), '')
        .replace(/[^a-z0-9_-]/gi, '_')
        .replace(/_+/g, '_')
        .replace(/^_|_$/g, '');

      const gpxString = togpx(geojsonToExport, {
        creator: 'Off-Road Trail Aggregator',
        featureTitle: (p) => p.name || trailName
      });

      const blob = new Blob([gpxString], { type: 'application/gpx+xml' });
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = `${prefix}_${safeName}.gpx`;
      a.click();
      URL.revokeObjectURL(a.href);
    });

    new maplibregl.Popup()
      .setLngLat(e.lngLat)
      .setDOMContent(container)
      .addTo(map);
  });
}
}
