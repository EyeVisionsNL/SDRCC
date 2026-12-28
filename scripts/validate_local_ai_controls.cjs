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
  const makeButton = (action, disabled=true) => ({action,disabled,classList:{remove(){},add(){}}});
  const ai = makeButton(null), generic = makeButton(null);
  const start = makeButton("start_ais"), stop = makeButton("stop_ais",false);
  const buttons = [ai,generic,start,stop];
  const owned = ["start_ais","stop_ais","start_adsb","stop_adsb","start_ais_control","stop_ais_control","scheduler_auto","scheduler_manual","scheduler_paused"];
  global.document = {
    querySelectorAll(selector) {
      const expected = owned.map(action=>'[data-action="'+action+'"]');
      assert.deepEqual(selector.split(","),expected,"Service refresh must own only decoder and scheduler actions");
      return buttons.filter(button=>expected.includes('[data-action="'+button.action+'"]'));
    },
    querySelector(selector){return buttons.find(button=>selector==='[data-action="'+button.action+'"]')||null;}
  };
  const module = await import("data:text/javascript;base64,"+Buffer.from(services).toString("base64"));
  module.updateServiceButtons({ais:{can_start:true,can_stop:false}});
  assert.equal(ai.disabled,true);
  assert.equal(generic.disabled,true,"Pending non-service controls must stay disabled");
  assert.equal(start.disabled,false);
  assert.equal(stop.disabled,true);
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
  assert(ui.includes('heading.textContent="Active alerts"') && ui.includes('api("anomaly-action"') && ui.includes('activeAlerts(data,target,true)'), "Actionable technical alerts missing");
  assert(ui.includes('anomalyCount.addEventListener("click"'), "Alert badge navigation missing");
  const voiceSource=ui.slice(ui.indexOf("  function voiceCategory("),ui.indexOf("  function paintVoiceOverview("));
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
  const selection={epoch:1040,events:[
    {id:"m",code:"ais_course_opened",epoch:1001},
    {id:"r",code:"ais_rate_opened",epoch:1002},
    {id:"c",code:"ram_cleared",epoch:1003},
    {id:"a",code:"adsb_fields_opened",epoch:1004},
    {id:"t",code:"usb_identity_opened",epoch:1005},
    {id:"u",code:"adsb_failed",epoch:1006}]};
  assert.deepEqual(selectVoiceEvents(selection,1000,new Map(),{technical:true,recovery:true,maritime:true,aviation:true,reception:false,cleared:false}).map(e=>e.id),["t","u","m"]);
  assert.deepEqual(selectVoiceEvents(selection,1000,new Map(),{technical:false,recovery:false,maritime:false,aviation:true,reception:false,cleared:false}).map(e=>e.id),["a"]);
  const emergencyBatch={epoch:1040,events:[{id:"em",epoch:1030,code:"emergency_knrm"}]};
  assert.deepEqual(selectVoiceEvents(emergencyBatch,1000,new Map(),{emergency:false}),[]);
  assert.deepEqual(selectVoiceEvents(emergencyBatch,1000,new Map(),{emergency:true}).map(e=>e.id),["em"]);
  for(const key of ["technical","recovery","maritime","aviation","emergency","reception","cleared","remember"])assert(section.includes('id="local-ai-voice-'+key+'"'));
  assert(ui.includes('enabled:voiceRequested&&voiceCategoryFields.remember.checked'));
  assert(ui.includes('restoreVoiceIfReady(s);'));
  assert(ui.includes('voiceBaseline=data.voice.epoch'));
  assert(ui.includes('voiceEnabled?"?voice=1":""'));
  for(const id of ["voice-toggle","voice-test","voice-engine","voice-language","voice-choice","voice-volume","voice-prepare"])assert(section.includes('id="local-ai-'+id+'"'));
  const voiceURLSource=ui.slice(ui.indexOf("  function voiceAudioURL("),ui.indexOf("  function renderVoiceControls("));
  const voiceAudioURL=new Function(voiceURLSource+"\nreturn voiceAudioURL;")();
  const voiceURL=new URL(voiceAudioURL("test","piper","nl","nathalie"),"https://station.local");
  assert.equal(voiceURL.searchParams.get("voice"),"nathalie");
  assert.equal(voiceURL.searchParams.get("language"),"nl");
  assert.equal(new URL(voiceAudioURL("ais_course_opened","piper","nl","nathalie","alert-ship-opened"),"https://station.local").searchParams.get("event"),"alert-ship-opened");
  assert(ui.includes("voiceAudio.volume=Number(voiceVolume.value)/100"));
  const source = ui.slice(ui.indexOf("  function checkLabel("), ui.indexOf("  function showEvidence("));
  const makeNode = tag => ({tagName:tag.toUpperCase(), textContent:"", children:[], append(...nodes){this.children.push(...nodes);}});
  const fakeDocument = {createElement:makeNode, createTextNode:text=>({tagName:"#TEXT",textContent:text,children:[]})};
  const {renderAIAnswer:render,overviewSummary,groupOverview}=new Function("document", source + "\nreturn {renderAIAnswer,overviewSummary,groupOverview};")(fakeDocument);
  const at=Date.parse("2026-12-05T11:00:00Z");
  const healthy={status:"monitoring",observed_utc:new Date(at).toISOString(),active:[],checks:{ram:{state:"ok",presentation:"normal"}}};
  assert.equal(overviewSummary(healthy,at).state,"normal");
  const reduced={...healthy,checks:{...healthy.checks,adsb_rate:{
    state:"ok",presentation:"information",traffic_classification:"reduced_traffic",
    traffic_summary:"Reduced received air traffic · Christmas Day context."
  }}};
  assert.equal(overviewSummary(reduced,at).state,"monitoring");
  assert.equal(overviewSummary(reduced,at).counts.information,1);
  assert.match(overviewSummary(reduced,at).summary,/Christmas Day context/);
  assert.deepEqual(groupOverview(reduced,["adsb_rate"],true),["Information","monitoring"]);
  assert.equal(overviewSummary({...reduced,active:[{rule:"ram"}]},at).state,"attention");
  assert.equal(overviewSummary(reduced,at+181000).state,"unavailable");

  assert.equal(overviewSummary(healthy,at+181000).state,"unavailable");
  assert.equal(overviewSummary({...healthy,status:"paused"},at).state,"unavailable");
  assert.equal(overviewSummary({...healthy,active:[{rule:"ram"}]},at).state,"attention");
  const waiting={...healthy,checks:{...healthy.checks,ais_loop:{state:"unknown",presentation:"collecting"}}};
  assert.equal(overviewSummary(waiting,at).state,"monitoring");
  assert.deepEqual(groupOverview(waiting,["ais_loop"],true),["Collecting data","monitoring"]);
  assert.equal(overviewSummary({...healthy,checks:{ram:{state:"unknown",presentation:"unavailable"}}},at).state,"attention");
  assert.equal(overviewSummary({...healthy,checks:{ram:{state:"unknown"}}},at).state,"attention");
  const primary=section.split('<nav class="ai-subnav"')[1].split("</nav>")[0];
  assert.deepEqual([...primary.matchAll(/data-ai-view="([^"]+)"/g)].map(m=>m[1]),["overview","ask","intelligence_feed","station_memory","settings"]);
  assert(section.includes('id="local-ai-settings-view" hidden'));
  assert(section.includes('id="local-ai-assessment-panel"'));
  assert(ui.includes("function readOverview()")&&ui.includes('api("inspect",{kind:"anomaly_detection"})'));
  assert(ui.includes('view!=="settings"||!monitorPrefsReady'));
  assert(ui.includes("Checks requiring context"));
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
  {
    // Execute the real behaviour table block with both information classes.
    const block=ui.slice(ui.indexOf("    const course=data.checks?.ais_course||{};"),ui.indexOf("    const behaviour=data.manoeuvre_learning;"));
    const tables={};
    const example={name:"JAMES COOK",mmsi:"244710118",measurement:"Measured ground track",
      service_type:"Sightseeing / Tour vessel",first_report_utc:"start",confirm_report_utc:"end"};
    new Function("data","detailTable","localHealthTime",block)({status:"monitoring",checks:{
      ais_course:{manoeuvre_counts:{sightseeing_course_change:1},manoeuvre_examples:[{...example,classification:"sightseeing_course_change"}]},
      ais_loop:{manoeuvre_counts:{sightseeing_loop:1},manoeuvre_examples:[{...example,classification:"sightseeing_loop"}]}
    }},(title,headers,rows)=>{tables[title]=rows;},x=>x);
    const counts=tables["Maritime Behaviour Awareness · current observation window"];
    assert(counts.some(row=>row[0]==="Sightseeing sharp turn (information only)"&&row[1]===1));
    assert(counts.some(row=>row[0]==="Sightseeing single loop (information only)"&&row[1]===1));
    const examples=tables["Informational manoeuvre examples"];
    assert(examples.some(row=>row[1]==="Sightseeing sharp turn (information only) · Sightseeing / Tour vessel"));
    assert(examples.some(row=>row[1]==="Sightseeing single loop (information only) · Sightseeing / Tour vessel"));
  }

  {
    const block=ui.slice(ui.indexOf("    const course=data.checks?.ais_course||{};"),ui.indexOf("    const behaviour=data.manoeuvre_learning;"));
    const tables={};
    const example={name:"BLANKENBURG",mmsi:"244191618",measurement:"Observed ferry movement",
      service_type:"Inland crossing ferry",first_report_utc:"start",confirm_report_utc:"end"};
    const course={ferry_berth_turn:1,ferry_reverse:1,ferry_repeated_crossing:1};
    const motion={ferry_berth_stop:1,ferry_waiting:1};
    const labels=["Ferry turn near landing","Ferry reverse motion","Repeated ferry crossing","Ferry stop near landing","Possible ferry waiting for traffic"];
    new Function("data","detailTable","localHealthTime",block)({status:"monitoring",checks:{
      ais_course:{manoeuvre_counts:course,manoeuvre_examples:Object.keys(course).map(classification=>({...example,classification}))},
      ais_motion:{manoeuvre_counts:motion,manoeuvre_examples:Object.keys(motion).map(classification=>({...example,classification}))}
    }},(title,headers,rows)=>{tables[title]=rows;},x=>x);
    for(const label of labels){
      assert(tables["Maritime Behaviour Awareness · current observation window"].some(row=>row[0]===label&&row[1]===1),label);
      assert(tables["Informational manoeuvre examples"].some(row=>row[1]===label+" · Inland crossing ferry"),label);
    }
  }

  {
    const block=ui.slice(ui.indexOf("    const course=data.checks?.ais_course||{};"),ui.indexOf("    const behaviour=data.manoeuvre_learning;"));
    const tables={};
    const example={name:"POOLSTER",mmsi:"244710707",measurement:"Measured legs in mapped water; mapped bank / quay",
      first_report_utc:"start",confirm_report_utc:"end",classification:"mapped_waterway_turn"};
    new Function("data","detailTable","localHealthTime",block)({status:"monitoring",checks:{
      ais_course:{manoeuvre_counts:{mapped_waterway_turn:1},manoeuvre_examples:[example]}
    }},(title,headers,rows)=>{tables[title]=rows;},x=>x);
    assert(tables["Maritime Behaviour Awareness · current observation window"].some(row=>row[0]==="Possible mapped waterway turn"&&row[1]===1));
    assert(tables["Informational manoeuvre examples"].some(row=>row[1]==="Possible mapped waterway turn"));
  }

  {
    const block=ui.slice(ui.indexOf("    const course=data.checks?.ais_course||{};"),ui.indexOf("    const behaviour=data.manoeuvre_learning;"));
    const tables={};
    const example={name:"SPLASH TOURS 3",mmsi:"244005089",measurement:"Land/water context unconfirmed",
      service_type:"Amphibious vehicle",first_report_utc:"start",confirm_report_utc:"end"};
    new Function("data","detailTable","localHealthTime",block)({status:"monitoring",checks:{
      ais_course:{manoeuvre_counts:{amphibious_course_change:1},manoeuvre_examples:[{...example,classification:"amphibious_course_change"}]},
      ais_motion:{manoeuvre_counts:{amphibious_speed_drop:1},manoeuvre_examples:[{...example,classification:"amphibious_speed_drop"}]}
    }},(title,headers,rows)=>{tables[title]=rows;},x=>x);
    for(const label of ["Amphibious sharp turn (information only)","Amphibious speed drop (information only)"]){
      assert(tables["Maritime Behaviour Awareness · current observation window"].some(row=>row[0]===label&&row[1]===1),label);
      assert(tables["Informational manoeuvre examples"].some(row=>row[1]===label+" · Amphibious vehicle"),label);
    }
    assert(tables["Maritime Behaviour Awareness · current observation window"].some(row=>row[0]==="Amphibious land/water turns"&&row[1]===0));
  }

  assert(ui.includes("Possible traffic avoidance"));
  assert(ui.includes("Maritime Hazard Awareness"));
  assert(ui.includes("ai-hazard-table"));
  assert(ui.includes("local-ai-hazard-map-status"));
  assert(template.includes('id="local-ai-hazard-map-status"'));
  assert(template.includes('id="local-ai-adaptive-toggle"'));
  assert(ui.includes("enable_adaptive_coverage")&&ui.includes("disable_adaptive_coverage"));
  assert(ui.includes("with structures and land/water data"));
  assert(ui.includes("Possible passenger stop"));
  assert(ui.includes("Water taxi sharp turn (information only)"));
  assert(ui.includes("motion.manoeuvre_examples"));
  assert(ui.includes("v.service_type"));
  assert(ui.includes("Course changes producing warnings"));
  assert(ui.includes('alertButton("Normal place"+suffix,"normal_place",event,!choices.place,index,reasons.place)'));
  assert(ui.includes('alertButton("Normal ship"+suffix,"normal_ship",event,!choices.ship,index,reasons.ship)'));
  assert(ui.includes('normal_manoeuvre_scope==="ship"'));
  assert(template.includes('id="local-ai-ship-approvals"'));
  assert(ui.includes('geographyAction("forget_ship_manoeuvre",v.id)'));
  {
    const source=ui.slice(ui.indexOf("  function manoeuvreAction("),ui.indexOf("  function paintAlertFeedback("));
    const {learningChoices,alertActionHint}=new Function(source+"\nreturn {learningChoices,alertActionHint};")();
    const vessel={name:"WATER SUPPLY",manoeuvre_sample:{profile:"cargo",turn_deg:100},manoeuvre_approach_cog:90,manoeuvre_geo_cell:[51901,4301]};
    const event={rule:"ais_course",local_vessels:[vessel],learning_unavailable:[{ship:null,place:null}]};
    assert.deepEqual(learningChoices(event,vessel),{ship:true,place:true});
    assert(alertActionHint("normal_place",event,0).includes("3 similar examples"));
    assert(alertActionHint("normal_ship",event,0).includes("here or elsewhere"));
    assert.deepEqual(learningChoices({...event,rule:"ais_motion",learning_unavailable:[{ship:null,place:"Speed-drop learning is ship-specific."}]},vessel),{ship:true,place:false});
    assert.deepEqual(learningChoices({...event,learning_unavailable:[{ship:"No measured manoeuvre sample was retained.",place:"No measured manoeuvre sample was retained."}]},vessel),{ship:false,place:false});
    assert.deepEqual(learningChoices({...event,learning_unavailable:[{ship:null,place:"Approach course was not retained."}]},vessel),{ship:true,place:false});
    assert.deepEqual(learningChoices(event,{name:"WATER SUPPLY"}),{ship:false,place:false});
  }
  {
    const source=ui.slice(ui.indexOf("  function openingAlertSummary("),ui.indexOf("  function activeAlerts("));
    const {openingAlertSummary,compactVesselMeasurement}=new Function(source+"\nreturn {openingAlertSummary,compactVesselMeasurement};")();
    assert.equal(openingAlertSummary({detail:"Course change observed. Informational context: 0 ferries, 3 taxis."}),"Course change observed.");
    assert.equal(compactVesselMeasurement({measurement:"COG 27.3 -> 187.3 -> 170.2 deg; change 160.0 deg; SOG 4.9/7.2/8.0 kn; no corroborated manoeuvre context"}),"Course change 160.0° · Speed 4.9 → 8.0 kn");
    assert(compactVesselMeasurement({measurement:"COG 27.3 -> 187.3 -> 170.2 deg; change 160.0 deg; SOG 4.9/7.2/8.0 kn; independent AIS inconsistency"}).includes("AIS inconsistency"));
    assert(!ui.includes("details.open=!compact"));
    assert(ui.includes('detailLine("At opening: "+event.detail)'));
  }
  {
  const replaySource=ui.slice(ui.indexOf("  function manoeuvreReplay("),ui.indexOf("  let replayObservation="));
  const {manoeuvreReplay,replayAvailability}=new Function(replaySource+"\nreturn {manoeuvreReplay,replayAvailability};")();
  const first=1796394000000,confirm=first+120000;
  const vessel={mmsi:"244123456",first_report_utc:new Date(first).toISOString(),confirm_report_utc:new Date(confirm).toISOString(),manoeuvre_sample:{cell:[10380,860]}};
  const link=manoeuvreReplay(vessel,confirm+1000,"http://station.local:8080/");
  const target=new URL(link.url);
  assert.equal(target.origin,"http://station.local:8119");
  assert.equal(target.searchParams.get("zoom"),"16","close-up replay starts two zoom levels closer");
  const savedLink=new Function("globalThis",replaySource+"\nreturn manoeuvreReplay;")({
    localStorage:{getItem:key=>{assert.equal(key,"sdrcc.mapLab.vesselLabels");return '{"mode":"selected"}';}}});
  assert.equal(new URL(savedLink(vessel,confirm+1000,"http://station.local:8080/").url)
    .searchParams.get("sdrccReplayLabels"),"selected");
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
  const received=20000,port=8121;
  const observe=(data)=>({received,data:{...data,port}});
  const bounds={now:confirm/1000+120,oldest:first/1000-1800,newest:confirm/1000+120};
  assert.deepEqual(replayAvailability(confirm,port,observe(bounds),received),{state:"available",minutes:58});
  assert.equal(replayAvailability(confirm,port,null,received).state,"checking");
  assert.equal(replayAvailability(confirm,port,{received,data:null},received).state,"api_unavailable");
  assert.equal(replayAvailability(confirm,8122,observe(bounds),received).state,"api_unavailable");
  assert.equal(replayAvailability(confirm,port,observe(bounds),received+36000).state,"checking");
  assert.equal(replayAvailability(confirm,port,observe({...bounds,oldest:confirm/1000+1}),received).state,"history_unavailable");
  assert.equal(replayAvailability(confirm,port,observe({...bounds,oldest:0,newest:0}),received).state,"history_unavailable");
  assert.equal(replayAvailability(confirm,port,observe({...bounds,now:confirm/1000+3600,newest:confirm/1000+3600}),received).state,"expired");
  assert.equal(replayAvailability(confirm,port,observe({...bounds,now:confirm/1000+3599,newest:confirm/1000+3599}),received+1000).state,"expired");
  // Actual short post-restart timeline reported by the station.
  assert.equal(replayAvailability(1796462789000,8121,observe({now:1796466406,oldest:1796464927,newest:1796466406}),received).state,"expired");
  assert.equal(replayAvailability(1796464000000,8121,observe({now:1796466406,oldest:1796464927,newest:1796466406}),received).state,"history_unavailable");
  assert.equal(replayAvailability(1796465000000,8121,observe({now:1796466406,oldest:1796464927,newest:1796466406}),received).state,"available");
  assert(ui.includes('api("replay-status")')&&ui.includes("await refreshReplayAvailability(true)")&&ui.includes("tab.location.replace(plan.url)"));
  assert(ui.includes("appendReplayActions(actions,event)")&&ui.includes("appendReplayActions(actions,entry)"));
  const ruleSource=ui.slice(ui.indexOf("  function vesselReplayRule("),ui.indexOf("  function appendReplayActions("));
  const vesselReplayRule=new Function(ruleSource+"\nreturn vesselReplayRule;")();
  for(const rule of ["ais_motion","ais_course","ais_loop","ais_consistency","ais_persistent_turn","ais_erratic_course","ais_land_track","ais_structure_contact","ais_vessel_contact"])assert(vesselReplayRule(rule));
  assert(!vesselReplayRule("ais_density"));
  assert(ui.includes("vesselReplayRule(event.rule)")&&ui.includes("vesselReplayRule(entry.rule)"));
  const speedVessel={mmsi:vessel.mmsi,first_report_utc:vessel.first_report_utc,confirm_report_utc:vessel.confirm_report_utc,measurement:"SOG 8.4 -> 0.3 -> 0.3 kn; speed reduction 96.4%"};
  const speedURL=new URL(manoeuvreReplay(speedVessel,confirm+1000,"http://station.local:8080/",8121).url);
  assert.equal(speedURL.searchParams.get("sdrccReplayMmsi"),speedVessel.mmsi);
  assert.equal(speedURL.searchParams.get("sdrccReplayFirst"),String(first/1000));
  assert.equal(speedURL.searchParams.get("sdrccReplayConfirm"),String(confirm/1000));
  const plugin=fs.readFileSync(path.join(root,"dashboard/static/mobile/atis-highlight.pjs"),"utf8");
  // Source/Web/PluginStore.cpp accepts only plugin API headers 3..5.
  // The bridge uses API 5; its own revision belongs in the description.
  const header=JSON.parse(plugin.split("\n")[0].slice(2));
  assert.equal(header.version,5,"AIS-Catcher rejects plugin headers outside its supported API versions");
  const helpers=plugin.slice(plugin.indexOf("  function readReplayRequest("),plugin.indexOf("  // Capture before the upstream"));
  const {readReplayRequest,replayPlan,replayHasVessel,replayLabelMode}=new Function(helpers+"\nreturn {readReplayRequest,replayPlan,replayHasVessel,replayLabelMode};")();
  const request=readReplayRequest(target.search);
  assert.equal(request.mmsi,vessel.mmsi);
  assert.equal(replayLabelMode(request,{labels_active_only:true,show_labels:"always"}),"selected");
  assert.equal(replayLabelMode(request,{labels_active_only:false,show_labels:"never"}),"off");
  assert.equal(replayLabelMode(request,{show_labels:"dynamic"}),"selected");
  assert.equal(replayLabelMode(request,{show_labels:"always"}),"all");
  assert.equal(replayLabelMode({...request,labels:"selected"},{show_labels:"dynamic"}),"selected");
  assert.equal(replayLabelMode({...request,labels:"off"},{show_labels:"dynamic"}),"off");
  assert.equal(replayLabelMode({...request,labels:"invalid"},{show_labels:"dynamic"}),"selected");
  assert.equal(replayLabelMode({...request,labels:"all"},{show_labels:"dynamic"}),"all");
  assert.equal(readReplayRequest("?sdrccReplayMmsi=invalid"),null);
  const info={oldest:first/1000-1800,newest:confirm/1000+120,now:confirm/1000+120,block:600,point_format:2};
  const plan=replayPlan(request,info);
  assert.equal(plan.at,first/1000-300);
  assert.equal(plan.clipped,false);
  assert.equal(replayPlan(request,{...info,oldest:first/1000-100}).clipped,true);
  assert.throws(()=>replayPlan(request,{...info,oldest:confirm/1000+1}),/History unavailable/);
  assert.throws(()=>replayPlan(request,{...info,oldest:0,newest:0}),/History unavailable/);
  assert.throws(()=>replayPlan(request,{...info,now:confirm/1000+3600}),/expired/);
  assert.equal(replayHasVessel({},request),false);
  assert.equal(replayHasVessel({[request.mmsi]:[[51.9,4.3,first/1000,confirm/1000,40]]},request),true);
  assert(plugin.includes("actions.replaySeek(null,{},scrub)")&&plugin.includes("AISCatcher.settings.center_point=request.mmsi"));
  // Exercise the real historical ring controller with native-style OL
  // layers and a replay marker. A matching live ship is deliberately present.
  {
    let now=1000, tick=null, cleared=0, visible=true, loading=false, overlay, zoom=14, zoomWrites=0, allLabels=false;
    const lifecycle=new Map();
    class Point{
      constructor(xy){this.xy=xy;}
      getType(){return "Point";}
      getCoordinates(){return this.xy;}
      setCoordinates(xy){this.xy=xy;}
    }
    class Feature{
      constructor({geometry}){this.geometry=geometry;}
      getGeometry(){return this.geometry;}
      setStyle(style){this.style=style;}
    }
    class Source{
      constructor(){this.rows=[];}
      getFeatures(){return this.rows.slice();}
      hasFeature(f){return this.rows.includes(f);}
      addFeature(f){this.rows.push(f);}
      clear(){this.rows=[];}
    }
    const map={getLayers(){return {getArray:()=>layers};},
      getView(){return {getZoom:()=>zoom,setZoom:value=>{zoom=value;zoomWrites++;}};}};
    class Layer{
      constructor({source,visible=true}){this.source=source;this.visible=visible;}
      getSource(){return this.source;}
      getVisible(){return this.visible;}
      setVisible(value){this.visible=value;}
      setOpacity(value){this.opacity=value;}
      getMapInternal(){return map;}
    }
    class Style{constructor(opts){Object.assign(this,opts);}}
    const fakeOl={Feature,geom:{Point},source:{Vector:Source},layer:{Vector:Layer},
      style:{Style,Circle:Style,Stroke:Style,Text:Style,Fill:Style}};
    const liveSource=new Source(),historySource=new Source();
    const live=new Feature({geometry:new Point([90,91])});
    live.get=()=>vessel.mmsi;liveSource.addFeature(live);
    const historical=new Feature({geometry:new Point([10,20])});
    historical.replayMmsi=Number(vessel.mmsi);
    historical.get=key=>key==="name"?"HISTORICAL SHIP":null;
    historySource.addFeature(historical);
    const nativeLayer=new Layer({source:historySource});
    const layers=[new Layer({source:liveSource}),nativeLayer];
    const api={addOverlayLayer(name,layer){assert.equal(name,"SDRCC Replay Highlight");overlay=layer;layers.push(layer);}};
    const win={setInterval(fn,ms){assert.equal(ms,150);tick=fn;return 7;},
      clearInterval(id){assert.equal(id,7);cleared++;},
      addEventListener(name,fn){lifecycle.set(name,fn);},removeEventListener(name){lifecycle.delete(name);}};
    const bar={classList:{contains(name){return name==="visible"?visible:name==="loading"?loading:false;}}};
    const ring=new Function("ol","AISCatcher","window","Date",helpers+"\nreturn startReplayHighlight;")(fakeOl,api,win,{now:()=>now});
    const advance=(ms=150)=>{now+=ms;tick();};
    const labelButton={getAttribute:key=>{assert.equal(key,"aria-pressed");return String(allLabels);}};
    ring(bar,vessel.mmsi,"selected",labelButton);
    assert.equal(zoom,16);
    assert.equal(zoomWrites,1);
    const coords=()=>overlay.getSource().getFeatures()[0]?.getGeometry().getCoordinates();
    assert.deepEqual(coords(),[10,20]);
    const text=()=>overlay.getSource().getFeatures()[0]?.style.find(style=>style.text)?.text.text;
    assert.equal(text(),"HISTORICAL SHIP","selected replay name comes from historical feature");
    allLabels=true;advance();
    assert.equal(text(),undefined,"native all-label override must not duplicate selected label");
    allLabels=false;advance();assert.equal(text(),"HISTORICAL SHIP");
    zoom=15;advance();assert.equal(zoom,15);assert.equal(zoomWrites,1,"do not override operator zoom during replay");
    assert(overlay.getVisible());
    assert.equal(overlay.getSource().getFeatures().length,1);
    const firstRadius=overlay.getSource().getFeatures()[0].style[1].image.radius;
    historical.getGeometry().setCoordinates([12,23]);advance();
    assert.deepEqual(coords(),[12,23],"follow interpolated historical coordinates");
    assert.notEqual(overlay.getSource().getFeatures()[0].style[1].image.radius,firstRadius);
    advance();assert.deepEqual(coords(),[12,23],"paused replay retains highlight");
    loading=true;advance();assert.equal(coords(),undefined);assert(!overlay.getVisible());
    loading=false;advance();assert.deepEqual(coords(),[12,23]);
    historySource.clear();advance(600);
    assert.equal(coords(),undefined,"must never use live AIS position");
    assert(!overlay.getVisible());
    const other=new Feature({geometry:new Point([80,81])});other.replayMmsi=244000000;
    historySource.addFeature(other);advance(600);assert.equal(coords(),undefined);
    historySource.addFeature(historical);advance(600);assert.deepEqual(coords(),[12,23]);
    nativeLayer.setVisible(false);advance();assert.equal(coords(),undefined);
    nativeLayer.setVisible(true);advance(600);assert.deepEqual(coords(),[12,23]);
    visible=false;advance();assert.equal(coords(),undefined);assert(!overlay.getVisible());
    assert.equal(cleared,1);assert.equal(lifecycle.size,0);
    advance(600);assert.equal(coords(),undefined,"closed replay cannot revive ring");
  }
  assert(plugin.includes("startReplayHighlight(bar,request.mmsi,labelMode,labels)"));
  assert(plugin.includes('replayLabelMode(request,AISCatcher.settings)'));
  assert(plugin.includes('(labelMode==="all")'));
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
