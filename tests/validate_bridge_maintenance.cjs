/* Offline browser control checks for the Remote Display maintenance card. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const code = fs.readFileSync("dashboard/static/js/bridge_display.js", "utf8");

async function fixture(initial, local = false, fleet = false) {
    const nodes = {}, calls = [], locations = [], parent = {open:false};
    const node = id => nodes[id] ||= {
        textContent:id==="bridge-display-result"?"Reading Remote Display configuration…":"",
        value:"", dataset:{}, listeners:{},
        addEventListener(event,cb){this.listeners[event]=cb;},
        closest(){return parent;},focus(){},select(){},
        querySelector(selector){assert.equal(selector,'button[type="submit"]');return node("own-fleet-save");}
    };
    const window = {
        location:{hostname:local?"127.0.0.1":"192.168.10.1",
            origin:local?"http://127.0.0.1:8080":"http://192.168.10.1:8080",
            hash:"",assign(url){locations.push(url);},reload(){locations.push("reload");}},
        confirm:()=>true, open:url=>locations.push(url), setInterval(){},
    };
    const fetch = async (url, opts={}) => {
        calls.push({url,opts});
        if (url === "/api/own-fleet") {
            const data = opts.method === "POST" ? JSON.parse(opts.body) :
                {vessels:[{name:"Test vessel",mmsi:"244700365"}],color:"#ffe600"};
            return {ok:true,status:200,json:async()=>({ok:true,...data})};
        }
        const data = opts.method === "POST"
            ? (JSON.parse(opts.body).action === "disable" ? {ok:true,reload:true}
                : {ok:true,login_required:true})
            : initial;
        return {ok:true,status:200,json:async()=>data};
    };
    const document = {getElementById:id=>!fleet && id.startsWith("own-fleet") ? null : node(id),hidden:false};
    const navigator = {clipboard:{writeText:async value=>locations.push(value)}};
    new Function("window","document","fetch","navigator",code)(window,document,fetch,navigator);
    const flush = ()=>new Promise(resolve=>setImmediate(resolve));
    await flush();
    return {node,calls,locations,flush};
}
(async()=>{
    const active=await fixture({enabled:true,editable:true,following:true,csrf:"token",logout_csrf:"logout"});
    assert.equal(active.node("bridge-display-badge").textContent,"ENABLED");
    assert.equal(active.node("bridge-display-sync").textContent,"Following operator");
    assert.equal(active.node("bridge-display-form").hidden,false);
    assert.equal(active.node("bridge-display-save").textContent,"Change operator password");
    await active.node("bridge-display-copy").listeners.click();
    assert.equal(active.locations.at(-1),"http://192.168.10.1:8080/bridge");
    active.node("bridge-display-open").listeners.click();
    assert.equal(active.locations.at(-1),"/bridge");
    active.node("bridge-display-current").value="current-strong-password";
    active.node("bridge-display-disable").listeners.click();
    await active.flush();
    const disable=JSON.parse(active.calls.at(-1).opts.body);
    assert.equal(disable.action,"disable");assert.equal(disable.confirm_disable,true);
    assert.equal(active.locations.at(-1),"reload");
    const remote=await fixture({enabled:false,editable:false,following:false});
    assert.equal(remote.node("bridge-display-form").hidden,true);
    assert.equal(remote.node("bridge-display-setup-note").hidden,false);
    const local=await fixture({enabled:false,editable:true,following:false,csrf:"token"},true);
    assert.equal(local.node("bridge-display-current-row").hidden,true);
    assert.equal(local.node("bridge-display-save").textContent,"Enable Remote Display");
    local.node("bridge-display-password").value="new-strong-password";
    local.node("bridge-display-confirm").value="new-strong-password";
    local.node("bridge-display-form").listeners.submit({preventDefault(){}});
    await local.flush();
    assert.equal(JSON.parse(local.calls.at(-1).opts.body).action,"enable");
    assert.equal(local.locations.at(-1),"/bridge/login");
    assert.equal(local.node("bridge-display-password").value,"");
    // Optional fleet card is absent on installations without AIS. On AIS
    // installations it must load only when opened and save independently.
    const fleet=await fixture({enabled:false,editable:true,following:false,csrf:"token"},true,true);
    assert.equal(fleet.calls.filter(c=>c.url==="/api/own-fleet").length,0);
    assert.equal(fleet.node("own-fleet-save").disabled,true);
    fleet.node("own-fleet").open=true;
    await fleet.node("own-fleet").listeners.toggle();
    assert.equal(fleet.node("own-fleet-list").value,"Test vessel | 244700365");
    assert.equal(fleet.node("own-fleet-save").disabled,false);
    fleet.node("own-fleet-list").value="Bad vessel | 123";
    await fleet.node("own-fleet-form").listeners.submit({preventDefault(){}});
    assert.equal(fleet.calls.filter(c=>c.url==="/api/own-fleet"&&c.opts.method==="POST").length,0);
    fleet.node("own-fleet-list").value="New vessel | 244700366";
    fleet.node("own-fleet-color").value="#ff8800";
    await fleet.node("own-fleet-form").listeners.submit({preventDefault(){}});
    assert.deepEqual(JSON.parse(fleet.calls.at(-1).opts.body),{vessels:[{name:"New vessel",mmsi:"244700366"}],color:"#ff8800"});
    assert.equal(fleet.node("own-fleet-count").textContent,"1 VESSELS");
    console.log("PASS: maintenance, optional own fleet, local setup, copy/open, password clearing and disable");
})().catch(err=>{console.error(err);process.exitCode=1;});
