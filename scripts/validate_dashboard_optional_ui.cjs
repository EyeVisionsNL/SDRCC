const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const root = path.resolve(__dirname, "..");
const read = p => fs.readFileSync(path.join(root, p), "utf8");

function element() {
    return {textContent:"", dataset:{}, children:[], attrs:{},
        classList:{add(){},remove(){}},
        append(child){this.children.push(child);}, replaceChildren(){this.children=[];},
        setAttribute(k,v){this.attrs[k]=v;}, addEventListener(){}};
}
async function analytics(keys) {
    const ids = new Map([["rx-activity-chart",element()],["analytics-updated",element()]]);
    for (const id of keys.includes("ais_on") ? ["rx-ais-count","rx-ais-coverage","rx-ais-status","rx-ais-messages"] : []) ids.set(id,element());
    const listeners = {};
    const document = {getElementById:id=>ids.get(id)||null,
        createElementNS:()=>element(), querySelectorAll:()=>keys.map(key=>({dataset:{activityKey:key}}))};
    const payload={summary:{},series:[],atis:{error:"test notice"},period_seconds:86400,bucket_seconds:3600,window_start:0,window_end:86400,updated_at:new Date().toISOString()};
    vm.runInNewContext(read("dashboard/static/js/reception_analytics.js"), {
        document, window:{addEventListener:(name,fn)=>listeners[name]=fn},
        fetch:async()=>({ok:true,json:async()=>payload}), console, Date
    });
    listeners["sdrcc:tab-changed"]({detail:{tab:"reception-analytics"}});
    await new Promise(resolve=>setImmediate(resolve));
    assert.match(ids.get("analytics-updated").textContent,/^Updated /);
    assert.equal(ids.get("rx-activity-chart").attrs.viewBox,"0 0 1000 "+(keys.length*38+52));
}
function buttonOwnership() {
    const unrelated = {...element(),disabled:true};
    const start = {...element(),disabled:true};
    const stop = {...element(),disabled:false};
    const document = {
        querySelectorAll(selector) {
            assert(!selector.includes(".control-button"),"generic refresh must not claim other controls");
            return [start,stop];
        },
        querySelector(selector) {
            if(selector.includes('"start_ais"'))return start;
            if(selector.includes('"stop_ais"'))return stop;
            return null;
        }
    };
    const source=read("dashboard/static/js/services.js").replace(/export function/g,"function");
    vm.runInNewContext(source+"\nupdateServiceButtons({ais:{can_start:true,can_stop:false}});",{document});
    assert.equal(start.disabled,false);
    assert.equal(stop.disabled,true);
    assert.equal(unrelated.disabled,true);
}
(async()=>{
    await analytics(["ais_on"]);
    await analytics(["radio_receiver_on"]);
    await analytics(["mission_on","marine_on","airband_on","radio_receiver_on","adsb_on","ais_on"]);
    buttonOwnership();
    console.log("PASS: optional analytics DOM and control ownership");
})().catch(error=>{console.error(error);process.exitCode=1;});
