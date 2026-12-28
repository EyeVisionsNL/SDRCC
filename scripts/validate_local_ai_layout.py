#!/usr/bin/env python3
"""Render the actual Intelligence HTML/CSS in headless Chrome, without RF or AI."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = (ROOT / "dashboard/templates/index.html").read_text()
SECTION = TEMPLATE.split('<section class="tab-page" id="tab-intelligence">', 1)[1].split('<script defer src="{{ url_for(\'static\', filename=\'js/local_ai.js\') }}', 1)[0]
CHROME = next((p for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser") if (p := shutil.which(name))), None)
assert CHROME, "Headless Chrome required for layout regression"

styles = []
for name in re.findall(r'href="/static/css/([^?"\s]+)(?:\?[^"]*)?"', TEMPLATE):
    css = ROOT / "dashboard/static/css" / name
    assert css.is_file(), name
    styles.append(f'<link rel="stylesheet" href="{css.as_uri()}">')

JS = """
const by = id => document.getElementById(id);
const assert = (condition, message) => { if (!condition) throw Error(message); };
const rect = node => node.getBoundingClientRect();
try {
    const ai = by("tab-intelligence"), answer = by("local-ai-answer");
    const source = by("local-ai-evidence"), settings = document.querySelector(".ai-settings");
    const chat = document.querySelector(".ai-chat");
    const overview=by("local-ai-overview"),settingsView=by("local-ai-settings-view");
    assert(!overview.hidden && by("local-ai-ask-view").hidden && settingsView.hidden,"Overview must be default");
    assert(document.documentElement.scrollWidth <= innerWidth+2,"Overview horizontal overflow");
    const mainNav=[...ai.querySelectorAll(".ai-subnav [data-ai-view]")];
    assert(mainNav.map(b=>b.dataset.aiView).join(",")==="overview,ask,intelligence_feed,station_memory,settings","Five primary views required");
    assert(by("local-ai-overview-hero").getBoundingClientRect().height>0,"Overview summary missing");
    assert(!ai.querySelector(".ai-more-analyses").open,"Extra analyses must be collapsed");
    overview.hidden=true;by("local-ai-ask-view").hidden=false;
    for (const b of ai.querySelectorAll("button,textarea,select")) b.disabled = false;
    by("local-ai-status").textContent = "Model and engine installed. · 15.4 GiB RAM · 9.1 GiB available · x86_64";
    by("local-ai-badge").textContent = "ENABLED";
    by("local-ai-toggle").textContent = "Disable Local AI";
    answer.textContent = Array.from({length: 7}, (_, i) => "Reception result " + (i + 1) + ": validated observations from the selected period.").join("\\n");
    source.hidden = false;
    assert(!source.open, "Evidence must be collapsed by default");
    assert(getComputedStyle(by("local-ai-transfer")).display === "none", "Inactive download should not occupy space");
    assert(getComputedStyle(by("local-ai-install")).display === "none", "Hidden install button occupies space");
    assert(by("local-ai-conversation").hidden, "Conversation starts hidden");
    assert(rect(by("local-ai-new-chat")).height <= 38,"New Chat button too tall");
    assert(rect(by("local-ai-send")).height <= 38, "Ask button too tall");
    assert(rect(by("local-ai-send")).width < 150, "Ask button too wide");
    assert(rect(answer).top < innerHeight * .78, "Answer begins below usable viewport: " + rect(answer).top + " / " + innerHeight);
    assert(rect(answer).top < rect(source).top, "Source data precedes answer");
    assert(answer.scrollHeight <= answer.clientHeight + 2, "Typical answer needs internal scrolling");
    assert(settingsView.hidden && rect(settings).height===0,"Model settings must not occupy Ask AI");
    if(innerWidth>850) assert(rect(answer).bottom<=innerHeight,"Typical desktop answer below fold");
    assert(document.documentElement.scrollWidth <= innerWidth + 2, "Horizontal overflow");
    const maritimeField=by("local-ai-chat-maritime-field");
    assert(maritimeField.hidden, "AIS chat radius must start hidden");
    assert([...by("local-ai-chat-maritime-radius").options].map(o=>o.value).join(",")==="10,25,50,100", "AIS chat radius options");
    assert(by("local-ai-chat-maritime-radius").value==="25","AIS chat default radius");
    maritimeField.hidden=false;
    assert(document.documentElement.scrollWidth <= innerWidth+2,"AIS radius horizontal overflow");
    maritimeField.hidden=true;
    source.querySelector("summary").click();
    assert(source.open, "Evidence cannot be expanded");
    const observer = by("local-ai-inspect-view");
    assert(observer.hidden && getComputedStyle(observer).display === "none", "Observer must not enlarge Ask AI");
    const navButtons=mainNav;
    assert([...by("local-ai-detail-select").options].length===11,"Existing analysis views must remain reachable");
    assert(parseFloat(getComputedStyle(navButtons[0]).borderTopWidth) >= 2, "Intelligence tab border too thin");
    const activeFill=getComputedStyle(navButtons[0]).backgroundImage;
    navButtons[0].setAttribute("aria-pressed","false");
    assert(getComputedStyle(navButtons[0]).backgroundImage !== activeFill, "Selected Intelligence tab not visually distinct");
    navButtons[0].setAttribute("aria-pressed","true");
    by("local-ai-ask-view").hidden = true;
    observer.hidden = false;
    const assessment=by("local-ai-assessment-panel");
    assert(!assessment.open,"Empty AI assessment must be collapsed");
    assessment.open=true;
    assert(rect(by("local-ai-inspect-answer")).top < innerHeight * .85, "Observer answer starts too low");
    assert(document.documentElement.scrollWidth <= innerWidth + 2, "Observer horizontal overflow");
    assert(by("local-ai-feed-category-field").hidden, "Feed filter must start hidden");
    by("local-ai-feed-category-field").hidden=false;
    assert(document.documentElement.scrollWidth <= innerWidth+2,"Feed filter horizontal overflow");
    by("local-ai-feed-category-field").hidden=true;
    assert(by("local-ai-mission-period-field").hidden, "Mission filter must start hidden");
    assert(ai.querySelector('[data-ai-view="reception_performance"]') && ai.querySelector('[data-ai-view="mission_analyst"]'), "Missing historical views");
    by("local-ai-mission-period-field").hidden = false;
    assert(rect(by("local-ai-inspect-answer")).top < innerHeight * .85, "Mission answer starts too low");
    assert(by("local-ai-memory-tools").hidden, "Memory controls leak into other views");
    assert(ai.querySelector('[data-ai-view="aviation"]') && ai.querySelector('[data-ai-view="station_memory"]'), "Missing new views");
    by("local-ai-mission-period-field").hidden = true;
    by("local-ai-memory-tools").hidden = false;
    assert(!by("local-ai-memory-form").open, "Note editor must be collapsed");
    assert(rect(by("local-ai-inspect-answer")).top < innerHeight * .85, "Memory answer starts too low");
    assert(document.documentElement.scrollWidth <= innerWidth + 2, "Memory horizontal overflow");
    assert(settingsView.hidden && rect(by("local-ai-anomaly-settings")).height===0,"Monitor settings leak into other views");
    assert(ai.querySelector('[data-ai-view="anomaly_detection"]'), "Missing anomaly view");
    by("local-ai-memory-tools").hidden = true;
    observer.hidden=true;settingsView.hidden=false;
    const management=ai.querySelector(".ai-management-card"),monitor=ai.querySelector(".ai-monitor-card"),voice=ai.querySelector(".ai-voice-card");
    const geography=by("local-ai-maritime-geography"),resources=by("local-ai-resource-usage"),marine=by("marine-asr-settings");
    const cards=[management,monitor,geography,voice,marine,resources].filter(Boolean);
    assert(cards.every(card=>card.tagName==="DETAILS"&&card.parentElement===settingsView&&card.querySelector(":scope > summary")),"Each settings group must be an independent disclosure");
    assert(cards.every(card=>card.open===(card===resources)),"Initial settings view must be compact, with Resource Usage visible");
    assert(geography.parentElement===settingsView&&!management.contains(geography),"Maritime Intelligence must have its own section");
    for(let i=1;i<cards.length;i++)assert(rect(cards[i]).top>=rect(cards[i-1]).bottom,"Settings sections out of order or overlapping");
    for(const card of cards)assert(Math.abs(rect(card).width-rect(settingsView).width)<2,"Settings sections must span the page");
    assert(rect(by("local-ai-geography-toggle")).height===0,"Collapsed map controls leak");
    assert(rect(by("local-ai-anomaly-settings")).height===0,"Collapsed monitoring controls leak");
    const closedHeight=rect(geography).height;
    geography.querySelector("summary").click();
    assert(geography.open&&rect(geography).height>closedHeight&&rect(by("local-ai-geography-toggle")).height>0,"Map section must open in place");
    geography.querySelector("summary").click();
    assert(!geography.open&&rect(geography).height===closedHeight,"Map section must collapse without reserving space");
    for(const card of cards)card.open=true;
    for(let i=1;i<cards.length;i++)assert(rect(cards[i]).top>=rect(cards[i-1]).bottom,"Expanded settings sections overlap");
    assert(rect(by("local-ai-anomaly-settings")).height>0&&rect(by("local-ai-voice-settings")).height>0,"Monitoring and voice controls unreachable");
    assert(rect(by("local-ai-threads")).height>0&&management.contains(by("local-ai-threads")),"AI model settings must be grouped with management");
    const engines=[...resources.querySelectorAll(".ai-resource-engine")];
    assert(engines.length===3,"All three resource groups must remain visible");
    assert(by("local-ai-resource-asr-peak-gpu") && rect(by("local-ai-resource-asr-peak-gpu")).width>0,"Marine Speech GPU metric missing");
    assert(by("local-ai-resource-asr-peak-gpu-bar").hidden,"Unavailable GPU must not show a zero bar");
    if(innerWidth>850){
      assert(rect(engines[1]).left>=rect(engines[0]).right&&rect(engines[2]).left>=rect(engines[1]).right,"Desktop resource groups must be side by side");
    }else{
      assert(rect(engines[1]).top>=rect(engines[0]).bottom&&rect(engines[2]).top>=rect(engines[1]).bottom,"Mobile resource groups must stack");
    }
    if(marine){
      by("marine-asr-regional-details").open=true;
      assert(rect(resources).top>=rect(marine).bottom,"Expanded vocabulary must push resource section down");
      by("marine-asr-regional-details").open=false;
    }
    for(const panel of [management,monitor,voice,geography,resources,by("local-ai-panel"),overview,observer]){
        const corner=getComputedStyle(panel,"::after");
        assert(corner.content==='""' && corner.width==="53px" && corner.height==="31px" && corner.top==="0px" && corner.right==="0px" && corner.backgroundImage.includes("radial-gradient"),"Missing shared SDRCC corner accent");
        assert(corner.pointerEvents==="none" && corner.borderTopRightRadius==="8px","Corner must not intercept controls or overflow");
    }
    by("local-ai-voice-choice-field").hidden=false;
    by("local-ai-voice-prepare").hidden=false;
    by("local-ai-voice-credit").hidden=false;
    by("local-ai-voice-prepare-status").textContent="Ready · cached offline audio.";
    assert(rect(by("local-ai-voice-engine")).width>0 && rect(by("local-ai-voice-choice")).width>0,"Voice selector hidden");
    assert(rect(by("local-ai-voice-toggle")).right<=rect(voice).right+1,"Voice toggle outside card");
    assert(document.documentElement.scrollWidth <= innerWidth + 2, "Settings horizontal overflow");
    settingsView.hidden=true;observer.hidden=false;
    assert(rect(by("local-ai-inspect-answer")).top < innerHeight * .85, "Anomaly assessment starts too low");
    assert(by("local-ai-briefing-date-field").hidden, "Briefing selector leaks into other views");
    assert(ai.querySelector('[data-ai-view="daily_briefing"]'), "Missing briefing view");
    assert(settingsView.hidden,"Settings must remain hidden in analyses");
    by("local-ai-briefing-date-field").hidden = false;
    assert(rect(by("local-ai-inspect-answer")).top < innerHeight * .85, "Briefing assessment starts too low");
    assert(document.documentElement.scrollWidth <= innerWidth + 2, "Briefing horizontal overflow");
    assert(by("local-ai-advisor-hours-field").hidden, "Advisor selector leaks into other views");
    assert(ai.querySelector('[data-ai-view="mission_advisor"]'), "Missing advisor view");
    by("local-ai-briefing-date-field").hidden = true;
    by("local-ai-advisor-hours-field").hidden = false;
    assert(rect(by("local-ai-inspect-answer")).top < innerHeight * .85, "Advisor assessment starts too low");
    assert(document.documentElement.scrollWidth <= innerWidth + 2, "Advisor horizontal overflow");
    assert(by("local-ai-rf-tools").hidden, "RF controls leak into other views");
    assert(ai.querySelector('[data-ai-view="rf_optimization"]'), "Missing RF view");
    by("local-ai-advisor-hours-field").hidden = true;
    by("local-ai-rf-tools").hidden = false;
    assert(!by("local-ai-rf-form").open, "RF editor must start collapsed");
    assert(rect(by("local-ai-inspect-answer")).top < innerHeight * .85, "RF assessment starts too low");
    assert(document.documentElement.scrollWidth <= innerWidth + 2, "RF horizontal overflow");
    document.body.dataset.result = "PASS";
} catch (error) {
    document.body.dataset.result = "FAIL";
    document.body.dataset.error = error.message;
}
"""
with tempfile.TemporaryDirectory() as temp:
    fixture = Path(temp) / "intelligence.html"
    fixture.write_text('<!doctype html><html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">' + "".join(styles) + '</head><body><div style="height:180px"></div><main><section class="tab-page active" id="tab-intelligence">' + SECTION + '</main><script>' + JS + '</script></body></html>')
    for width, height in ((1649, 928), (1280, 800), (600, 900)):
        run = subprocess.run([CHROME, "--headless", "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu", "--allow-file-access-from-files", "--no-first-run", f"--window-size={width},{height}", "--dump-dom", fixture.as_uri()], capture_output=True, text=True, timeout=30)
        result = re.search(r'<body[^>]*>', run.stdout)
        assert run.returncode == 0 and result and 'data-result="PASS"' in result.group(0), (width, height, result.group(0) if result else run.stderr[-1500:])
        print(f"PASS: {width}x{height} Intelligence layout")


# Run the real navigation/controller with only local, deterministic mock API
# responses. This exercises the event handlers rather than only CSS geometry.
CONTROLLER_MOCK = """
const by=id=>document.getElementById(id);
window.addEventListener("error",event=>{document.body.dataset.controllerError=event.message;});
const assert=(ok,message)=>{if(!ok)throw Error(message);};
const enabledStatus={enabled:true,installed:true,busy:false,installing:false,has_assets:true,
    max_threads:4,ram_gib:15,available_gib:9,architecture:"x86_64",runtime_state:"standby",
    settings:{threads:2,max_tokens:384,address_space_gib:7,device:"auto"},voice:{ready:[]},
    gpu:{ready:true,accessible:true,detected:true,profile:{name:"Intel UHD 730",offloaded_layers:12,tokens_per_second:7.3}},
    last_inference:{state:"ok",elapsed_seconds:5,backend:"vulkan"}};
const current={kind:"anomaly_detection",status:"monitoring",observed_utc:new Date().toISOString(),
    enabled:true,mqtt:false,auto_analysis:true,auto_recovery:false,auto_ais_recovery:true,
    active:[],history:[],checks:{
      ram:{title:"Available RAM",state:"ok",presentation:"normal",detail:"9 GiB",consecutive:3},
      ais_loop:{title:"AIS possible circular movement",state:"unknown",presentation:"collecting",detail:"Waiting for sufficient distinct fresh reports",consecutive:0},
      ais_density:{title:"AIS received traffic density",state:"unknown",presentation:"unavailable",detail:"Missing valid data",consecutive:0},
      ais_course:{title:"AIS abrupt reported course change",state:"ok",presentation:"normal",detail:"Known course manoeuvre",consecutive:1,known_count:1}
    },
    maritime_geography:{enabled:false,status:"off",points:0,retry_seconds:0,adaptive:{enabled:false,active:false,state:"off",observed:0,selected:0,limit:16,ready:0,points:0,failed:0,retry_seconds:0}},
    manoeuvre_learning:{status:"ok",approvals:4,capacity:5250,required:3,geographic_zones:3,learned_zones:1,
      ship_approval_count:1,ship_capacity:250,ship_approvals:[{id:"saved-ship:0",name:"WATER SUPPLY",mmsi:"244555555",rule:"ais_motion",profile:"cargo",turn_deg:0,max_sog_knots:8,drop_seconds:60,confirm_utc:new Date().toISOString()}],recent:[{
      name:"TEST TOUR",mmsi:"244123456",rule:"ais_course",profile:"passenger",turn_deg:100,max_sog_knots:8,
      support:3,confirm_utc:new Date().toISOString()}]}};
const testVessel={name:"TEST CARGO",mmsi:"123456789",measurement:"COG changed 120 degrees",
    first_report_utc:new Date(Date.now()-120000).toISOString(),confirm_report_utc:new Date(Date.now()-60000).toISOString(),
    manoeuvre_sample:{profile:"cargo",cell:[10380,860],turn_deg:120,max_sog_tenths:80},manoeuvre_approach_cog:0,manoeuvre_geo_cell:[51900,4300]};
const openEpisode={id:"open-test",rule:"ais_course",title:"AIS abrupt reported course change",timestamp:new Date().toISOString(),detail:"Confirmed course change. Informational context: 0 ferries, 3 taxis.",transition:"opened",local_vessels:[testVessel],learning_unavailable:[{ship:null,place:null}]};
const oldEpisode={...openEpisode,id:"closed-test",timestamp:new Date(Date.now()-180000).toISOString(),transition:"cleared"};
current.checks.ais_course.known_examples=[{...testVessel,name:"TEST TOUR",mmsi:"244123456",
  manoeuvre_sample:{profile:"passenger"},approval_count:3}];
const requests=[],openedReplay=[];
let replayHistoryAvailable=true;
let popupCalls=0;
window.open=()=>({opener:window,closed:false,close(){this.closed=true;},location:{replace(url){openedReplay.push(url);}}});
window.confirm=window.prompt=()=>{popupCalls++;throw Error("Unexpected browser confirmation popup");};
window.fetch=async (url,options={})=>{
    const route=String(url).split("/api/local-ai/")[1],body=options.body?JSON.parse(options.body):null;
    requests.push([route,body]);
    let response;
    if(route==="status")response=enabledStatus;
    else if(route==="settings"){enabledStatus.settings={...body};response={settings:enabledStatus.settings};}
    else if(route==="resources")response={ram_bytes:16*1024**3,asr:{active:false,last_peak:{cpu_percent:12.3,rss_bytes:1024**2,gpu_percent:87.5}}};
    else if(route==="anomaly-status")response={enabled:true,active_count:0,status:"monitoring"};
    else if(route==="inspect"&&body.kind==="anomaly_detection")response={evidence:current};
    else if(route==="anomaly-settings"){Object.assign(current,body);response={evidence:current};}
    else if(route==="anomaly-action"&&["enable_maritime_zones","disable_maritime_zones","refresh_maritime_zones"].includes(body.action)){
      const adaptive=current.maritime_geography.adaptive;
      if(body.action==="disable_maritime_zones")current.maritime_geography={enabled:false,status:"off",points:0,saved_points:386,cache_available:true,retry_seconds:0};
      else if(body.action==="enable_maritime_zones")current.maritime_geography={enabled:true,status:"cached",points:386,saved_points:386,cache_available:true,retry_seconds:current.maritime_geography.cache_available?3000:0};
      else current.maritime_geography={enabled:true,status:"cached",points:386,saved_points:386,cache_available:true,retry_seconds:3600,error:"Provider unavailable",hazards:{states:{structures:"ready",areas:"failed"},counts:{structures:89,areas:0},errors:{areas:"Map provider timed out"},area_download_pending:true,area_parts_saved:2,area_parts_total:4,retry_seconds:3600}};
      current.maritime_geography.adaptive={...adaptive,active:current.maritime_geography.enabled&&adaptive.enabled,state:adaptive.enabled?(current.maritime_geography.enabled?"learning":"paused"):"off"};
      response={evidence:current};
    }
    else if(route==="anomaly-action"&&["enable_adaptive_coverage","disable_adaptive_coverage"].includes(body.action)){
      const enabled=body.action==="enable_adaptive_coverage";
      current.maritime_geography.adaptive={...current.maritime_geography.adaptive,enabled,active:enabled,state:enabled?"learning":"off",observed:enabled?4:0,selected:enabled?2:0,ready:enabled?1:0};
      response={evidence:current};
    }
    else if(route==="anomaly-action"&&body.action==="forget_ship_manoeuvre"){
      assert(current.manoeuvre_learning.ship_approvals.some(v=>v.id===body.approval_id),"Wrong ship approval ID");
      current.manoeuvre_learning.ship_approvals=current.manoeuvre_learning.ship_approvals.filter(v=>v.id!==body.approval_id);
      current.manoeuvre_learning.ship_approval_count=current.manoeuvre_learning.ship_approvals.length;
      current.manoeuvre_learning.approvals--;
      response={evidence:current};
    }
    else if(route==="anomaly-action"&&body.action==="clear_manoeuvre_learning"){
      assert(body.confirmation==="CLEAR BEHAVIOUR","Missing behaviour reset confirmation");
      current.manoeuvre_learning={...current.manoeuvre_learning,approvals:0,geographic_zones:0,learned_zones:0,recent:[],ship_approvals:[],ship_approval_count:0};
      current.checks.ais_course.known_count=0;current.checks.ais_course.known_examples=[];
      response={evidence:current};
    }
    else if(route==="anomaly-action"&&body.action==="recheck"){response={evidence:current};}
    else if(route==="anomaly-action"){
      const event=current.active.find(e=>e.id===body.id);
      if(!event)throw Error("Incorrect episode");
      if(body.action==="acknowledge")event.acknowledged_at=new Date().toISOString();
      if(["normal_manoeuvre","normal_place","normal_ship"].includes(body.action)){
        const v=event.local_vessels[body.index],scope=body.action==="normal_place"?"place":body.action==="normal_ship"?"ship":"legacy";
        v.normal_manoeuvre_at=new Date().toISOString();v.normal_manoeuvre_scope=scope;
        current.manoeuvre_feedback="saved";current.manoeuvre_feedback_scope=scope;
        if(scope==="place")current.manoeuvre_geo_feedback_count=1;
        if(scope==="ship"){
          current.manoeuvre_ship_feedback_count=1;delete current.manoeuvre_geo_feedback_count;
          current.manoeuvre_learning.ship_approvals.push({id:event.id+":"+body.index,name:v.name,mmsi:v.mmsi,rule:event.rule,profile:v.manoeuvre_sample.profile,turn_deg:v.manoeuvre_sample.turn_deg,max_sog_knots:v.manoeuvre_sample.max_sog_tenths/10,confirm_utc:v.confirm_report_utc});
          current.manoeuvre_learning.ship_approval_count=current.manoeuvre_learning.ship_approvals.length;
        }
        current.manoeuvre_alert_closed=!event.local_vessels_omitted&&event.local_vessels.every(v=>v.normal_manoeuvre_at);
        if(current.manoeuvre_alert_closed)current.active=current.active.filter(e=>e!==event);
      }
      if(body.action==="reset")current.active=current.active.filter(e=>e!==event);
      response={evidence:current};
    }
    else if(route==="replay-status"){const now=Math.floor(Date.now()/1000);response={port:8119,now,oldest:now-(replayHistoryAvailable?600:10),newest:now};}
    else if(route==="inspect"&&body.kind==="intelligence_feed"){
      const entry=e=>({id:e.id,category:"maritime",source:"Anomaly Detection",rule:e.rule,title:e.title,time_utc:e.timestamp,opened_utc:e.timestamp,state:e.id==="open-test"?"reset":"cleared",observation:e.detail,opening_retained:true,local_vessels:e.local_vessels});
      response={evidence:{kind:"intelligence_feed",status:"ok",entries:[entry(openEpisode),entry(oldEpisode)],matched:2,retained_total:2,open_alert_count:0,analysis_count:0,monitor_status:"monitoring",recovery_status:"observed",scope:"Test history"}};
    }
    else if(route==="inspect"&&body.kind==="maritime"){
      response={evidence:{kind:"maritime",status:"ok",radius_km:25,scope:"Received AIS only",ais:{status:"ok",validated_targets:3,moving:1,stationary_or_slow:2,freshness_seconds:300,speed_unknown:0,by_profile:{cargo:2,tug:1},nearest_examples:[{name:"TEST CARGO",profile:"cargo",distance_km:1,speed_knots:3}]},atis:{status:"ok",candidates:3,decoded:2,ais_matched:2,photo_found:1,decoded_without_match:0,decode_pct:66.7,ais_match_pct:100,photo_pct:50}}};
    }
    else throw Error("Unexpected API: "+route);
    return {ok:true,json:async()=>response};
};
"""
CONTROLLER_TEST = """
(async()=>{
  const wait=()=>new Promise(resolve=>setTimeout(resolve,30));
  const until=async (predicate,label)=>{for(let i=0;i<30;i++){if(predicate())return;await wait();}throw Error(label);};
  const go=name=>document.querySelector('.ai-subnav [data-ai-view="'+name+'"]').click();
  try{
    await until(()=>by("local-ai-overview-state").textContent==="Review observations","Overview not loaded");
    assert(by("local-ai-overview-summary").textContent.includes("1 data unavailable"),"Unavailable check not visible");
    assert(requests.filter(([route,body])=>route==="inspect"&&body.question).length===0,"Overview invoked inference");
    assert(by("local-ai-settings-view").hidden,"Settings initially visible");
    go("settings");
    for(const details of document.querySelectorAll("#local-ai-settings-view > details"))details.open=true;
    assert(by("local-ai-backend-summary").textContent.includes("Auto · Vulkan GPU preferred"),"Header must report tested GPU preference");
    assert(by("local-ai-backend-engine").textContent==="llama.cpp · Auto · Vulkan GPU preferred","Engine must reflect Auto preference");
    assert(by("local-ai-status").textContent.includes("Last analysis: 5 s · Vulkan GPU"),"Actual last analysis backend missing");
    await until(()=>!by("local-ai-anomaly-save").disabled,"Saved monitoring settings not ready");
    const geoToggle=by("local-ai-geography-toggle"),geoRefresh=by("local-ai-geography-refresh");
    assert(!geoToggle.disabled&&by("local-ai-geography-state").textContent==="Disabled","Map import must be visible and operable in Settings");
    assert(by("local-ai-geography-toggle-hint").textContent.includes("Home Position"),"Map button must explain its action");
    assert(by("local-ai-geography-clear-panel").hidden,"Permanent delete confirmation must be closed initially");
    assert(by("local-ai-geography-learning").textContent==="2"&&by("local-ai-geography-learned").textContent==="1","Learning counters wrong");
    const shipSearch=by("local-ai-ship-approval-search");
    assert(by("local-ai-ship-approvals").textContent.includes("WATER SUPPLY")&&by("local-ai-ship-approval-count").textContent==="1 / 250","Ship approval list unavailable");
    shipSearch.value="unknown";shipSearch.dispatchEvent(new Event("input"));
    assert(by("local-ai-ship-approvals").textContent.includes("No matching"),"Ship search failed");
    shipSearch.value="244555555";shipSearch.dispatchEvent(new Event("input"));
    by("local-ai-ship-approvals").querySelector('[data-ship-approval-id="saved-ship:0"]').click();
    await until(()=>by("local-ai-ship-approval-count").textContent==="0 / 250"&&!geoToggle.disabled,"Selective ship removal failed");
    assert(by("local-ai-geography-learned").textContent==="1","Ship removal changed learned zones");
    shipSearch.value="";shipSearch.dispatchEvent(new Event("input"));
    geoToggle.click();
    await until(()=>by("local-ai-geography-mapped").textContent==="386"&&!geoRefresh.disabled,"Map import status did not update");
    geoRefresh.click();
    await until(()=>by("local-ai-geography-status").textContent.includes("Refresh failed")&&!geoToggle.disabled,"Map refresh failure not clearly displayed");
    assert(geoRefresh.disabled&&by("local-ai-geography-mapped").textContent==="386","Failed refresh must retain saved features and cooldown");
    assert(by("local-ai-hazard-map-status").textContent.includes("Map provider timed out"),"Geometry failure reason missing");
    assert(by("local-ai-hazard-map-status").textContent.includes("Land/water parts saved: 2/4"),"Resumable area import progress missing");
    assert(by("local-ai-geography-summary").textContent==="Map data incomplete","Incomplete geometry must not show regional point status as ready");
    geoToggle.click();
    await until(()=>by("local-ai-geography-state").textContent==="Paused"&&!geoToggle.disabled,"Map pause not reflected");
    assert(geoToggle.textContent==="Resume map import"&&by("local-ai-geography-mapped").textContent==="386 (saved)","Paused saved data must be visible");
    assert(by("local-ai-geography-learned").textContent==="1","Pausing map import must retain learned zones");
    geoToggle.click();
    await until(()=>by("local-ai-geography-state").textContent==="Ready"&&!geoToggle.disabled,"Saved map features not restored immediately");
    assert(by("local-ai-geography-mapped").textContent==="386"&&geoRefresh.disabled,"Resume must restore data without bypassing cooldown");
    const adaptive=by("local-ai-adaptive-toggle");
    assert(!adaptive.disabled&&adaptive.textContent==="Enable adaptive coverage","Adaptive opt-in missing");
    adaptive.click();
    await until(()=>adaptive.textContent==="Disable adaptive coverage"&&!adaptive.disabled,"Adaptive enable failed");
    assert(by("local-ai-adaptive-status").textContent.includes("2/16 selected")&&by("local-ai-adaptive-status").textContent.includes("1 with structures and land/water data"),"Adaptive coverage progress missing");
    adaptive.click();
    await until(()=>adaptive.textContent==="Enable adaptive coverage"&&!adaptive.disabled,"Adaptive disable failed");
    assert(by("local-ai-geography-state").textContent==="Ready","Adaptive disable must retain base map");

    const device=by("local-ai-device");
    for(const [mode,label] of [["cpu","CPU"],["vulkan","Vulkan GPU"],["auto","Auto · Vulkan GPU preferred"]]){
      device.value=mode;
      device.dispatchEvent(new Event("change"));
      by("local-ai-save").click();
      await until(()=>by("local-ai-backend-engine").textContent==="llama.cpp · "+label&&!by("local-ai-save").disabled,"Saved backend label did not update: "+mode);
      assert(by("local-ai-backend-summary").textContent.includes("Local · "+label+" · No cloud"),"Header and engine disagree");
    }
    await until(()=>by("local-ai-resource-asr-peak-gpu").textContent==="87.5%","GPU peak not rendered");
    assert(by("local-ai-resource-asr-peak-gpu-bar").value===87.5,"GPU progress mismatch");
    assert(by("local-ai-anomaly-enabled").checked&&by("local-ai-anomaly-auto").checked,"Monitor preferences not loaded");
    assert(!by("local-ai-anomaly-mqtt").checked,"Unexpected MQTT state");
    by("local-ai-anomaly-mqtt").click();
    by("local-ai-anomaly-save").click();
    await until(()=>by("local-ai-monitor-settings-status").textContent==="Monitoring settings saved.","Save did not complete");
    assert(requests.some(([route,body])=>route==="anomaly-settings"&&body.mqtt===true&&body.auto_analysis===true),"Settings request lost preferences");
    await until(()=>!document.querySelector('.ai-subnav [data-ai-view="ask"]').disabled,"Navigation locked");
    go("ask");
    assert(!by("local-ai-ask-view").hidden&&by("local-ai-settings-view").hidden,"Ask navigation failed");
    go("overview");
    document.querySelector('#local-ai-overview [data-ai-view="anomaly_detection"]').click();
    await until(()=>by("local-ai-inspect-data").textContent.includes("Checks requiring context"),"Anomaly details not loaded");
    assert(!by("local-ai-inspect-view").hidden&&by("local-ai-overview").hidden,"Details navigation failed");
    assert(by("local-ai-detail-select").value==="anomaly_detection","Detail selector out of sync");
    assert(document.querySelector('.ai-subnav [data-ai-view="intelligence_feed"]').getAttribute("aria-pressed")==="true","Activity grouping not selected");
    assert(by("local-ai-inspect-data").textContent.includes("Collecting data")&&by("local-ai-inspect-data").textContent.includes("Data unavailable"),"Context labels missing");
    assert(!by("local-ai-inspect-data").querySelector(".ai-technical-details").open,"Technical detail not collapsed");
    const detail=by("local-ai-inspect-data").querySelector(".ai-technical-details");
    assert(detail.textContent.includes("Adaptive Vessel Behaviour")&&detail.textContent.includes("TEST TOUR")&&detail.textContent.includes("3/3 · Known"),"Learned vessel progress missing");
    assert(detail.textContent.includes("Known vessel behaviour · current observation"),"Known live manoeuvre missing");
    assert(!by("local-ai-assessment-panel").open,"Assessment not collapsed");
    assert(!detail.querySelector('[data-anomaly-action="clear_manoeuvre_learning"]'),"Behaviour controls must not be hidden in analysis");
    const recheck=by("local-ai-inspect-data").querySelector('[data-anomaly-action="recheck"]');
    assert(recheck&&by(recheck.getAttribute("aria-describedby")).textContent.includes("fresh diagnostics"),"Recheck explanation missing");
    recheck.click();
    await until(()=>by("local-ai-inspect-data").textContent.includes("Scheduled confirmation counts unchanged"),"Recheck inline result missing");
    await until(()=>!document.querySelector('.ai-subnav [data-ai-view="settings"]').disabled,"Recheck locked navigation");
    go("settings");
    for(const details of document.querySelectorAll("#local-ai-settings-view > details"))details.open=true;
    const clear=by("local-ai-geography-clear");
    await until(()=>!clear.disabled&&!clear.hidden,"Behaviour reset not visible in Settings");
    clear.click();
    const clearPanel=by("local-ai-geography-clear-panel"),clearText=by("local-ai-geography-clear-text"),clearConfirm=by("local-ai-geography-clear-confirm");
    assert(!clearPanel.hidden&&clearConfirm.disabled,"Inline destructive confirmation did not open safely");
    clearText.value="wrong";clearText.dispatchEvent(new Event("input"));
    assert(clearConfirm.disabled,"Wrong confirmation phrase enabled delete");
    by("local-ai-geography-clear-cancel").click();
    assert(clearPanel.hidden&&!clearText.value,"Cancel must close and clear confirmation");
    assert(!requests.some(([route,b])=>route==="anomaly-action"&&b.action==="clear_manoeuvre_learning"),"Unconfirmed behaviour reset sent");
    clear.click();
    clearText.value="CLEAR BEHAVIOUR";clearText.dispatchEvent(new Event("input"));
    assert(!clearConfirm.disabled,"Correct phrase did not enable inline confirmation");
    clearConfirm.click();
    await until(()=>clear.hidden&&by("local-ai-geography-learned").textContent==="0","Behaviour clear did not refresh counters");
    await until(()=>!document.querySelector('.ai-subnav [data-ai-view="overview"]').disabled,"Navigation locked");
    current.active=[openEpisode];current.history=[openEpisode,oldEpisode];
    current.checks.ais_course={title:openEpisode.title,state:"bad",presentation:"threshold",severity:"warning",detail:"Course change",consecutive:1};
    go("overview");
    await until(()=>by("local-ai-overview-alerts").querySelector('[data-alert-id="open-test"]'),"Open alert missing on Overview");
    const card=()=>by("local-ai-overview-alerts").querySelector("[data-alert-id]");
    assert(card().textContent.includes("TEST CARGO"),"Opening vessel evidence missing");
    assert(!card().querySelector("details").open,"Overview diagnostics must be collapsed");
    assert(!card().innerText.includes("0 ferries"),"Old irrelevant counters must not appear in collapsed alert");
    assert(card().querySelector("details").textContent.includes("0 ferries"),"Retained technical details lost");
    assert(card().querySelector('[data-anomaly-action="normal_ship"]')&&!card().querySelector('[data-anomaly-action="normal_ship"]').disabled,"Eligible ship learning button unavailable");
    document.querySelector('[data-ai-overview-status="maritime"]').closest("button").click();
    assert(!by("local-ai-overview").hidden&&document.activeElement===card(),"Open alert click did not focus exact episode");
    const replay=()=>card().querySelector("[data-ais-replay-confirmed]");
    await until(()=>replay()&&!replay().disabled,"Replay unavailable on Overview");
    const countBefore=requests.filter(([route])=>route==="replay-status").length;
    replay().click();
    await until(()=>openedReplay.length===1,"Replay did not open");
    assert(new URL(openedReplay[0]).searchParams.get("sdrccReplayMmsi")==="123456789","Replay opened wrong vessel");
    assert(requests.filter(([route])=>route==="replay-status").length>countBefore,"Click-time replay check missing");
    await until(()=>!replay().disabled,"Replay remained locked");
    replayHistoryAvailable=false;
    replay().click();
    await until(()=>by("local-ai-overview-action-status").textContent.includes("no longer available"),"Replay failure not visible on Overview");
    assert(openedReplay.length===1&&replay().disabled,"Expired history must not open another replay");
    // All operations use the existing action API with the original episode ID.
    for(const [action,word] of [["normal_place","learning"],["normal_ship","here or elsewhere"],["acknowledge","stays open"],["reset","History and learning stay"]]){
      const button=card().querySelector('[data-anomaly-action="'+action+'"]');
      const hint=by(button.getAttribute("aria-describedby"));
      assert(hint?.textContent.includes(word),"Visible action explanation missing: "+action);
    }
    const scopedCardHTML=card().outerHTML;
    card().querySelector('[data-anomaly-action="normal_place"]').click();
    await until(()=>by("local-ai-overview-alerts").hidden,"Alert block remains after Normal place");
    const approvalStatus=by("local-ai-overview-action-status").textContent;
    assert(approvalStatus.includes("Alert closed")&&approvalStatus.includes("1/3"),"Approval closure / learning progress missing");
    assert(requests.filter(([route,b])=>route==="anomaly-action"&&b.action==="normal_place").length===1,"One click must record once");
    const shipEpisode={...oldEpisode,id:"ship-test",local_vessels:oldEpisode.local_vessels.map(v=>({...v,normal_manoeuvre_at:null}))};
    current.active=[shipEpisode];
    await until(()=>!document.querySelector('.ai-subnav [data-ai-view="ask"]').disabled,"Navigation locked after place approval");
    go("ask");go("overview");await until(()=>card()?.dataset.alertId==="ship-test","Ship alert missing");
    await until(()=>!card()?.querySelector('[data-anomaly-action="normal_ship"]').disabled,"Normal ship locked");
    card().querySelector('[data-anomaly-action="normal_ship"]').click();
    await until(()=>by("local-ai-overview-alerts").hidden,"Alert block remains after Normal ship");
    assert(by("local-ai-overview-action-status").textContent.includes("at any location"),"Portable ship pattern result missing");
    assert(requests.filter(([route,b])=>route==="anomaly-action"&&b.action==="normal_ship").length===1,"Ship approval must be sent once");
    // Open a separate fresh episode to check the other actions independently.
    const extraEpisode={...oldEpisode,id:"extra-test",local_vessels:oldEpisode.local_vessels.map(v=>({...v,normal_manoeuvre_at:null}))};
    current.active=[extraEpisode];
    await until(()=>!document.querySelector('.ai-subnav [data-ai-view="ask"]').disabled,"Navigation locked after approval");
    go("ask");await until(()=>!by("local-ai-ask-view").hidden,"Ask navigation failed");
    go("overview");await until(()=>card()?.dataset.alertId==="extra-test","Fresh alert missing");
    await until(()=>!card()?.querySelector('[data-anomaly-action="acknowledge"]').disabled,"Action still locked");
    card().querySelector('[data-anomaly-action="acknowledge"]').click();
    await until(()=>card()?.textContent.includes("Acknowledged"),"Acknowledge missing");
    await until(()=>!card()?.querySelector('[data-anomaly-action="reset"]').disabled,"Reset locked");
    card().querySelector('[data-anomaly-action="reset"]').click();
    await until(()=>by("local-ai-overview-alerts").hidden,"Alert block remains after reset");
    assert(by("local-ai-overview-action-status").textContent.includes("History and learned behaviour retained"),"Reset result must explain retained history and learning");
    assert(requests.filter(([route,b])=>route==="anomaly-action"&&b.action==="reset").length===1,"One click must reset once");
    assert(popupCalls===0,"Routine actions and inline confirmation must never show browser popups");
    await until(()=>!by("local-ai-overview-activity").querySelector('[data-episode-id="closed-test"]').disabled,"History locked");
    by("local-ai-overview-activity").querySelector('[data-episode-id="closed-test"]').click();
    await until(()=>by("local-ai-inspect-data").querySelector(".ai-focused-episode"),"Recent episode link failed");
    assert(by("local-ai-inspect-data").querySelector(".ai-feed-entry").dataset.feedId==="closed-test","Wrong history episode focused");
    await until(()=>!document.querySelector('.ai-subnav [data-ai-view="overview"]').disabled,"Activity navigation locked");
    go("overview");
    await until(()=>!document.querySelector('[data-ai-overview-status="maritime"]').closest("button").dataset.overviewAlertId,"Cleared alert link retained");
    document.querySelector('[data-ai-overview-status="maritime"]').closest("button").click();
    await until(()=>by("local-ai-inspect-data").querySelector(".ai-vessel-profile-chart"),"Maritime chart missing");
    assert(by("local-ai-inspect-data").querySelector(".ai-detail-table table"),"Vessel table missing");
    assert(!by("local-ai-inspect-data").querySelector(".ai-maritime-columns details").open,"Vessel details not collapsed");
    const correlation=by("local-ai-inspect-data").querySelector(".ai-atis-correlation-table");
    assert(correlation&&correlation.querySelectorAll("tbody tr").length===5,"ATIS correlation table missing");
    const values=[...correlation.querySelectorAll("tbody tr")].map(row=>[...row.cells].map(cell=>cell.textContent));
    assert(values[1].join("|")==="Decoded|2|66.7 % of candidates"&&values[4][1]==="0","ATIS counts or ratios missing");
    // Use the actual Maritime Intelligence disclosure with a realistic
    // status, in addition to the real alert card and responsive table.
    const maritimeCard=by("local-ai-geography-title").closest("details").cloneNode(true);
    maritimeCard.removeAttribute("open");
    maritimeCard.querySelector(".ai-disclosure-status").textContent="Map geometry ready";
    // Use the rendered card and real styles inside phone-sized viewports.
    for(const [width,mobile] of [[320,true],[360,true],[390,true],[600,true],[820,true],[390,false]]){
      const frame=document.createElement("iframe");
      frame.width=width;frame.height=820;frame.style.border="0";
      const ready=new Promise(resolve=>frame.onload=resolve);
      frame.srcdoc='<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"><style>'+layoutCss+'</style></head><body><main class="'+(mobile?'mobile-intelligence-embed':'')+'"><section class="tab-page active" id="tab-intelligence"><div class="ai-page">'+by("local-ai-inspect-view").outerHTML+scopedCardHTML+'<div class="ai-settings-page">'+maritimeCard.outerHTML+'</div></div></section></main></body></html>';
      document.body.append(frame);await ready;
      const doc=frame.contentDocument,win=frame.contentWindow;
      const table=doc.querySelector(".ai-atis-correlation-table table"),scroll=table.parentElement;
      const narrow=mobile&&width<=600;
      if(narrow){
        const title=doc.getElementById("local-ai-geography-title");
        const status=doc.getElementById("local-ai-geography-summary");
        assert(status.getBoundingClientRect().top>=title.getBoundingClientRect().bottom-1,"Geography status squeezes the title at "+width);
        assert(title.scrollWidth<=title.clientWidth+1,"Geography title clipped at "+width);
        assert(win.getComputedStyle(title).overflowWrap==="normal","Long geography title may split mid-word");
      }
      for(const action of ["normal_place","normal_ship"]){
        const button=doc.querySelector('[data-anomaly-action="'+action+'"]');
        assert(button&&button.getBoundingClientRect().width>0&&button.getBoundingClientRect().right<=width+1,"Approval button overflows at "+width);
      }
      assert(win.getComputedStyle(table).tableLayout===(narrow?"fixed":"auto"),"ATIS responsive layout scope incorrect at "+width);
      if(mobile){
        assert(table.getBoundingClientRect().right<=scroll.getBoundingClientRect().right+1&&scroll.scrollWidth<=scroll.clientWidth+1,"ATIS columns overflow at "+width);
        for(const cell of table.querySelectorAll("th,td")){
          assert(cell.scrollWidth<=cell.clientWidth+1,"ATIS text clipped at "+width+": "+cell.textContent);
          assert(cell.getBoundingClientRect().right<=scroll.getBoundingClientRect().right+1,"ATIS cell outside visible table at "+width);
        }
      }
      frame.remove();
    }
    assert(!document.body.dataset.controllerError,document.body.dataset.controllerError);
    document.body.dataset.controllerResult="PASS";
  }catch(error){document.body.dataset.controllerResult="FAIL";document.body.dataset.controllerError=error.message;}
})();
"""
with tempfile.TemporaryDirectory() as temp:
    fixture=Path(temp)/"intelligence-controller.html"
    script=(ROOT/"dashboard/static/js/local_ai.js").read_text()
    layout_css = "\n".join((ROOT/"dashboard/static/css"/name).read_text() for name in re.findall(r'href="/static/css/([^?"\s]+)(?:\?[^"]*)?"', TEMPLATE))
    fixture.write_text('<!doctype html><html><head><meta charset="UTF-8"></head><body><main><section class="tab-page active" id="tab-intelligence">'+SECTION+'</main><script>'+CONTROLLER_MOCK+'\nconst layoutCss='+json.dumps(layout_css,ensure_ascii=True)+';</script><script>'+script+'</script><script>'+CONTROLLER_TEST+'</script></body></html>',encoding="utf-8")
    # Serve this mock-only fixture on loopback so the actual replay URL builder
    # sees HTTP rather than file://. Fetch and popup navigation are mocked.
    from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
    from functools import partial
    from threading import Thread
    with ThreadingHTTPServer(("127.0.0.1",0),partial(SimpleHTTPRequestHandler,directory=temp)) as server:
        worker=Thread(target=server.serve_forever,daemon=True)
        worker.start()
        try:
            url=f"http://127.0.0.1:{server.server_port}/{fixture.name}"
            run=subprocess.run([CHROME,"--headless","--no-sandbox","--disable-dev-shm-usage","--disable-gpu","--no-first-run","--virtual-time-budget=5000","--dump-dom",url],capture_output=True,text=True,timeout=30)
        finally:
            server.shutdown()
            worker.join(timeout=3)
    result=re.search(r'<body[^>]*>',run.stdout)
    assert run.returncode==0 and result and 'data-controller-result="PASS"' in result.group(0),result.group(0) if result else run.stderr[-1500:]
    print("PASS: Intelligence real navigation, overview and monitoring settings controller")
