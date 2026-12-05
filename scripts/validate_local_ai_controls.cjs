#!/usr/bin/env node
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const root = path.join(__dirname, "..");
(async () => {
  const services = fs.readFileSync(path.join(root,"dashboard/static/js/services.js"),"utf8");
  const template = fs.readFileSync(path.join(root,"dashboard/templates/index.html"),"utf8");
  const section = template.split('id="tab-intelligence"')[1].split('id="tab-logs"')[0];
  for (const id of ["install","toggle","remove","cancel","save","send"]) {
    const button = section.match(new RegExp('<button[^>]*id="local-ai-'+id+'"[^>]*>'))?.[0];
    assert(button?.includes("data-local-ai-control"), "AI button missing isolation: "+id);
  }
  const ai = {disabled:true,classList:{remove(){throw Error("AI controls touched by service refresh");}}};
  const generic = {disabled:true,classList:{remove(){}}};
  global.document = {
    querySelectorAll(selector) {
      assert.equal(selector,".control-button:not([data-local-ai-control])");
      return [generic];
    },
    querySelector(){return null;}
  };
  const module = await import("data:text/javascript;base64,"+Buffer.from(services).toString("base64"));
  module.updateServiceButtons({});
  assert.equal(ai.disabled,true);
  assert.equal(generic.disabled,false);
  const ui=fs.readFileSync(path.join(root,"dashboard/static/js/local_ai.js"),"utf8");
  assert(ui.includes('install.hidden = !s || s.installed;'));
  assert(ui.includes('install.style.display = install.hidden ? "none" : "";'));
  const nav = template.split('<nav class="tabs">')[1].split('</nav>')[0];
  const mission = nav.indexOf('data-tab="mission-analytics"');
  const intelligence = nav.indexOf('data-tab="intelligence"');
  const reception = nav.indexOf('data-tab="reception-analytics"');
  assert(mission >= 0 && mission < intelligence && intelligence < reception, "Wrong Intelligence tab order");
  const polish = fs.readFileSync(path.join(root,"dashboard/static/css/dashboard_polish.css"),"utf8");
  assert(polish.includes('.topbar[data-banner-scene="intelligence"] .topbar-visuals::before {'), "Width must target actual panorama layer");
  assert(template.includes('dashboard_polish.css?v={{ asset_version }}'), "Banner polish CSS must use release cache key");
  assert(ui.includes('inspectAnswer.textContent = "AI analysis failed: "'), "Analysis error must stay in answer panel");
  assert(ui.includes('void inspect(false, true)'), "Station Health automatic refresh missing");
  assert(ui.includes('else if (kind !== "station_health" && kind !== "anomaly_detection")'), "Health refresh must preserve assessment");
  assert(ui.includes('inspectData.scrollTop = automatic ? scroll : 0;'), "Automatic refresh must preserve observation scroll");
  assert(ui.includes('Time (local)') && ui.includes('dataset.recoveryOutcome'), "Recovery outcome styling missing");
  assert(ui.includes('Active Technical Alerts') && ui.includes('api("anomaly-action"'), "Actionable technical alerts missing");
  assert(ui.includes('anomalyCount.addEventListener("click"'), "Alert badge navigation missing");
  const voiceSource=ui.slice(ui.indexOf("  function selectVoiceEvents("),ui.indexOf("  function stopVoice("));
  const selectVoiceEvents=new Function(voiceSource+"\nreturn selectVoiceEvents;")();
  const seen=new Map(), baseline=1000, batch={epoch:1040,events:[
    {id:"old",code:"usb_identity_opened",epoch:999},
    {id:"a",code:"usb_identity_opened",epoch:1010},
    {id:"b",code:"adsb_failed",epoch:1020},
    {id:"a",code:"usb_identity_opened",epoch:1010},
    {id:"bad",code:"test",epoch:1025},
    {id:"future",code:"adsb_verified",epoch:1050}]};
  assert.deepEqual(selectVoiceEvents(batch,baseline,seen).map(e=>e.id),["a","b"]);
  assert.deepEqual(selectVoiceEvents(batch,baseline,seen),[]);
  assert.deepEqual(selectVoiceEvents(batch,1040,new Map()),[]);
  assert.deepEqual(selectVoiceEvents({epoch:1200,events:batch.events},baseline,seen),[]);
  assert(ui.includes('voiceBaseline=data.voice.epoch'));
  assert(ui.includes('voiceEnabled?"?voice=1":""'));
  for(const id of ["voice-toggle","voice-test","voice-engine","voice-language","voice-choice","voice-volume","voice-prepare"])assert(section.includes('id="local-ai-'+id+'"'));
  const voiceURLSource=ui.slice(ui.indexOf("  function voiceAudioURL("),ui.indexOf("  function renderVoiceControls("));
  const voiceAudioURL=new Function(voiceURLSource+"\nreturn voiceAudioURL;")();
  const voiceURL=new URL(voiceAudioURL("test","piper","nl","nathalie"),"https://station.local");
  assert.equal(voiceURL.searchParams.get("voice"),"nathalie");
  assert.equal(voiceURL.searchParams.get("language"),"nl");
  assert(ui.includes("voiceAudio.volume=Number(voiceVolume.value)/100"));
  const source = ui.slice(ui.indexOf("  function renderAIAnswer("), ui.indexOf("  function showEvidence("));
  const makeNode = tag => ({tagName:tag.toUpperCase(), textContent:"", children:[], append(...nodes){this.children.push(...nodes);}});
  const fakeDocument = {createElement:makeNode, createTextNode:text=>({tagName:"#TEXT",textContent:text,children:[]})};
  const render = new Function("document", source + "\nreturn renderAIAnswer;")(fakeDocument);
  const target = makeNode("div");
  render(target, "**Conclusion**\n- <img src=x onerror=alert(1)>\n- *Normal*", {truncated:true,evidence:{kind:"anomaly_detection",status:"monitoring",active:[],checks:{a:{state:"ok"}}}});
  const nodes = node => [node,...node.children.flatMap(nodes)];
  const rendered = nodes(target);
  assert(rendered.some(n=>n.tagName==="STRONG" && n.textContent==="Conclusion"));
  assert(rendered.some(n=>n.tagName==="UL"));
  assert(rendered.some(n=>n.tagName==="#TEXT" && n.textContent.includes("<img")));
  assert(!rendered.some(n=>n.tagName==="IMG"));
  assert(rendered.some(n=>n.className==="ai-verified-summary"));
  assert(rendered.some(n=>n.className==="ai-answer-limit"));
  const appendSource=ui.slice(ui.indexOf("  function appendConversation("),ui.indexOf("  function renderConversation("));
  const appendConversation=new Function(appendSource+"\nreturn appendConversation;")();
  let conversation=[];
  for(let i=0;i<4;i++)conversation=appendConversation(conversation,"question "+i,"answer "+i);
  assert.equal(conversation.length,3);
  assert.equal(conversation[0].question,"question 1");
  assert.equal(Array.from(appendConversation([], "😀".repeat(300),"x")[0].question).length,240);
  assert(ui.includes("conversation=[];conversationPanel.open=false;queryContext=null"));
  const ctxSource=ui.slice(ui.indexOf("  function nextQueryContext("),ui.indexOf("  function appendConversation("));
  const nextQueryContext=new Function(ctxSource+"\nreturn nextQueryContext;")();
  const context={domain:"ais",plan:{radius_km:10,profile:"tug"}};
  assert.deepEqual(nextQueryContext("auto",{query_context:context}),context);
  assert.equal(nextQueryContext("live_ais",{query_context:context}),null);
  assert.equal(nextQueryContext("auto",{answer:"generic"}),null);
  assert.equal(nextQueryContext("auto",{query_context:{domain:"unknown",plan:{}}}),null);
  assert(ui.includes('query_context:requestMode==="auto"?queryContext:null'));
  assert(ui.includes('period.addEventListener("change",()=>{queryContext=null;'));
  assert(ui.includes("filters retained"));
  assert(ui.includes('newChat.addEventListener("click"'));
  const staleSource=ui.slice(ui.indexOf("  function anomalySignature("),ui.indexOf("  function updateAssessmentNotice("));
  const stale=new Function(staleSource+"\nreturn assessmentStaleness;")();
  const old={status:"monitoring",observed_utc:"2026-11-30T14:00:00Z",active:[{rule:"adsb_rate",id:"a"}],checks:{adsb_rate:{state:"bad"}}};
  assert(stale(old,{...old,active:[],checks:{adsb_rate:{state:"ok"}}}).includes("changed"));
  assert.equal(stale(old,{...old,observed_utc:"2026-11-30T14:01:00Z"}),"");
  assert(stale(old,{...old,observed_utc:"2026-11-30T14:06:00Z"}).includes("5 minutes"));
  assert(ui.includes("Reception · latest minute sample vs historical comparison"));
  assert(ui.includes("Maritime Behaviour Awareness · current observation window"));
  assert(ui.includes("Informational manoeuvre examples"));
  assert(ui.includes("Unexplained confirmed course changes"));
  assert(ui.includes('action==="normal_manoeuvre"'));
  assert(ui.includes('alertButton(label,"normal_manoeuvre",event,!!v.normal_manoeuvre_at,index)'));
  assert(ui.includes('Operator: normal manoeuvre'));
  {
  const replaySource=ui.slice(ui.indexOf("  function manoeuvreReplay("),ui.indexOf("  function updateReplayLinks("));
  const manoeuvreReplay=new Function(replaySource+"\nreturn manoeuvreReplay;")();
  const first=1796394000000,confirm=first+120000;
  const vessel={mmsi:"244123456",first_report_utc:new Date(first).toISOString(),confirm_report_utc:new Date(confirm).toISOString(),manoeuvre_sample:{cell:[10380,860]}};
  const link=manoeuvreReplay(vessel,confirm+1000,"http://station.local:8080/");
  const target=new URL(link.url);
  assert.equal(target.origin,"http://station.local:8119");
  for(let port=8120;port<=8129;port++){
    assert.equal(new URL(manoeuvreReplay(vessel,confirm+1000,"http://station.local:8080/",port).url).origin,"http://station.local:"+port);
  }
  assert.equal(new URL(manoeuvreReplay(vessel,confirm+1000,"http://station.local:8080/",8130).url).origin,"http://station.local:8119");
  assert.equal(new URL(manoeuvreReplay(vessel,confirm+1000,"http://station.local:8080/",9999).url).origin,"http://station.local:8119");
  assert.equal(target.searchParams.get("sdrccReplayMmsi"),vessel.mmsi);
  assert.equal(target.searchParams.get("sdrccReplayFirst"),String(first/1000));
  assert.equal(link.expired,false);
  assert.equal(manoeuvreReplay(vessel,confirm+3600000,"http://station.local:8080/").expired,true);
  assert.equal(manoeuvreReplay({...vessel,mmsi:"bad"},confirm,"http://station.local:8080/"),null);
  assert.equal(manoeuvreReplay({...vessel,first_report_utc:"bad"},confirm,"http://station.local:8080/"),null);
  assert(ui.includes("appendReplayActions(actions,event)")&&ui.includes("appendReplayActions(actions,entry)"));
  const plugin=fs.readFileSync(path.join(root,"dashboard/static/mobile/atis-highlight.pjs"),"utf8");
  // Source/Web/PluginStore.cpp accepts only plugin API headers 3..5.
  // The bridge uses API 5; its own revision belongs in the description.
  const header=JSON.parse(plugin.split("\n")[0].slice(2));
  assert.equal(header.version,5,"AIS-Catcher rejects plugin headers outside its supported API versions");
  const helpers=plugin.slice(plugin.indexOf("  function readReplayRequest("),plugin.indexOf("  // Capture before the upstream"));
  const {readReplayRequest,replayPlan,replayHasVessel}=new Function(helpers+"\nreturn {readReplayRequest,replayPlan,replayHasVessel};")();
  const request=readReplayRequest(target.search);
  assert.equal(request.mmsi,vessel.mmsi);
  assert.equal(readReplayRequest("?sdrccReplayMmsi=invalid"),null);
  const info={oldest:first/1000-1800,newest:confirm/1000+120,now:confirm/1000+120,block:600,point_format:2};
  const plan=replayPlan(request,info);
  assert.equal(plan.at,first/1000-300);
  assert.equal(plan.clipped,false);
  assert.equal(replayPlan(request,{...info,oldest:first/1000-100}).clipped,true);
  assert.throws(()=>replayPlan(request,{...info,oldest:confirm/1000+1}),/expired/);
  assert.throws(()=>replayPlan(request,{...info,now:confirm/1000+3600}),/expired/);
  assert.equal(replayHasVessel({},request),false);
  assert.equal(replayHasVessel({[request.mmsi]:[[51.9,4.3,first/1000,confirm/1000,40]]},request),true);
  assert(plugin.includes("actions.replaySeek(null,{},scrub)")&&plugin.includes("AISCatcher.settings.center_point=request.mmsi"));
  assert(Buffer.byteLength(plugin)<25000);
  new Function(plugin);
  }
  for(const id of ["memory-export","memory-clear","memory-cleanup","memory-retention-save","memory-protect","memory-management"])assert(section.includes('id="local-ai-'+id+'"'));
  assert(ui.includes('confirmation==="CLEAR ALL"'));
  assert(ui.includes('data-memory-pin'));
  assert(ui.includes('data.export.entries.length'));
  const capabilitySource=ui.slice(ui.indexOf("  function applyDecoderVisibility("),ui.indexOf("  applyDecoderVisibility(page, adsbAvailable);"));
  const {applyDecoderVisibility,visibleAnomaly}=new Function(capabilitySource+"\nreturn {applyDecoderVisibility,visibleAnomaly};")();
  const makeCapabilityRoot=()=>{
    const option={tagName:"OPTION",removed:false,remove(){this.removed=true;}};
    const tab={tagName:"BUTTON",hidden:false,style:{}};
    const label={tagName:"LABEL",hidden:false,style:{}};
    const copy={textContent:"Auto AIS / ADS-B",dataset:{aiNoAdsbText:"Auto AIS"}};
    return {option,tab,label,copy,querySelectorAll(selector){return selector==="[data-ai-requires-adsb]"?[option,tab,label]:[copy];}};
  };
  const full=makeCapabilityRoot();applyDecoderVisibility(full,true);
  assert(!full.option.removed&&!full.tab.hidden&&!full.label.hidden);
  assert.equal(full.copy.textContent,"Auto AIS / ADS-B");
  const ais=makeCapabilityRoot();applyDecoderVisibility(ais,false);
  assert(ais.option.removed&&ais.tab.hidden&&ais.label.hidden);
  assert.equal(ais.tab.style.display,"none");
  assert.equal(ais.copy.textContent,"Auto AIS");
  const mixed={checks:{ais_input:{state:"ok"},adsb_samples:{state:"bad"}},active:[{rule:"adsb_samples"},{rule:"ais_input"}],history:[],incident_jobs:[]};
  const shown=visibleAnomaly(mixed,false);
  assert.deepEqual(Object.keys(shown.checks),["ais_input"]);
  assert.deepEqual(shown.active,[{rule:"ais_input"}]);
  assert.equal(mixed.active.length,2);
  assert.equal(visibleAnomaly(mixed,true),mixed);
  for(const marker of ['data-ai-view="aviation"','value="live_adsb"','value="adsb_compare"','value="aviation"','value="adsb"']){
    assert(section.split(marker)[1]?.split(">")[0].includes("data-ai-requires-adsb"),"Missing capability marker: "+marker);
  }
  assert(section.includes('<label data-ai-requires-adsb><input type="checkbox" id="local-ai-anomaly-recovery"'));
  assert(section.includes('data-adsb-available='));
  console.log("PASS: ADS-B installation-dependent menu, options and current anomaly observations");
  console.log("PASS: AI controls, safe Markdown, verified snapshot, stale assessment and reception display");
})().catch(error=>{console.error(error);process.exitCode=1;});
