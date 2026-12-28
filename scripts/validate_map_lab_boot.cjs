#!/usr/bin/env node
"use strict";
/*
 * Regression for MapLibre GL JS 6: the ESM namespace provides Map but no
 * supported() function. Test startup with an offline module substitute.
 * No receiver services or external network are touched.
 */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const source = fs.readFileSync(
    path.join(__dirname, "../dashboard/static/js/traffic_map_lab.js"), "utf8");
const importStatement =
    'await import("https://unpkg.com/maplibre-gl@6.14.0/dist/maplibre-gl.mjs")';

assert(source.includes(importStatement), "expected pinned MapLibre ESM import");
assert(!source.includes("maplibregl.supported()"),
    "MapLibre v6 has no supported() API");
const stubbed = source.replace(importStatement, "await Promise.resolve(window.__maplibreMock)");
assert(stubbed.startsWith("/* SDRCC Map Lab:"));
const runner = new Function(
    "document", "window", "fetch",
    stubbed.replace("(async () => {", "return (async () => {"));

const fixture = (mock, bridge = false) => {
    const nodes = {};
    const element = id => nodes[id] ||= {
        textContent: "", checked: true, setAttribute() {}, addEventListener() {},
        classList: {add() {}, remove() {}},
    };
    return {
        nodes,
        run: () => runner(
            {getElementById: element, hidden: false, body:{dataset:bridge ? {bridgeView:'1',bridgeEnabled:'1'} : {}}},
            {__maplibreMock: mock, setInterval() {}},
            async () => ({ok: true, json: async () => ({})}),
        ),
    };
};

(async () => {
    let constructed = 0;
    const v6 = {
        Map: class {
            constructor(options) {
                assert.equal(options.container, "map");
                constructed++;
            }
            addControl() {}
            on() {}
        },
        NavigationControl: class {},
        ScaleControl: class {},
    };
    const normal = fixture(v6);
    await normal.run();
    assert.equal(constructed, 1, "MapLibre 6 Map constructor must run");

    const readOnly = fixture({
        ...v6,
        Map: class {
            constructor(options) {assert.equal(options.interactive, false);}
            addControl(control) {assert(control instanceof v6.ScaleControl);}
            on() {}
        },
    }, true);
    await readOnly.run();

    const noGpu = fixture({
        Map: class {constructor() {throw new Error("WebGL unavailable");}},
    });
    await noGpu.run();
    assert.match(noGpu.nodes["map-error"].textContent,
        /Map initialization failed: WebGL unavailable/);

    const badCdn = fixture({});
    await badCdn.run();
    assert.match(badCdn.nodes["map-error"].textContent,
        /MapLibre library could not load.*Map export is missing/);

    // Actual geography fetch logic must explain empty and failed imports.
    const loader=source.slice(source.indexOf("    async function loadGeography()"),source.indexOf("    async function refresh()"));
    const testGeo=new Function("fetch","document","map","el","geographyToggle",`
        let loaded=true, geographyBusy=false, lastGeographyFetch=0;
        const geographyEnabled=()=>geographyToggle.checked;
        ${loader}
        return loadGeography();
    `);
    for(const [state,expected] of [["off","Import off"],["downloading","Downloading…"],["failed","Download failed"],["no_home","Home Position required"],["cached","No mapped features"]]){
        const rows={};
        const el=id=>rows[id]||=( {checked:true,textContent:""} );
        await testGeo(async()=>({ok:true,json:async()=>({type:"FeatureCollection",features:[],geography:{status:state}})}),
            {hidden:false},{getSource:()=>({setData(){}})},el,{checked:true});
        assert.equal(el("geography-status").textContent,expected);
    }
    const countsRows={};
    const countsEl=id=>countsRows[id]||=({checked:true,textContent:""});
    await testGeo(async()=>({ok:true,json:async()=>({type:"FeatureCollection",features:[
        {properties:{status:"learning"}},{properties:{status:"learned"}}],geography:{status:"cached"}})}),
        {hidden:false},{getSource:()=>({setData(){}})},countsEl,{checked:true});
    assert.equal(countsEl("geography-status").textContent,"No mapped features");
    assert.match(countsEl("geography-detail").textContent,/0 mapped \(0 turning points\/basins\) · 1 learning · 1 learned/);
    const mappedRows={};
    const mappedEl=id=>mappedRows[id]||=({checked:true,textContent:""});
    await testGeo(async()=>({ok:true,json:async()=>({type:"FeatureCollection",features:[
        {properties:{status:"mapped",kind:"Turning basin"}},{properties:{status:"learning"}}],geography:{status:"cached"}})}),
        {hidden:false},{getSource:()=>({setData(){}})},mappedEl,{checked:true});
    assert.equal(mappedEl("geography-status").textContent,"1 mapped");
    assert.match(mappedEl("geography-detail").textContent,/1 turning points\/basins/);
    const pausedRows={};
    const pausedEl=id=>pausedRows[id]||=({checked:true,textContent:""});
    await testGeo(async()=>({ok:true,json:async()=>({type:"FeatureCollection",features:[],
        geography:{status:"off",cache_available:true,saved_points:386}})}),
        {hidden:false},{getSource:()=>({setData(){}})},pausedEl,{checked:true});
    assert.equal(pausedEl("geography-status").textContent,"Import paused");
    assert.match(pausedEl("geography-detail").textContent,/386 saved map features/);
    const template=fs.readFileSync(path.join(__dirname,"../dashboard/templates/traffic_map_lab.html"),"utf8");
    assert(template.includes('href="/#maritime-intelligence"'),"Direct settings link missing");
    console.log("PASS: clear regional maritime import statuses and direct Settings link");
    console.log("PASS: MapLibre v6 boots without supported(), CDN/GPU errors separated");
})().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
