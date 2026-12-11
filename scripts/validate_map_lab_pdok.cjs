#!/usr/bin/env node
"use strict";
// Replaces the retired PDOK diagnostic test on existing installations.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const root = path.join(__dirname, "..");
const source = fs.readFileSync(path.join(root, "dashboard/static/js/traffic_map_lab.js"), "utf8");
const template = fs.readFileSync(path.join(root, "dashboard/templates/traffic_map_lab.html"), "utf8");
new Function(source);
for (const token of ["nlBuildings", "scheduleNlBuildings", "Tile3DLayer", "@deck.gl", "api/map-lab/nl-buildings", "sdrcc-pdok-buildings"]) {
    assert(!source.includes(token), "retired overlay still referenced: " + token);
}
assert(!template.includes("layer-nl-buildings"));
assert(!template.includes("3dbag.nl"));
assert(source.includes('id: "sdrcc-buildings"'));
assert(source.includes('type: "fill-extrusion", minzoom: 15'));
const start = source.indexOf("    function setMode(");
const end = source.indexOf("    function popup(", start);
const calls = [];
const map = {getLayer: id => id === "sdrcc-buildings", setLayoutProperty: (...args) => calls.push(args)};
const element = () => ({checked: true, setAttribute() {}});
const setMode = new Function("map", "el", "setLayerVisibility", "let mode3d = false, loaded = true;\n" + source.slice(start, end) + "\nreturn setMode;")(map, element, () => {});
setMode(true, false);
setMode(false, false);
assert.deepEqual(calls, [["sdrcc-buildings", "visibility", "visible"], ["sdrcc-buildings", "visibility", "none"]]);
console.log("PASS: native MapLibre buildings retained; experimental overlays retired");
