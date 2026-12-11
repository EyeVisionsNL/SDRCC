#!/usr/bin/env node
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const source = fs.readFileSync(path.join(__dirname, "../dashboard/static/js/traffic_map_lab.js"), "utf8");
new Function(source);
assert(source.includes('const NL_MIN_ZOOM = 12.5;'));
assert(source.includes('collections/gebouwen/3dtiles?f=json'));
assert(source.includes('interleaved: true'));
assert(source.includes('pickable: false'));
assert(source.includes('maximumMemoryUsage: mobileEmbedded3d ? 64 : 128'));
assert(source.includes('map.removeControl(overlay)'));
assert(source.includes('mode3d && !active'));
assert(!source.includes('/api/map-lab/nl-buildings'));
assert(!source.includes('function addNlBuildings()'));
console.log("PASS: optional PDOK tiles, fallback, zoom and native map isolation (static checks)");
