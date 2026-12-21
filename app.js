import * as maplibregl from 'https://unpkg.com/maplibre-gl@6.22.0/dist/maplibre-gl.mjs';

// 1. Register the PMTiles protocol
const protocol = new pmtiles.Protocol();
maplibregl.addProtocol('pmtiles', protocol.tile);

const config = await fetch('./sources.json').then(r => r.json());
const activeTiers = new Set(config.tiers.map(t => t.id));
const activeSources = new Set(config.sources.filter(s => s.enabled).map(s => s.id));

// Track selected trails: key -> { key, srcId, tierId, srcCfg, trailName, feature }
const selectedTrails = new Map();

// Helper: map source IDs to clean filename prefixes
function getSourcePrefix(srcId) {
  const prefixes = {
    usfs_mvum: 'USFS',
    blm_gtlf: 'BLM',
    osm_tracks: 'OSM'
  };
  return prefixes[srcId] || srcId.split('_')[0].toUpperCase();
}

function getFeatureKey(srcId, srcCfg, feature, fallbackName) {
  const rawId = feature.properties?.[srcCfg.idField] ?? fallbackName;
  return `${srcId}::${rawId}`;
}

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

// 3. Initialize map
const map = new maplibregl.Map({
  container: 'map',
  style: 'https://tiles.openfreemap.org/styles/liberty',
  center: [-115.25, 36.2],
  zoom: 8
});

map.on('load', () => {
  // Snapshot the base style before route layers are added, so basemap toggles don't hide them
  const baseStyleLayers = map.getStyle().layers;
  basemapLayerIds = baseStyleLayers.filter(l => l.type !== 'symbol').map(l => l.id);
  const firstSymbolId = baseStyleLayers.find(l => l.type === 'symbol')?.id;

  for (const [id, source] of Object.entries(styleSources)) {
    map.addSource(id, source);
  }
  for (const layer of styleLayers) {
    map.addLayer(layer);
  }

  // Satellite raster goes under the base style's labels; route layers already sit above it
  map.addSource('satellite', {
    type: 'raster',
    tiles: ['https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}'],
    tileSize: 256,
    maxzoom: 19,
    attribution: 'Imagery © Esri, Maxar, Earthstar Geographics'
  });
  map.addLayer({ id: 'satellite', type: 'raster', source: 'satellite', layout: { visibility: 'none' } }, firstSymbolId);

  // Highlight overlay for multi-selected trails
  map.addSource('selected-highlight', {
    type: 'geojson',
    data: { type: 'FeatureCollection', features: [] }
  });
  map.addLayer({
    id: 'selected-highlight-line',
    type: 'line',
    source: 'selected-highlight',
    layout: { 'line-join': 'round', 'line-cap': 'round' },
    paint: {
      'line-color': '#06b6d4',
      'line-width': ['interpolate', ['linear'], ['zoom'], 6, 3.5, 12, 6, 15, 8],
      'line-opacity': 0.85
    }
  });

  buildFilterUI();
  bindSelectionControls();
  bindClickHandlers();
});

// 4. Sync layer visibility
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

let basemapLayerIds = [];

function setBasemap(mode) {
  const satellite = mode === 'satellite';
  map.setLayoutProperty('satellite', 'visibility', satellite ? 'visible' : 'none');
  for (const id of basemapLayerIds) {
    map.setLayoutProperty(id, 'visibility', satellite ? 'none' : 'visible');
  }
}

function buildFilterUI() {
  const basemapEl = document.getElementById('basemap-filters');
  for (const [mode, label] of [['street', 'Street'], ['satellite', 'Satellite']]) {
    const lbl = document.createElement('label');
    lbl.innerHTML = `
      <input type="radio" name="basemap" value="${mode}" ${mode === 'street' ? 'checked' : ''} />
      <span>${label}</span>`;
    lbl.querySelector('input').addEventListener('change', () => setBasemap(mode));
    basemapEl.appendChild(lbl);
  }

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

// 5. Fetch full unclipped geometry from ArcGIS REST when available
async function resolveFullFeatures(entry) {
  const { srcCfg, feature, srcId, trailName } = entry;
  const props = feature.properties || {};
  const prefix = getSourcePrefix(srcId);
  const labeledName = `${prefix}: ${trailName}`;

  if (srcCfg.restEndpoint && props[srcCfg.idField] != null) {
    const queryUrl =
      `${srcCfg.restEndpoint}/query?where=${encodeURIComponent(`${srcCfg.idField}=${props[srcCfg.idField]}`)}` +
      `&outFields=*&outSR=4326&f=geojson`;
    try {
      const resp = await fetch(queryUrl);
      if (resp.ok) {
        const fullData = await resp.json();
        if (fullData.features?.length) {
          return fullData.features.map(f => ({
            ...f,
            properties: { ...(f.properties || {}), name: labeledName }
          }));
        }
      }
    } catch {
      console.warn(`REST fetch failed for ${trailName}; using vector-tile geometry.`);
    }
  }

  return [{
    type: 'Feature',
    geometry: feature.geometry,
    properties: { ...(feature.properties || {}), name: labeledName }
  }];
}

function downloadGpxFromFeatures(features, filename) {
  const gpxString = togpx(
    { type: 'FeatureCollection', features },
    {
      creator: 'Off-Road Trail Aggregator',
      featureTitle: (p) => p.name || 'Off-Road Route'
    }
  );
  const blob = new Blob([gpxString], { type: 'application/gpx+xml' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  URL.revokeObjectURL(a.href);
}

// 6. Sync highlight layer + panel selection list
function updateSelectionUI() {
  const countEl = document.getElementById('sel-count');
  const listEl = document.getElementById('selected-list');
  const exportBtn = document.getElementById('export-combined-btn');

  countEl.textContent = selectedTrails.size;

  const highlightFeatures = Array.from(selectedTrails.values()).map(e => ({
    type: 'Feature',
    geometry: e.feature.geometry,
    properties: {}
  }));
  const src = map.getSource('selected-highlight');
  if (src) {
    src.setData({ type: 'FeatureCollection', features: highlightFeatures });
  }

  if (selectedTrails.size === 0) {
    listEl.innerHTML = '<em>Click trails to add them to your export.</em>';
    exportBtn.disabled = true;
    exportBtn.style.opacity = '0.5';
    exportBtn.style.cursor = 'not-allowed';
    return;
  }

  exportBtn.disabled = false;
  exportBtn.style.opacity = '1';
  exportBtn.style.cursor = 'pointer';
  listEl.innerHTML = '';

  for (const [key, entry] of selectedTrails.entries()) {
    const row = document.createElement('div');
    row.style.cssText = 'display:flex;justify-content:space-between;align-items:center;padding:2px 0;border-bottom:1px solid #e2e8f0;';
    const prefix = getSourcePrefix(entry.srcId);
    row.innerHTML = `
      <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:190px;" title="${prefix}: ${entry.trailName}">
        <strong>${prefix}</strong> ${entry.trailName}
      </span>
      <button data-key="${key}" style="border:none;background:none;color:#dc2626;cursor:pointer;font-weight:bold;padding:0 4px;" title="Remove">×</button>
    `;
    row.querySelector('button').addEventListener('click', () => {
      selectedTrails.delete(key);
      updateSelectionUI();
    });
    listEl.appendChild(row);
  }
}

function bindSelectionControls() {
  document.getElementById('clear-sel-btn').addEventListener('click', () => {
    selectedTrails.clear();
    updateSelectionUI();
  });

  document.getElementById('export-combined-btn').addEventListener('click', async () => {
    if (selectedTrails.size === 0) return;
    const btn = document.getElementById('export-combined-btn');
    const origText = btn.textContent;
    btn.textContent = 'Building GPX...';
    btn.disabled = true;

    const allFeatures = [];
    for (const entry of selectedTrails.values()) {
      const resolved = await resolveFullFeatures(entry);
      allFeatures.push(...resolved);
    }

    const stamp = new Date().toISOString().slice(0, 10);
    downloadGpxFromFeatures(allFeatures, `Combined_Offroad_${selectedTrails.size}_trails_${stamp}.gpx`);

    btn.textContent = origText;
    btn.disabled = false;
  });
}

// 7. Click-to-inspect, toggle multi-select, & single-trail download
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
    const key = getFeatureKey(srcId, srcCfg, feature, trailName);
    const isSelected = selectedTrails.has(key);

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
      <button class="toggle-sel-btn gpx-btn" style="background:${isSelected ? '#dc2626' : '#0284c7'};">
        ${isSelected ? 'Remove from Export' : 'Add to Export'}
      </button>
      <button class="gpx-btn single-gpx-btn">Download This Trail GPX</button>
    `;

    const toggleBtn = container.querySelector('.toggle-sel-btn');
    toggleBtn.addEventListener('click', () => {
      if (selectedTrails.has(key)) {
        selectedTrails.delete(key);
        toggleBtn.textContent = 'Add to Export';
        toggleBtn.style.background = '#0284c7';
      } else {
        selectedTrails.set(key, { key, srcId, tierId, srcCfg, trailName, feature });
        toggleBtn.textContent = 'Remove from Export';
        toggleBtn.style.background = '#dc2626';
      }
      updateSelectionUI();
    });

    container.querySelector('.single-gpx-btn').addEventListener('click', async () => {
      const entry = { key, srcId, tierId, srcCfg, trailName, feature };
      const resolved = await resolveFullFeatures(entry);
      const prefix = getSourcePrefix(srcId);
      const safeName = trailName
        .replace(new RegExp(`^${prefix}_`, 'i'), '')
        .replace(/[^a-z0-9_-]/gi, '_')
        .replace(/_+/g, '_')
        .replace(/^_|_$/g, '');
      downloadGpxFromFeatures(resolved, `${prefix}_${safeName}.gpx`);
    });

    new maplibregl.Popup()
      .setLngLat(e.lngLat)
      .setDOMContent(container)
      .addTo(map);
  });
}
