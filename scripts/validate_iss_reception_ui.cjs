/* Exercise the actual Mission Planner projection without an SDR or server. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const root = path.resolve(__dirname, "..");
const source = fs.readFileSync(path.join(root, "dashboard/static/js/mission_planner.js"), "utf8");
const ids = new Map();
for (const id of ["iss-reception-next-title", "iss-reception-next-badge", "iss-reception-next-frequency",
    "iss-reception-next-detail", "iss-reception-sstv-frequency", "iss-reception-event-detail", "mission-planner-table-body"]) {
    ids.set(id, {textContent: "", innerHTML: ""});
}
const doc = {getElementById: id => ids.get(id) || null};
const now = Math.floor(Date.now()/1000);
const common = {
    start: "2026-12-31 00:59:00", end: "2026-12-31 01:06:00", name: "ISS (ZARYA)",
    start_epoch: now + 60, end_epoch: now + 480, automation_eligible:true, execution_enabled:true,
    status: "TARGET", decision_class: "target", decision:"TARGET", max_elevation:60
};
const voice = {...common, mission_type:"iss_voice", frequency:437800000, frequency_mhz:437.8, mode:"NFM"};
const sstv = {...common, mission_type:"iss_sstv", frequency:437550000, frequency_mhz:437.55, decoder:"ROBOT36 SSTV"};
let queue = [voice, {...sstv, status:"QUEUED", decision_class:"eligible", start_epoch:now+600}];
let settings = {enabled:true, frequency_hz:437550000, mode:"robot36",
    start_utc:"2026-12-31T07:00:00Z", end_utc:"2027-01-07T17:00:00Z"};
let status = "upcoming", queueOk = true, decoderAvailable = true;
const timers = new Map();
const window = {addEventListener(){}, setInterval(fn, ms){timers.set(ms,fn); return ms;}};
const fetch = async url => {
    if(url.includes("mission-queue")) return {ok:queueOk,json:async()=>({ok:queueOk,queue,hours_ahead:48})};
    if(url.includes("announcements")) return {ok:true,json:async()=>({ok:true})};
    if(url.includes("iss-sstv/settings")) return {ok:true,json:async()=>({ok:true,settings,event_status:status,decoder:{available:decoderAvailable}})};
    throw Error("Unexpected request "+url);
};
const flush = () => new Promise(resolve=>setImmediate(resolve));
const value = id=>ids.get(id).textContent;
(async()=>{
    vm.runInNewContext(source,{document:doc,window,fetch,Date,console});
    await flush();
    assert.equal(value("iss-reception-next-frequency"),"437.800 MHz");
    assert.equal(value("iss-reception-sstv-frequency"),"437.550 MHz");
    assert.match(value("iss-reception-next-badge"),/ISS Voice/);
    assert.match(value("iss-reception-event-detail"),/UPCOMING/);
    assert.match(ids.get("mission-planner-table-body").innerHTML,/ISS SSTV · Robot 36/);
    queue=[sstv]; status="active"; timers.get(15000)(); await flush();
    assert.equal(value("iss-reception-next-frequency"),"437.550 MHz");
    assert.match(value("iss-reception-next-badge"),/ISS SSTV · Robot 36/);
    queue=[{...sstv,decision_class:"active", status:"IN PROGRESS"}]; timers.get(15000)(); await flush();
    assert.equal(value("iss-reception-next-title"),"Active ISS mission");
    queue=[{...sstv, decision_class:"skipped",skipped:true},{...voice,decision_class:"blocked",blocked_by:"weather"},
        {...sstv,execution_enabled:false}]; decoderAvailable=false;
    timers.get(15000)(); await flush();
    assert.equal(value("iss-reception-next-frequency"),"—");
    assert.match(value("iss-reception-next-detail"),/No executable ISS pass/);
    assert.match(value("iss-reception-event-detail"),/Decoder unavailable/);
    settings={...settings,enabled:false,frequency_hz:437600123,mode:"pd120"};status="disabled";queue=[voice];
    timers.get(15000)(); await flush();
    assert.equal(value("iss-reception-sstv-frequency"),"437.600123 MHz");
    assert.match(value("iss-reception-event-detail"),/DISABLED · PD120/);
    assert.equal(value("iss-reception-next-frequency"),"437.800 MHz");
    queueOk=false;timers.get(15000)();await flush();
    assert.equal(value("iss-reception-next-frequency"),"—");
    assert.match(value("iss-reception-next-detail"),/unavailable/);
    console.log("PASS: Voice/SSTV queue display, active pass, skip/block/unavailable/disabled and custom frequency");
})().catch(err=>{console.error(err);process.exitCode=1;});
