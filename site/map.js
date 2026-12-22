/* The page's map: a plain basemap in the site's own greys, with the commute zone drawn UNDER the water, roads and
 * labels, so rivers and lakes cut it and street names stay readable. Leaflet runs the map; MapLibre draws the
 * OpenFreeMap tiles. Without WebGL it falls back to OpenStreetMap's picture tiles with the zone laid over them. */
(function (root) {
  "use strict";

  const LIGHT = {
    land: "#f4f5f7", park: "#e8ede8", water: "#d3dce8", waterLine: "#c3cfde", road: "#ffffff", roadBig: "#ffffff", rail: "#b9c0ca",
    border: "#c5cbd3", text: "#2b333f", textSoft: "#5b6470", halo: "rgba(255,255,255,0.86)", roadAlpha: 0.75,
  };
  const DARK = {
    land: "#161b24", park: "#19221f", water: "#0b0f16", waterLine: "#0b0f16", road: "#2a313d", roadBig: "#3a4352", rail: "#454e5c",
    border: "#3a4352", text: "#e6eaf1", textSoft: "#aab3c0", halo: "rgba(12,16,23,0.82)", roadAlpha: 0.6,
  };

  function baseStyle(dark) {
    const c = dark ? DARK : LIGHT;
    const name = ["coalesce", ["get", "name:latin"], ["get", "name"]];
    const road = (id, classes, from, widths, color) => ({
      id, type: "line", source: "omt", "source-layer": "transportation", minzoom: from,
      filter: ["in", ["get", "class"], ["literal", classes]],
      layout: { "line-cap": "round", "line-join": "round" },
      paint: { "line-color": color, "line-opacity": c.roadAlpha, "line-width": ["interpolate", ["exponential", 1.6], ["zoom"], ...widths] },
    });
    const label = (id, classes, from, to, sizes, extra) => ({
      id, type: "symbol", source: "omt", "source-layer": "place", minzoom: from, maxzoom: to,
      filter: ["in", ["get", "class"], ["literal", classes]],
      layout: { "text-field": name, "text-font": ["Noto Sans Regular"], "text-size": ["interpolate", ["linear"], ["zoom"], ...sizes], "text-max-width": 7, "text-padding": 6, ...(extra || {}) },
      paint: { "text-color": c.textSoft, "text-halo-color": c.halo, "text-halo-width": 1.3 },
    });
    const city = label("city", ["city"], 4, 13, [6, 13, 11, 17], { "text-font": ["Noto Sans Bold"] });
    city.paint["text-color"] = c.text;
    return {
      version: 8,
      glyphs: "https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf",
      sources: { omt: { type: "vector", url: "https://tiles.openfreemap.org/planet" } },
      layers: [
        { id: "land", type: "background", paint: { "background-color": c.land } },
        { id: "park", type: "fill", source: "omt", "source-layer": "park", paint: { "fill-color": c.park } },
        { id: "green", type: "fill", source: "omt", "source-layer": "landcover", filter: ["in", ["get", "class"], ["literal", ["grass", "wood"]]], paint: { "fill-color": c.park } },
        // the zone goes here
        { id: "water", type: "fill", source: "omt", "source-layer": "water", filter: ["!=", ["get", "brunnel"], "tunnel"], paint: { "fill-color": c.water } },
        { id: "river", type: "line", source: "omt", "source-layer": "waterway", minzoom: 11, paint: { "line-color": c.waterLine, "line-width": 1.2 } },
        road("streets", ["minor", "service"], 13, [13, 0.4, 16, 5], c.road),
        road("avenues", ["secondary", "tertiary"], 11, [11, 0.4, 16, 8], c.road),
        road("main", ["trunk", "primary"], 9, [9, 0.5, 16, 10], c.roadBig),
        road("motorway", ["motorway"], 7, [7, 0.5, 16, 12], c.roadBig),
        { id: "rail", type: "line", source: "omt", "source-layer": "transportation", minzoom: 10, filter: ["in", ["get", "class"], ["literal", ["rail", "transit"]]],
          paint: { "line-color": c.rail, "line-width": ["interpolate", ["linear"], ["zoom"], 10, 0.5, 15, 1.4], "line-opacity": 0.75 } },
        { id: "border", type: "line", source: "omt", "source-layer": "boundary", filter: ["<=", ["get", "admin_level"], 4], paint: { "line-color": c.border, "line-dasharray": [3, 2] } },
        { id: "street-names", type: "symbol", source: "omt", "source-layer": "transportation_name", minzoom: 14,
          layout: { "symbol-placement": "line", "text-field": name, "text-font": ["Noto Sans Regular"], "text-size": 11 },
          paint: { "text-color": c.textSoft, "text-halo-color": c.halo, "text-halo-width": 1.2 } },
        label("hoods", ["neighbourhood", "quarter"], 12.5, 17, [12.5, 10.5, 15, 13]),
        label("suburbs", ["suburb", "borough", "village"], 10.5, 16, [10.5, 10.5, 14, 13.5]),
        label("towns", ["town"], 8, 15, [8, 11, 13, 14]),
        city,
      ],
    };
  }

  function hasWebGL() {
    try { return Boolean(document.createElement("canvas").getContext("webgl2")); } catch { return false; }
  }

  class ZoneMap {
    constructor(element, dark) {
      const L = root.L;
      this.leaflet = L.map(element, { zoomControl: false, zoomSnap: 0.25, zoomDelta: 1, wheelPxPerZoomLevel: 90, minZoom: 6, maxZoom: 17 });
      this.leaflet.setView([41.88, -87.63], 11);
      L.control.zoom({ position: "topright" }).addTo(this.leaflet);
      this.leaflet.attributionControl.setPrefix(false);
      this.leaflet.attributionControl.addAttribution('Travel times <a href="https://transitous.org/sources/" target="_blank" rel="noopener">Transitous and its sources</a>');
      this.canvas = document.createElement("canvas");
      this.canvas.width = this.canvas.height = 1;
      this.grid = null;
      if (root.maplibregl && L.maplibreGL && hasWebGL()) this.startVector(dark);
      else this.startPictures();
    }

    startVector(dark) {
      this.layer = root.L.maplibreGL({ style: baseStyle(dark), fadeDuration: 0, padding: 0.12 }).addTo(this.leaflet);
      this.gl = this.layer.getMaplibreMap();
      this.gl.on("style.load", () => { this.ready = true; this.place(); });
      this.gl.on("error", () => {}); // a missing tile leaves a blank square, not a broken page
    }

    startPictures() {
      const L = root.L;
      L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors',
      }).addTo(this.leaflet);
      this.leaflet.getContainer().classList.add("pictures");
      this.pictures = true;
      this.ready = true;
    }

    setDark(dark) {
      if (!this.gl) return;
      this.ready = false;
      this.gl.setStyle(baseStyle(dark), { diff: false });
    }

    /* Draw one colour per grid cell. rgba: Uint8ClampedArray of cols x rows x 4. */
    paint(grid, rgba) {
      const moved = !this.grid || this.grid !== grid;
      if (moved) {
        this.canvas.width = grid.cols;
        this.canvas.height = grid.rows;
        this.grid = grid;
      }
      this.canvas.getContext("2d").putImageData(new ImageData(rgba, grid.cols, grid.rows), 0, 0);
      if (this.ready) this.place(moved);
    }

    clear() {
      this.grid = null;
      if (this.gl && this.ready) { if (this.gl.getLayer("zone")) this.gl.removeLayer("zone"); if (this.gl.getSource("zone")) this.gl.removeSource("zone"); }
      if (this.overlay) { this.overlay.remove(); this.overlay = null; }
    }

    place(moved) {
      const g = this.grid;
      if (!g) return;
      if (this.pictures) {
        const bounds = [[g.south, g.west], [g.north, g.east]];
        const url = this.canvas.toDataURL();
        if (this.overlay) { this.overlay.setUrl(url); this.overlay.setBounds(bounds); }
        else this.overlay = root.L.imageOverlay(url, bounds, { opacity: 0.9, className: "zone-over" }).addTo(this.leaflet);
        return;
      }
      let source = this.gl.getSource("zone");
      if (source && moved) { this.gl.removeLayer("zone"); this.gl.removeSource("zone"); source = null; }
      if (!source) {
        this.gl.addSource("zone", {
          type: "canvas", canvas: this.canvas, animate: false,
          coordinates: [[g.west, g.north], [g.east, g.north], [g.east, g.south], [g.west, g.south]],
        });
        this.gl.addLayer({ id: "zone", type: "raster", source: "zone", paint: { "raster-fade-duration": 0 } }, "water");
        source = this.gl.getSource("zone");
      }
      // a paused canvas source keeps its old picture; play it for exactly one frame
      source.play();
      this.gl.once("render", () => source.pause());
      this.gl.triggerRepaint();
    }

    /* Neighbourhood names in the loaded tiles, for cities without a saved list. */
    placeNames() {
      if (!this.gl || !this.ready) return [];
      const seen = new Map();
      for (const f of this.gl.querySourceFeatures("omt", { sourceLayer: "place", filter: ["in", ["get", "class"], ["literal", ["neighbourhood", "quarter", "suburb", "borough", "town", "village"]]] })) {
        const name = f.properties["name:latin"] || f.properties.name;
        if (name) seen.set(name, [name, f.geometry.coordinates[1], f.geometry.coordinates[0]]);
      }
      return [...seen.values()];
    }
  }

  root.ZoneMap = ZoneMap;
})(window);
