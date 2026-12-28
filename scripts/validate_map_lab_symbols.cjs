#!/usr/bin/env node
"use strict";
/*
 * Offline MapLibre 6 regression for course-aligned traffic sprites.
 * The simulated map does not contact network, receivers, or an SDRCC server.
 */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const bridgeTest = process.argv.includes("--bridge-view");

const source = fs.readFileSync(
    path.join(__dirname, "../dashboard/static/js/traffic_map_lab.js"), "utf8");
const markup = fs.readFileSync(
    path.join(__dirname, "../dashboard/templates/traffic_map_lab.html"), "utf8");
const rwsWidget = fs.readFileSync(
    path.join(__dirname, "../dashboard/static/js/traffic_map_rws.js"), "utf8");
for (const required of ["hoekvanholland", "OphalenWaarnemingen",
                        "OphalenLaatsteWaarnemingen", "WINDSHD", "WINDRTG",
                        "astronomisch", "rws-tide-chart", "rws-wind-value"]) {
    assert(rwsWidget.includes(required), "RWS tide/wind widget missing " + required);
}
assert(rwsWidget.includes('"/api/map-lab/rws/"'),
    "RWS widget must call SDRCC's same-origin relay adapter");
assert(!rwsWidget.includes('window.location.hostname + ":8120/"'),
    "browser must not call the AIS-Catcher-only port 8120 origin directly");
assert(!rwsWidget.includes("api.openweathermap"),
    "RWS data must not be silently substituted with unrelated weather providers");
// The expanded map must not compete with a permanent 280px right sidebar.
assert(markup.includes('<details id="map-lab-legend" class="map-legend"'),
    "layer controls must live in a floating native details legend");
assert(markup.includes('<div class="map-stage">'));
assert(!markup.includes('<aside class="side">'), "legacy sidebar still steals map space");
// The map must start at the top, with map modes and compact floating map actions.
assert(!markup.includes('<header>'), "oversized page header still steals map height");
assert(!markup.includes('SDRCC Radio View'), "redundant dashboard link must be removed");
assert(!markup.includes('class="toolbar"'), "old toolbar must not reserve vertical space");
assert(markup.includes('#map{height:calc(100dvh - 58px)'), "map must fill available viewport height");
assert(markup.includes('.map-tools{position:absolute'), "floating controls must be on the map");
const mapIndex = markup.indexOf('<div id="map"');
const controlIndex = markup.indexOf('<div class="map-tools"');
const legendIndex = markup.indexOf('<details id="map-lab-legend"');
assert(mapIndex >= 0 && controlIndex > mapIndex && legendIndex > controlIndex,
    "map mode controls and legend must overlay the map in the same stage");
for (const id of ["mode-2d","mode-3d","refresh-now"]) {
    assert.equal(markup.split('id="' + id + '"').length, 2, "missing/duplicate control " + id);
}
assert(!markup.includes('grid-template-columns:minmax(0,1fr) 280px'));
const legendRuleStart = markup.indexOf('.legend-content{');
const legendRuleEnd = markup.indexOf('}', legendRuleStart);
const legendRule = legendRuleStart >= 0 && legendRuleEnd > legendRuleStart
    ? markup.slice(legendRuleStart, legendRuleEnd)
    : "";
assert(legendRule.includes('max-height:') && legendRule.includes('overflow-y:auto'),
    "expanded legend must scroll");
for (const id of ["layer-ais","layer-adsb","layer-station","layer-vts",
                  "layer-emergency","layer-atis","atis-auto-focus","atis-focus-zoom","atis-focus-zoom-value","layer-tracks","track-status","track-duration","track-duration-value","show-names","feed-status"]) {
    assert(markup.includes('id="' + id + '"'), "missing existing control " + id);
}
const esm = 'await import("https://unpkg.com/maplibre-gl@6.14.0/dist/maplibre-gl.mjs")';
assert(source.includes(esm), "MapLibre 6 import unexpectedly changed");
assert(markup.includes('id="track-duration" type="range" min="1" max="60" step="1" value="15"'),
    "AIS track duration must be adjustable from 1 to 60 minutes");
for(const id of ["rws-conditions","rws-tide-chart","rws-next-high","rws-wind-value",
                 "rws-refresh","traffic-layer-settings"]) {
    assert(markup.includes('id="' + id + '"'),"missing Rijnmond legend widget "+id);
}
assert(markup.indexOf('id="rws-conditions"') < markup.indexOf('id="traffic-layer-settings"'),
    "Hoek van Holland tide and wind must appear above collapsible Live Traffic Layers");
assert(markup.includes("js/traffic_map_rws.js"),"RWS widget script must load separately");
assert(source.includes('sdrcc.mapLab.tracksEnabled'),
    "AIS track visibility preference must be remembered independently of track length");

const nodes = {};
const node = id => nodes[id] ||= {
    textContent: "", checked: true, listeners: {}, style: {},
    addEventListener(event, cb) {this.listeners[event] = cb;},
    setAttribute(name, value) {this[name] = value;},
    removeAttribute(name) {delete this[name];},
    classList: {add() {}, remove() {}},
};
const canvas = () => {
    const rects = [];
    return {
        width: 0, height: 0,
        getContext: () => ({
            scale() {}, beginPath() {}, moveTo() {}, bezierCurveTo() {},
            lineTo() {}, quadraticCurveTo() {}, closePath() {},
            fill() {}, stroke() {}, fillRect(...values) {rects.push(values);},
            arc() {}, fillText() {},
            getImageData(x, y, width, height) {
                return {width, height, data: new Uint8ClampedArray(width * height * 4),
                    rects: rects.slice()};
            },
        }),
    };
};
const document = {
    hidden: false, getElementById: node,
    createElement(tag) {
        if (tag === "canvas") return canvas();
        return {
            tag, children: [], textContent:"", className:"",
            appendChild(child) {this.children.push(child); return child;},
            remove() {},
        };
    },
};
let instance;
let lastPopup;
const openPopups = new Set();
class FakePopup {
    setLngLat(value) {this.position = value; return this;}
    setDOMContent(element) {this.element = element; return this;}
    addTo() {lastPopup = this; openPopups.add(this); return this;}
    remove() {openPopups.delete(this); this.wasRemoved = true; return this;}
}
class FakeMap {
    constructor() {
        instance = this;
        this.callbacks = {};
        this.layers = {};
        this.sources = {};
        this.images = {};
        this.layoutChanges = [];
        this.paintChanges = [];
        this.camera = {};
    }
    addControl() {}
    on(type, layer, handler) {
        const key = type + (typeof layer === "string" ? ":" + layer : "");
        this.callbacks[key] = typeof layer === "function" ? layer : handler;
    }
    addSource(id, options) {
        this.sources[id] = {options, data: options.data, setData(value) {this.data = value;}};
    }
    getSource(id) {return this.sources[id];}
    addImage(id, image, options) {
        assert.equal(options.pixelRatio, 2);
        assert.equal(image.width, 96);
        assert.equal(image.height, id.startsWith("sdrcc-name-") ? 48 : 96);
        if (id.startsWith("sdrcc-name-")) {
            assert(options.stretchX && options.stretchY, "label plates must support text fitting");
            assert.deepEqual(image.rects, [[0, 0, 48, 24]],
                "label must be a single uninterrupted class colour, without black frame");
        }
        this.images[id] = image;
    }
    getStyle() {return {layers: []};}
    addLayer(layer) {
        if (layer.id.endsWith("-icons")) {
            assert(Object.keys(this.images).length === 106,
                "14 nameplates, 56 ship, 4 offshore, 28 ADS-B, 2 AIS helicopter and 2 amphibious sprites");
        }
        this.layers[layer.id] = layer;
    }
    getLayer(id) {return this.layers[id];}
    setFilter(id, filter) {this.layers[id].filter = filter;}
    setLayoutProperty(id, key, value) {
        this.layoutChanges.push({id, key, value});
    }
    setPaintProperty(id, key, value) {
        this.paintChanges.push({id, key, value});
    }
    easeTo(camera) {this.camera = camera;}
    jumpTo(camera) {this.camera = camera;}
    getZoom() {return this.camera.zoom ?? 12;}
    getCanvas() {return {style: {}};}
}

(async () => {
    const data = {
        ok: true, center: [4.28, 51.93],
        station: {name:"EyeVisions Home", lon:4.28, lat:51.93, altitude_m:12},
        ais: {available: true, source_count: 22, count: 22, unverified_count: 1,
            targets: [
                {type:"ais", id:"123456789", name:"Known ship",
                    lon:4.3, lat:51.9, course:132, hull_heading:134, speed_knots:6,
                    length_m:140, to_bow:110, to_stern:30,
                    to_port:9, to_starboard:10, hull_available:true, shipclass:6,
                    render_profile:"tanker",validation_state:"verified"},
                {type:"ais", id:"987654321", name:"Unverified ship",
                    lon:4.4, lat:51.91, course:90, speed_knots:7, shipclass:2,
                    validation_state:"unverified"},
                {type:"ais", id:"111222333", name:"No heading",
                    lon:4.31, lat:51.9, course:null, validation_state:"unknown"},
                {type:"ais",id:"992440001",name:"WTG 19",lon:4.33,lat:51.94,
                    render_profile:"offshore_wtg",is_offshore_structure:true,shipclass:12},
                {type:"ais",id:"992440002",name:"P15",lon:4.34,lat:51.94,
                    render_profile:"offshore_platform",is_offshore_structure:true,shipclass:11},
                {type:"ais",id:"244660333",name:"KAREL DOORMAN",lon:4.35,lat:51.93,
                     webcam_url:"https://webcam-binnenvaart.nl/pages/cam-karel-doorman.php",
                    render_profile:"cargo",shipclass:2,shiptype:70,course:90,hull_heading:90,
                    to_bow:90,to_stern:20,to_port:7,to_starboard:8,hull_available:true},
                {type:"ais",id:"244555000",name:"MULTRATUG",lon:4.42,lat:51.94,
                    render_profile:"tug",shipclass:5,shiptype:52,course:160,hull_heading:160,
                    to_bow:14,to_stern:8,to_port:3,to_starboard:3,hull_available:true},
                {type:"ais",id:"244600015",name:"P15",lon:4.46,lat:51.96,
                    render_profile:"police",shipclass:5,shiptype:55,course:165,hull_heading:165,
                    to_bow:12,to_stern:8,to_port:2.5,to_starboard:2.5,hull_available:true},
                {type:"ais",id:"244020742",name:"MSTX 12",lon:4.48,lat:51.96,
                    render_profile:"watertaxi",shipclass:7,shiptype:1900,
                    course:86.3,hull_heading:86.3,speed_knots:19.7,
                    length_m:11,beam_m:3,to_bow:8,to_stern:3,
                    to_port:1.5,to_starboard:1.5,hull_available:true},
                {type:"ais",id:"244456065",name:"KRVE 65",lon:4.49,lat:51.96,
                    render_profile:"krve",shipclass:7,shiptype:1900,
                    course:75,hull_heading:75,speed_knots:13.4,
                    length_m:10,beam_m:3.6,to_bow:7,to_stern:3,
                    to_port:1.8,to_starboard:1.8,hull_available:true},
                {type:"ais",id:"992456974",name:"Q13A-A PLATFORM",
                    lon:4.13618,lat:52.19112,render_profile:"offshore_platform",
                    is_offshore_structure:true,shipclass:12,shiptype:0},
                {type:"ais",id:"244050469",name:"RPA12",
                    lon:4.34,lat:51.93,render_profile:"port_authority",
                    shipclass:5,shiptype:99,course:186.3,hull_heading:186.3,
                    speed_knots:4.5,length_m:28.8,beam_m:8.2,
                    to_bow:14.39,to_stern:14.39,to_port:4.1,to_starboard:4.1,
                    hull_available:true,hull_bearing_approximate:true,
                    hull_geometry_source:"Published dimensions; approximate AIS position offset"},
                {type:"ais",id:"244901101",name:"CLASS B PLEASURE",
                    lon:4.39,lat:51.94,shipclass:3,shiptype:37,
                    render_profile:"pleasure",course:76,hull_heading:76,
                    speed_knots:3.1,length_m:11,beam_m:3.2,
                    to_bow:5.5,to_stern:5.5,to_port:1.6,to_starboard:1.6,
                    hull_available:true,hull_geometry_source:
                        "Illustrative Class B pleasure hull; antenna offsets unavailable",
                    hull_bearing_approximate:true},
                {type:"ais",id:"244901102",name:"CLASS B REAL DIMENSIONS",
                    lon:4.40,lat:51.94,shipclass:3,shiptype:36,
                    render_profile:"pleasure",course:160,hull_heading:160,
                    length_m:9,beam_m:3,to_bow:6,to_stern:3,
                    to_port:1.4,to_starboard:1.6,hull_available:true,
                    hull_geometry_source:"AIS dimensions"},
                {type:"ais",id:"111205511",name:"PILOT SERVICES SV",
                    lon:3.98,lat:52.06,shipclass:10,shiptype:0,
                    callsign:"OO-NSV",render_profile:"ais_helicopter",
                    course:318,speed_knots:0,hull_available:false,
                    age_seconds:71},
                {type:"ais",id:"244777777",name:"INLAND SERVICE",
                    lon:4.36,lat:51.95,shipclass:0,shiptype:99,
                    inland_type_code:8450,inland_type_name:"Service vessel",
                    render_profile:"service",course:72,hull_heading:72,
                    length_m:9,beam_m:3.5,to_bow:4.5,to_stern:4.5,
                    to_port:1.75,to_starboard:1.75,hull_available:true,
                    hull_geometry_source:"Reported AIS length/beam; illustrative antenna position (ERI)"},
                {type:"ais",id:"244888001",name:"FREIGHT BARGE",
                    lon:4.51,lat:51.95,shiptype:8150,
                    inland_type_code:8150,render_profile:"barge_cargo",
                    course:93,hull_heading:93,beam_m:11,
                    to_bow:50,to_stern:30,to_port:5.5,to_starboard:5.5,
                    hull_available:true},
                {type:"ais",id:"244888002",name:"TANK BARGE",
                    lon:4.52,lat:51.95,shiptype:8162,
                    inland_type_code:8162,render_profile:"barge_tanker",
                    course:80,hull_heading:80,beam_m:9,
                    to_bow:55,to_stern:20,to_port:4.5,to_starboard:4.5,
                    hull_available:true},
                {type:"ais",id:"244888003",name:"PUSH TOW CARGO",
                    lon:4.53,lat:51.95,shiptype:8230,
                    inland_type_code:8230,inland_convoy_barges:3,
                    render_profile:"convoy_cargo",course:45,hull_heading:45,
                    beam_m:21,to_bow:90,to_stern:30,to_port:10,to_starboard:11,
                    hull_available:true},
                {type:"ais",id:"244888004",name:"PUSH TOW TANKER",
                    lon:4.54,lat:51.95,shiptype:8320,
                    inland_type_code:8320,inland_convoy_barges:2,
                    render_profile:"convoy_tanker",course:75,hull_heading:75,
                    beam_m:20,to_bow:100,to_stern:40,to_port:10,to_starboard:10,
                    hull_available:true},
                {type:"ais",id:"244888005",name:"PUSH BOAT",
                    lon:4.55,lat:51.95,shiptype:8430,
                    inland_type_code:8430,render_profile:"pushboat",
                    course:180,hull_heading:180,beam_m:5,
                    to_bow:12,to_stern:5,to_port:2.5,to_starboard:2.5,
                    hull_available:true},
                {type:"ais",id:"244888006",name:"WORK BOAT",
                    lon:4.56,lat:51.95,shiptype:8460,
                    inland_type_code:8460,render_profile:"workboat",
                    course:120,hull_heading:120,beam_m:8,
                    to_bow:23,to_stern:7,to_port:4,to_starboard:4,
                    hull_available:true},
            ]},
        adsb: {available: true, source_count: 3, count: 3, targets:[
            {type:"adsb", id:"4ca123", name:"TEST123",
                registration:"PH-BGX", aircraft_type:"B738", operator:"KLM",
                squawk:"4720", lon:4.5, lat:51.92, course:212, altitude_ft:24000},
            {type:"adsb", id:"4ca124", name:"POLICE HELI",
                registration:"PH-POL", aircraft_type:"H145",is_helicopter:true,
                lon:4.45,lat:51.92,course:112,altitude_ft:1500},
            {type:"adsb", id:"4ca125", name:"UNKNOWN ALT",
                aircraft_type:"A320",lon:4.5,lat:51.93,course:null,altitude_ft:null},
        ]},
    };
    const highlights = {
        ok: true, read_only: true, own_fleet:[{mmsi:"111222333"}], emergency_vessels: [
            {mmsi:"123456789",category:"knrm",color:"#ff8800",latitude:51.9,longitude:4.3,remaining_seconds:300},
            {mmsi:"987654321",category:"waterpolitie",color:"invalid",latitude:51.91,longitude:4.4,remaining_seconds:90},
        ],
        atis_match: {mmsi:"123456789",atis_code:"9244050123",
            event_id:"9244050123|2026-10-23T11:34:56+02:00",
            latitude:51.9,longitude:4.3,remaining_seconds:25},
    };
    const vts = {
        ok: true, available: true, count: 1,
        geojson: {type:"FeatureCollection",features:[{
            type:"Feature", properties:{
                name:"Sector Botlek", vhfchannel:"61", color:"#e5007e",
            }, geometry:{type:"Polygon",coordinates:[[[
                4.25,51.88],[4.30,51.88],[4.30,51.90],[4.25,51.88]]]},
        }]},
    };
    const stored = new Map([["sdrcc.mapLab.legendOpen", "1"],
        ["sdrcc.mapLab.trackMinutes", "7"]]);
    let lastTrackUrl = "";
    let directPhotoUrl = "";
    // Advance the map clock without waiting in real time for the 30s TTL.
    let clockNow = Date.now();
    class MockDate extends Date {
        constructor(...args) { super(...(args.length ? args : [clockNow])); }
        static now() { return clockNow; }
    }
    const bridgePolls = [];
    let highlightTick;
    const photoRequests = [];
    const sharedView = {center:[4.12,51.98],zoom:16,pitch:62,bearing:-22,mode3d:true,
        speaker:true,trackMinutes:23,layers:{"layer-ais":true,"layer-adsb":false,"layer-tracks":true,
            "show-names":false,"layer-station":true,"layer-vts":false,"layer-emergency":true,"layer-atis":true},
        geography:true,geographyLayers:{mapped:true,learning:false,learned:true},
        legend:{open:true,traffic:false,colours:true,scroll:240,autoFocus:true,focusZoom:16},
        atis:{mmsi:"244555000",atis_code:"9244555000",event_id:"9244555000|old",
            latitude:51.94,longitude:4.42,expiresAt:clockNow-60000,shipname:"MULTRATUG",imo:"",eni:""}};
    const fakeWindow = {
        localStorage: {
            getItem(key) { return stored.get(key) ?? null; },
            setItem(key, value) { stored.set(key, value); },
        },
        __maplibreMock: {Map: FakeMap, Popup: FakePopup, NavigationControl: class {}, ScaleControl: class {}},
        setInterval(cb,ms) {if (bridgeTest && ms===2000) bridgePolls.push(cb); if (ms===650) highlightTick=cb;},
    };
    node("layer-tracks").checked = false; // HTML default: tracks are opt-in
    if (bridgeTest) document.body = {dataset:{bridgeView:"1",bridgeEnabled:"1"}};
    const patched = source.replace(esm, "await Promise.resolve(window.__maplibreMock)");
    vm.runInNewContext(patched, {
        document, window: fakeWindow, setInterval() {}, Date: MockDate,
        fetch: async (url, opts) => {
            if (bridgeTest) {
                assert.notEqual(opts?.method,"POST","viewer must never publish");
                if(url==="/api/bridge/state") return {ok:true,json:async()=>({ok:true,following:true,view:sharedView})};
                if(url.startsWith("/api/traffic-voice/vessel-photo?")) {
                    photoRequests.push(url);
                    return {ok:true,json:async()=>({ok:true,image_url:"https://example.test/ship.jpg",source:"Test source",artist:"Test photographer"})};
                }
            }
            if (url.startsWith("/api/map-lab/ais-tracks?")) lastTrackUrl = url;
            return url === "/api/map-lab/vts-sectors"
            ? {ok:true, json:async () => vts}
            : url === "/api/map-lab/highlights"
            ? {ok:true, json:async () => highlights}
            : url.startsWith("/api/map-lab/ais-tracks?minutes=")
            ? {ok:true, json:async () => ({
                ok:true,available:true,track_count:2,point_count:5,
                geojson:{type:"FeatureCollection",features:[
                    {type:"Feature",properties:{mmsi:"244555000",shipclass:5},
                     geometry:{type:"LineString",coordinates:[[4.3,51.9],[4.42,51.94]]}},
                    {type:"Feature",properties:{mmsi:"123456789",shipclass:6},
                     geometry:{type:"LineString",coordinates:[[4.2,51.9],[4.25,51.93],[4.3,51.9]]}},
                ]},
            })}
            : url.startsWith("https://api.planespotters.net/pub/photos/hex/")
            ? (directPhotoUrl=url, {ok:true, json:async () => ({
                photos:url.includes("4ca125") ? [] : [{thumbnail_large:{src:"http://unsafe.invalid/photo.jpg"},
                         thumbnail:{src:"https://t.plnspttrs.net/heli.jpg"},
                         photographer:"Helicopter Photographer",
                         link:"https://www.planespotters.net/photo/124"}],
            })})
            : url.startsWith("/api/map-lab/aircraft-photo/")
            ? {ok:true, json:async () => (url.includes("4ca124")||url.includes("4ca125"))
                ? {ok:false, message:"No server-side photo available"}
                : {ok:true, image_url:"https://t.plnspttrs.net/mock.jpg",
                    source_url:"https://www.planespotters.net/photo/123",
                    photographer:"Example Photographer", source:"Planespotters.net"}}
            : {ok:true, json:async () => data};
        },
    });
    await new Promise(resolve => setImmediate(resolve));
    assert(instance, "map must be constructed");
    if (bridgeTest) {
        instance.callbacks.load();
        await new Promise(resolve => setImmediate(resolve));
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual(JSON.parse(JSON.stringify(instance.camera)),{center:[4.12,51.98],zoom:16,pitch:62,bearing:-22});
        assert.equal(node("map-lab-legend").open,true);
        assert.equal(node("traffic-layer-settings").open,false);
        assert.equal(node("map-lab-colours").open,true);
        assert.equal(node("map-lab-legend-content").scrollTop,240);
        assert.equal(node("atis-auto-focus").checked,true);
        assert.equal(node("atis-focus-zoom").value,"16");
        assert.equal(node("layer-adsb").checked,false);
        assert.equal(node("layer-geography").checked,true);
        assert.equal(node("layer-geography-learning").checked,false);
        assert.equal(node("layer-geography-learned").checked,true);
        sharedView.geographyLayers={mapped:false,learning:true,learned:false};
        await bridgePolls[0]();
        assert.equal(node("layer-geography").checked,false);
        assert.equal(node("layer-geography-learning").checked,true);
        assert.equal(node("layer-geography-learned").checked,false);
        assert(JSON.stringify(instance.layers["sdrcc-geography-fill"].filter).includes('"learning"'));

        assert.equal(node("speaker-photo-panel").hidden,false);
        assert.equal(node("speaker-photo-name").textContent,"MULTRATUG");
        assert(photoRequests.some(url=>url.includes("mmsi=244555000")&&url.includes("shipname=MULTRATUG")));
        assert.equal(instance.sources["sdrcc-atis"].data.features[0].properties.mmsi,"244555000");
        assert.equal(node("atis-status").textContent,"Last ATIS match");
        assert.equal(bridgePolls.length,1);
        assert.equal(node("vessel-label-mode").value,"off","legacy shared name toggle still controls AIS");
        sharedView.vesselLabels={mode:"selected",selectedMmsi:"111222333",atis:true,fleet:false,emergency:false};
        await bridgePolls[0]();
        assert.equal(node("vessel-label-mode").value,"selected");
        assert.deepEqual(JSON.parse(JSON.stringify(instance.layers["sdrcc-ais-priority-labels"].filter[2][1])),
            ["111222333","244555000"],"Remote Display mirrors the operator's selected and matched names");
        node("refresh-now").listeners.click();
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(instance.sources["sdrcc-atis"].data.features[0].properties.mmsi,"244555000");
        sharedView.legend.open=false; sharedView.legend.colours=false;
        sharedView.layers["layer-atis"]=false; sharedView.speaker=false;
        await bridgePolls[0]();
        assert.equal(node("map-lab-legend").open,false);
        assert.equal(node("map-lab-colours").open,false);
        assert.equal(node("speaker-photo-panel").hidden,true);
        assert(instance.layoutChanges.some(row=>row.id==="sdrcc-atis-ring"&&row.value==="none"));
        sharedView.atis=null;
        await bridgePolls[0]();
        assert.equal(instance.sources["sdrcc-atis"].data.features.length,0);
        assert.equal(node("atis-status").textContent,"No active match");
        assert(markup.includes("body.bridge-view .map-overlay-controls *"));
        assert(markup.includes("aria-label=\"Map legend and actions\" {{ 'inert' if bridge_view else '' }}"));
        console.log("PASS: operator-only legend, scroll, retained ATIS identity and photo; no viewer writes");
        return;
    }
    assert.equal(node("map-lab-legend").open, true, "stored legend preference ignored");
    node("map-lab-legend").open = false;
    node("map-lab-legend").listeners.toggle();
    assert.equal(stored.get("sdrcc.mapLab.legendOpen"), "0",
        "collapsing the legend must be persisted");
    assert.equal(node("track-duration").value, "7", "saved track duration ignored");
    assert.equal(node("track-duration-value").textContent, "7 min");
    assert.equal(node("layer-tracks").checked,false,"AIS tracks off by default unless saved");
    assert.equal(node("traffic-layer-settings").open,true,
        "Live Traffic Layers initially expanded");
    node("traffic-layer-settings").open=false;
    node("traffic-layer-settings").listeners.toggle();
    assert.equal(stored.get("sdrcc.mapLab.trafficLayersOpen"),"0");
    node("traffic-layer-settings").open=true;
    node("traffic-layer-settings").listeners.toggle();
    assert.equal(node("atis-auto-focus").checked, false,
        "ATIS camera follow must default to off");
    instance.callbacks.load();
    await new Promise(resolve => setImmediate(resolve));

    // Independent layer controls filter the actual MapLibre source, without
    // modifying the imported data or operator learning.
    assert.equal(node("layer-geography-learning").checked,false,"orange cells hidden by default");
    assert.equal(node("layer-geography-learned").checked,false);
    const geographyPoints=instance.layers["sdrcc-geography-points"];
    assert.equal(geographyPoints.paint["circle-stroke-color"],"#c026d3");
    assert.equal(geographyPoints.paint["circle-opacity"],0);
    assert.equal(instance.layers["sdrcc-geography-halo"].paint["circle-stroke-color"],"#ffffff");
    assert.equal(Object.keys(instance.layers).at(-1),"sdrcc-geography-points","Mapped points must be drawn above the ships");
    node("layer-geography").checked=true;
    node("layer-geography").listeners.change();
    node("layer-geography-learned").checked=true;
    node("layer-geography-learned").listeners.change();
    assert.deepEqual(JSON.parse(JSON.stringify(instance.layers["sdrcc-geography-fill"].filter)),
        ["all",["==",["geometry-type"],"Polygon"],["in",["get","status"],["literal",["learned"]]]]);
    node("layer-geography-learning").checked=true;
    node("layer-geography-learning").listeners.change();
    assert.deepEqual(JSON.parse(JSON.stringify(instance.layers["sdrcc-geography-outline"].filter)),
        ["all",["==",["geometry-type"],"Polygon"],["in",["get","status"],["literal",["learning","learned"]]]]);
    node("layer-geography").checked=false;
    node("layer-geography").listeners.change();
    for(const id of ["sdrcc-geography-points","sdrcc-geography-halo"])
        assert(instance.layoutChanges.some(row=>row.id===id&&row.value==="none"));
    assert.deepEqual(JSON.parse(stored.get("sdrcc.mapLab.geographyLayers")),
        {mapped:false,learning:true,learned:true});
    node("layer-geography-learning").checked=false;
    node("layer-geography-learning").listeners.change();
    node("layer-geography-learned").checked=false;
    node("layer-geography-learned").listeners.change();

    assert.equal(Object.keys(instance.images).length, 106); // 56 AIS + 4 offshore + 14 labels + 28 ADS-B altitude + 2 AIS heli
    assert(!instance.images["sdrcc-tug"], "tugs must reuse class icons at distant zoom");
    for(const id of ["sdrcc-offshore-wtg","sdrcc-offshore-wtg-unverified",
                     "sdrcc-offshore-platform","sdrcc-offshore-platform-unverified"]){
        assert(instance.images[id], "missing offshore symbol "+id);
    }
    for (const name of [
        "sdrcc-ship-6-moving", "sdrcc-ship-2-moving-unverified",
        "sdrcc-ship-1-still", "sdrcc-plane-alt-upper",
        "sdrcc-helicopter-alt-low", "sdrcc-plane-alt-unknown-no-course",
        "sdrcc-ais-helicopter","sdrcc-ais-helicopter-unverified",
    ]) assert(instance.images[name], "missing " + name);
    for(const code of Array.from({length:14}, (_,i)=>i)){
        for(const movement of ["moving","still"]){
            assert(instance.images[`sdrcc-ship-${code}-${movement}`]);
            assert(instance.images[`sdrcc-ship-${code}-${movement}-unverified`]);
        }
    }

    for (let cls = 0; cls < 14; cls++)
        assert(instance.images["sdrcc-name-" + cls], "missing readable class nameplate");

    for (const kind of ["ais", "adsb"]) {
        const layer = instance.layers["sdrcc-" + kind + "-icons"];
        assert.equal(layer.type, "symbol", "traffic icons must be MapLibre symbols");
        assert.equal(layer.layout["icon-allow-overlap"], true);
        assert.equal(layer.layout["icon-ignore-placement"], true);
        assert.equal(layer.layout["icon-rotation-alignment"], "map");
        assert.equal(layer.layout["icon-pitch-alignment"], "viewport");
        assert.deepEqual(JSON.parse(JSON.stringify(layer.layout["icon-rotate"])),
            kind === "ais"
                ? ["case", ["==", ["get", "render_profile"], "ais_helicopter"],
                    ["coalesce", ["get", "course"], 0],
                    ["get", "is_offshore_structure"], 0,
                    ["get", "is_moving"], ["coalesce", ["get", "course"], 0], 0]
                : ["case", ["get", "is_helicopter"],
                    ["coalesce", ["get", "course"], 0],
                    ["coalesce", ["get", "course"], 0]]);
        assert(instance.callbacks["click:sdrcc-" + kind + "-icons"]);
    }
    const boats = instance.sources["sdrcc-ais"].data.features;
    const planes = instance.sources["sdrcc-adsb"].data.features;
    assert.equal(boats.length, 22);
    const pilotHelo=boats[14];
    assert.equal(pilotHelo.properties.render_profile,"ais_helicopter");
    assert.equal(pilotHelo.properties.icon_name,"sdrcc-ais-helicopter");
    assert.equal(pilotHelo.properties.course,318);
    assert.equal(pilotHelo.properties.is_moving,true,
        "AIS helicopter needs course rotation even if ship speed is zero");
    assert.equal(pilotHelo.properties.hull_available,false);
    assert.equal(pilotHelo.properties.icon_scale,0.82,
        "AIS helicopter must be compact like other map symbols");
    for (const target of boats.slice(12,14)) {
        assert.equal(target.properties.render_profile,"pleasure");
        assert.equal(target.properties.hull_available,true);
    }
    assert.equal(boats[12].properties.icon_name,"sdrcc-ship-3-moving");
    assert.equal(boats[13].properties.icon_name,"sdrcc-ship-3-still",
        "Class B keeps original AIS icon at low zoom");
    assert.equal(boats[12].properties.hull_geometry_source,
        "Illustrative Class B pleasure hull; antenna offsets unavailable");
    assert.equal(boats[13].properties.hull_geometry_source,"AIS dimensions");
    assert.equal(boats[10].properties.icon_name,"sdrcc-offshore-platform");
    assert.equal(boats[10].properties.hull_available,false);
    assert.equal(boats[11].properties.render_profile,"port_authority");
    assert.equal(boats[11].properties.icon_name,"sdrcc-ship-5-moving");
    assert.equal(boats[11].properties.hull_available,true);
    assert.equal(boats[11].properties.hull_geometry_source,
                 "Published dimensions; approximate AIS position offset");
    assert.equal(boats[11].properties.hull_bearing_approximate,true);
    assert.equal(boats[9].properties.render_profile,"krve");
    assert.equal(boats[9].properties.icon_name,"sdrcc-ship-7-moving",
        "KRVE must retain the normal HSC symbol while zoomed out");
    assert.equal(boats[9].properties.hull_available,true);
    assert.equal(boats[9].properties.length_m,10);
    assert.equal(boats[9].properties.icon_scale,.75);
    assert.equal(boats[8].properties.render_profile,"watertaxi");
    assert.equal(boats[8].properties.icon_name,"sdrcc-ship-7-moving",
        "MSTX must use normal AIS high-speed icon at low zoom");
    assert.equal(boats[8].properties.hull_available,true);
    assert.equal(boats[8].properties.length_m,11);
    assert.equal(boats[8].properties.icon_scale,0.75);
    assert.equal(boats[7].properties.icon_name,"sdrcc-ship-5-still",
        "police must use its original AIS class icon when zoomed out");
    assert.equal(boats[7].properties.render_profile,"police");
    assert.equal(boats[7].properties.hull_available,true);
    assert.equal(boats[6].properties.icon_name,"sdrcc-ship-5-still");
    assert.equal(boats[6].properties.hull_available,true);
    assert.equal(boats[3].properties.icon_name,"sdrcc-offshore-wtg");
    assert.equal(boats[3].properties.icon_scale,0.78,
        "WTG should be reduced to a similar size as offshore platform icons");
    assert.equal(boats[4].properties.icon_scale,0.9,
        "offshore platforms should have 20% larger icons");
    assert.equal(boats[4].properties.icon_name,"sdrcc-offshore-platform");
    assert.equal(boats[3].properties.hull_available,false);
    assert.equal(boats[4].properties.hull_available,false);
    assert.equal(boats[5].properties.render_profile,"cargo");
    assert.equal(planes.length, 3);
    assert.equal(boats[0].properties.course, 132);
    assert.equal(boats[0].properties.course_known, true);
    assert.equal(boats[0].properties.icon_name, "sdrcc-ship-6-moving");
    assert.equal(boats[0].properties.is_moving, true);
    assert.equal(boats[1].properties.validation_state, "unverified");
    assert.equal(boats[1].properties.icon_name, "sdrcc-ship-2-moving-unverified");
    assert.equal(boats[2].properties.course, null);
    assert.equal(boats[2].properties.course_known, false);
    assert.equal(boats[2].properties.icon_name, "sdrcc-ship-1-still");
    assert.equal(boats[2].properties.is_moving, false);
    assert.equal(planes[0].properties.course, 212);
    assert.equal(planes.length,3);
    assert.equal(planes[0].properties.icon_name,"sdrcc-plane-alt-upper");
    assert.equal(planes[1].properties.icon_name,"sdrcc-helicopter-alt-low");
    assert.equal(planes[1].properties.altitude_color,"#3bd66f");
    assert.equal(planes[2].properties.icon_name,"sdrcc-plane-alt-unknown-no-course");

    // The 3D geometry is intentionally larger than the old miniature:
    // it must be recognizable without inventing a real ADS-B wingspan.
    const aircraftParts = instance.sources["sdrcc-adsb-air-3d"].data.features;
    const pilotParts = instance.sources["sdrcc-ais-air-3d"].data.features;
    const planeParts = aircraftParts.filter(f=>f.properties.id===planes[0].properties.id);
    const helicopterParts = aircraftParts.filter(f=>f.properties.id===planes[1].properties.id);
    assert.equal(planeParts.length,5,"one ADS-B plane must have five 3D pieces");
    assert.equal(helicopterParts.length,4,"one ADS-B helicopter must have four 3D pieces");
    assert.equal(pilotParts.length,4,"only the AIS helicopter should get a 3D model");
    function aircraftMaxSpan(features) {
        const points=features.flatMap(f=>f.geometry.coordinates[0]);
        const lat=features[0].properties.lat;
        const metres=points.map(([lon,y])=>[
            lon*111320*Math.cos(lat*Math.PI/180), y*111320
        ]);
        let largest=0;
        for(let i=0;i<metres.length;i++)
            for(let j=0;j<i;j++)
                largest=Math.max(largest,Math.hypot(
                    metres[i][0]-metres[j][0],metres[i][1]-metres[j][1]));
        return largest;
    }
    assert(aircraftMaxSpan(planeParts)>70,"3D plane should be larger and recognizable");
    assert(aircraftMaxSpan(helicopterParts)>30,"3D helicopter rotor should be visible");
    assert(pilotParts.every(f=>f.properties.base_height_m>=52));
    assert(planeParts.every(f=>f.properties.base_height_m>=62));
    assert.equal(instance.layers["sdrcc-adsb-air-3d-models"].minzoom,15);
    assert.equal(instance.layers["sdrcc-ais-air-3d-models"].minzoom,15);
    assert.equal(planes[2].properties.altitude_color,"#aebdcc");
    assert(instance.layers["sdrcc-adsb-labels"].layout["icon-image"][0]==="get");

    const polygons = instance.sources["sdrcc-ais-hulls"].data.features;
    assert.equal(polygons.length, 16,
        "existing ten hulls and six distinct ERI phase-two hulls");
    const decks=instance.sources["sdrcc-ais-decks"].data.features;
    // Passenger geometry is generated at high zoom only when AIS hull exists.
    assert(source.includes('"passenger-lower-deck"'));
    assert(source.includes('"passenger-upper-windows"'));
    assert(source.includes('"passenger-bridge"'));
    assert.equal(decks.length,72,
        "existing 51 deck parts plus 21 special ERI barge, convoy and workboat parts");
    for(const part of ["bridge","cargo-hatch","tanker-pipe","tanker-cap","tug-wheelhouse","tug-winch",
                       "police-cabin","police-stripe","police-lightbar",
                       "watertaxi-cabin","watertaxi-roof","watertaxi-stripe","watertaxi-window",
                       "krve-workdeck","krve-cabin","krve-roof","krve-fender",
                       "krve-windows","krve-mooring-gear","rpa-cabin","rpa-roof",
                       "rpa-yellow-stripe","rpa-windows","rpa-fire-monitor",
                       "pleasure-deck","pleasure-cabin","pleasure-windshield","pleasure-cockpit",
                        "service-workdeck","service-cabin","service-roof","service-windows",
                        "barge-rim","barge-hatch","barge-pipe","convoy-pusher-house",
                        "convoy-coupling","convoy-cargo-bay","convoy-tank-bay",
                        "pushboat-wheelhouse","pushboat-push-knees","workboat-deck",
                        "workboat-cabin","workboat-equipment"])
        assert(decks.some(f=>f.properties.part===part), "missing deck part "+part);
    assert(decks.every(f=>["123456789","244660333","244555000",
        "244600015","244020742","244456065","244050469",
        "244901101","244901102","244777777",
         "244888001","244888002","244888003","244888004",
         "244888005","244888006"].includes(f.properties.id)));
    assert.equal(decks.filter(f=>f.properties.id==="244901101").length,4);
    assert.equal(decks.filter(f=>f.properties.id==="244901102").length,4);
    const serviceParts=decks.filter(f=>f.properties.id==="244777777");
    assert.equal(serviceParts.length,5,"ERI service craft needs deck, cabin, roof and windows");
    for(const [id,expected] of [
        ["244888001",4],["244888002",3],["244888003",5],
        ["244888004",4],["244888005",2],["244888006",3]]) {
        assert.equal(decks.filter(f=>f.properties.id===id).length,expected,
            "wrong number of illustrative 3D parts for "+id);
        const hull=polygons.find(f=>f.properties.id===id);
        assert(hull,"missing ERI hull "+id);
        if (["244888001","244888002","244888003","244888004","244888005"].includes(id))
            assert.equal(hull.geometry.coordinates[0].length,9,"ERI barge/push hull needs flat ends");
    }
    assert.equal(boats[18].properties.inland_convoy_barges,3);
    assert.equal(boats[19].properties.inland_convoy_barges,2);
    const lowBarge=polygons.find(f=>f.properties.id==="244888001").properties;
    assert(lowBarge.display_height_m < 2.6,"unpowered cargo barge must stay low");
    assert(source.includes('"convoy-cargo-bay"'));
    assert(source.includes('"workboat-equipment"'));
    assert(boats[15].properties.render_profile==="service");
    assert(boats[15].properties.hull_available);
    assert.equal(boats[15].properties.inland_type_code,8450);
    assert(instance.layers["sdrcc-ais-hull-3d"].paint["fill-extrusion-color"]
        .includes("#345368"),"Neutral service hull needs its own colour");
    assert(instance.layers["sdrcc-ais-hull-3d"].paint["fill-extrusion-color"]
        .includes("#29475b"),"Class B boat hull is dark blue");
    assert(instance.layers["sdrcc-ais-hull-decks"].paint["fill-extrusion-color"]
        .includes("#f7f8f3"),"Class B boat cabin is white");
    const rpaDetails=decks.filter(f=>f.properties.id==="244050469");
    assert.equal(rpaDetails.length,7);
    assert(instance.layers["sdrcc-ais-hull-3d"].paint["fill-extrusion-color"]
        .includes("#1d4c79"),"RPA hull must be navy blue");
    assert(instance.layers["sdrcc-ais-hull-decks"].paint["fill-extrusion-color"]
        .includes("#f7d438"),"RPA needs bright yellow flank stripes");
    const krveParts=decks.filter(f=>f.properties.id==="244456065");
    assert.equal(krveParts.length,8,"KRVE has a cabin, roof, yellow fenders, windows and working deck");
    const krveRoof=krveParts.find(f=>f.properties.part==="krve-roof");
    assert(krveRoof.properties.base_height_m>2.5);
    assert(instance.layers["sdrcc-ais-hull-3d"].paint["fill-extrusion-color"]
        .includes("#20272e"),"KRVE hull is dark");
    assert(instance.layers["sdrcc-ais-hull-decks"].paint["fill-extrusion-color"]
        .includes("#f8bf1e"),"KRVE fenders are yellow");
    const taxideck=decks.filter(f=>f.properties.id==="244020742");
    assert.equal(taxideck.length,6);
    assert(Math.abs(taxideck.find(f=>f.properties.part==="watertaxi-roof")
        .properties.base_height_m - 2.9)<0.001);
    assert(instance.layers["sdrcc-ais-hull-3d"].paint["fill-extrusion-color"]
        .includes("#11161c"),"water taxi hull must be black");
    assert(instance.layers["sdrcc-ais-hull-decks"].paint["fill-extrusion-color"]
        .includes("#ffd31a"),"water taxi roof must be yellow");
    assert(decks.every(f=>f.geometry.coordinates[0].every(p=>p.every(Number.isFinite))));
    // Harbour-scale 3D ships must show their structures one zoom level earlier:
    // decks/wheelhouses appear together with the hull at zoom 14, not 15.
    assert.equal(instance.layers["sdrcc-ais-hull-decks"].minzoom,14);
    assert.equal(instance.layers["sdrcc-ais-hull-decks"].minzoom,
        instance.layers["sdrcc-ais-hull-3d"].minzoom,
        "3D vessel structures must not appear later than their hulls");
    assert.equal(instance.layers["sdrcc-ais-hull-decks"].layout.visibility,"none",
        "3D deck geometry must remain off by default in 2D mode");
    assert.equal(instance.layers["sdrcc-ais-hull-decks"].type,"fill-extrusion");
    assert(instance.layers["sdrcc-ais-hull-3d"].paint["fill-extrusion-color"]
        .includes !== undefined, "police hull paint layer must remain distinct");
    assert(JSON.stringify(instance.layers["sdrcc-ais-hull-3d"].paint["fill-extrusion-color"])
        .includes("police"), "police hull must receive a distinctive navy colour");
    assert(instance.callbacks["click:sdrcc-ais-hull-decks"]);
    assert.equal(instance.layers["sdrcc-ais-hull-fill"].type, "fill");
    assert.equal(instance.layers["sdrcc-ais-hull-border"].type, "line");
    const extrusion = instance.layers["sdrcc-ais-hull-3d"];
    assert.equal(extrusion.type, "fill-extrusion");
    assert.equal(extrusion.layout.visibility, "none");
    assert.deepEqual(JSON.parse(JSON.stringify(extrusion.paint["fill-extrusion-height"])),
        ["get", "display_height_m"]);
    assert(instance.callbacks["click:sdrcc-ais-hull-3d"]);
    assert.equal(polygons[0].properties.display_height_m, 7.22);
    assert.equal(instance.layers["sdrcc-ais-hull-fill"].minzoom, 14);
    const ring = polygons[0].geometry.coordinates[0];
    assert.equal(ring.length, 8, "stern, shoulders, bow and closed polygon");
    assert.deepEqual(ring[0], ring[ring.length - 1], "hull polygon must close");
    assert(ring.every(pair => pair.every(Number.isFinite)), "hull geometry must be finite");
    // Antenna offset is real-world metres: a 140 m ship must not remain a fixed-sized icon.
    const x = (point) => (point[0] - 4.3) * 111320 * Math.cos(51.9 * Math.PI / 180);
    const y = (point) => (point[1] - 51.9) * 111320;
    const forward = p => x(p) * Math.sin(134*Math.PI/180) + y(p)*Math.cos(134*Math.PI/180);
    const projected = ring.map(forward);
    const length = Math.max(...projected) - Math.min(...projected);
    assert(length > 138 && length < 142, "hull should span the actual 140 metres");
    assert.equal(boats[0].properties.hull_available, true);
    assert.equal(boats[1].properties.hull_available, false);
    assert.equal(boats[0].properties.length_m, 140);
    // Exact, non-overlapping zoom ranges: no cartoon icon drawn on top of a hull.
    assert.equal(instance.layers["sdrcc-ais-icons"].maxzoom, 14);
    assert.equal(instance.layers["sdrcc-ais-fallback-icons"].minzoom, 14);
    assert.deepEqual(JSON.parse(JSON.stringify(instance.layers["sdrcc-ais-fallback-icons"].filter)),
        ["any",["!=", ["get", "hull_available"], true],["==",["get","render_profile"],"amphibious"]]);
    assert.equal(instance.layers["sdrcc-ais-labels"].minzoom, 12.5);
    const labels = instance.layers["sdrcc-ais-labels"];
    assert.equal(labels.layout["icon-text-fit"], "both");
    assert.deepEqual(JSON.parse(JSON.stringify(labels.layout["icon-text-fit-padding"])), [2,4,2,4]);
    assert.deepEqual(JSON.parse(JSON.stringify(labels.layout["text-variable-anchor"])),
        ["top","bottom","right","left"], "AIS names must move away from ship markers");
    const sizes = JSON.parse(JSON.stringify(labels.layout["text-size"]));
    assert.equal(sizes[0], "interpolate");
    assert.equal(sizes[sizes.length-1], 9.5, "labels must stay compact even at maximum zoom");
    assert.equal(labels.layout["text-radial-offset"][0], "interpolate",
        "AIS text must be offset away from vessel icons and hulls");
    assert.equal(labels.layout["text-radial-offset"].at(-1), 5);
    assert.deepEqual(JSON.parse(JSON.stringify(labels.layout["text-field"])),
        ["get", "label_name"]);
    assert.equal(labels.paint["text-color"][0], "match");
    assert(instance.callbacks["click:sdrcc-ais-labels"]);
    assert(instance.callbacks["click:sdrcc-adsb-labels"]);
    const colors = JSON.parse(JSON.stringify(instance.layers["sdrcc-ais-labels"].paint["text-color"]));
    assert.equal(colors[0], "match");
    assert(colors.includes("#17232b"), "light nameplates use dark text for contrast");
    assert.equal(boats[0].properties.label_name, "Known ship");
    assert(instance.callbacks["click:sdrcc-ais-hull-fill"], "hull must be selectable");

    // A single native mouse click on a 3D ship also hits its extruded deck
    // and possibly its symbol label. MapLibre dispatches to each registered
    // layer callback: there must be exactly one popup, not two or three.
    const sameClick = {button: 0, type: "click"};
    instance.callbacks["click:sdrcc-ais-hull-3d"]({
        features: [polygons[0]], originalEvent: sameClick,
    });
    const firstShipPopup = lastPopup;
    assert.equal(openPopups.size, 1, "first hull click opens one popup");
    instance.callbacks["click:sdrcc-ais-hull-decks"]({
        features: [decks[0]], originalEvent: sameClick,
    });
    instance.callbacks["click:sdrcc-ais-labels"]({
        features: [boats[0]], originalEvent: sameClick,
    });
    assert.strictEqual(lastPopup, firstShipPopup,
        "overlapping 3D hull, deck and label must not create another popup");
    assert.equal(openPopups.size, 1, "same click must show only one popup");

    // A separate click replaces the old card. It must not be discarded
    // merely because it hits the same vessel/layer.
    instance.callbacks["click:sdrcc-ais-hull-3d"]({
        features: [polygons[0]], originalEvent: {button: 0, type: "click"},
    });
    assert.notStrictEqual(lastPopup, firstShipPopup,
        "a new native click must still open a new popup");
    assert.equal(openPopups.size, 1, "next click replaces previous popup");
    assert(firstShipPopup.wasRemoved, "previous popup must be removed");
    // Synthetic/test clicks without originalEvent must also be safe.
    instance.callbacks["click:sdrcc-ais-hull-3d"]({features: [polygons[0]]});
    assert.equal(openPopups.size, 1,
        "legacy popup event without originalEvent still keeps one card");

    // The curated camera link is available on direct AIS selection, not just ATIS.
    const webcamUrl = "https://webcam-binnenvaart.nl/pages/cam-karel-doorman.php";
    const webcamLink = () => lastPopup.element.children
        .flatMap(row => row.children || []).find(child => child.className === "popup-webcam-link");
    for (const [layer, features] of [
        ["sdrcc-ais-icons", boats], ["sdrcc-ais-labels", boats],
        ["sdrcc-ais-hull-fill", polygons], ["sdrcc-ais-hull-3d", polygons],
        ["sdrcc-ais-hull-decks", decks],
    ]) {
        const feature = features.find(f => f.properties.id === "244660333");
        assert(feature, "camera ship missing from " + layer);
        instance.callbacks["click:" + layer]({features:[feature]});
        const link = webcamLink();
        assert.equal(link?.href, webcamUrl, "camera link missing from " + layer);
        assert.equal(link.target, "_blank");
        assert.equal(link.rel, "noopener noreferrer");
    }
    const cameraBoat = boats.find(f => f.properties.id === "244660333");
    instance.callbacks["click:sdrcc-ais-icons"]({features:[boats[0]]});
    assert(!webcamLink(), "non-catalog ship must not have a webcam link");
    instance.callbacks["click:sdrcc-ais-icons"]({features:[{
        ...cameraBoat, properties:{...cameraBoat.properties, webcam_url:"javascript:alert(1)"}
    }]});
    assert(!webcamLink(), "untrusted webcam URL must not be rendered");

    assert.equal(node("count-ais").textContent, 22);
    assert.equal(node("count-adsb").textContent, 3);
    assert.equal(node("legend-mini-status").textContent, "AIS 22 · ADS-B 3",
        "compact legend must still show live receiver target counts");
    assert.equal(instance.sources["sdrcc-home"].data.features.length, 1);
    const home = instance.sources["sdrcc-home"].data.features[0];
    assert.deepEqual(JSON.parse(JSON.stringify(home.geometry.coordinates)), [4.28,51.93]);
    assert.equal(home.properties.name, "EyeVisions Home");
    assert.equal(node("station-status").textContent, "Home Position");
    assert.equal(node("vts-status").textContent, "1 RWS sectors");
    // Live Emergency Monitor and ATIS rings overlay the original vessel.
    // The Map Lab polls its observer endpoint after traffic refresh.
    for (let i = 0; i < 8; i++) await Promise.resolve();
    assert(instance.layers["sdrcc-emergency-ring"]);
    assert(instance.layers["sdrcc-atis-ring"]);
    assert.equal(instance.layers["sdrcc-offshore-3d-structures"].type,
        "fill-extrusion", "offshore models use native MapLibre extrusions");
    assert.equal(instance.layers["sdrcc-adsb-air-3d-models"].type, "fill-extrusion");
    assert.equal(instance.layers["sdrcc-ais-air-3d-models"].layout.visibility, "none");
    const air3d = instance.sources["sdrcc-adsb-air-3d"].data.features;
    assert(air3d.some(x=>x.properties.part==="plane-wing"));
    assert(air3d.some(x=>x.properties.part==="heli-rotor"));
    const aisAir3d = instance.sources["sdrcc-ais-air-3d"].data.features;
    assert(aisAir3d.some(x=>x.properties.part==="heli-body"));
    assert(instance.callbacks["click:sdrcc-adsb-air-3d-models"]);
    const offshore = instance.sources["sdrcc-offshore-3d"].data.features;
    assert(offshore.some(x=>x.properties.part==="wind-tower"));
    assert(offshore.some(x=>x.properties.part==="wind-nacelle"));
    assert(offshore.some(x=>x.properties.part==="wind-rotor"));
    assert(offshore.some(x=>x.properties.part==="platform-leg"));
    assert(offshore.some(x=>x.properties.part==="platform-deck"));
    assert(offshore.some(x=>x.properties.part==="platform-building"));

    assert.deepEqual(JSON.parse(JSON.stringify(
        instance.layers["sdrcc-emergency-ring"].paint["circle-stroke-color"])),
        ["get","color"]);
    assert.deepEqual(JSON.parse(JSON.stringify(
        instance.layers["sdrcc-emergency-ring"].paint["circle-color"])), ["get","color"]);
    const emergencyFeatures = instance.sources["sdrcc-emergency"].data.features;
    assert.equal(emergencyFeatures.length, 2);
    assert.equal(emergencyFeatures.find(f=>f.properties.mmsi==="123456789").properties.color,
        "#ff8800", "custom KNRM ring colour must survive normalization");
    assert.equal(emergencyFeatures.find(f=>f.properties.mmsi==="987654321").properties.color,
        "#2499ff", "invalid police colour must use the safe default");
    assert.equal(instance.sources["sdrcc-atis"].data.features.length, 1);
    assert.equal(node("emergency-status").textContent, "2 highlighted");
    assert.equal(node("atis-status").textContent, "ATIS matched");
    // Auto-focus uses latitude/longitude from the highlight API, never lon/lat.
    assert.equal(node("atis-auto-focus").checked, false);
    node("atis-auto-focus").checked = true;
    node("atis-auto-focus").listeners.change();
    assert.deepEqual(JSON.parse(JSON.stringify(instance.camera.center)), [4.3, 51.9],
        "ATIS follow must center on a valid vessel coordinate");
    assert.equal(instance.camera.zoom, 15, "default ATIS focus zoom");
    node("atis-focus-zoom").value = "17";
    node("atis-focus-zoom").listeners.change();
    assert.equal(stored.get("sdrcc.mapLab.atisFocusZoom"), "17");
    assert.deepEqual(JSON.parse(JSON.stringify(
        instance.sources["sdrcc-atis"].data.features[0].geometry.coordinates)),
        [4.3,51.9]);
    assert(instance.paintChanges.some(p =>
        p.id === "sdrcc-atis-ring" && p.key === "circle-radius"),
        "rings should pulse without modifying camera");

    // After the backend's strict 30s TTL ends, the last VALIDATED ring
    // remains visible and pulsing, but no longer claims to be a live match.
    // Re-polling the same event must NOT extend its live status.
    const initialMatch = highlights.atis_match;
    highlights.atis_match = null;
    clockNow += 31000;
    node("refresh-now").listeners.click();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(instance.sources["sdrcc-atis"].data.features.length, 1,
        "last validated green ring should persist without new ATIS");
    assert.equal(node("atis-status").textContent, "Last ATIS match");
    assert.equal(instance.sources["sdrcc-atis"].data.features[0].properties.mmsi,
        "123456789");

    highlights.atis_match = {...initialMatch, mmsi:"244555000",
        latitude:51.94, longitude:4.42, remaining_seconds:25,
        event_id:"9244050123|2026-10-25T18:01:00+01:00"};
    node("refresh-now").listeners.click();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(instance.sources["sdrcc-atis"].data.features.length,1,
        "new match replaces rather than adds to the green ring");
    assert.equal(instance.sources["sdrcc-atis"].data.features[0].properties.mmsi,
        "244555000");
    assert.equal(node("atis-status").textContent, "ATIS matched");
    assert.deepEqual(JSON.parse(JSON.stringify(
        instance.sources["sdrcc-atis"].data.features[0].geometry.coordinates)),
        [4.42,51.94]);

    clockNow += 31000;
    node("refresh-now").listeners.click();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(node("atis-status").textContent, "Last ATIS match",
        "repeated API event must not renew the 30s live designation");
    assert.equal(instance.sources["sdrcc-atis"].data.features.length, 1);

    assert.equal(instance.sources["sdrcc-vts"].data.features.length, 1);
    assert.equal(instance.sources["sdrcc-vts"].data.features[0].properties.color, "#e5007e");
    assert.equal(instance.layers["sdrcc-vts-fill"].type, "fill");
    assert.equal(instance.layers["sdrcc-vts-line"].type, "line");
    assert(!instance.layers["sdrcc-vts-labels"],
        "sector labels must never cover vessels in the shipping lanes");
    assert(instance.layers["sdrcc-home-name"]);
    assert(instance.callbacks["click:sdrcc-home-dot"]);
    assert(!instance.callbacks["click:sdrcc-vts-fill"],
        "clicking water must not pop up VTS info or steal ship clicks");

    assert.equal(instance.layers["sdrcc-ais-track"].type,"line");
    assert.equal(instance.layers["sdrcc-ais-track"].layout.visibility,"none");
    node("layer-tracks").checked = true;
    node("layer-tracks").listeners.change();
    assert.equal(stored.get("sdrcc.mapLab.tracksEnabled"),"1",
        "enabling AIS track overlay must be saved");
    assert(instance.layoutChanges.some(x=>x.id==="sdrcc-ais-track"&&x.value==="visible"));
    for(let i=0;i<8;i++) await Promise.resolve();
    assert.equal(instance.sources["sdrcc-ais-track"].data.features.length,2);
    assert(node("track-status").textContent.includes("2 vessel tracks"));
    assert.equal(lastTrackUrl, "/api/map-lab/ais-tracks?minutes=7");
    assert.equal(instance.layers["sdrcc-ais-track"].paint["line-color"][0],"match");
    node("track-duration").value = "1";
    node("track-duration").listeners.input();
    assert.equal(node("track-duration-value").textContent, "1 min");
    node("track-duration").listeners.change();
    for (let i=0;i<8;i++) await Promise.resolve();
    assert.equal(stored.get("sdrcc.mapLab.trackMinutes"), "1");
    assert.equal(lastTrackUrl, "/api/map-lab/ais-tracks?minutes=1");
    node("track-duration").value = "60";
    node("track-duration").listeners.change();
    for (let i=0;i<8;i++) await Promise.resolve();
    assert.equal(lastTrackUrl, "/api/map-lab/ais-tracks?minutes=60");
    const priority = () => JSON.parse(JSON.stringify(instance.layers["sdrcc-ais-priority-labels"].filter[2][1]));
    const labelVisibility = id => instance.layoutChanges.filter(row=>row.id===id&&row.key==="visibility").at(-1)?.value;
    const changeCheck = (id, value) => {node(id).checked=value;node(id).listeners.change();};
    const changeMode = mode => {node("vessel-label-mode").value=mode;node("vessel-label-mode").listeners.change();};
    assert.equal(node("vessel-label-mode").value,"all");
    assert.equal(node("label-atis").checked,false);
    assert.equal(node("label-own-fleet").checked,false);
    assert.equal(node("label-emergency").checked,false);
    changeMode("off");
    assert.deepEqual(priority(),[]);
    changeCheck("label-atis",true);
    assert.deepEqual(priority(),["244555000"],"retained ATIS ring still gets a name");
    changeCheck("label-own-fleet",true);
    assert.deepEqual(priority(),["111222333","244555000"]);
    changeCheck("label-emergency",true);
    assert.deepEqual(priority(),["111222333","123456789","244555000","987654321"]);
    assert.equal(labelVisibility("sdrcc-ais-priority-labels"),"visible");
    assert.equal(labelVisibility("sdrcc-ais-labels"),"none");
    assert.equal(instance.layers["sdrcc-ais-priority-labels"].minzoom,0);
    assert.deepEqual(JSON.parse(stored.get("sdrcc.mapLab.vesselLabels")),
        {mode:"off",atis:true,fleet:true,emergency:true});
    changeCheck("layer-emergency",false);
    assert.deepEqual(priority(),["111222333","244555000"]);
    changeCheck("layer-emergency",true);
    changeCheck("layer-atis",false);
    assert.deepEqual(priority(),["111222333","123456789","987654321"]);
    changeCheck("layer-atis",true);
    changeCheck("layer-ais",false);
    assert.deepEqual(priority(),[]);
    assert.equal(labelVisibility("sdrcc-ais-priority-labels"),"none");
    changeCheck("layer-ais",true);
    changeMode("selected");
    instance.callbacks["click:sdrcc-ais-icons"]({features:[boats.find(row=>row.properties.id==="244660333")]});
    assert.deepEqual(priority(),["111222333","123456789","244555000","244660333","987654321"]);
    changeMode("all");
    assert.equal(labelVisibility("sdrcc-ais-labels"),"visible");
    assert.deepEqual(JSON.parse(JSON.stringify(instance.layers["sdrcc-ais-labels"].filter)),
        ["!",["in",["get","id"],["literal",priority()]]],"no duplicate labels");
    changeMode("off");
    // Run the existing expiry timer without a network response.
    const beforeExpiry = clockNow;
    clockNow+=301000;
    highlightTick();
    assert.deepEqual(priority(),["244555000"],"fleet and emergency labels expire; last ATIS remains");
    clockNow=beforeExpiry;
    highlightTick();
    changeCheck("label-atis",false);
    changeCheck("label-own-fleet",false);
    changeCheck("label-emergency",false);
    node("show-names").checked = false;
    node("show-names").listeners.change();
    assert(instance.layoutChanges.some(change =>
        change.id === "sdrcc-ais-labels" && change.value === "none"));
    assert(instance.layoutChanges.some(change =>
        change.id === "sdrcc-ais-icons" && change.value === "visible"),
        "hiding labels must not hide distant ship arrows");
    assert(instance.layoutChanges.some(change =>
        change.id === "sdrcc-ais-fallback-icons" && change.value === "visible"),
        "hiding labels must not hide fallback ship arrows");

    // Clicking a plane requests the optional photo only at selection time.
    instance.callbacks["click:sdrcc-adsb-icons"]({features:[planes[0]]});
    assert(lastPopup && lastPopup.element, "aircraft popup must open");
    // Flush the small async chain: fetch -> JSON -> render image / attribution.
    for (let i = 0; i < 8; i++) await Promise.resolve();
    const card = lastPopup.element;
    const detailLines = card.children.map(item => item.children?.map(child => child.textContent).join("") || "");
    assert(detailLines.some(x => x.includes("Registration: PH-BGX")));
    assert(detailLines.some(x => x.includes("Type: B738")));
    const photo = card.children.find(child => child.className === "popup-photo");
    assert.equal(card.children[1],photo,
        "the aircraft photo must be visible directly below the title");
    assert(photo && photo.children.some(child =>
        child.tag === "img" && child.src.startsWith("https://t.plnspttrs.net/")),
        "credited aircraft image must be rendered on click");
    assert(photo.children.some(child => child.textContent.includes("Example Photographer")));
    // Server may have no outgoing internet even when browser tar1090 has
    // photos. Direct browser lookup must then preserve image + attribution.
    instance.callbacks["click:sdrcc-adsb-icons"]({features:[planes[1]]});
    for (let i=0;i<12;i++) await Promise.resolve();
    assert(directPhotoUrl.includes("/pub/photos/hex/4ca124"));
    assert(directPhotoUrl.includes("reg=PH-POL"));
    assert(directPhotoUrl.includes("icaoType=H145"));
    const heliCard=lastPopup.element;
    const heliPhoto=heliCard.children.find(child => child.className==="popup-photo");
    assert(heliPhoto.children.some(child =>
        child.tag==="img" && child.src==="https://t.plnspttrs.net/heli.jpg"));
    assert(heliPhoto.children.some(child =>
        child.textContent.includes("Helicopter Photographer")));
    // If both server and browser API fail, never claim the aircraft has
    // no photographs: provide a direct accredited aircraft photo page.
    instance.callbacks["click:sdrcc-adsb-icons"]({features:[planes[2]]});
    for (let i=0;i<12;i++) await Promise.resolve();
    const noPhotoCard=lastPopup.element;
    const noPhoto=noPhotoCard.children.find(child=>child.className==="popup-photo");
    assert(noPhoto.children.some(child=>child.tag==="a"
        && child.href==="https://www.planespotters.net/hex/4ca125"));
    // AIS helicopters are air targets, but do not have ADS-B ICAO photo IDs.
    instance.callbacks["click:sdrcc-ais-icons"]({features:[pilotHelo]});
    const aisHeloCard=lastPopup.element;
    assert(aisHeloCard.children[0].textContent.includes("🚁"));
    assert(aisHeloCard.children.some(child=>child.children?.some(value=>
        value.textContent.includes("Helicopter (not a marine vessel)"))));
    assert(!aisHeloCard.children.some(child=>child.className==="popup-photo"));
    instance.callbacks["click:sdrcc-ais-hull-3d"]({features:[polygons[0]]});
    assert(lastPopup.element.children.some(child =>
        child.children?.some(value => value.textContent.includes("Length"))));
    assert(lastPopup.element.children.some(child =>
        child.children?.some(value => value.textContent.includes("Emergency vessel"))));
    // This ship made the FIRST ATIS match. The next received event must
    // move the last-match indication rather than marking multiple ships.
    assert(!lastPopup.element.children.some(child =>
        child.children?.some(value => value.textContent.includes("Marine ATIS"))));
    const latestAtisHull=polygons.find(f=>f.properties.id==="244555000");
    assert(latestAtisHull,"second match requires an existing AIS hull");
    instance.callbacks["click:sdrcc-ais-hull-3d"]({features:[latestAtisHull]});
    assert(lastPopup.element.children.some(child =>
        child.children?.some(value => value.textContent.includes("Last matched Marine ATIS"))));

    node("mode-3d").listeners.click();
    assert.equal(instance.camera.pitch, 62);
    // At zoom 15, 2D symbols disappear exactly as the 3D models begin.
    // This must affect both ADS-B planes and AIS helicopters, not vessel
    // symbols or the 2D mode's permanent aircraft silhouettes.
    const latestPaint = (id,key) => instance.paintChanges.filter(c =>
        c.id===id && c.key===key).at(-1)?.value;
    const latestLayout = (id,key) => instance.layoutChanges.filter(c =>
        c.id===id && c.key===key).at(-1)?.value;
    assert.deepEqual(JSON.parse(JSON.stringify(latestPaint(
        "sdrcc-adsb-icons","icon-opacity"))),["step",["zoom"],1,15,0]);
    assert.deepEqual(JSON.parse(JSON.stringify(latestLayout(
        "sdrcc-adsb-labels","icon-image"))),
        ["step",["zoom"],["get","icon_name"],15,""]);
    const aisHeliHandoff=JSON.parse(JSON.stringify(latestPaint(
        "sdrcc-ais-fallback-icons","icon-opacity")));
    assert.equal(aisHeliHandoff[0],"step");
    assert.equal(aisHeliHandoff[3],14);
    assert.equal(aisHeliHandoff[5],15);
    assert(JSON.stringify(aisHeliHandoff).includes('"air_3d"'),
        "AIS helicopters must also lose their 2D icon at zoom 15");
    assert.equal(latestLayout("sdrcc-adsb-air-3d-models","visibility"),"visible");
    // Normal plates persist through zoom 15. At zoom 16, readable
    // high-contrast text moves near each 3D hull, and 2D restores defaults.
    instance.camera.zoom = 15;
    instance.callbacks["zoom"]();
    assert.deepEqual(JSON.parse(JSON.stringify(latestLayout(
        "sdrcc-ais-labels","icon-image"))),
        ["concat","sdrcc-name-",["to-string",["get","shipclass"]]]);
    instance.camera.zoom = 16;
    instance.callbacks["zoom"]();
    assert.equal(latestLayout("sdrcc-ais-labels","icon-image"),"");
    assert.equal(latestLayout("sdrcc-ais-priority-labels","icon-image"),"");
    assert.equal(latestPaint("sdrcc-ais-priority-labels","text-color"),"#f5faff");
    assert.deepEqual(JSON.parse(JSON.stringify(latestLayout(
        "sdrcc-ais-labels","text-variable-anchor"))),["left","right"]);
    assert.deepEqual(JSON.parse(JSON.stringify(latestLayout(
        "sdrcc-ais-labels","text-size"))),
        ["interpolate",["linear"],["zoom"],16,11.5,17,12,18,13]);
    assert.equal(latestPaint("sdrcc-ais-labels","text-color"),"#f5faff");
    assert.equal(latestPaint("sdrcc-ais-labels","text-halo-color"),"#102436");
    assert.equal(latestPaint("sdrcc-ais-labels","text-halo-width"),1.9);
    const closeOffset = JSON.parse(JSON.stringify(latestLayout(
        "sdrcc-ais-labels","text-radial-offset")));
    assert.equal(closeOffset.at(-1)[1],3.4,
        "close-up names must not drift 18 text heights from small craft");
    node("mode-2d").listeners.click();
    assert.deepEqual(JSON.parse(JSON.stringify(latestLayout(
        "sdrcc-ais-labels","text-size"))),
        ["interpolate",["linear"],["zoom"],12.5,8.5,15,9,18,9.5]);
    assert.equal(latestPaint("sdrcc-ais-labels","text-halo-width"),0.4);
    assert.equal(latestPaint("sdrcc-adsb-icons","icon-opacity"),1,
        "2D mode must keep normal aircraft symbols even at close zoom");
    assert.deepEqual(JSON.parse(JSON.stringify(latestLayout(
        "sdrcc-adsb-labels","icon-image"))),["get","icon_name"]);
    assert.equal(latestLayout("sdrcc-adsb-air-3d-models","visibility"),"none");
    node("mode-3d").listeners.click();
    assert.equal(latestLayout("sdrcc-adsb-air-3d-models","visibility"),"visible");
    assert(instance.layers["sdrcc-buildings"], "existing 3D buildings preserved");
    assert(instance.layoutChanges.some(change =>
        change.id === "sdrcc-buildings" && change.value === "visible"));
    assert(instance.layoutChanges.some(change =>
        change.id === "sdrcc-ais-hull-3d" && change.value === "visible"));
    assert(instance.layoutChanges.some(change =>
        change.id === "sdrcc-ais-hull-decks" && change.value === "visible"));
    assert(instance.layoutChanges.some(change =>
        change.id === "sdrcc-ais-hull-fill" && change.value === "none"));

    node("layer-emergency").checked = false;
    node("layer-emergency").listeners.change();
    assert(instance.layoutChanges.some(c=>c.id==="sdrcc-emergency-ring"&&c.value==="none"));
    node("layer-atis").checked = false;
    node("layer-atis").listeners.change();
    assert(instance.layoutChanges.some(c=>c.id==="sdrcc-atis-ring"&&c.value==="none"));
    node("layer-vts").checked = false;
    node("layer-vts").listeners.change();
    assert(instance.layoutChanges.some(c => c.id==="sdrcc-vts-fill" && c.value==="none"));
    assert(instance.layoutChanges.some(c => c.id==="sdrcc-vts-line" && c.value==="none"));
    node("layer-station").checked = false;
    node("layer-station").listeners.change();
    assert(instance.layoutChanges.some(c => c.id==="sdrcc-home-name" && c.value==="none"));
    assert(instance.layoutChanges.some(c => c.id==="sdrcc-home-ring" && c.value==="none"));

    // Clicking another vessel must not replace the all-vessel trail set.
    instance.callbacks["click:sdrcc-ais-icons"]({features:[boats[6]]});
    for (let i=0;i<8;i++) await Promise.resolve();
    assert.equal(instance.sources["sdrcc-ais-track"].data.features.length,2);
    node("layer-tracks").checked=false;
    node("layer-tracks").listeners.change();
    assert.equal(stored.get("sdrcc.mapLab.tracksEnabled"),"0",
        "disabling AIS track overlay must also be saved");
    assert.equal(instance.sources["sdrcc-ais-track"].data.features.length,0);
    assert(instance.layoutChanges.some(x=>x.id==="sdrcc-ais-track"&&x.value==="none"));
    node("layer-ais").checked = false;
    node("layer-ais").listeners.change();
    assert(instance.layoutChanges.some(change =>
        change.id === "sdrcc-ais-icons" && change.value === "none"));
    assert(instance.layoutChanges.some(change =>
        change.id === "sdrcc-ais-hull-fill" && change.value === "none"),
        "hiding AIS must hide actual hull polygons too");
    assert(instance.layoutChanges.some(change =>
        change.id === "sdrcc-ais-hull-decks" && change.value === "none"));
    assert(instance.layoutChanges.some(change =>
        change.id === "sdrcc-ais-hull-3d" && change.value === "none"),
        "hiding AIS must hide 3D hulls too");
    assert(instance.layoutChanges.some(change =>
        change.id === "sdrcc-ais-fallback-icons" && change.value === "none"),
        "hiding AIS must hide zoomed-in fallback vessels too");

    // RIGEL (Zeekadetkorps Maassluis): only the real AIS identity receives
    // the photo-inspired silhouette, even if other ships share a name/type.
    const rigelFixture = {
        type:"ais", id:"245730000", name:"RIGEL",callsign:"PC8261",
        lon:4.315,lat:51.91,course:214,hull_heading:214,
        to_bow:34,to_stern:14,to_port:4,to_starboard:4,
        length_m:48,beam_m:8,shipclass:5,shiptype:99,
        hull_available:true,render_profile:"service",validation_state:"verified",
    };
    data.ais.targets = [
        rigelFixture,
        {...rigelFixture,id:"245730001",name:"RIGEL",lon:4.32},
        {...rigelFixture,id:"245730002",name:"ANOTHER SHIP",lon:4.325},
    ];
    await node("refresh-now").listeners.click();
    const vesselPoints = instance.sources["sdrcc-ais"].data.features;
    assert.equal(vesselPoints[0].properties.render_profile,"rigel",
        "RIGEL must use its dedicated ship profile");
    assert(vesselPoints[0].properties.special_profile_evidence.includes("Zeekadetkorps Maassluis"));
    assert(vesselPoints.slice(1).every(v=>v.properties.render_profile==="service"),
        "same-name or same-type ships must not get RIGEL's profile");
    const rigelHulls = instance.sources["sdrcc-ais-hulls"].data.features;
    const rigelHull = rigelHulls.find(f=>f.properties.id==="245730000");
    assert(rigelHull && rigelHull.geometry.coordinates[0].length>=15,
        "RIGEL requires an individual tapered bow and cruiser stern");
    assert.equal(rigelHull.properties.display_height_m,3.15);
    const rigelParts = instance.sources["sdrcc-ais-decks"].data.features
        .filter(f=>f.properties.id==="245730000");
    for (const part of ["rigel-house","rigel-bridge","rigel-bridge-glass",
                        "rigel-funnel","rigel-mast","rigel-yard","rigel-rail-top",
                        "rigel-lifeboat"]) {
        assert(rigelParts.some(f=>f.properties.part===part),
            "RIGEL heritage model missing "+part);
    }
    assert(rigelParts.length>=35,"RIGEL must have a detailed 3D superstructure");
    assert(instance.sources["sdrcc-ais-decks"].data.features
        .filter(f=>f.properties.id!=="245730000")
        .every(f=>!f.properties.part.startsWith("rigel-")),
        "other ships must never inherit RIGEL deck details");
    assert(rigelParts.every(f=>f.geometry.coordinates[0].every(point=>
        point.every(Number.isFinite))),"RIGEL geometry must remain finite");
    assert(JSON.stringify(instance.layers["sdrcc-ais-hull-3d"].paint["fill-extrusion-color"])
        .includes("#121820"),"RIGEL requires a distinctive black hull");
    console.log("PASS: RIGEL bespoke 3D hull, funnel, bridge, masts and strict MMSI override");

    const busFixture={...rigelFixture,id:"244005089",name:"SPLASH TOURS 3",
        render_profile:"amphibious",shipclass:4,shiptype:60,
        to_bow:6,to_stern:6,to_port:1.3,to_starboard:1.3,length_m:12,beam_m:2.6,
        speed_knots:6,course:100,hull_heading:100};
    data.ais.targets=[busFixture,{...busFixture,id:"244690547",name:"SPLASHTOURS 1",validation_state:"unverified"}];
    await node("refresh-now").listeners.click();
    const buses=instance.sources["sdrcc-ais"].data.features;
    assert.equal(buses[0].properties.icon_name,"sdrcc-amphibious");
    assert.equal(buses[1].properties.icon_name,"sdrcc-amphibious-unverified");
    for(const bus of buses) assert(instance.images[bus.properties.icon_name]);
    const busParts=instance.sources["sdrcc-ais-decks"].data.features
        .filter(f=>f.properties.id==="244005089");
    for(const part of ["amphibious-cabin","amphibious-roof","amphibious-window","amphibious-wheel"])
        assert(busParts.some(f=>f.properties.part===part),"missing bus part "+part);
    assert.equal(busParts.filter(f=>f.properties.part==="amphibious-wheel").length,4);
    assert(busParts.every(f=>f.geometry.coordinates[0].every(p=>p.every(Number.isFinite))));
    node("mode-2d").listeners.click();
    assert(JSON.stringify(instance.layers["sdrcc-ais-fallback-icons"].filter).includes("amphibious"),
        "amphibious vehicles retain the bus symbol at high 2D zoom");
    assert(JSON.stringify(instance.layers["sdrcc-ais-hull-fill"].filter).includes("amphibious"),
        "2D bus symbol must not overlap a second hull");
    node("mode-3d").listeners.click();
    assert.deepEqual(JSON.parse(JSON.stringify(instance.layers["sdrcc-ais-fallback-icons"].filter)),
        ["!=",["get","hull_available"],true],"3D bus hull replaces its 2D symbol");
    console.log("PASS: Amphibious AIS sprite and bus-shaped 3D model");

    console.log("PASS: 106 AIS/aircraft sprites including AIS class 10 helicopters, photo fallback, original tug and Class B models, "
        + "emergency/ATIS matched rings, visibility, nameplates and 3D");
})().catch(error => {console.error(error); process.exitCode = 1;});
