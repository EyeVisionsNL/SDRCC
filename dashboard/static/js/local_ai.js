(() => {
  "use strict";
  const by = id => document.getElementById(id);
  const panel = by("local-ai-panel");
  if (!panel) return;
  const status = by("local-ai-status"), badge = by("local-ai-badge");
  const install = by("local-ai-install"), toggle = by("local-ai-toggle");
  const remove = by("local-ai-remove"), send = by("local-ai-send");
  const question = by("local-ai-question"), answer = by("local-ai-answer");
  const page = by("tab-intelligence");
  const adsbAvailable = panel.dataset.adsbAvailable !== "false";
  const aisAvailable = panel.dataset.aisAvailable !== "false";
  const satelliteAvailable = panel.dataset.satelliteAvailable !== "false";
  const trafficVoiceAvailable = panel.dataset.trafficVoiceAvailable !== "false";
  const caps={ais:aisAvailable,adsb:adsbAvailable,satellite:satelliteAvailable,atis:aisAvailable&&trafficVoiceAvailable,rf_reception:aisAvailable||adsbAvailable};
  function applyDecoderVisibility(root, available) {
    if (available) return;
    for (const element of root.querySelectorAll("[data-ai-requires-adsb]")) {
      if (element.tagName === "OPTION") element.remove();
      else {
        element.hidden = true;
        element.style.display = "none";
      }
    }
    for (const element of root.querySelectorAll("[data-ai-no-adsb-text]"))
      element.textContent = element.dataset.aiNoAdsbText;
  }
  function visibleAnomaly(data, available, ais=true) {
    if (available&&ais) return data;
    const visible = rule => (available||!String(rule || "").startsWith("adsb_")) && (ais||!String(rule || "").startsWith("ais_"));
    const checks = Object.fromEntries(Object.entries(data.checks || {}).filter(([rule]) => visible(rule)));
    return {...data, checks, active:(data.active || []).filter(e=>visible(e.rule)),
      history:(data.history || []).filter(e=>visible(e.rule)),
      incident_jobs:(data.incident_jobs || []).filter(e=>visible(e.rule)),
      ...(!ais ? {manoeuvre_learning:undefined,maritime_geography:undefined,manoeuvre_feedback:undefined,manoeuvre_feedback_count:undefined,manoeuvre_geo_feedback_count:undefined,manoeuvre_ship_feedback_count:undefined,manoeuvre_feedback_scope:undefined} : {}),
      ...(data.recheck ? {recheck:{...data.recheck, checks:Object.fromEntries(Object.entries(data.recheck.checks || {}).filter(([rule])=>visible(rule)))}} : {})};
  }
  applyDecoderVisibility(page, adsbAvailable);
  for(const element of page.querySelectorAll("[data-ai-requires]")){
    if(caps[element.dataset.aiRequires]!==false)continue;
    if(element.tagName==="OPTION")element.remove();
    else{element.hidden=true;element.style.display="none";}
  }
  const receptionServices = [["ais","AIS"],["adsb","ADS-B"]].filter(([key])=>caps[key]);
  const sources=[...receptionServices.map(([,label])=>label),...(caps.atis?["ATIS"]:[]),"history"];
  if(!aisAvailable||!adsbAvailable||!caps.atis){
    by("local-ai-period").querySelector('option[value="auto"]').textContent="Auto ("+sources.join(" / ")+")";
    page.querySelector("[data-ai-no-adsb-text]:not(option)").textContent="Application Knowledge · "+sources.join(" / ")+(aisAvailable?" · Vessel History":"");
  }
  const period = by("local-ai-period"), evidence = by("local-ai-evidence");
  const vesselQuery = by("local-ai-vessel-query"), vesselField = by("local-ai-vessel-field");
  const vesselPeriod=by("local-ai-vessel-period"), vesselPeriodField=by("local-ai-vessel-period-field");
  const chatAviationRadius=by("local-ai-chat-aviation-radius"), chatAviationField=by("local-ai-chat-aviation-field");
  const chatMaritimeRadius=by("local-ai-chat-maritime-radius"), chatMaritimeField=by("local-ai-chat-maritime-field");
  const evidenceText = by("local-ai-evidence-text");
  const newChat=by("local-ai-new-chat"), conversationStatus=by("local-ai-conversation-status");
  const conversationPanel=by("local-ai-conversation"), conversationText=by("local-ai-conversation-text");
  let conversation=[], queryContext=null;
  function nextQueryContext(mode,data){
    // Only the server's normalized selection is retained, never counts.
    const ctx=data?.query_context;
    return mode==="auto" && ctx && ["ais","adsb"].includes(ctx.domain) && ctx.plan ? ctx : null;
  }
  function appendConversation(history,q,a){
    // Use code points, not UTF-16 halves; byte cap is enforced on the server.
    const short=(value,n)=>Array.from(String(value||"").trim()).slice(0,n).join("");
    const turn={question:short(q,240),answer:short(a,420)};
    return turn.question && turn.answer ? [...history,turn].slice(-3):history;
  }
  function renderConversation(){
    conversationStatus.textContent=(conversation.length?"Conversation: "+conversation.length+" recent":"Conversation: new")+
      (queryContext?" · "+(queryContext.domain==="ais"?"AIS":"ADS-B")+" filters retained":"");
    conversationPanel.hidden=!conversation.length;
    conversationText.replaceChildren();
    for(const turn of conversation){
      const section=document.createElement("section"),q=document.createElement("strong"),a=document.createElement("p");
      q.textContent=turn.question;a.textContent=turn.answer;section.append(q,a);conversationText.append(section);
    }
  }
  function clearConversation(){
    conversation=[];conversationPanel.open=false;queryContext=null;renderConversation();
    question.value="";answer.textContent="";showEvidence(null);
  }
  // Small Markdown subset; model output is never interpreted as HTML or URLs.
  function checkLabel(check){
    const labels={normal:"Normal",information:"Information",collecting:"Collecting data",learning:"Learning baseline",standby:"Standby",unavailable:"Data unavailable",insufficient:"Insufficient baseline",threshold:"Threshold exceeded",watch:"Watching"};
    return labels[check?.presentation]||(check?.state==="ok"?"Normal":check?.state==="bad"?"Threshold exceeded":check?.state==="hold"?"Watching":"Data unavailable");
  }
  function overviewSummary(data,now=Date.now()){
    const active=data?.active||[], rows=Object.values(data?.checks||{}),stamp=Date.parse(data?.observed_utc);
    const fresh=data?.status==="monitoring"&&Number.isFinite(stamp)&&now-stamp<=180000&&now-stamp>=-30000&&!data.error;
    const counts={normal:0,information:0,collecting:0,learning:0,standby:0,unavailable:0,insufficient:0,threshold:0,watch:0};
    for(const row of rows){
      const key=Object.hasOwn(counts,row.presentation)?row.presentation:row.state==="ok"?"normal":row.state==="bad"?"threshold":row.state==="hold"?"watch":"unavailable";
      counts[key]++;
    }
    const waiting=counts.collecting+counts.learning+counts.insufficient;
    const traffic=fresh?rows.find(row=>row.presentation==="information"&&row.traffic_classification==="reduced_traffic"):null;
    const trafficNote=traffic?.traffic_summary?" "+traffic.traffic_summary:"";
    if(active.length)return {state:"attention",title:active.length+" open alert"+(active.length===1?"":"s"),summary:"Review the retained alert"+(active.length===1?"":"s")+" directly below."+(fresh?trafficNote:" Current monitoring is not verified."),counts,fresh};
    if(!fresh)return {state:"unavailable",title:data?.status==="paused"?"Monitoring paused":"Monitoring not verified",summary:"No open alerts recorded. Current checks are unavailable, paused or stale.",counts,fresh};
    if(counts.threshold||counts.unavailable)return {state:"attention",title:"Review observations",summary:counts.threshold+" threshold breach"+(counts.threshold===1?"":"es")+" awaiting or requiring review · "+counts.unavailable+" data unavailable. No open alerts."+trafficNote,counts,fresh};
    if(!rows.length||(!counts.normal&&!counts.information))return {state:"unavailable",title:"Collecting observations",summary:"No completed normal checks yet. No open alerts recorded.",counts,fresh};
    if(counts.information)return {state:"monitoring",title:traffic?"Reduced air traffic · information":"Monitoring · information",summary:"No open alerts."+trafficNote+(waiting||counts.standby||counts.watch?" Other checks are waiting, on standby or watching; see checks.":""),counts,fresh};
    if(waiting||counts.standby||counts.watch)return {state:"monitoring",title:"Monitoring · no open alerts",summary:waiting+" collecting / learning / insufficient baseline · "+counts.standby+" standby · "+counts.watch+" watching. Details remain available.",counts,fresh};
    return {state:"normal",title:"Monitored checks normal",summary:"No open alerts. All available scheduled checks are normal.",counts,fresh};
  }
  function groupOverview(data,keys,fresh){
    const rows=keys.filter(k=>data?.checks?.[k]).map(k=>data.checks[k]);
    if((data?.active||[]).some(a=>keys.includes(a.rule)))return ["Open alert","attention"];
    if(!fresh||!rows.length)return ["Not verified","unavailable"];
    const states=rows.map(c=>checkLabel(c));
    if(states.includes("Threshold exceeded"))return ["Review","attention"];
    if(states.includes("Data unavailable"))return ["Data unavailable","attention"];
    if(states.includes("Watching"))return ["Watching","monitoring"];
    if(states.includes("Collecting data"))return ["Collecting data","monitoring"];
    if(states.includes("Learning baseline"))return ["Learning baseline","monitoring"];
    if(states.includes("Insufficient baseline"))return ["Insufficient baseline","monitoring"];
    if(states.includes("Standby"))return [states.every(s=>s==="Standby")?"Standby":"Partial standby","unavailable"];
    if(states.includes("Information"))return ["Information","monitoring"];
    return ["Normal","normal"];
  }
  function renderAIAnswer(target, value, meta = {}) {
    target.textContent = "";
    const inline = (node, text) => {
      const pattern = /(\*\*[^*\n]+\*\*|\*[^*\n]+\*)/g;
      let pos = 0;
      for (const match of text.matchAll(pattern)) {
        node.append(document.createTextNode(text.slice(pos, match.index)));
        const strong = match[0].startsWith("**");
        const tag = document.createElement(strong ? "strong" : "em");
        tag.textContent = match[0].slice(strong ? 2 : 1, strong ? -2 : -1);
        node.append(tag);
        pos = match.index + match[0].length;
      }
      node.append(document.createTextNode(text.slice(pos)));
    };
    const add = (tag, text, parent = target) => {
      const node = document.createElement(tag);
      inline(node, text);
      parent.append(node);
      return node;
    };
    const evidence = meta.evidence;
    if (evidence?.kind === "anomaly_detection") {
      const checks = Object.values(evidence.checks || {});
      const summary = add("div", evidence.status === "unavailable"
        ? "Verified snapshot unavailable"
        : "Verified snapshot · " + (evidence.active || []).length + " open alerts · " +
          checks.filter(c => c.state === "unknown" && checkLabel(c)==="Data unavailable").length + " data unavailable · " +
          checks.filter(c => c.state === "unknown" && checkLabel(c)!=="Data unavailable").length + " waiting / standby checks · " +
          checks.filter(c => c.state === "hold").length + " between thresholds · " +
          checks.filter(c => c.state === "bad").length + " threshold breaches · " + evidence.status);
      summary.className = "ai-verified-summary";
    }
    if (evidence?.observed_utc) {
      const stamp = new Date(evidence.observed_utc);
      const note = add("div", "Assessment snapshot: " + (Number.isNaN(stamp.getTime()) ? evidence.observed_utc : stamp.toLocaleString()) +
        " · Live observations may change.");
      note.className = "ai-assessment-note";
    }
    let list = null;
    for (const raw of String(value || "").split(/\r?\n/)) {
      const line = raw.trim();
      if (!line) { list = null; continue; }
      const bullet = line.match(/^([-*+]|\d+\.)\s+(.+)$/);
      if (bullet) {
        const tag = /^\d/.test(bullet[1]) ? "ol" : "ul";
        if (!list || list.tagName.toLowerCase() !== tag) {
          list = document.createElement(tag);
          target.append(list);
        }
        add("li", bullet[2], list);
      } else {
        list = null;
        const heading = line.match(/^#{1,6}\s+(.+)$/);
        add(heading ? "h4" : "p", heading ? heading[1] : line);
      }
    }
    if (meta.truncated) {
      const note = add("div", "Answer limit reached. This assessment is incomplete; ask a shorter question or increase Answer length in AI Settings.");
      note.className = "ai-answer-limit";
    }
  }
  function showEvidence(data) {
    evidence.hidden = !data;
    evidence.open = false;
    evidenceText.textContent = "";
    if (!data) return;
    if (data.kind === "application_knowledge") {
      evidence.querySelector("summary").textContent = "Application Knowledge · verified help";
      evidenceText.textContent = (data.entries || []).join("\n\n");
      return;
    }
    if (data.kind === "aviation") {
      evidence.querySelector("summary").textContent = "Live ADS-B · station observations";
      const lines=[data.source,"Observed: "+data.observed_utc,"Radius: "+data.radius_km+" km","Status: "+data.status,data.scope];
      if(data.reason)lines.push(data.reason);
      const decoder=data.decoder_window||{};
      if(decoder.status==="ok")lines.push("Readsb minute interval: "+decoder.samples_processed+" samples processed; dropped "+(decoder.samples_dropped??"Unavailable")+"; lost "+(decoder.samples_lost??"Unavailable")+"; messages "+(decoder.messages??"Unavailable")+" · End "+decoder.end_utc);
      else lines.push("Readsb sample window: "+(decoder.reason||"Unavailable"));
      if(data.status==="ok"){
        lines.push("Positioned aircraft: "+data.aircraft+" · Ground: "+data.ground_aircraft+" · Rotorcraft: "+data.helicopters,
          "Vertical motion: "+JSON.stringify(data.vertical_motion||{}),
          "Altitude bands: "+JSON.stringify(data.altitude_bands),"Categories: "+JSON.stringify(data.categories),
          "Mean altitude: "+numberUnit(data.altitude_mean_ft,"ft")+" · Mean speed: "+numberUnit(data.speed_mean_knots,"kn"),
          "Max range: "+numberUnit(data.max_range_nm,"NM")+" · Station rate: "+numberUnit(data.message_rate_station,"msg/s"),
          ...aviationFieldLines(data.field_quality));
        if(data.query_plan?.filters && data.query_result){
          const p=data.query_plan, f=p.filters, r=data.query_result;
          lines.push("Exact selection: "+p.target+" · "+r.count+" unique targets"+(p.motion?" · "+p.motion:""));
          for(const [field,unit] of [["altitude","ft"],["speed","knots"]]){
            for(const side of ["min","max"]){
              const value=f[side+"_"+field+"_"+unit];
              if(value==null)continue;
              const inclusive=f[side+"_"+field+"_inclusive"];
              lines.push((field==="altitude"?"Reported altitude":"Ground speed")+" "+(side==="min"?(inclusive?"≥":">"):(inclusive?"≤":"<"))+" "+value+" "+unit);
            }
          }
          lines.push("Missing / invalid required fields (type selection; may overlap): "+JSON.stringify(r.unknown_fields||{}));
        }
      }
      evidenceText.textContent=lines.join("\n");
      return;
    }
    if (data.kind === "aviation_comparison") {
      evidence.querySelector("summary").textContent = "ADS-B Traffic Comparison · verified source data";
      const lines=[data.source,data.scope,"Status: "+data.status,
        "Last 24h: "+data.current.window_start_utc+" → "+data.current.window_end_utc+" · Coverage "+numberUnit(data.current.coverage_pct,"%"),
        "Prior 7d: "+data.baseline.window_start_utc+" → "+data.baseline.window_end_utc+" · Coverage "+numberUnit(data.baseline.coverage_pct,"%")];
      for(const [key,label,unit] of [["targets","Simultaneous aircraft",""],["rate","Message rate","msg/s"],["range_nm","Range","NM"]]){
        const m=data.adsb.metrics[key];
        lines.push(label+": "+numberUnit(m.current_mean,unit)+" vs "+numberUnit(m.baseline_mean,unit)+" · "+(m.change_pct==null?m.status:signedPct(m.change_pct))+
          " · Valid samples "+m.current_valid_samples+"/"+m.baseline_valid_samples);
      }
      evidenceText.textContent=lines.join("\n");
      return;
    }
    if (data.kind === "vessel_history") {
      evidence.querySelector("summary").textContent = "Vessel Search & History · station observations";
      const lines = [data.source, "Observed: " + data.observed_utc, data.scope, "Search: " + data.status];
      if (data.reason) lines.push(data.reason);
      for (const vessel of data.matches || []) {
        lines.push(vessel.name + " · MMSI " + vessel.mmsi + " · " + vessel.profile,
          "Last report: " + vessel.last_report_age_seconds + " s · Speed: " + (vessel.speed_knots ?? "Unavailable") + " kn",
          "Reported destination: " + (vessel.reported_destination || "Unavailable"));
      }
      if (data.status === "ambiguous") lines.push("Multiple matches; search by MMSI." + (data.matches_limited ? " Results limited." : ""));
      const h = data.history || {};
      lines.push("Native history requested: "+(data.history_period||h.period||"1h")+" · "+h.status);
      if(h.window_start_utc)lines.push("Requested window (UTC): "+h.window_start_utc+" → "+h.window_end_utc);
      if(h.native_first_utc)lines.push("Available native point bounds (UTC): "+h.native_first_utc+" → "+h.native_last_utc);
      lines.push("Retention and continuous coverage are not guaranteed. Missing data does not establish absence.");
      if (h.status === "ok") {
        lines.push("Points: " + h.point_count + " · " + h.first_point_utc + " → " + h.last_point_utc,
          "Observed distance: " + (h.observed_distance_km == null ? "Unavailable" : h.observed_distance_km + " km") + " · Excluded gaps: " + h.excluded_gaps,
          "Observation groups: "+display(h.observation_groups)+" · Days with points: "+display(h.days_with_points),
          "Recorded points per UTC day: "+JSON.stringify(h.points_by_utc_day||{}),
          "Connected interval seconds: "+display(h.connected_interval_seconds)+" (not dwell time)");
      }
      evidenceText.textContent = lines.join("\n");
      return;
    }
    if (data.kind === "atis_analysis") {
      evidence.querySelector("summary").textContent = "ATIS / AIS Correlation · recorded statistics";
      evidenceText.textContent = [data.source, data.window_start_utc+" → "+data.window_end_utc,
        "Status: "+data.status,data.scope,...atisEvidenceLines(data)].join("\n");
      return;
    }
    if (data.kind === "maritime_chat") {
      evidence.querySelector("summary").textContent = "Live AIS · station observations";
      const ais = data.ais || {};
      const lines = [data.source, "Observed: " + data.observed_utc, "Radius: " + data.radius_km + " km", data.scope, "AIS: " + ais.status];
      if (ais.reason) lines.push(ais.reason);
      if (ais.status === "ok") {
        lines.push("Validated targets: " + ais.validated_targets + " · Moving: " + ais.moving + " · Stationary / slow: " + ais.stationary_or_slow,
          "By profile: " + JSON.stringify(ais.by_profile),
          "Examples: " + ais.example_selection + (ais.examples_limited ? " (limited)" : ""));
        const selected = ais.query_result;
        if(selected && data.query_plan){
          const p=data.query_plan;
          lines.push("Exact selection: "+(p.profile||"all vessels")+" · "+selected.count+" unique targets");
          if(p.min_speed_knots!=null)lines.push("Speed "+(p.min_speed_inclusive?"≥":">")+" "+p.min_speed_knots+" kn");
          if(p.max_speed_knots!=null)lines.push("Speed "+(p.max_speed_inclusive?"≤":"<")+" "+p.max_speed_knots+" kn");
          if(p.min_speed_knots!=null||p.max_speed_knots!=null)lines.push("Unknown speed in type selection: "+selected.speed_unknown);
        }
        for (const vessel of (selected ? (data.query_plan?.operation==="count"?[]:selected.examples.slice(0,data.query_plan?.operation==="nearest"?1:undefined)) : ais.vessel_examples) || []) {
          lines.push(vessel.name + (vessel.profile ? " · " + vessel.profile : "") + " · " + vessel.distance_km + " km · " +
            (vessel.speed_knots == null ? "Speed unavailable" : vessel.speed_knots + " kn") +
            (vessel.reported_destination ? " · Destination: " + vessel.reported_destination : ""));
        }
      }
      if(caps.atis)lines.push("ATIS (24h, station-wide): " + (data.atis?.status || "unavailable"),...atisEvidenceLines(data.atis||{}));
      evidenceText.textContent = lines.join("\n");
      return;
    }
    evidence.querySelector("summary").textContent = "Reception Analytics · verified source data";
    const display = v => v == null ? "Unavailable" : String(v);
    const lines = [
      data.source + " · " + data.period,
      data.window_start_utc + " → " + data.window_end_utc,
      "Station-wide; sampled simultaneous targets, not unique totals."
    ];
    if (data.samples != null) {
      lines.push("Samples: " + data.samples + " / " + data.expected_samples + " nominal · " + data.coverage_pct + "% coverage",
        "First: " + display(data.first_sample_utc) + " · Last: " + display(data.last_sample_utc));
    }
    if (data.latest_sample_stale) lines.push("Latest sample is older than 3 minutes; no live status inferred.");
    if (data.status !== "ok") lines.push(data.reason || data.status);
    else for (const [key, label] of receptionServices) {
      const row = data[key];
      lines.push("", label + " · Active samples: " + display(row.active_samples) + " · Inactive: " + display(row.inactive_samples) + " · Unknown: " + display(row.unknown_activity_samples));
      for (const [field, name] of [["targets", "Targets"], ["rate", "Messages/sec"], ["range_nm", "Range (NM)"]]) {
        const metric = row[field];
        lines.push(name + ": mean " + display(metric.mean) + " · peak " + display(metric.peak) + " · valid samples " + metric.valid_samples);
      }
    }
    evidenceText.textContent = lines.join("\n");
  }
  const transfer = by("local-ai-transfer"), progress = by("local-ai-progress");
  const transferText = by("local-ai-transfer-text"), cancel = by("local-ai-cancel");
  const installError = by("local-ai-install-error");
  const mib = bytes => (bytes / 1048576).toFixed(1) + " MiB";
  const threads = by("local-ai-threads"), tokens = by("local-ai-tokens"), memory = by("local-ai-memory");
  const aiDevice=by("local-ai-device"), gpuInstall=by("local-ai-gpu-install"), gpuStatus=by("local-ai-gpu-status");
  const chatProgress = by("local-ai-chat-progress");
  const save = by("local-ai-save"), settingsResult = by("local-ai-settings-result");
  let snapshot = null, pending = false, timer = null, dirty = false, actionError = "", chatting = false, refreshing = false, epoch = 0;
  const visible = () => page.classList.contains("active");
  const inspectView = by("local-ai-inspect-view"), inspectStatus = by("local-ai-inspect-status");
  const inspectRefresh = by("local-ai-inspect-refresh"), inspectAnalyze = by("local-ai-inspect-analyze");
  const inspectQuestion = by("local-ai-inspect-question"), inspectAnswer = by("local-ai-inspect-answer");
  const inspectMetrics = by("local-ai-inspect-metrics"), inspectData = by("local-ai-inspect-data");
  const radius = by("local-ai-radius"), missionPeriod = by("local-ai-mission-period"), briefingDate = by("local-ai-briefing-date"), advisorHours = by("local-ai-advisor-hours");
  const viewNames = {intelligence_feed:"Activity",station_health:"Station Health",maritime:"Maritime Intelligence",reception_performance:"Reception Performance",mission_analyst:"Mission Analyst",aviation:"Aviation Intelligence",station_memory:"Station Memory",anomaly_detection:"Anomaly Detection",daily_briefing:"Daily Briefing",mission_advisor:"Mission Advisor",rf_optimization:"RF Optimization"};
  const defaultQuestions = {
    intelligence_feed:"Summarize recent retained incidents, open alerts and receiver recovery outcomes. Explain limitations and safe checks.",
    station_health:"Assess station health, explain any findings and recommend safe checks.",
    maritime:"Summarize the available maritime observations. Explain limitations.",
    reception_performance:"Compare AIS and ADS-B reception with the preceding seven days. Explain changes, coverage and safe checks without claiming a cause.",
    mission_analyst:"Summarize mission results, compare satellites and receivers cautiously, and suggest improvements based on the available measurements.",
    aviation:"Summarize current aggregate aviation observations, altitude distribution and reception limits.",
    station_memory:"Summarize the selected technical notes and log classifications. Identify reported successful recoveries and unresolved issues without inventing causes.",
    anomaly_detection:"Explain current anomaly alerts, recent transitions, and safe diagnostic checks. Distinguish suspected problems from proven faults.",
    daily_briefing:"Write a concise station briefing from the available observations and retained technical alerts. Explain missing data and recommend any necessary checks.",
    mission_advisor:"Explain which upcoming passages have promising geometry, historical evidence and any conflicts or receiver concerns. Do not guarantee reception or recommend changing scheduler settings.",
    rf_optimization:"Evaluate the selected RF experiment, its sample coverage and before/after observations. Distinguish measured changes from causal proof. Suggest safe follow-up measurements."
  };
  const tabs = Array.from(page.querySelectorAll("[data-ai-view]")).filter(t=>!t.hidden);
  const primaryTabs = Array.from(page.querySelectorAll(".ai-subnav [data-ai-view]"));
  const detailSelect=by("local-ai-detail-select"), overview=by("local-ai-overview"),settingsView=by("local-ai-settings-view");
  const assessmentPanel=by("local-ai-assessment-panel"),monitorSettingsStatus=by("local-ai-monitor-settings-status");
  let view = "overview", inspecting = false;
  let overviewData=null, overviewReading=false, lastOverviewRead=0, overviewError="", monitorPrefsReady=false;
  const isOverviewView=()=>view==="overview"||view==="settings";
  function primaryView(next){
    if(["overview","ask","intelligence_feed","station_memory","settings"].includes(next))return next;
    return next==="anomaly_detection"?"intelligence_feed":"overview";
  }
  const memoryTools = by("local-ai-memory-tools"), memoryQuery = by("local-ai-memory-query");
  const memorySearch = by("local-ai-memory-search"), memoryImport = by("local-ai-memory-import");
  const memoryAdd = by("local-ai-memory-add"), memoryPrev = by("local-ai-memory-prev"), memoryNext = by("local-ai-memory-next");
  const memoryKind = by("local-ai-memory-kind"), memoryTitle = by("local-ai-memory-title"), memoryDetails = by("local-ai-memory-details"), memoryOutcome = by("local-ai-memory-outcome");
  const memoryResult = by("local-ai-memory-result");
  const memoryExport=by("local-ai-memory-export"),memoryClear=by("local-ai-memory-clear"),
    memoryAge=by("local-ai-memory-age"),memoryCleanup=by("local-ai-memory-cleanup"),
    memoryRetention=by("local-ai-memory-retention"),memoryRetentionSave=by("local-ai-memory-retention-save"),
    memoryProtect=by("local-ai-memory-protect"),memoryManagementStatus=by("local-ai-memory-management-status");
  let memoryPage = 1, memoryFilter = "", memoryMatched = 0, memoryTotal=null;
  function renderMemoryControls(busy) {
    for (const el of [memoryQuery,memorySearch,memoryImport,memoryAdd,memoryKind,memoryTitle,memoryDetails,memoryOutcome,memoryExport,memoryClear,memoryAge,memoryCleanup,memoryRetention,memoryRetentionSave,memoryProtect]) el.disabled = busy;
    memoryPrev.disabled = busy || memoryPage <= 1;
    memoryNext.disabled = busy || memoryPage*10 >= memoryMatched;
    memoryClear.disabled=memoryCleanup.disabled=busy||!memoryTotal;
    for (const el of inspectData.querySelectorAll("[data-memory-delete], [data-memory-pin]")) el.disabled = busy;
    by("local-ai-memory-page").textContent = "Page " + memoryPage + " / " + Math.max(1,Math.ceil(memoryMatched/10));
  }
  const rfTools=by("local-ai-rf-tools"), rfSelect=by("local-ai-rf-select"), rfFinalize=by("local-ai-rf-finalize"), rfDelete=by("local-ai-rf-delete"), rfRecord=by("local-ai-rf-record"), rfResult=by("local-ai-rf-result");
  const rfService=by("local-ai-rf-service"), rfCategory=by("local-ai-rf-category"), rfPeriod=by("local-ai-rf-period"), rfTitle=by("local-ai-rf-title"), rfDetails=by("local-ai-rf-details");
  let rfId=0, rfCurrent=null;
  function renderRFControls(busy){
    for(const el of [rfSelect,rfRecord,rfService,rfCategory,rfPeriod,rfTitle,rfDetails]) el.disabled=busy;
    rfFinalize.disabled=busy||!rfCurrent||rfCurrent.saved||rfCurrent.status==="measuring";
    rfDelete.disabled=busy||!rfCurrent;
  }
  const display = value => value == null ? "Unavailable" : String(value);
  const numberUnit = (value, unit) => value == null ? "Unavailable" : value + " " + unit;
  function metric(label, value, state = "unknown") {
    const tile = document.createElement("div");
    tile.className = "ai-metric"; tile.dataset.state = state;
    const name = document.createElement("span"), val = document.createElement("strong");
    name.textContent = label; val.textContent = display(value);
    tile.append(name, val); inspectMetrics.append(tile);
  }
  function atisEvidenceLines(a) {
    return ["Candidates: "+display(a.candidates)+" · Decoded: "+display(a.decoded)+" · AIS matched: "+display(a.ais_matched)+" · Photos found: "+display(a.photo_found),
      "Decode / candidates: "+numberUnit(a.decode_pct,"%")+" · AIS match / decoded: "+numberUnit(a.ais_match_pct,"%")+" · Photos / decoded: "+numberUnit(a.photo_pct,"%"),
      "Decoded without recorded match: "+display(a.decoded_without_match),
      "Recorded events, not unique vessels or all voice transmissions. No per-channel data or confirmed speaker identification."];
  }
  const signedPct = value => value == null ? "Unavailable" : (value > 0 ? "+" : "") + value + "%";
  function detailTable(title, headers, rows, outcomeColumn = -1) {
    const section = document.createElement("section");
    section.className = "ai-detail-table";
    const heading = document.createElement("h4"); heading.textContent = title;
    const scroll = document.createElement("div"); scroll.className = "ai-table-scroll";
    const table = document.createElement("table"), head = table.createTHead(), tr = head.insertRow();
    for (const label of headers) {
      const th = document.createElement("th"); th.scope = "col"; th.textContent = label; tr.append(th);
    }
    const body = table.createTBody();
    for (const row of rows) {
      const line = body.insertRow();
      for (const [index,value] of row.entries()) {
        const cell = line.insertCell(); cell.textContent = display(value);
        if (index === outcomeColumn) {
          cell.dataset.recoveryOutcome = String(value).replaceAll(" ", "_");
        }
      }
    }
    scroll.append(table); section.append(heading,scroll); inspectData.append(section);
    return section;
  }
  function comparisonBars(label, metric, unit, currentLabel="Last 24h", baselineLabel="Prior 7d") {
    const group = document.createElement("div"); group.className = "ai-compare-group";
    const title = document.createElement("strong"); title.textContent = label + " · " + signedPct(metric.change_pct);
    group.append(title);
    const max = Math.max(metric.current_mean ?? 0, metric.baseline_mean ?? 0, 0.000001);
    for (const [name,value,style] of [[currentLabel,metric.current_mean,"current"],[baselineLabel,metric.baseline_mean,"baseline"]]) {
      const row = document.createElement("div"); row.className = "ai-compare-row";
      const text = document.createElement("span"); text.textContent = name;
      const track = document.createElement("div"); track.className = "ai-compare-track";
      const bar = document.createElement("div"); bar.className = "ai-compare-bar " + style;
      bar.style.width = (value == null ? 0 : Math.max(0,Math.min(100,100*value/max))) + "%";
      const number = document.createElement("span"); number.textContent = numberUnit(value,unit);
      track.append(bar); row.append(text,track,number); group.append(row);
    }
    inspectData.append(group);
  }
  function note(text) {
    const p = document.createElement("p"); p.className = "ai-detail-note"; p.textContent = text; inspectData.append(p);
  }
  function renderPerformance(data) {
    const labels = {targets:"Targets",rate:"Messages/sec",range_nm:"Range (NM)"};
    for (const [key,name] of receptionServices) {
      for (const [metricKey, label] of Object.entries(labels)) {
        const m = data.services[key].metrics[metricKey];
        metric(name + " · " + label, signedPct(m.change_pct),m.status === "above" ? "ok" : m.status === "below" ? "attention" : "unknown");
      }
      comparisonBars(name + " message rate",data.services[key].metrics.rate,"msg/s");
      const service = data.services[key];
      detailTable(name + " reception",["Metric","24h mean","7d mean","24h peak","7d peak","Change"],Object.entries(labels).map(([k,label])=>{
        const m=service.metrics[k];
        return [label,m.current_mean,m.baseline_mean,m.current_peak,m.baseline_peak,m.change_pct == null ? m.status.replaceAll("_"," ") : signedPct(m.change_pct)];
      }));
      note("Active samples: " + display(service.current_active_samples) + " / " + display(service.baseline_active_samples) + " · Inactive: " + display(service.current_inactive_samples) + " / " + display(service.baseline_inactive_samples));
      note("Valid samples (24h / prior 7d): " + Object.entries(labels).map(([k,l])=>l+" "+service.metrics[k].current_valid_samples+"/"+service.metrics[k].baseline_valid_samples).join(" · "));
    }
    note("Coverage: 24h " + numberUnit(data.current.coverage_pct,"%") + " · prior 7d " + numberUnit(data.baseline.coverage_pct,"%"));
    note("Current: " + data.current.window_start_utc + " → " + data.current.window_end_utc + " · Baseline: " + data.baseline.window_start_utc + " → " + data.baseline.window_end_utc);
    note(data.scope);
    const coverage=data.coverage;
    if(coverage){
      note("Directional reception coverage · "+coverage.status+(coverage.reason?" · "+coverage.reason:""));
      for(const [key,name] of receptionServices){
        const c=coverage.services?.[key];
        if(!c)continue;
        detailTable(name+" · directional coverage",["Sector","24h targets","Prior 7d targets","Target change","24h range (NM)","Prior 7d range (NM)","Range change","Range minutes 24h / 7d"],
          c.sectors.map(s=>[s.direction,s.current_targets,s.prior_targets,signedPct(s.target_change_pct),s.current_range_nm,s.prior_range_nm,signedPct(s.range_change_pct),s.current_range_minutes+" / "+s.prior_range_minutes]));
        note(name+": valid directional minutes "+c.current_minutes+" / 1440 · prior "+c.prior_minutes+" / 10080. "+(c.status==="ok"?"Comparison available where supported.":"Collecting comparable history."));
      }
      note(coverage.scope);
    }
  }
  function renderMissions(data) {
    if (!data.summary) { note(data.reason || "Mission history unavailable."); return; }
    const m = data.summary;
    metric("Stored missions",m.missions);
    metric("Success",numberUnit(m.success_pct,"%"),m.success_pct === 100 ? "ok" : "unknown");
    metric("Images",m.images);
    metric("Best peak SNR",numberUnit(m.peak_snr_best_db,"dB"));
    metric("Total frames",m.frames);
    metric("Mean quality",numberUnit(m.quality_mean_pct,"%"));
    const rows = group=>group.groups.map(g=>[g.name,g.missions,numberUnit(g.success_pct,"%"),numberUnit(g.peak_snr_mean_db,"dB"),numberUnit(g.peak_snr_best_db,"dB"),g.snr_samples,g.images]);
    for (const [label,group] of [["By satellite",data.satellites],["By receiver",data.receivers]]) {
      detailTable(label,["Name","Missions","Success","Mean peak SNR","Best peak SNR","SNR samples","Images"],rows(group));
      if (group.omitted_groups) note(group.omitted_groups + " additional groups not displayed.");
    }
    detailTable("By maximum elevation",["Elevation","Missions","Success","Mean peak SNR","SNR samples"],data.elevation.map(g=>[g.name,g.missions,numberUnit(g.success_pct,"%"),numberUnit(g.peak_snr_mean_db,"dB"),g.snr_samples]));
    const trend=data.satellite_performance;
    if(trend){
      note("Satellite Performance · "+trend.status+" · Previous: "+trend.prior_start_utc+" → "+trend.current_start_utc+" · Recent: "+trend.current_start_utc+" → "+trend.end_utc);
      const change=(value,unit)=>value==null?"Unavailable":(value>0?"+":"")+value+" "+unit;
      const pair=(a,b,unit)=>numberUnit(a,unit)+" → "+numberUnit(b,unit);
      detailTable("Matched satellite performance",["Satellite / pipeline","Receiver / elevation","Completed prior → recent","Success prior → recent","Success Δ","Peak SNR prior → recent","SNR Δ","Quality prior → recent","Quality Δ","Measured SNR / quality (prior → recent)"],
        trend.cohorts.map(r=>[r.cohort+". "+r.satellite+" / "+r.pipeline,r.receiver+" / "+r.elevation,
          r.prior_completed+" → "+r.current_completed,pair(r.prior_success_pct,r.current_success_pct,"%"),change(r.success_change_pp,"pp"),
          pair(r.prior_snr_db,r.current_snr_db,"dB"),change(r.snr_change_db,"dB"),
          pair(r.prior_quality_pct,r.current_quality_pct,"%"),change(r.quality_change_pp,"pp"),
          r.prior_snr_samples+" → "+r.current_snr_samples+" / "+r.prior_quality_samples+" → "+r.current_quality_samples]));
      note("Eligible completed missions: "+trend.eligible_missions+" · Missing match fields: "+trend.missing_match_fields+" · Matched cohorts: "+trend.total_cohorts+" · Omitted: "+trend.omitted_cohorts);
      if(!trend.cohorts.length)note("No completed missions with all matching fields in the selected comparison windows.");
      note(trend.scope);
    }
    note("Results: " + Object.entries(m.results).map(([k,v])=>k+": "+v).join(" · ") + " · Unknown: " + m.unknown_result);
    note("Success: "+m.success+" / "+m.completed+" known completed · Cancelled: "+m.cancelled+" · Simulations excluded: "+data.excluded_simulations+" · Retained records: "+data.retained_records+" · Undated records: "+data.undated_records);
    note("Measurements available: SNR "+m.snr_samples+" · images "+m.image_samples+" · frames "+m.frame_samples+" · quality "+m.quality_samples+" · Mean duration "+numberUnit(m.duration_mean_s,"s"));
    note(data.scope);
  }
  function distribution(title, counts) {
    const block = document.createElement("section"); block.className = "ai-compare-group";
    const heading = document.createElement("strong"); heading.textContent = title; block.append(heading);
    const max = Math.max(1,...Object.values(counts));
    for (const [label,count] of Object.entries(counts)) {
      const row = document.createElement("div"); row.className = "ai-distribution-row";
      const name = document.createElement("span"); name.textContent = label;
      const track = document.createElement("div"); track.className = "ai-compare-track";
      const bar = document.createElement("div"); bar.className = "ai-compare-bar"; bar.style.width = (100*count/max)+"%";
      const n = document.createElement("span"); n.textContent = count;
      track.append(bar); row.append(name,track,n); block.append(row);
    }
    inspectData.append(block);
  }
  function aviationFieldLines(q) {
    if(!q)return [];
    return ["Field quality: "+display(q.outside_rows)+"/"+display(q.comparable)+" comparable reports outside local diagnostic bounds",
      ...Object.entries(q.fields||{}).map(([k,v])=>k+": "+v.usable+" usable / "+v.missing+" missing / "+v.outside+" outside"),
      "Barometric/geometric altitude differences >=5000 ft: "+q.altitude_disagreements+"/"+q.altitude_pairs+" pairs",
      "Vertical rate differences >=6000 ft/min: "+q.vertical_rate_disagreements+"/"+q.vertical_rate_pairs+" pairs",q.scope];
  }
  function renderAviation(data) {
    metric("Radius",numberUnit(data.radius_km,"km"));
    metric("Positioned aircraft",data.aircraft,data.status==="ok"?"ok":"unknown");
    metric("Rotorcraft",data.helicopters);
    metric("Ground aircraft",data.ground_aircraft);
    metric("Mean altitude",numberUnit(data.altitude_mean_ft,"ft"));
    metric("Max range",numberUnit(data.max_range_nm,"NM"));
    const decoder=data.decoder_window||{};
    if(decoder.status==="ok"){
      detailTable("Readsb · latest minute interval",["Processed samples","Dropped samples","Lost samples","Decoded messages","End (local)"],
        [[decoder.samples_processed,decoder.samples_dropped,decoder.samples_lost,decoder.messages,localHealthTime(decoder.end_utc)]]);
    } else note("Readsb sample window: "+(decoder.reason||"Unavailable"));
    if (data.status!=="ok") { note(data.reason || "Aviation data unavailable."); return; }
    distribution("Reported vertical motion · excluding reported ground",data.vertical_motion||{});
    note("Climb / descent threshold: ±500 ft/min; missing rates are unknown. This is not a flight path or landing/takeoff detection.");
    distribution("Altitude distribution · excluding reported ground",data.altitude_bands);
    const q=data.field_quality;
    if(q){
      detailTable("Reported field quality · selected radius",["Field","Usable","Missing","Outside bounds"],
        Object.entries(q.fields).map(([key,v])=>[key,v.usable,v.missing,v.outside]));
      note(aviationFieldLines(q).filter((_,i)=>i===0||i>Object.keys(q.fields).length).join("\n"));
    }
    distribution("Reported / inferred aircraft category",data.categories);
    note("Mean speed: "+numberUnit(data.speed_mean_knots,"kn")+" · altitude samples: "+data.altitude_samples+" · speed samples: "+data.speed_samples);
    note("Station message rate: "+numberUnit(data.message_rate_station,"msg/s")+" · excluded surface targets: "+data.surface_targets_excluded);
    note(data.scope);
  }
  function renderMemory(data) {
    memoryMatched=data.matched ?? 0;
    memoryTotal=data.total;
    memoryRetention.value=String(data.retention_days||0);
    memoryManagementStatus.textContent=(data.pinned_count??0)+" protected · "+(data.retention_days?data.retention_days+"-day automatic retention":"Automatic retention off")+". Age-based cleanup keeps protected entries; Clear all removes them too. Learned vessel behaviour is separate.";
    metric("Stored entries",data.total);
    metric("Incidents / log entries",data.total == null ? null : (data.counts.incident ?? 0));
    metric("Hardware changes",data.total == null ? null : (data.counts.hardware ?? 0));
    metric("Configuration",data.total == null ? null : (data.counts.configuration ?? 0));
    metric("Notes",data.total == null ? null : (data.counts.note ?? 0));
    metric("Search matches",data.matched);
    if (data.reason) note(data.reason);
    else if (!data.entries.length) note("No entries on this page. Add a technical note or import recent logs.");
    for (const entry of data.entries) {
      const card=document.createElement("article"); card.className="ai-memory-entry";
      const head=document.createElement("div"); head.className="ai-memory-entry-head";
      const title=document.createElement("strong"); title.textContent=entry.title;
      const del=document.createElement("button"); del.type="button"; del.className="control-button ai-danger"; del.textContent="Delete"; del.setAttribute("data-local-ai-control",""); del.dataset.memoryDelete=String(entry.id);
      del.addEventListener("click",()=>{if(confirm("Delete this station memory entry? Imported entries may reappear if the original log is imported again.")) memoryAction({action:"delete",id:entry.id});});
      const actions=document.createElement("div"); actions.className="ai-memory-toolbar";
      const pin=document.createElement("button");pin.type="button";pin.className="control-button ai-secondary";pin.textContent=entry.pinned?"Unprotect":"Protect";pin.setAttribute("data-local-ai-control","");pin.dataset.memoryPin=String(entry.id);
      pin.setAttribute("aria-pressed",String(!!entry.pinned));
      pin.addEventListener("click",()=>memoryAction({action:"pin",id:entry.id,pinned:!entry.pinned}));
      actions.append(pin,del);head.append(title,actions);
      const meta=document.createElement("div"); meta.className="ai-subtitle"; meta.textContent=entry.kind+" · "+entry.source+" · "+new Date(entry.created_utc).toLocaleString()+(entry.pinned?" · Protected":"");
      const body=document.createElement("div"); body.textContent=entry.details;
      const outcome=document.createElement("div"); outcome.className="ai-memory-outcome"; outcome.textContent=entry.outcome ? "Outcome: "+entry.outcome : "";
      card.append(head,meta,body,outcome); inspectData.append(card);
    }
    note(data.scope+" AI sees at most the first six entries on this page, with shortened details/outcomes.");
  }
  async function memoryAction(body) {
    if(view!=="station_memory" || pending || !snapshot?.enabled || !snapshot?.installed || snapshot.busy) return;
    epoch++; pending=true; render(); memoryResult.textContent="Working...";
    let changed=false;
    try {
      const data=await api("memory",body);
      changed=body.action!=="export";
      if(body.action==="export"){
        const blob=new Blob([JSON.stringify(data.export,null,2)],{type:"application/json"});
        const url=URL.createObjectURL(blob),link=document.createElement("a");
        link.href=url;link.download="sdrcc-station-memory-"+new Date().toISOString().slice(0,10)+".json";
        document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
        memoryResult.textContent="Exported "+data.export.entries.length+" entries.";
      } else if(body.action==="clear"||body.action==="delete_older"){
        memoryPage=1;memoryFilter=memoryQuery.value="";
        inspectAnswer.textContent="";
        memoryResult.textContent="Deleted "+data.deleted+" entries."+ (body.action==="clear"?" New events will still be recorded.":" Protected entries retained.");
      } else if(body.action==="retention"){
        memoryResult.textContent="Retention saved. Applies to new writes and hourly maintenance.";
      } else if(body.action==="pin"){
        memoryResult.textContent=body.pinned?"Entry protected.":"Entry unprotected.";
      } else if(body.action==="add"){
        memoryTitle.value=memoryDetails.value=memoryOutcome.value="";memoryProtect.checked=true;
        by("local-ai-memory-form").open=false;
        memoryFilter=memoryQuery.value=""; memoryPage=1;
        memoryResult.textContent="Note saved.";
      } else if(body.action==="import"){
        memoryPage=1; memoryFilter=memoryQuery.value="";
        memoryResult.textContent="Imported "+data.added+" of "+data.matched+" matching log entries. "+Object.entries(data.sources).map(([k,v])=>k+": "+v).join(" · ")+(data.truncated?" · Limited":"");
      } else { memoryPage=1; memoryResult.textContent="Entry deleted."; }
    } catch(err){memoryResult.textContent=err.message;}
    finally{epoch++; pending=false; render(); if(changed) await inspect(); else schedule();}
  }
  const anomalySettings=by("local-ai-anomaly-settings"), anomalyEnabled=by("local-ai-anomaly-enabled"), anomalyMqtt=by("local-ai-anomaly-mqtt"), anomalySave=by("local-ai-anomaly-save"), anomalyCount=by("local-ai-anomaly-count");
  const anomalyAuto=by("local-ai-anomaly-auto"), anomalyRecovery=by("local-ai-anomaly-recovery"), anomalyAISRecovery=by("local-ai-anomaly-ais-recovery");
  const geographyPanel=by("local-ai-maritime-geography"), geographyToggle=by("local-ai-geography-toggle"),
    geographyRefresh=by("local-ai-geography-refresh"), geographyClear=by("local-ai-geography-clear");
  const geographyClearPanel=by("local-ai-geography-clear-panel"), geographyClearText=by("local-ai-geography-clear-text"),
    geographyClearConfirm=by("local-ai-geography-clear-confirm"), geographyClearCancel=by("local-ai-geography-clear-cancel");
  let geographyActionFeedback=null;
  const shipApprovalList=by("local-ai-ship-approvals"), shipApprovalSearch=by("local-ai-ship-approval-search");
  let shipApprovalKey="";
  function patternDescription(v){
    return v.rule==="ais_motion"?"Speed drop · "+v.max_sog_knots+" kn → stop / "+v.drop_seconds+" s":
      (v.rule==="ais_loop"?"Circular movement":"Course change")+" · "+v.turn_deg+"° / "+v.max_sog_knots+" kn";
  }
  function paintShipApprovals(b,busy,ready){
    if(!shipApprovalList||!shipApprovalSearch)return;
    const available=ready&&b?.status==="ok";
    const rows=available?(b.ship_approvals||[]):[];
    const query=shipApprovalSearch.value.trim().toLowerCase();
    const matches=rows.filter(v=>(v.name+" "+v.mmsi+" "+v.profile+" "+patternDescription(v)).toLowerCase().includes(query));
    shipApprovalSearch.disabled=busy||!available||!rows.length;
    by("local-ai-ship-approval-count").textContent=available?String(rows.length)+" / "+(b.ship_capacity||250):"—";
    const key=JSON.stringify([available,!!busy,query,rows.length,matches]);
    if(key===shipApprovalKey)return;
    shipApprovalKey=key;shipApprovalList.replaceChildren();
    if(!matches.length){
      const empty=document.createElement("p");empty.className="ai-note";
      empty.textContent=!available?"Ship learning data unavailable.":rows.length?"No matching ship patterns.":"No ship patterns yet. Use Normal ship on an eligible vessel alert.";
      shipApprovalList.append(empty);return;
    }
    for(const v of matches){
      const item=document.createElement("div");item.className="ai-ship-approval";
      const info=document.createElement("div");
      const title=document.createElement("strong");title.textContent=v.name+" · MMSI "+v.mmsi;
      const description=document.createElement("small");description.textContent=patternDescription(v)+" · "+v.profile+" · "+localHealthTime(v.confirm_utc);
      info.append(title,description);
      const remove=document.createElement("button");remove.type="button";remove.className="control-button ai-danger";
      remove.dataset.localAiControl="";remove.dataset.shipApprovalId=v.id;remove.textContent="Remove";
      remove.setAttribute("aria-label","Remove "+v.name+" — "+patternDescription(v));
      remove.disabled=busy||!available;
      remove.addEventListener("click",()=>geographyAction("forget_ship_manoeuvre",v.id));
      item.append(info,remove);shipApprovalList.append(item);
    }
  }
  shipApprovalSearch?.addEventListener("input",()=>paintGeography(snapshot,pending||!snapshot||snapshot.busy));
  function showGeographyClear(open) {
    if(!geographyClearPanel)return;
    geographyClearPanel.hidden=!open;
    geographyClear.setAttribute("aria-expanded",String(open));
    geographyClearText.value="";
    geographyClearConfirm.disabled=true;
    if(open)geographyClearText.focus();
  }

  function paintGeography(s,busy) {
    if(!geographyPanel||!aisAvailable)return;
    const g=overviewData?.maritime_geography, b=overviewData?.manoeuvre_learning;
    const available=!!s?.enabled&&!!s?.installed;
    const ready=available&&monitorPrefsReady&&!overviewError&&!!g;
    const state=ready?g.status:available?(overviewError?"unavailable":"checking"):"unavailable";
    const labels={off:g?.cache_available?"Paused":"Disabled",downloading:"Downloading…",cached:"Ready",no_home:"Home Position required",
      waiting:"Waiting",failed:"Download failed",unavailable:"Unavailable",checking:"Checking…"};
    const stateNode=by("local-ai-geography-state");
    stateNode.textContent=labels[state]||"Unavailable";stateNode.dataset.state=state;
    by("local-ai-geography-mapped").textContent=ready?(!g.enabled&&g.cache_available?String(g.saved_points??0)+" (saved)":String(g.points??0)):"—";
    const learned=ready&&b?.status==="ok"&&Number.isInteger(b.geographic_zones)&&Number.isInteger(b.learned_zones);
    by("local-ai-geography-learning").textContent=learned?String(b.geographic_zones-b.learned_zones):"—";
    by("local-ai-geography-learned").textContent=learned?String(b.learned_zones):"—";
    let message=!available?"Install and enable Local AI first.":overviewError||"Reading regional map status…";
    if(ready){
      const retry=Number(g.retry_seconds)||0;
      const retryText=retry>0?" Retry available in "+Math.ceil(retry/60)+" min.":"";
      message=state==="off"?(g.cache_available?"Map import paused. Saved regional features are ready to use when resumed.":"Enable regional map import to download public map features."):
        state==="downloading"?(g.cache_available?"Updating regional map features. Existing map data remains available.":"Downloading features around Home Position. This may take a minute.") :
        state==="no_home"?"Configure Home Position in System → Maintenance first.":
        state==="failed"?"Map provider unavailable. No map features are cached."+retryText:
        state==="cached"?(g.points?"Map features downloaded.":"Download complete; no mapped features found in this region.")+
          (g.updated_utc?" Updated: "+localHealthTime(g.updated_utc)+".":"")+(g.error?" Refresh failed; previous data retained."+retryText:""):
        "Waiting for map download."+retryText;
    }
    by("local-ai-geography-status").textContent=message;
    const mapSummary=by("local-ai-geography-summary");
    if(mapSummary){
      const h=g?.hazards;
      const hs=h?.states||{};
      const failure=ready&&g.enabled&&(g.status==="failed"||Object.values(hs).some(v=>v.includes("failed")));
      const geometryReady=ready&&g.enabled&&hs.areas==="ready"&&hs.structures==="ready";
      const cachedGeometry=ready&&g.enabled&&["areas","structures"].every(k=>hs[k]==="ready"||hs[k]?.startsWith("cached;"));
      const pending=ready&&g.enabled&&h?.area_download_pending;
      const downloading=ready&&g.enabled&&Object.values(hs).includes("updating");
      mapSummary.textContent=failure?(cachedGeometry?"Map refresh failed (cached)":"Map data incomplete"):
        downloading?"Map geometry downloading":pending?(cachedGeometry?"Map refresh pending (cached)":"Map import pending"):
        geometryReady?"Map geometry ready":ready&&g.enabled&&h?"Map geometry waiting":labels[state]||"Unavailable";
      mapSummary.dataset.state=failure||pending?"attention":geometryReady?"ready":"";
    }
    const geometry=by("local-ai-hazard-map-status");
    if(geometry){
      const h=g?.hazards;
      geometry.textContent=ready&&h? "Hazard geometry · Structures: "+(h.states?.structures||"Unavailable")+" ("+(h.counts?.structures||0)+") · Land/water areas: "+(h.states?.areas||"Unavailable")+" ("+(h.counts?.areas||0)+")"+(h.retry_seconds>0?" · Retry in "+Math.ceil(h.retry_seconds/60)+" min":""):"Hazard geometry status unavailable.";
      if(ready&&h?.area_download_pending){
        geometry.textContent+=" · Land/water parts saved: "+h.area_parts_saved+"/"+h.area_parts_total+" · resumes automatically; oversized parts split during download; partial data not active";
      }
      if(ready&&h?.errors){
        const errors=[["Structures",h.errors.structures],["Land/water",h.errors.areas]].filter(([,reason])=>reason);
        if(errors.length)geometry.textContent+=" · "+errors.map(([name,reason])=>name+": "+reason).join(" · ");
      }
    }
    const adaptiveToggle=by("local-ai-adaptive-toggle");
    const adaptiveStatus=by("local-ai-adaptive-status");
    const adaptive=g?.adaptive;
    if(adaptiveToggle&&adaptiveStatus){
      adaptiveToggle.textContent=adaptive?.enabled?"Disable adaptive coverage":"Enable adaptive coverage";
      adaptiveToggle.disabled=busy||!ready||!adaptive||(!g?.enabled&&!adaptive.enabled);
      const stateLabels={off:"Disabled",paused:"Paused with regional map import",no_home:"Home Position required",
        learning:"Learning reception coverage",downloading:"Downloading selected tile",waiting:"Waiting for tile downloads",ready:"Selected geometry cached"};
      adaptiveStatus.textContent=ready&&adaptive?
        (stateLabels[adaptive.state]||"Unavailable")+" · "+adaptive.observed+" observed tiles · "+adaptive.selected+"/"+adaptive.limit+" selected · "+adaptive.ready+" with structures and land/water data · "+adaptive.points+" with extra map points"+
        (adaptive.failed?" · "+adaptive.failed+" tile download(s) failed; retry later":"")+
        (adaptive.areas_pending?" · "+adaptive.areas_pending+" tile area download(s) pending":"")+
        (adaptive.retry_seconds?" · Next download slot in "+Math.ceil(adaptive.retry_seconds/60)+" min":""):
        "Adaptive map coverage unavailable.";
    }
    geographyToggle.textContent=g?.enabled?"Pause map import":g?.cache_available?"Resume map import":"Enable regional map import";
    geographyToggle.disabled=busy||!ready;
    geographyRefresh.hidden=!g?.enabled;
    geographyRefresh.disabled=busy||!ready||state==="downloading"||state==="no_home"||Number(g?.retry_seconds)>0;
    paintShipApprovals(b,busy,available&&monitorPrefsReady&&!overviewError);
    geographyClear.hidden=!b?.approvals;
    geographyClear.disabled=busy||!ready||b?.status!=="ok";
    by("local-ai-geography-toggle-hint").textContent=g?.enabled?"Pause map context; keep downloaded features and learned manoeuvres.":g?.cache_available?"Use saved features immediately; download only if a refresh is due.":"Download public map features around Home Position.";
    by("local-ai-geography-refresh-wrap").hidden=geographyRefresh.hidden;
    by("local-ai-geography-clear-wrap").hidden=geographyClear.hidden;
    if(geographyClear.hidden&&!geographyClearPanel.hidden)showGeographyClear(false);
    geographyClearText.disabled=busy||!ready;
    geographyClearCancel.disabled=busy;
    geographyClearConfirm.disabled=busy||!ready||geographyClear.hidden||geographyClearPanel.hidden||geographyClearText.value!=="CLEAR BEHAVIOUR";
    const feedback=by("local-ai-geography-feedback");
    feedback.hidden=!geographyActionFeedback;
    feedback.textContent=geographyActionFeedback?.message||"";
    feedback.dataset.actionState=geographyActionFeedback?.state||"info";

  }
  async function geographyAction(action,approvalId=null) {
    if(pending||view!=="settings"||!aisAvailable||!snapshot?.enabled||!snapshot?.installed||snapshot.busy||!monitorPrefsReady)return;
    const confirmation=action==="clear_manoeuvre_learning"?geographyClearText.value:undefined;
    if(action==="clear_manoeuvre_learning"&&(geographyClearPanel.hidden||confirmation!=="CLEAR BEHAVIOUR"))return;
    if(action==="forget_ship_manoeuvre"&&!(overviewData?.manoeuvre_learning?.ship_approvals||[]).some(v=>v.id===approvalId))return;
    geographyActionFeedback={message:"Applying change…",state:"info"};epoch++;pending=true;render();
    try{
      const data=await api("anomaly-action",{action,...(confirmation?{confirmation}:{}),...(approvalId?{approval_id:approvalId}:{})});
      overviewData=visibleAnomaly(data.evidence,adsbAvailable,aisAvailable);
      overviewError="";applyMonitorPreferences(overviewData);
      if(action==="clear_manoeuvre_learning")showGeographyClear(false);
      geographyActionFeedback={state:"success",message:
        action==="clear_manoeuvre_learning"?"Learned vessel and location behaviour cleared. Map data and Station Memory retained.":
        action==="forget_ship_manoeuvre"?"Ship pattern removed. Similar movements can produce alerts again. Other approvals remain.":
        action==="enable_maritime_zones"?(data.evidence?.maritime_geography?.cache_available?"Map import resumed. Saved regional features available.":"Map import enabled. Check the download status above."):
        action==="disable_maritime_zones"?"Map import paused. Saved map and learned behaviour retained.":
        action==="enable_adaptive_coverage"?"Adaptive coverage enabled. Repeated AIS observations select additional map tiles.":
        action==="disable_adaptive_coverage"?"Adaptive coverage disabled. The original regional map remains available.":
        "Map refresh requested. Check the download status above."};
    }catch(error){geographyActionFeedback={state:"error",message:String(error.message||error)};}
    finally{epoch++;pending=false;lastOverviewRead=0;render();schedule();void readOverview();}
  }
  geographyToggle?.addEventListener("click",()=>geographyAction(overviewData?.maritime_geography?.enabled?"disable_maritime_zones":"enable_maritime_zones"));
  geographyRefresh?.addEventListener("click",()=>geographyAction("refresh_maritime_zones"));
  by("local-ai-adaptive-toggle")?.addEventListener("click",()=>geographyAction(overviewData?.maritime_geography?.adaptive?.enabled?"disable_adaptive_coverage":"enable_adaptive_coverage"));
  geographyClear?.addEventListener("click",()=>showGeographyClear(geographyClearPanel.hidden));
  geographyClearCancel?.addEventListener("click",()=>{showGeographyClear(false);geographyClear.focus();});
  geographyClearText?.addEventListener("input",()=>paintGeography(snapshot,pending||!snapshot||snapshot.busy));
  geographyClearConfirm?.addEventListener("click",()=>geographyAction("clear_manoeuvre_learning"));
  let anomalyDirty=false;
  let anomalyActionMessage = "";
  let anomalyActionState="info", lastAlertFeedback=null, actionHintSequence=0;
  function actionWithHint(button,hint) {
    const wrap=document.createElement("div");wrap.className="ai-action-with-hint";
    const text=document.createElement("small");text.className="ai-action-hint";
    text.id="ai-action-hint-"+(++actionHintSequence);text.textContent=hint;
    button.setAttribute("aria-describedby",text.id);button.title=hint;wrap.append(button,text);
    return wrap;
  }
  function manoeuvreAction(action){return ["normal_manoeuvre","normal_place","normal_ship"].includes(action);}
  function learningReasons(event,v){
    // Use the server's validation of the retained opening sample; old
    // responses fail closed rather than inventing a ship or location.
    const index=event.local_vessels?.indexOf(v);
    if(event.learning_unavailable?.[index])return event.learning_unavailable[index];
    return {ship:"Learning eligibility unavailable; refresh the station.",place:"Learning eligibility unavailable; refresh the station."};
  }
  function learningChoices(event,v){
    const reasons=learningReasons(event,v);
    return {ship:reasons.ship===null,place:reasons.place===null};
  }
  function alertActionHint(action,event,index) {
    if(action==="acknowledge")return "Mark as seen. The alert stays open.";
    if(action==="reset")return "Close this alert. History and learning stay; it can trigger again.";
    if(action==="recheck")return "Read fresh diagnostics without closing alerts or advancing scheduled checks.";
    if(manoeuvreAction(action)){
      const vessel=event?.local_vessels?.[index];
      const remaining=(event?.local_vessels||[]).filter((v,i)=>i!==index&&!v.normal_manoeuvre_at).length;
      const closes=!remaining&&!event?.local_vessels_omitted;
      if(vessel?.normal_manoeuvre_at)return closes?"Close this reviewed alert without adding another learning example.":"Feedback saved for this vessel; other examples remain.";
      const effect=closes?" Closes this alert; monitoring continues.":" Other unreviewed examples remain open.";
      if(action==="normal_place")return "Location learning: 3 similar examples from distinct ships and observation windows. This applies only here."+effect;
      if(action==="normal_ship")return "Approve this ship’s similar pattern here or elsewhere, not every manoeuvre."+effect;
      return "Record a normal manoeuvre note; no eligible learning sample."+effect;
    }
    return "";
  }
  function paintAlertFeedback(){
    for(const card of page.querySelectorAll("[data-alert-id]")){
      const node=card.querySelector(".ai-alert-action-feedback");
      if(!node)continue;
      const feedback=lastAlertFeedback?.id===card.dataset.alertId?lastAlertFeedback:null;
      node.hidden=!feedback;node.textContent=feedback?.message||"";
      node.dataset.actionState=feedback?.state||"info";
    }
  }
  function reportAlertAction(event,message,state){
    anomalyActionMessage=message;anomalyActionState=state;
    lastAlertFeedback=event?{id:event.id,message,state}:null;
    if(view==="overview")setOverviewActionStatus(message,state);
    else{
      const node=inspectData.querySelector(".ai-anomaly-action-message");
      if(node){node.textContent=message;node.dataset.actionState=state;}
    }
    paintAlertFeedback();
  }
  let lastAnomalyRead = 0;
  let assessmentSnapshot = null;
  function anomalySignature(data) {
    return JSON.stringify([data.status, (data.active || []).map(a => [a.rule,a.id,!!a.acknowledged_at]).sort(),
      Object.entries(data.checks || {}).map(([key,c]) => [key,c.state,c.presentation]).sort()]);
  }
  function assessmentStaleness(previous, current) {
    if (!previous || !current) return "";
    if (anomalySignature(previous) !== anomalySignature(current)) return "Observations or alert states changed since this assessment. Analyze again for an updated assessment.";
    const elapsed = Date.parse(current.observed_utc) - Date.parse(previous.observed_utc);
    return elapsed >= 300000 ? "Assessment is over 5 minutes older than the current observations. Analyze again if needed." : "";
  }
  function updateAssessmentNotice(data) {
    const notice=inspectAnswer.querySelector(".ai-assessment-stale");
    if (!notice || !assessmentSnapshot) return;
    const message=assessmentStaleness(assessmentSnapshot,data);
    notice.textContent=message;
    notice.hidden=!message;
  }
  function alertButton(label, action, event, disabled=false, index=null, unavailable=null) {
    const button=document.createElement("button");
    button.type="button";button.className="control-button ai-secondary";
    button.dataset.localAiControl="";button.dataset.anomalyAction=action;
    button.textContent=label;button.disabled=disabled;
    button.dataset.originalDisabled=String(disabled);
    button.addEventListener("click",()=>performAlertAction(action,event,index));
    const wrap=actionWithHint(button,unavailable||alertActionHint(action,event,index));
    if(unavailable)wrap.dataset.learningUnavailable="";
    return wrap;
  }
  async function performAlertAction(action,event,index=null) {
    if(pending || !["overview","anomaly_detection"].includes(view) || snapshot?.busy || !snapshot?.enabled || !snapshot?.installed) return;
    epoch++;pending=true;
    const review=manoeuvreAction(action);
    const vesselName=review?(event?.local_vessels?.[index]?.name||event?.local_vessels?.[index]?.mmsi||""): "";
    reportAlertAction(event,review?"Saving manoeuvre…":action==="reset"?"Closing alert…":action==="acknowledge"?"Marking alert as seen…":"Reading fresh diagnostics…","info");
    render();
    try {
      const data=await api("anomaly-action",{action,rule:event?.rule,id:event?.id,...(review?{index}:{})});
      const feedback=data.evidence?.manoeuvre_feedback,scope=data.evidence?.manoeuvre_feedback_scope;
      const progress=Number.isInteger(data.evidence?.manoeuvre_geo_feedback_count)?" Location approvals (distinct ships / windows): "+Math.min(data.evidence.manoeuvre_geo_feedback_count,3)+"/3.":"";
      const reviewMessage=scope==="ship"&&(feedback==="saved"||feedback==="already_known")?
        "Normal ship saved. Similar manoeuvres by this ship are informational at any location.":
        scope==="place"&&feedback==="saved"?"Normal place saved. Location learning example recorded."+progress:
        feedback==="duplicate_window"?"Normal manoeuvre saved. Same 20-minute observation window; no additional learning credit."+progress:
        feedback==="already_saved"?"Normal manoeuvre already recorded.":
        feedback==="saved"?"Normal manoeuvre saved. Legacy learning example recorded."+progress:
        "Normal manoeuvre saved in Station Memory; no new learning example.";
      anomalyActionMessage=review?
        reviewMessage+(vesselName?" Vessel: "+vesselName+".":"")+(data.evidence?.manoeuvre_alert_closed?" Alert closed. History and learning retained; monitoring continues.":event?.local_vessels_omitted?" Alert remains open: additional vessels were not retained for individual review. Reset alert closes the episode.":" Alert remains open until the other vessels are reviewed.") :
        action==="reset"?"Alert closed: "+(event?.title||"Alert")+". History and learned behaviour retained. Monitoring continues; not a repair.":action==="acknowledge"?"Alert marked as seen. It remains open and monitoring continues.":"Fresh diagnostic sample collected. Scheduled confirmation counts unchanged.";
      reportAlertAction(event,anomalyActionMessage,"success");
      if(view==="overview"){
        overviewData=visibleAnomaly(data.evidence,adsbAvailable,aisAvailable);
        overviewError="";lastOverviewRead=Date.now();
        setOverviewActionStatus(anomalyActionMessage,"success");
      }else renderObservation(data.evidence);
      await updateAnomalyBadge();
    } catch(err) {
      reportAlertAction(event,err.message,"error");
      if(view==="overview")lastOverviewRead=0;
      inspectStatus.textContent=err.message;
    } finally {epoch++;pending=false;render();schedule();if(view==="overview")void refreshReplayAvailability();}
  }
  // Use only retained opening evidence. Availability is based on the
  // native viewer's current timeline, not a reset/transition timestamp.
  // The one-hour policy is an upper bound, not a guarantee of retention.
  function manoeuvreReplay(vessel, now=Date.now(), pageURL=location.href, port=8119) {
    if(!/^\d{9}$/.test(String(vessel?.mmsi||"")))return null;
    const first=Date.parse(vessel.first_report_utc), confirmed=Date.parse(vessel.confirm_report_utc);
    if(!Number.isFinite(first)||!Number.isFinite(confirmed)||first>confirmed)return null;
    const base=new URL(pageURL);
    if(!["http:","https:"].includes(base.protocol))return null;
    const url=new URL("/",base);const selectedPort=Number(port);
    url.port=Number.isInteger(selectedPort)&&selectedPort>=8120&&selectedPort<=8129?String(selectedPort):"8119";url.username="";url.password="";
    url.searchParams.set("tab","map");url.searchParams.set("zoom","16");
    // The native viewer is on another origin, so carry the SDRCC map's
    // label preference on this explicit replay link only.
    try {
      const mode=JSON.parse(globalThis.localStorage?.getItem("sdrcc.mapLab.vesselLabels")||"null")?.mode;
      if(["all","selected","off"].includes(mode))url.searchParams.set("sdrccReplayLabels",mode);
    } catch (_) { /* Native AIS label settings remain available. */ }
    url.searchParams.set("sdrccReplayMmsi",String(vessel.mmsi));
    url.searchParams.set("sdrccReplayFirst",String(Math.floor(first/1000)));
    url.searchParams.set("sdrccReplayConfirm",String(Math.floor(confirmed/1000)));
    const cell=vessel.manoeuvre_sample?.cell;
    if(Array.isArray(cell)&&cell.length===2&&cell.every(Number.isInteger)&&Math.abs(cell[0])<18000&&Math.abs(cell[1])<36000){
      url.searchParams.set("lat",String((cell[0]+.5)/200));
      url.searchParams.set("lon",String((cell[1]+.5)/200));
    }
    return {url:url.href,confirmed:Math.floor(confirmed/1000)*1000,expires:Math.floor(confirmed/1000)*1000+3600000,expired:now>=Math.floor(confirmed/1000)*1000+3600000};
  }
  function replayAvailability(confirmed,port,observation,now=Date.now()){
    if(!observation)return {state:"checking"};
    if(!Number.isFinite(observation.received)||now-observation.received>35000||now<observation.received)return {state:"checking"};
    const data=observation.data;
    if(!data||data.port!==port||![data.now,data.oldest,data.newest].every(Number.isInteger)||
       data.now<=0||data.oldest<0||data.oldest>data.newest||data.newest>data.now||
       (data.oldest===0&&data.newest!==0))return {state:"api_unavailable"};
    // Use the AIS server clock, advanced only by elapsed time since the
    // last fresh response. A short timeline after restart is not a new
    // one-hour window for previously recorded observations.
    const stationNow=data.now*1000+(now-observation.received);
    const remaining=confirmed+3600000-stationNow;
    if(remaining<=0)return {state:"expired"};
    if(data.oldest<=0||data.newest<=data.oldest||confirmed<data.oldest*1000||
       confirmed>data.newest*1000+30000)return {state:"history_unavailable"};
    return {state:"available",minutes:Math.max(1,Math.ceil(remaining/60000))};
  }
  let replayObservation=null,replayPoll=null;
  function paintReplayButton(button,now=Date.now()){
    const current=replayAvailability(Number(button.dataset.aisReplayConfirmed),
        Number(button.dataset.aisReplayPort),replayObservation,now);
    const labels={
      checking:["Checking replay history…","Waiting for native AIS-Catcher timeline."],
      api_unavailable:["Replay API unavailable","The configured AIS viewer could not supply a valid timeline. Will retry."],
      expired:["Replay expired","Outside the SDRCC one-hour replay limit."],
      history_unavailable:["History unavailable","This observation is outside currently retained AIS history. History can be shorter after restart."],
      available:["Replay manoeuvre · ≤"+current.minutes+" min","Current timeline covers this observation. Remaining time is the one-hour upper bound; vessel history may be evicted sooner. Native viewer verifies the target track."]
    };
    const [label,title]=labels[current.state];
    button.disabled=button.dataset.aisReplayChecking==="1"||current.state!=="available"||pending||!snapshot?.enabled||!snapshot?.installed;
    button.textContent=(button.dataset.aisReplayChecking==="1"?"Checking replay history…":label)+button.dataset.aisReplaySuffix;
    button.title=title;
    const hint=button.parentElement?.querySelector(".ai-action-hint");
    if(hint)hint.textContent=current.state==="available"?"View retained AIS movement in a new tab. Does not change the alert.":title;
  }
  function visibleReplayRoot(){return view==="overview"?by("local-ai-overview-alerts"):inspectView.hidden?null:inspectData;}
  function updateReplayLinks(now=Date.now()){
    for(const button of page.querySelectorAll("[data-ais-replay-confirmed]"))paintReplayButton(button,now);
  }
  async function refreshReplayAvailability(force=false){
    if(!aisAvailable)return null;
    if(replayPoll)return replayPoll;
    if(!force){
      if(document.hidden||!visible()||!visibleReplayRoot()?.querySelector("[data-ais-replay-confirmed]"))return replayObservation;
      if(replayObservation&&Date.now()-replayObservation.received>=0&&Date.now()-replayObservation.received<28000){
        updateReplayLinks();return replayObservation;
      }
    }
    replayPoll=(async()=>{
      try{
        const data=await api("replay-status");
        replayObservation={data,received:Date.now()};
      }catch(_){
        // Fail closed; do not keep a formerly successful estimate on error.
        replayObservation={data:null,received:Date.now()};
      }finally{replayPoll=null;updateReplayLinks();}
      return replayObservation;
    })();
    return replayPoll;
  }
  function vesselReplayRule(rule){
    return ["ais_motion","ais_course","ais_loop","ais_consistency","ais_persistent_turn","ais_erratic_course","ais_land_track","ais_structure_contact","ais_vessel_contact"].includes(rule);
  }
  function appendReplayActions(container,event){
    if(!aisAvailable||!vesselReplayRule(event.rule))return;
    const vessels=event.local_vessels||[];
    for(const vessel of vessels){
      const port=Number(document.body?.dataset?.aisViewerPort)||8119;
      const plan=manoeuvreReplay(vessel,Date.now(),location.href,port);
      if(!plan)continue;
      const button=document.createElement("button");
      button.type="button";button.className="control-button ai-secondary";
      button.dataset.localAiControl="";
      button.dataset.aisReplayConfirmed=String(plan.confirmed);
      button.dataset.aisReplayPort=String(new URL(plan.url).port);
      button.dataset.aisReplaySuffix=vessels.length>1?" · "+(vessel.name||vessel.mmsi):"";
      button.addEventListener("click",async()=>{
        if(button.disabled||button.dataset.aisReplayChecking==="1")return;
        const fromOverview=overview.contains(button);
        const replayMessage=text=>{if(fromOverview)setOverviewActionStatus(text);else inspectStatus.textContent=text;};
        // Reserve a blank tab during the actual user gesture (popup blockers),
        // sever its opener, and navigate only after a fresh server check.
        const tab=window.open("about:blank","_blank");
        if(!tab){replayMessage("Replay popup blocked. Allow popups for this dashboard and retry.");return;}
        try{tab.opener=null;}catch(_){tab.close();return;}
        button.dataset.aisReplayChecking="1";paintReplayButton(button);
        try{
          const observation=await refreshReplayAvailability(true);
          const current=replayAvailability(plan.confirmed,Number(button.dataset.aisReplayPort),observation);
          if(current.state!=="available"){
            tab.close();
            replayMessage(current.state==="expired"?"Replay expired.":current.state==="history_unavailable"?"Replay history is no longer available.":"Replay availability could not be verified.");
            return;
          }
          if(!tab.closed)tab.location.replace(plan.url);
        }catch(_){
          tab.close();replayMessage("Replay could not be opened.");
        }finally{
          delete button.dataset.aisReplayChecking;paintReplayButton(button);updateReplayLinks();
        }
      });
      container.append(actionWithHint(button,"View retained AIS movement in a new tab. Does not change the alert."));
      paintReplayButton(button);
    }
  }
  function localVesselLines(event) {
    const rows = (event.local_vessels || []).map(v =>
      (v.name || "Name unavailable") + " · MMSI " + v.mmsi + " · " + v.measurement +
      (v.map_context?" · Mapped nearby: "+v.map_context.kind+(v.map_context.name?" · "+v.map_context.name:"")+" (~"+v.map_context.distance_m+" m; context only)":"") +
      " · Reports (local, estimated): " + localHealthTime(v.first_report_utc) + " → " + localHealthTime(v.confirm_report_utc)+(v.normal_manoeuvre_at?" · Operator: "+(v.normal_manoeuvre_scope==="ship"?"normal ship":v.normal_manoeuvre_scope==="place"?"normal place":"normal manoeuvre"):""));
    if (event.local_vessels_omitted) rows.push(event.local_vessels_omitted + " additional matching vessel(s) not retained.");
    if (!rows.length && vesselReplayRule(event.rule)) rows.push("Vessel evidence not retained for this alert. Replay unavailable.");
    return rows;
  }
  function openingAlertSummary(event){
    // The full opening text remains in Technical details, including legacy
    // alerts that still contain the former all-category counter dump.
    return String(event.detail||"Observation unavailable").split(" Informational context:")[0];
  }
  function compactVesselMeasurement(v){
    const value=String(v.measurement||"Measurements unavailable");
    const turn=value.match(/change (\d+(?:\.\d+)?) deg; SOG ([\d.]+)\/[\d.]+\/([\d.]+) kn/);
    if(turn)return "Course change "+turn[1]+"° · Speed "+turn[2]+" → "+turn[3]+" kn"+(value.includes("independent AIS inconsistency")?" · AIS inconsistency": "");
    return value.split("; no corroborated manoeuvre context")[0];
  }
  const expandedAlertDetails=new Set();
  function activeAlerts(data,target=inspectData,compact=false) {
    const section=document.createElement("section");section.className="ai-active-alerts";
    const heading=document.createElement("h4");heading.textContent="Active alerts";section.append(heading);
    if(!compact){
      const message=document.createElement("p");message.className="ai-anomaly-action-message";message.setAttribute("role","status");message.textContent=anomalyActionMessage;message.dataset.actionState=anomalyActionState;section.append(message);
      section.append(alertButton("Recheck now","recheck",null,!data.enabled));
    }
    if (!data.active.length) {
      const item=document.createElement("p");item.textContent=data.status==="monitoring"?"No open technical alerts in monitored checks.":"No open alerts recorded; monitoring is not active.";section.append(item);
    }
    const severityRank={critical:0,warning:1};
    for(const id of expandedAlertDetails)if(!data.active.some(event=>event.id===id))expandedAlertDetails.delete(id);
    const ordered=[...data.active].sort((a,b)=>(severityRank[data.checks[a.rule]?.severity]??2)-(severityRank[data.checks[b.rule]?.severity]??2));
    for(const event of ordered) {
      const check=data.checks[event.rule]||{}, fresh=data.recheck?.checks?.[event.rule];
      const card=document.createElement("article");card.className="ai-active-alert";card.dataset.severity=check.severity||"warning";
      card.dataset.alertId=event.id;card.tabIndex=-1;
      const head=document.createElement("div");head.className="ai-active-alert-head";
      const title=document.createElement("strong");title.textContent=event.title;
      const status=document.createElement("span");
      const recovering=data.status==="monitoring" && check.state==="ok";
      const reclassifying=recovering&&check.presentation==="information";
      status.textContent=(check.severity||"warning").toUpperCase()+" · "+(reclassifying?"RECLASSIFYING":recovering?"RECOVERING":check.state==="unknown"?"NOT VERIFIED":"OPEN");
      head.append(title,status);card.append(head);
      const line=text=>{const el=document.createElement("p");el.textContent=text;card.append(el);};
      line("Opened: "+localHealthTime(event.timestamp)+" (local)"+(event.acknowledged_at?" · Acknowledged":""));
      const opening=openingAlertSummary(event);
      const vessels=event.local_vessels||[];
      if(vessels.length){
        for(const v of vessels){
          const identity=document.createElement("p");identity.className="ai-alert-vessel";
          const name=document.createElement("strong");name.textContent=v.name||"Name unavailable";
          const mmsi=document.createElement("small");mmsi.textContent="MMSI "+v.mmsi;
          identity.append(name,mmsi);card.append(identity);
          line(compactVesselMeasurement(v));
        }
        if(event.local_vessels_omitted)line(event.local_vessels_omitted+" additional matching vessel(s).");
        if(event.rule==="ais_course")line("Course change confirmed in AIS reports; manoeuvre intent unverified.");
        else line(opening);
      }else line(opening);
      const actions=document.createElement("div");actions.className="ai-alert-actions";
      appendReplayActions(actions,event);
      if(aisAvailable&&["ais_motion","ais_course","ais_loop"].includes(event.rule)){
        const vessels=event.local_vessels||[];
        if(!vessels.length){
          const reason="No retained vessel evidence; learning unavailable.";
          actions.append(alertButton("Normal ship","normal_ship",event,true,null,reason));
          const placeButton=alertButton("Normal place","normal_place",event,true,null,reason);
          delete placeButton.dataset.learningUnavailable;actions.append(placeButton);
        }
        vessels.forEach((v,index)=>{
          const closeReviewed=!!v.normal_manoeuvre_at&&!event.local_vessels_omitted&&vessels.every(row=>row.normal_manoeuvre_at);
          const suffix=vessels.length>1?" · "+(v.name||v.mmsi):"";
          if(v.normal_manoeuvre_at){
            const saved=v.normal_manoeuvre_scope==="ship"?"Normal ship saved":v.normal_manoeuvre_scope==="place"?"Normal place saved":"Normal manoeuvre saved";
            actions.append(alertButton((closeReviewed?"Close reviewed alert":saved)+suffix,"normal_manoeuvre",event,!closeReviewed,index));
          }else{
            const choices=learningChoices(event,v);
            const reasons=learningReasons(event,v);
            actions.append(alertButton("Normal ship"+suffix,"normal_ship",event,!choices.ship,index,reasons.ship));
            const placeButton=alertButton("Normal place"+suffix,"normal_place",event,!choices.place,index,reasons.place);
            if(reasons.place&&reasons.place===reasons.ship)delete placeButton.dataset.learningUnavailable;
            actions.append(placeButton);
            if(!choices.ship&&!choices.place)actions.append(alertButton("Mark normal (note only)"+suffix,"normal_manoeuvre",event,false,index));
          }
        });
      }
      actions.append(alertButton(event.acknowledged_at?"Acknowledged":"Acknowledge","acknowledge",event,!!event.acknowledged_at),alertButton("Reset alert","reset",event));
      card.append(actions);
      const feedback=document.createElement("p");feedback.className="ai-action-feedback ai-alert-action-feedback";feedback.setAttribute("role","status");feedback.hidden=true;card.append(feedback);
      const details=document.createElement("details");details.className="ai-alert-details";
      details.open=expandedAlertDetails.has(event.id);
      details.addEventListener("toggle",()=>{
        if(details.open)expandedAlertDetails.add(event.id);else expandedAlertDetails.delete(event.id);
      });
      const caption=document.createElement("summary");caption.textContent="Technical details & AI assessment";details.append(caption);card.append(details);
      const detailLine=text=>{const el=document.createElement("p");el.textContent=text;details.append(el);};
      detailLine("At opening: "+event.detail);
      for(const value of localVesselLines(event))detailLine("Opening evidence: "+value);
      if(check.detail!==event.detail)detailLine("Latest scheduled observation: "+(check.detail||"Unavailable"));
      const assessment=(data.incident_jobs||[]).find(job=>job.id===event.id);
      if(assessment){
        detailLine("Automatic AI assessment (at opening): "+assessment.status);
        if(assessment.answer)detailLine(assessment.answer.replace(/\*\*/g,""));
      }
      if(check.current!=null && check.baseline!=null && check.baseline>0) {
        const gauge=document.createElement("div");gauge.className="ai-alert-gauge";
        const fill=document.createElement("div");fill.style.width=Math.max(0,Math.min(100,check.current/check.baseline*100))+"%";gauge.append(fill);details.append(gauge);
        const comparisonUnit=event.rule.endsWith("_density")?" simultaneous targets":" msg/s";
        detailLine("Current / historical baseline: "+check.current.toFixed(2)+" / "+check.baseline.toFixed(2)+comparisonUnit+" ("+check.change_pct+"%; "+check.prior_days+" prior days).");
        detailLine("Traffic and propagation vary; this is not proof of a hardware fault.");
      }
      detailLine(recovering?(reclassifying?"Context confirmation: ":"Recovery confirmation: ")+Math.min(check.consecutive,check.clear_required||3)+"/"+(check.clear_required||3)+(reclassifying?" supported checks. Alert closes automatically; cause not verified.":" normal checks. Alert closes automatically."):check.state==="unknown"?"Condition not verified; missing data cannot clear the alert.":"Waiting for "+(check.clear_required||3)+" consecutive normal checks.");
      if(fresh)detailLine("Manual recheck at "+localHealthTime(data.recheck.observed_utc)+": "+fresh.state+" · "+fresh.detail+" (not counted toward confirmation)");
      detailLine("Recommended: "+(recovering?"Allow automatic confirmation; investigate only if the warning recurs.":check.advice||"Review the observation."));
      section.append(card);
    }
    target.append(section);paintAlertFeedback();
  }
  function applyMonitorPreferences(data){
    if(!data||data.status==="unavailable"){monitorPrefsReady=false;return;}
    if(!anomalyDirty){anomalyEnabled.checked=data.enabled;anomalyMqtt.checked=data.mqtt;anomalyAuto.checked=!!data.auto_analysis;anomalyRecovery.checked=!!data.auto_recovery;anomalyAISRecovery.checked=!!data.auto_ais_recovery;}
    monitorPrefsReady=true;
  }
  let anomalyTechnicalOpen=false;
  function renderAnomaly(data) {
    data=visibleAnomaly(data,adsbAvailable,aisAvailable);
    updateAssessmentNotice(data);
    applyMonitorPreferences(data);
    overviewData=data;overviewError="";
    const summary=overviewSummary(data);
    metric("Monitoring",data.status,data.status==="monitoring"?"ok":"unknown");
    metric("Open alerts",data.active.length,data.active.length?"attention":"ok");
    metric("Pending checks",Object.values(data.checks).filter(c=>c.state==="bad"&&c.consecutive<(c.confirm_required||3)).length);
    metric("Data unavailable",summary.counts.unavailable,summary.counts.unavailable?"attention":"ok");
    metric("Collecting / learning",summary.counts.collecting+summary.counts.learning+summary.counts.insufficient);
    metric("Standby",summary.counts.standby);
    if(data.reason||data.error) note(data.reason||data.error);
    if(data.memory_error||data.memory_overflow) note("Memory: "+(data.memory_error||"Queue capacity exceeded; some transitions were not stored."));
    if(data.mqtt) note(data.mqtt_result||"No MQTT event sent.");
    if(data.status!=="monitoring") note("Monitoring paused or not yet sampled. Open alerts are retained; no recovery inferred.");
    activeAlerts(data);
    const contextRows=Object.entries(data.checks).filter(([,c])=>c.state!=="ok"||c.presentation==="information").map(([key,c])=>[c.title||key,checkLabel(c),c.detail||"Not observed"]);
    if(contextRows.length)detailTable("Checks requiring context",["Check","Status","Reason"],contextRows);
    const technicalStart=inspectData.children.length;
    const rateRows = receptionServices.map(([key,label])=>{
      const check=data.checks?.[key+"_rate"]||{};
      const service=data.checks?.[key+"_service"];
      const latest=check.latest_sample||{};
      const rate=latest.rate;
      const usable=data.status==="monitoring" && Number.isFinite(rate) && latest.sample_utc &&
        Date.now()-Date.parse(latest.sample_utc)<=180000;
      const reception=usable ? (rate>0?"Receiving":"Zero messages in sample") :
        data.status!=="monitoring"?"Monitoring paused / unavailable": latest.state==="inactive"?"Inactive": "Unavailable";
      return [label,service?.detail||"Unavailable",usable?rate.toFixed(2)+" msg/s":"Unavailable",reception,
        latest.sample_utc?localHealthTime(latest.sample_utc):"—",
        check.current==null?"—":check.current.toFixed(2)+" msg/s",
        check.state==="unknown"?"Insufficient / unavailable: "+(check.detail||"Not observed"):(check.detail||"Not observed")];
    });
    detailTable("Reception · latest minute sample vs historical comparison",
      ["Decoder","Service","Latest rate","Reception","Sample (local)","15-min mean","Historical comparison"],rateRows);
    note("Latest collector sample, refreshed by the station once per minute; not a new decoder poll. Zero is a measured value, not missing data.");
    const patternRows=[["AIS rate","ais_rate","msg/s"],["AIS targets","ais_density",""],["ADS-B rate","adsb_rate","msg/s"],["ADS-B targets","adsb_density",""]].filter(([,key])=>(adsbAvailable||!key.startsWith("adsb_"))&&(aisAvailable||!key.startsWith("ais_"))).map(([label,key,unit])=>{
      const c=data.checks?.[key]||{};
      const basis=c.baseline_mode==="same_weekday"?"Same weekday":c.baseline_mode==="same_daytype"?"Same weekday/weekend type":"Insufficient / unavailable";
      return [label,c.local_weekday?c.local_weekday+" "+c.local_time+" "+c.local_timezone:"—",basis,
        display(c.prior_days),numberUnit(c.baseline,unit),
        c.baseline_min==null?"—":numberUnit(c.baseline_min,unit)+" – "+numberUnit(c.baseline_max,unit)];
    });
    detailTable("Traffic Pattern Learning · existing reception history",
      ["Metric","Station local time","Comparison basis","Valid days","Median","Observed min–max"],patternRows);
    note("Same weekday over 8 weeks, otherwise matching weekday/weekend type over 28 days. At least 3 valid active windows. DST gaps/repeated times excluded. Common calendar occasions are labelled and kept out of the ordinary ADS-B baseline. There is no annual holiday baseline. Min–max is descriptive; no new storage or AI training.");
    if(aisAvailable){
    detailTable("AIS decoder input · native diagnostics",["Check","Status","Observation"],["ais_input"].map(key=>{const c=data.checks?.[key]||{};return [c.title||key,checkLabel(c),c.detail||"Not observed"];}));
    note("AIS raw input counters must be available and unchanged across three distinct intervals. Missing diagnostics or quiet traffic never trigger an automatic restart.");
    detailTable("Maritime observations · advisory alerts",["Check","Status","Observation"],
      ["ais_density","ais_motion","ais_course","ais_loop","ais_consistency"].map(key=>{const c=data.checks?.[key]||{};return [c.title||key,checkLabel(c),c.detail||"Not observed"];}));
    detailTable("Maritime Hazard Awareness · retrospective AIS observations",["Observation","Status","Evidence"],
      ["ais_persistent_turn","ais_erratic_course","ais_land_track","ais_structure_contact","ais_vessel_contact"].map(key=>{const c=data.checks?.[key]||{};return [c.title||key,checkLabel(c),c.detail||"Not observed"];})).classList.add("ai-hazard-table");
    note("Repeated turns, mapped-land movement, structure/shoreline approach-and-stop patterns and paired vessel stops are observational warnings. Missing data or geometry is not proof of safe passage. No impact, grounding, steering defect, collision prediction or navigational decision is verified. View retained vessel evidence and replay in the alert.");
    const course=data.checks?.ais_course||{};
    const motion=data.checks?.ais_motion||{};
    const contexts=course.manoeuvre_counts;
    const stops=motion.manoeuvre_counts;
    const otherManoeuvreChecks=[data.checks?.ais_land_track,data.checks?.ais_loop,
      data.checks?.ais_persistent_turn,data.checks?.ais_erratic_course].filter(Boolean);
    const otherManoeuvres=otherManoeuvreChecks.flatMap(c=>c.manoeuvre_examples||[]);
    if((contexts || stops || otherManoeuvres.length) && data.status==="monitoring"){
      const contextLabels={possible_departure:"Possible departure / turning",possible_reverse:"Possible reverse motion",
        possible_traffic_avoidance:"Possible traffic avoidance",possible_passenger_slow_turn:"Possible passenger-service slow turn",water_taxi_course_change:"Water taxi sharp turn (information only)",possible_passenger_stop:"Possible passenger stop at mapped berth",water_taxi_stop:"Possible water taxi stop (information only)",water_taxi_speed_drop:"Water taxi speed drop (information only)",speed_drop_long_interval:"Speed drop · longer report interval",mapped_passenger_turn:"Passenger turn near mapped berth",
        amphibious_land:"Amphibious vehicle · mapped land (information only)",amphibious_transition:"Amphibious vehicle · land/water transition (information only)",
        amphibious_course_change:"Amphibious sharp turn (information only)",amphibious_speed_drop:"Amphibious speed drop (information only)",
        sightseeing_course_change:"Sightseeing sharp turn (information only)",sightseeing_loop:"Sightseeing single loop (information only)",
        ferry_berth_turn:"Ferry turn near landing",ferry_reverse:"Ferry reverse motion",ferry_repeated_crossing:"Repeated ferry crossing",
        ferry_berth_stop:"Ferry stop near landing",ferry_waiting:"Possible ferry waiting for traffic",
        mapped_waterway_turn:"Possible mapped waterway turn"};
      const rows=[];
      if(contexts)rows.push(["Possible departure / turning",contexts.possible_departure||0],
        ["Possible reverse motion",contexts.possible_reverse||0],["Possible traffic avoidance",contexts.possible_traffic_avoidance||0],["Possible passenger-service slow turn",contexts.possible_passenger_slow_turn||0],["Water taxi sharp turn (information only)",contexts.water_taxi_course_change||0],
        ["Passenger turn near mapped berth",contexts.mapped_passenger_turn||0],["Known course manoeuvres",course.known_count||0],["Known circular manoeuvres",data.checks?.ais_loop?.known_count||0],
        ["Course changes producing warnings",course.confirmed_count||0]);
      if(stops)rows.push(["Possible passenger stop at mapped berth",stops.possible_passenger_stop||0],["Possible water taxi stop (information only)",stops.water_taxi_stop||0],["Water taxi speed drop (information only)",stops.water_taxi_speed_drop||0],["Speed drop · longer report interval",stops.speed_drop_long_interval||0],["Known speed drops",motion.known_count||0]);
      if(contexts) rows.push(["Amphibious turns on mapped land",contexts.amphibious_land||0],["Amphibious land/water turns",contexts.amphibious_transition||0],[contextLabels.amphibious_course_change,contexts.amphibious_course_change||0]);
      if(contexts) rows.push(["Sightseeing sharp turn (information only)",contexts.sightseeing_course_change||0]);
      if(contexts) rows.push([contextLabels.mapped_waterway_turn,contexts.mapped_waterway_turn||0]);
      if(contexts) rows.push([contextLabels.ferry_berth_turn,contexts.ferry_berth_turn||0],
        [contextLabels.ferry_reverse,contexts.ferry_reverse||0],[contextLabels.ferry_repeated_crossing,contexts.ferry_repeated_crossing||0]);
      if(stops) rows.push([contextLabels.ferry_berth_stop,stops.ferry_berth_stop||0],[contextLabels.ferry_waiting,stops.ferry_waiting||0]);
      const loopContexts=data.checks?.ais_loop?.manoeuvre_counts;
      if(loopContexts) rows.push(["Sightseeing single loop (information only)",loopContexts.sightseeing_loop||0]);
      if(stops) rows.push(["Amphibious speed drops on land",stops.amphibious_land||0],["Amphibious land/water speed drops",stops.amphibious_transition||0],[contextLabels.amphibious_speed_drop,stops.amphibious_speed_drop||0]);
      const landTrack=data.checks?.ais_land_track?.manoeuvre_counts;
      if(landTrack) rows.push(["Amphibious movement on mapped land",landTrack.amphibious_land||0],["Amphibious land/water transitions",landTrack.amphibious_transition||0]);
      const examples=[...(course.manoeuvre_examples||[]),...(motion.manoeuvre_examples||[]),...otherManoeuvres];
      if(rows.length) detailTable("Maritime Behaviour Awareness · current observation window",["Classification","Vessels"],rows);
      if(examples.length)detailTable("Informational manoeuvre examples",
        ["Vessel","Context","Evidence","Reports (local, estimated)"],
        examples.map(v=>[(v.name||"Name unavailable")+" · MMSI "+v.mmsi,
          (contextLabels[v.classification]||"Possible manoeuvre")+(v.service_type?" · "+v.service_type:""),v.measurement,
          localHealthTime(v.first_report_utc)+" → "+localHealthTime(v.confirm_report_utc)]));
    }
    const behaviour=data.manoeuvre_learning;
    if(behaviour){
      const known=["ais_motion","ais_course","ais_loop"].flatMap(rule=>
        (data.checks?.[rule]?.known_examples||[]).map(v=>({...v,rule})));
      if(data.status==="monitoring"&&known.length)detailTable("Known vessel behaviour · current observation",
        ["Vessel","Type","Manoeuvre","Learning source / approvals","Evidence"],
        known.map(v=>[(v.name||"Name unavailable")+" · MMSI "+v.mmsi,v.manoeuvre_sample?.profile||"—",
          v.rule==="ais_motion"?"Speed drop":v.rule==="ais_loop"?"Circular movement":"Course change",(v.learning_source==="ship"?"Normal ship":v.learning_source==="location"?"Location":"Legacy vessel + location")+" · "+v.approval_count,v.measurement]));
      if(behaviour.status==="ok"){
        detailTable("Adaptive Vessel Behaviour · recent location and legacy approvals",
          ["Vessel","Type","Manoeuvre","Turn / speed / interval","Learning scope / approvals","Observed (local)"],
          (behaviour.recent||[]).map(v=>[v.name+" · MMSI "+v.mmsi,v.profile,
            v.rule==="ais_motion"?"Speed drop":v.rule==="ais_loop"?"Circular movement":"Course change",v.rule==="ais_motion"?v.max_sog_knots+" kn → stop / "+v.drop_seconds+" s":v.turn_deg+"° / "+v.max_sog_knots+" kn",
            (v.scope==="place"?"Place":"Legacy")+" · "+Math.min(v.support,behaviour.required)+"/"+behaviour.required+(v.support>=behaviour.required?" · Known":" · Learning"),
            localHealthTime(v.confirm_utc)]));
        note("Geographic Behaviour Learning: "+(behaviour.learned_zones||0)+" learned / "+(behaviour.geographic_zones||0)+" observed zones. Normal place requires three distinct ships in separate 20-minute windows with similar pattern and approach in the same fine cell.");
        note("Normal ship: "+(behaviour.ship_approval_count||0)+" approved patterns. Similar turns or speed drops by the same ship are informational independently of location and absolute approach direction. Manage these approvals in Settings → Maritime Intelligence.");
        if(!behaviour.approvals)note("No learning examples yet. Use Normal place or Normal ship on an eligible vessel alert.");
        note("Learning data is retained separately from Station Memory. Other manoeuvres and independent hazard checks remain active.");
      }else note("Vessel behaviour memory unavailable. Ordinary alerts remain enabled.");
    }
    if(data.maritime_geography){
      note("Maritime map import and learned behaviour controls are in Intelligence → Settings → Maritime Intelligence.");
      const settingsShortcut=document.createElement("button");
      settingsShortcut.type="button";settingsShortcut.className="control-button ai-secondary";
      settingsShortcut.textContent="Open Maritime Intelligence settings";settingsShortcut.dataset.localAiControl="";
      settingsShortcut.addEventListener("click",()=>switchView("settings"));
      inspectData.append(settingsShortcut);
    }
    note("Course changes with corroborated slow manoeuvre or nearby-traffic context, sufficiently similar operator-approved manoeuvres, and confirmed passenger stops near mapped ferry terminals or berths, aligned water taxi stops and drops with insufficient braking-rate evidence are informational. Informational examples are retained as bounded, unpinned Station Memory notes, not alert notifications. Unknown or different manoeuvres still warn. No route or timetable is inferred. AIS data does not prove intent or safety; independent consistency and circular-movement checks remain active.");
    note("AIS movement, density and consistency observations are advisory, not distress or spoofing alerts. Normal port manoeuvres, traffic, stale fields and reception changes can explain them.");
    }
    if(adsbAvailable){
      detailTable("Aviation & decoder observations · advisory alerts",["Check","Status","Observation"],
        ["adsb_density","adsb_samples","adsb_drops","adsb_fields"].map(key=>{const c=data.checks?.[key]||{};return [c.title||key,checkLabel(c),c.detail||"Not observed"];}));
      note("Raw sample flow is independent of aircraft count. A proportional decrease with comparable observed range and fresh healthy technical diagnostics can be informational. Missing, zero, repeated or conflicting evidence cannot downgrade a warning. A calendar occasion alone never changes alert severity.");
    }
    note("Monitoring, automatic AI, MQTT, recovery and voice preferences are in Settings.");
    if(aisAvailable&&data.ais_recovery_last_utc)note("Last automatic AIS restart claimed (local): "+localHealthTime(data.ais_recovery_last_utc)+" · See Receiver Recovery history for outcome.");
    if(adsbAvailable&&data.recovery_last_utc)note("Last automatic sample-flow restart claimed (local): "+localHealthTime(data.recovery_last_utc)+" · See Receiver Recovery history for outcome.");
    if(data.incident_overflow)note("Automatic AI queue reached capacity; some alerts were not analyzed.");
    detailTable("Automatic AI incident assessments",["Alert opened (local)","Check","Status","Advisory assessment"],
      (data.incident_jobs||[]).map(job=>[localHealthTime(job.opened_utc),job.title,job.status,job.answer||"—"]));
    note("Historical opening evidence only. Automatic assessments do not verify a cause or perform repairs.");
    const active=new Set(data.active.map(a=>a.rule));
    detailTable("Current observations",["Check","Status","Streak","Observation"],Object.entries(data.checks).map(([key,c])=>[c.title,active.has(key)?"OPEN · "+checkLabel(c):checkLabel(c),c.consecutive,c.detail]));
    detailTable("Recent transitions",["Time (local)","Event","Check","Observation"],data.history.map(e=>[localHealthTime(e.timestamp),e.transition,e.title,[e.detail,...localVesselLines(e)].join(" · ")]),1);
    note(data.scope||"");
    const technical=document.createElement("details");technical.className="ai-technical-details";technical.open=anomalyTechnicalOpen;
    const heading=document.createElement("summary");heading.textContent="Technical details · reception, vessel observations and history";technical.append(heading);
    for(const child of Array.from(inspectData.children).slice(technicalStart))technical.append(child);
    technical.addEventListener("toggle",()=>{if(technical.isConnected)anomalyTechnicalOpen=technical.open;});
    inspectData.append(technical);
  }
  // Use the existing 30-second badge poll, not a second monitoring loop.
  const voiceSettings=by("local-ai-voice-settings"), voiceToggle=by("local-ai-voice-toggle"),
    voiceTest=by("local-ai-voice-test"), voiceStatus=by("local-ai-voice-status"),
    voiceEngine=by("local-ai-voice-engine"),voiceLanguage=by("local-ai-voice-language"),
    voiceChoice=by("local-ai-voice-choice"),voiceChoiceField=by("local-ai-voice-choice-field"),
    voiceVolume=by("local-ai-voice-volume"),voiceVolumeValue=by("local-ai-voice-volume-value"),
    voicePrepare=by("local-ai-voice-prepare"),voicePrepareStatus=by("local-ai-voice-prepare-status"),
    voiceCredit=by("local-ai-voice-credit");
  const voiceOptions={nl:[["nathalie","Nathalie (Belgium)","nl/nl_BE/nathalie/medium","v1.0.0"],["ronnie","Ronnie (Netherlands)","nl/nl_NL/ronnie/medium","1af0d6b01d3dbe698a426f0c3424650ef77fc131"]],
    en:[["cori","Cori (UK)","en/en_GB/cori/medium","v1.0.0"],["jenny","Jenny (UK)","en/en_GB/jenny_dioco/medium","v1.0.0"]]};
  let voicePreparePending=false;
  function setVoiceOptions(preferred){
    const choices=voiceOptions[voiceLanguage.value]||voiceOptions.en;
    voiceChoice.replaceChildren();
    for(const [id,label] of choices){const option=document.createElement("option");option.value=id;option.textContent=label;voiceChoice.append(option);}
    voiceChoice.value=choices.some(v=>v[0]===preferred)?preferred:choices[0][0];
  }
  const voiceCategoryFields=Object.fromEntries(["technical","recovery","maritime","aviation","emergency","reception","cleared","remember"].map(key=>[key,by("local-ai-voice-"+key)]));
  function voiceCategories(){return Object.fromEntries(Object.entries(voiceCategoryFields).map(([key,field])=>[key,field.checked]));}
  function saveVoicePreferences(){
    try{localStorage.setItem("sdrcc-voice-preferences",JSON.stringify({engine:voiceEngine.value,language:voiceLanguage.value,voice:voiceChoice.value,volume:Number(voiceVolume.value),categories:voiceCategories(),enabled:voiceRequested&&voiceCategoryFields.remember.checked}));}catch(_){}
  }
  let voicePrefs={};
  try{voicePrefs=JSON.parse(localStorage.getItem("sdrcc-voice-preferences")||"{}")||{};}catch(_){}
  voiceEngine.value=voicePrefs.engine==="piper"?"piper":"basic";
  voiceLanguage.value=voicePrefs.language==="nl"?"nl":"en";
  setVoiceOptions(voicePrefs.voice);
  voiceVolume.value=Number.isFinite(voicePrefs.volume)?Math.max(0,Math.min(100,voicePrefs.volume)):80;
  for(const [key,field] of Object.entries(voiceCategoryFields)){
    if(typeof voicePrefs.categories?.[key]==="boolean")field.checked=voicePrefs.categories[key];
    field.addEventListener("change",()=>{
      saveVoicePreferences();
      voiceQueue=voiceQueue.filter(event=>voiceAllowed(event.code,voiceCategories()));
      if(key==="remember"&&!field.checked&&!voiceEnabled&&!voicePlaying){voiceRequested=false;saveVoicePreferences();paintVoiceOverview();}
    });
  }
  function voiceAudioURL(code,engine,language,voice,eventId="",namedTest=false){
    const params=new URLSearchParams({engine,language,voice});
    if(eventId)params.set("event",eventId);
    if(namedTest)params.set("named_test","1");
    return "/api/local-ai/voice-audio/"+encodeURIComponent(code)+"?"+params.toString();
  }
  function renderVoiceControls(s){
    const piper=voiceEngine.value==="piper",state=s?.voice||{},isReady=(state.ready||[]).includes(voiceChoice.value),
      dynamicReady=(state.dynamic_ready||[]).includes(voiceChoice.value),
      unavailable=!s?.enabled||!s?.installed,preparing=!!state.preparing||voicePreparePending;
    voiceChoiceField.hidden=voicePrepare.hidden=voiceCredit.hidden=!piper;
    voiceChoice.disabled=voiceEngine.disabled=voiceLanguage.disabled=preparing;
    voicePrepare.disabled=unavailable||preparing||!!s?.busy||dynamicReady;
    voicePrepare.textContent=dynamicReady?"Voice prepared":isReady?"Prepare named alerts":"Prepare voice";
    voiceToggle.disabled=voiceTest.disabled=unavailable||preparing||(piper&&!isReady);
    voiceVolumeValue.textContent=voiceVolume.value+"%";
    const option=(voiceOptions[voiceLanguage.value]||voiceOptions.en).find(v=>v[0]===voiceChoice.value);
    if(option){
      voiceCredit.href="https://huggingface.co/rhasspy/piper-voices/blob/"+option[3]+"/"+option[2]+"/MODEL_CARD";
      voiceCredit.textContent=option[0]==="jenny"?"Jenny · Dioco dataset / Bryce Beattie · model credit":option[1]+" · Piper model credit";
    }
    voicePrepareStatus.textContent=preparing?(state.progress||"Starting voice preparation…"):piper?(state.error?state.error:dynamicReady?"Ready · named vessel alerts + cached audio.":isReady?"Cached audio ready · prepare named alerts to speak vessel names.":"Prepare offline audio and named alerts."):(voiceLanguage.value==="nl"?"Basic Dutch voice requires eSpeak.":"Basic English · Flite or eSpeak.");
  }
  let voiceRequested=voicePrefs.enabled===true&&voiceCategoryFields.remember.checked,voiceRestoreAttempted=false;
  let voiceEnabled=false, voiceAudio=null, voiceBaseline=null, voiceSeen=new Map(),
      voiceQueue=[], voiceGeneration=0, voicePlaying=false, anomalyPollBusy=false;
  function voiceCategory(code){
    if(/^emergency_/.test(code))return "emergency";
    if(/_(attempt|verified|failed|attention)$/.test(code))return "recovery";
    if(/^ais_(motion|course|loop|consistency)_/.test(code))return "maritime";
    if(/^adsb_fields_/.test(code))return "aviation";
    if(/^(ais|adsb)_(rate|density)_/.test(code))return "reception";
    return "technical";
  }
  function voiceAllowed(code,preferences){
    const category=voiceCategory(code);
    return (category==="emergency"?preferences.emergency===true:preferences[category]!==false)&&(!code.endsWith("_cleared")||preferences.cleared===true);
  }
  function voicePriority(event){
    return {emergency:-1,technical:0,recovery:1,maritime:2,aviation:2,reception:3}[voiceCategory(event.code)];
  }
  function prioritizeVoice(events){
    return events.sort((a,b)=>voicePriority(a)-voicePriority(b)||a.epoch-b.epoch).slice(0,3);
  }
  function selectVoiceEvents(batch,baseline,seen,preferences={technical:true,recovery:true,maritime:true,aviation:true,reception:true,cleared:true}){
    if(!Number.isFinite(batch?.epoch)||!Number.isFinite(baseline))return [];
    for(const [id,stamp] of seen)if(batch.epoch-stamp>120)seen.delete(id);
    const fresh=[];
    for(const event of Array.isArray(batch.events)?batch.events:[]){
      if(!event||typeof event.id!=="string"||!Number.isFinite(event.epoch)||
         typeof event.code!=="string"||!/^[a-z_]+$/.test(event.code)||event.code==="test"||
         event.epoch<=baseline||batch.epoch-event.epoch>120||event.epoch>batch.epoch||seen.has(event.id))continue;
      seen.set(event.id,event.epoch);
      if(voiceAllowed(event.code,preferences))fresh.push(event);
    }
    // A burst of incidents must not produce an unbounded audio queue.
    return prioritizeVoice(fresh);
  }
  function paintVoiceOverview(){
    by("local-ai-overview-voice").textContent="Voice alerts · "+(voiceEnabled?document.hidden?"paused while browser hidden":"enabled in this tab":voiceRequested?"saved · enable or test if playback is blocked":"off in this tab");
  }
  function stopVoice(message="Off · this browser tab only."){
    voiceEnabled=false;voiceGeneration++;voiceBaseline=null;voiceSeen.clear();voiceQueue=[];
    voicePlaying=false;
    if(voiceAudio){voiceAudio.onended=null;voiceAudio.onerror=null;voiceAudio.pause();}
    voiceToggle.textContent="Enable voice alerts";
    voiceStatus.textContent=message;paintVoiceOverview();
  }
  function playVoice(code,done,eventId="",namedTest=false){
    if(!voiceAudio)voiceAudio=new Audio();
    const generation=voiceGeneration;
    voicePlaying=true;
    voiceAudio.onended=()=>{if(generation===voiceGeneration){voicePlaying=false;done();}};
    const fail=()=>{if(generation===voiceGeneration)stopVoice("Voice unavailable or playback blocked. Use Enable voice alerts or Test voice to retry.");};
    voiceAudio.onerror=fail;
    voiceAudio.volume=Number(voiceVolume.value)/100;
    voiceAudio.src=voiceAudioURL(code,voiceEngine.value,voiceLanguage.value,voiceChoice.value,eventId,namedTest);
    try{Promise.resolve(voiceAudio.play()).catch(fail);}catch(_){fail();}
  }
  function drainVoice(){
    if(!voiceEnabled||voicePlaying||document.hidden||!voiceQueue.length)return;
    const event=voiceQueue.shift();
    if(!voiceAllowed(event.code,voiceCategories())){drainVoice();return;}
    playVoice(event.code,drainVoice,event.named?event.id:"");
  }
  function testVoice(arm,namedTest=false){
    if(arm){voiceRequested=true;voiceRestoreAttempted=true;saveVoicePreferences();}
    stopVoice();
    const generation=voiceGeneration;
    voiceStatus.textContent="Playing local voice test…";
    playVoice("test",()=>{
      if(generation!==voiceGeneration)return;
      if(arm){
        voiceEnabled=true;voiceBaseline=null;
        voiceToggle.textContent="Disable voice alerts";
        voiceStatus.textContent="Voice enabled · waiting for live alert baseline.";paintVoiceOverview();
        void updateAnomalyBadge();
      }else voiceStatus.textContent="Voice test finished · alerts off.";
    },"",namedTest);
  }
  for(const field of [voiceEngine,voiceLanguage,voiceChoice])field.addEventListener("change",()=>{
    if(field===voiceLanguage)setVoiceOptions();
    stopVoice("Off · voice selection changed. Test or enable again.");voiceRestoreAttempted=false;
    saveVoicePreferences();renderVoiceControls(snapshot);
  });
  voiceVolume.addEventListener("input",()=>{
    if(voiceAudio)voiceAudio.volume=Number(voiceVolume.value)/100;
    voiceVolumeValue.textContent=voiceVolume.value+"%";saveVoicePreferences();
  });
  voicePrepare.addEventListener("click",async()=>{
    if(voicePreparePending||!confirm("Download the selected Piper voice and retain a local speech engine for named vessel alerts? Internet is required only for preparation."))return;
    stopVoice();voicePreparePending=true;renderVoiceControls(snapshot);
    try{
      const data=await api("voice-prepare",{voice:voiceChoice.value,dynamic:true});
      if(snapshot)snapshot={...snapshot,voice:data.voice};
    }catch(err){
      voiceStatus.textContent=err.message;
    }finally{voicePreparePending=false;renderVoiceControls(snapshot);schedule();}
  });
  voiceToggle.addEventListener("click",()=>{
    if(voiceEnabled||voicePlaying){voiceRequested=false;voiceRestoreAttempted=true;saveVoicePreferences();stopVoice();}
    else testVoice(true);
  });
  voiceTest.addEventListener("click",()=>testVoice(voiceRequested||voiceEnabled,true));
  function restoreVoiceIfReady(s){
    if(!voiceRequested||voiceRestoreAttempted||voiceEnabled||voicePlaying||document.hidden||!s?.enabled||!s?.installed||voiceToggle.disabled)return;
    voiceRestoreAttempted=true;
    // Attempt the same short test as manual enabling; autoplay denial remains visible.
    testVoice(true);
  }
  document.addEventListener("visibilitychange",()=>{
    if(document.hidden&&voiceEnabled){
      voiceGeneration++;voiceBaseline=null;voiceSeen.clear();voiceQueue=[];voicePlaying=false;
      if(voiceAudio){voiceAudio.onended=null;voiceAudio.onerror=null;voiceAudio.pause();}
      voiceStatus.textContent="Voice paused · dashboard not visible.";
    }else if(!document.hidden){if(voiceEnabled)void updateAnomalyBadge();else restoreVoiceIfReady(snapshot);}
  });
  async function updateAnomalyBadge(){
    if((!anomalyCount&&!voiceEnabled)||anomalyPollBusy)return;
    anomalyPollBusy=true;
    const generation=voiceGeneration;
    try{
      const data=await api("anomaly-status"+(voiceEnabled?"?voice=1":""));
      const count=Math.max(0,(data.active_count||0)-(adsbAvailable?0:(data.adsb_active_count||0))-(aisAvailable?0:(data.ais_active_count||0)));
      if(anomalyCount){
        anomalyCount.hidden=!data.enabled||!count;
        anomalyCount.textContent=String(count||"");
        anomalyCount.title=count+" open alerts · click to view";
      }
      if(view==="overview"&&count!==(overviewData?.active||[]).length){lastOverviewRead=0;void readOverview();}
      if(voiceEnabled&&generation===voiceGeneration&&!document.hidden){
        if(!data.voice){
          voiceBaseline=null;voiceSeen.clear();voiceQueue=[];
          voiceStatus.textContent="Voice enabled · waiting for active monitoring.";
        }else if(voiceBaseline===null){
          // First observation is a baseline, never a historical replay.
          voiceBaseline=data.voice.epoch;
          voiceStatus.textContent="Voice enabled · listening for selected new alerts.";
        }else{
          voiceQueue=prioritizeVoice([...voiceQueue,...selectVoiceEvents(data.voice,voiceBaseline,voiceSeen,voiceCategories())]);
          voiceStatus.textContent="Voice enabled · listening for selected new alerts.";
          drainVoice();
        }
      }
    }catch(_){
      if(anomalyCount)anomalyCount.hidden=true;
      if(voiceEnabled&&generation===voiceGeneration){
        voiceBaseline=null;voiceSeen.clear();voiceQueue=[];
        voiceStatus.textContent="Voice paused · station connection unavailable.";
      }
    }finally{anomalyPollBusy=false;}
  }
  if(anomalyCount) anomalyCount.addEventListener("click",()=> {
    if(!pending) {
      if(view!=="anomaly_detection") switchView("anomaly_detection");
      else void inspect();
    }
  });
  anomalyEnabled.addEventListener("change",()=>{anomalyDirty=true;});
  anomalyMqtt.addEventListener("change",()=>{anomalyDirty=true;});
  anomalyAuto.addEventListener("change",()=>{anomalyDirty=true;});
  anomalyRecovery.addEventListener("change",()=>{anomalyDirty=true;});
  anomalyAISRecovery.addEventListener("change",()=>{anomalyDirty=true;});
  anomalySave.addEventListener("click",async()=>{
    if(pending||view!=="settings"||!monitorPrefsReady||!snapshot?.enabled||!snapshot?.installed)return;
    epoch++;pending=true;render();
    try{
      const data=await api("anomaly-settings",{enabled:anomalyEnabled.checked,mqtt:anomalyMqtt.checked,auto_analysis:anomalyAuto.checked,...(adsbAvailable?{auto_recovery:anomalyRecovery.checked}:{}),...(aisAvailable?{auto_ais_recovery:anomalyAISRecovery.checked}:{})});
      anomalyDirty=false;overviewData=data.evidence;overviewError="";applyMonitorPreferences(data.evidence);
      monitorSettingsStatus.textContent="Monitoring settings saved.";
      await updateAnomalyBadge();
    }catch(err){monitorSettingsStatus.textContent=err.message;}
    finally{epoch++;pending=false;render();schedule();}
  });
  function renderBriefing(data) {
    const selection=briefingDate.value;
    briefingDate.replaceChildren(new Option("Last 24 hours","rolling"),new Option("Last 7 days · Weekly Report","rolling_week"));
    for(const week of data.available_weeks||[])briefingDate.append(new Option("Week of "+week.slice(5)+" (UTC archive)",week));
    for(const day of data.available_dates||[]) briefingDate.append(new Option(day+" (UTC archive)",day));
    if(selection!=="rolling" && !Array.from(briefingDate.options).some(o=>o.value===selection)) briefingDate.append(new Option(selection+" (unavailable)",selection));
    briefingDate.value=selection;
    if(!data.reception){note(data.reason||"Briefing unavailable.");return;}
    const rx=data.reception, m=data.missions.summary, a=data.atis, alerts=data.alerts;
    if(aisAvailable)metric("AIS peak targets",rx.ais?.targets?.peak);
    if(adsbAvailable)metric("ADS-B peak targets",rx.adsb?.targets?.peak);
    if(caps.atis)metric("ATIS decoded",a.decoded);
    if(satelliteAvailable){metric("Stored missions",m?.missions);metric("Images",m?.images);}
    const weekly=data.period==="7d", totals=data.weekly_alerts||alerts;
    metric("Visible alert openings",totals.opened,totals.opened>0?"attention":"unknown");
    note((data.mode==="archive"?(weekly?"Archived UTC week starting "+data.date.slice(5):"Archived UTC day "+data.date):(weekly?"Rolling 7 days · Weekly Report":"Rolling 24 hours"))+" · "+data.window_start_utc+" → "+data.window_end_utc);
    if(receptionServices.length)detailTable("Reception overview",["Metric",...receptionServices.map(([,label])=>label) ],[
      ["Mean targets",rx.ais?.targets?.mean,rx.adsb?.targets?.mean],
      ["Peak targets",rx.ais?.targets?.peak,rx.adsb?.targets?.peak],
      ["Mean msg/s",rx.ais?.rate?.mean,rx.adsb?.rate?.mean],
      ["Peak msg/s",rx.ais?.rate?.peak,rx.adsb?.rate?.peak],
      ["Max range (NM)",rx.ais?.range_nm?.peak,rx.adsb?.range_nm?.peak],
      ["Active samples",rx.ais?.active_samples,rx.adsb?.active_samples],
      ["Valid rate samples",rx.ais?.rate?.valid_samples,rx.adsb?.rate?.valid_samples]
    ].map(row=>row.filter((_,index)=>index===0||(index===1?aisAvailable:adsbAvailable))));
    note("Reception: "+rx.status+" · "+display(rx.samples)+"/"+display(rx.expected_samples)+" samples · coverage "+numberUnit(rx.coverage_pct,"%"));
    if(satelliteAvailable||caps.atis)detailTable(satelliteAvailable&&caps.atis?"Missions and ATIS":satelliteAvailable?"Missions":"ATIS",["Metric","Value"],[
      ["Mission history",data.missions.status],["Successful",m?.success],["Known completed",m?.completed],
      ["Success rate",numberUnit(m?.success_pct,"%")],["Cancelled",m?.cancelled],["Unknown outcome",m?.unknown_result],
      ["Best peak SNR",numberUnit(m?.peak_snr_best_db,"dB")],["Images / measured missions",m?display(m.images)+" / "+m.image_samples:null],
      ["ATIS source",a.status],["Candidates",a.candidates],["Decoded",a.decoded],["AIS matched",a.ais_matched],["Photos",a.photo_found]
    ].filter((_,index)=>index<8?satelliteAvailable:caps.atis));
    if(data.weekly_alerts){
      const w=data.weekly_alerts;
      detailTable("Weekly alert observations · UTC",["From","To","Opened","Cleared","Source"],
        w.intervals.map(d=>[d.start_utc,d.end_utc,d.opened,d.cleared,d.source.replaceAll("_"," ")]));
      note("Visible weekly openings: "+display(w.opened)+" · clears: "+display(w.cleared)+" · Daily archive intervals: "+w.daily_archive_intervals+" · "+w.scope);
    }
    if(data.recovery){
      const r=data.recovery,c=r.counts||{};
      detailTable("Receiver recovery · retained episodes",["Automatic","Verified","Failed / attention","Unconfirmed","Manual","Source"],
        [[c.automatic,c.verified,c.failed,c.unconfirmed,c.manual,r.status]]);
      note(r.scope+(r.bounded?" Import was bounded.":""));
    }
    detailTable("Retained technical alert transitions",["Rule","Opened","Cleared"],Object.entries(alerts.rules||{}).filter(([k])=>(adsbAvailable||!k.startsWith("adsb_"))&&(aisAvailable||!k.startsWith("ais_"))).map(([k,v])=>[k.replaceAll("_"," "),v.opened,v.cleared]));
    note("Visible openings: "+display(alerts.opened)+" · clears: "+display(alerts.cleared)+" · "+alerts.scope);
    note(data.scope);
  }
  function renderAdvisor(data) {
    metric("Planning horizon",numberUnit(data.hours,"h"));
    metric("Candidates",data.candidate_count);
    metric("High elevation",data.high_elevation_count);
    metric("Needs review",data.review_count,data.review_count>0?"attention":"unknown");
    metric("Best geometry",numberUnit(data.best_geometry?.elevation,"°"));
    metric("Scheduler",data.scheduler_mode);
    if(!data.passes){note(data.reason||"Mission advice unavailable.");return;}
    if(data.best_geometry){
      const p=data.best_geometry;
      note("Highest unflagged elevation: "+p.name+" · "+new Date(p.start_utc).toLocaleString()+" · "+p.elevation+"° · "+display(p.receiver)+" (geometry only)");
    }
    if(data.scheduler_mode!=="AUTO") note("Scheduler is not in AUTO; no automatic execution implied.");
    detailTable("Upcoming predicted passes · local time",["Satellite / type","Start","Peak","Duration","Receiver","Assessment"],data.passes.map(p=>[
      p.name+" / "+p.mission_type,new Date(p.start_utc).toLocaleString(),numberUnit(p.elevation,"°"),numberUnit(Math.round(p.duration_seconds/60),"min"),p.receiver,p.flags.length?p.flags.join("; "):p.assessment
    ]));
    detailTable("Matched historical observations · last 90 days",["Pass","Completed","Success","Mean peak SNR","SNR samples","Shared roles"],data.passes.map(p=>[
      p.name+" · "+p.elevation+"°",p.history.completed,p.history.status==="observed"?numberUnit(p.history.success_pct,"%"):"Insufficient",numberUnit(p.history.mean_peak_snr_db,"dB"),p.history.snr_samples,p.shared_roles.join(", ")||"None observed"
    ]));
    if(data.omitted_passes) note(data.omitted_passes+" additional candidates omitted from the table.");
    note("History: "+data.history_status+" · "+display(data.history_completed)+" retained completed missions before matching.");
    note("TLE: "+Object.entries(data.tle||{}).map(([k,v])=>k+" "+(!v.valid?"invalid":v.stale?"stale":"current")+" ("+numberUnit(v.age_hours,"h")+")").join(" · "));
    note(data.scope);
    note("AI sees the first six displayed passes and best unflagged geometry only. No mission is started or altered.");
  }
  function renderRF(data) {
    rfCurrent=data.experiment;
    rfSelect.replaceChildren(new Option("Latest experiment","0"));
    for(const e of data.experiments||[]) rfSelect.append(new Option(e.service.toUpperCase()+" · "+e.title+" · "+new Date(e.changed_utc).toLocaleDateString()+(e.saved?" (saved)":""),String(e.id)));
    rfId=rfCurrent?.id||0; rfSelect.value=String(rfId);
    if(!rfCurrent){metric("Experiments",data.experiments?.length);note(data.reason||"No RF experiment selected. Record a physical change to begin.");return;}
    const e=rfCurrent;
    metric("Reception",e.service.toUpperCase());
    metric("Window per side",e.period);
    metric("Experiment",e.saved?"Saved":e.status==="measuring"?"Measuring":e.status==="ready"?"Ready":"Insufficient",e.status==="ready"?"ok":"unknown");
    metric("Targets",signedPct(e.metrics.targets?.change_pct));
    metric("Message rate",signedPct(e.metrics.rate?.change_pct));
    metric("Mean sampled range",signedPct(e.metrics.range_nm?.change_pct));
    note(e.title+" · "+e.category+" · recorded "+new Date(e.changed_utc).toLocaleString());
    if(e.details)note(e.details);
    if(e.status==="measuring"){
      note("After window ends "+new Date(e.after_end_utc).toLocaleString()+" · "+Math.ceil(e.remaining_seconds/3600)+" hours remaining (rounded up). No partial comparison.");
      detailTable("Frozen baseline",["Metric","Mean","Peak","Valid samples"],[["Targets","targets"],["Messages/sec","rate"],["Range (NM)","range_nm"]].map(([label,k])=>{const m=e.before[e.service]?.[k];return [label,m?.mean,m?.peak,m?.valid_samples];}));
    }else{
      const metrics=[["Targets","targets",""],["Message rate","rate","msg/s"],["Range","range_nm","NM"]];
      for(const [label,k,unit] of metrics)if(e.metrics[k])comparisonBars(label,e.metrics[k],unit,"After","Before");
      detailTable("Before / after",["Metric","Before mean","After mean","Before peak","After peak","Change","Status"],metrics.map(([label,k])=>{const m=e.metrics[k];return [label,m.baseline_mean,m.current_mean,m.baseline_peak,m.current_peak,signedPct(m.change_pct),m.status.replaceAll("_"," ")];}));
      if(e.intervening_changes)note("Comparison suppressed: "+e.intervening_changes+" other recorded change(s) for this service in the measurement interval.");
    }
    detailTable("Measurement coverage",["Window","Samples","Active","Coverage"],[["Before",e.before],["After",e.after]].map(([label,w])=>[label,w?display(w.samples)+"/"+display(w.expected_samples):null,w?.[e.service]?.active_samples,numberUnit(w?.coverage_pct,"%")]));
    note("Before: "+e.before.window_start_utc+" → "+e.before.window_end_utc+" · After: "+e.after_start_utc+" → "+e.after_end_utc+" (UTC)");
    note(e.saved?"Result frozen "+new Date(e.saved_utc).toLocaleString():"Save result after the measurement window to preserve it and update the linked Station Memory note.");
    note(data.scope);
  }
  async function rfAction(body){
    if(view!=="rf_optimization"||pending||!snapshot?.enabled||!snapshot?.installed||snapshot.busy)return;
    epoch++;pending=true;render();rfResult.textContent="Working...";
    let changed=false;
    try{
      const data=await api("rf-experiment",body);changed=true;
      if(body.action==="record"){rfId=data.id;rfTitle.value=rfDetails.value="";by("local-ai-rf-form").open=false;rfResult.textContent="Change recorded in Station Memory. Measurement scheduled by time window.";}
      else if(body.action==="finalize"){rfResult.textContent="Result saved.";}
      else{rfId=0;rfResult.textContent="Experiment deleted. Station Memory note retained.";}
    }catch(err){rfResult.textContent=err.message;}
    finally{epoch++;pending=false;render();if(changed)await inspect();else schedule();}
  }
  function localHealthTime(value) {
    if (!value) return "Unavailable";
    const stamp = new Date(value);
    return Number.isNaN(stamp.getTime()) ? String(value) : new Intl.DateTimeFormat("en-GB", {
      day:"2-digit", month:"short", year:"numeric", hour:"2-digit", minute:"2-digit", second:"2-digit", hourCycle:"h23"
    }).format(stamp);
  }
  function healthSummary(data) {
    const services = Object.entries(data.services || {}).map(([name,row])=>name+" "+row.state).join(" · ");
    const recovery = data.recovery_history;
    const day = recovery?.windows?.["24h"];
    const parts = ["Current observation: " + data.status + " · " + services + "."];
    if (day) {
      parts.push("Last 24h: " + day.automatic + " automatic recovery episodes; " + day.verified +
        " runtime verified, " + day.failed + " failed / attention, " + day.unconfirmed + " unconfirmed; " + day.manual + " manual.");
      if (recovery.recent?.length) {
        const latest=recovery.recent[0];
        parts.push("Latest observed episode: " + latest.receiver + " · " + (latest.service || "receiver") +
          " · " + latest.outcome.replaceAll("_"," ") + " · " + localHealthTime(latest.time_utc) + ".");
      }
      if (day.automatic) parts.push("Historical incidents remain relevant even if the receivers currently run. Nearby updates or missions are not proof of cause.");
    }
    if (recovery?.status !== "observed") parts.push("Recovery history unavailable or stale; stability cannot be inferred.");
    if (recovery?.bounded) parts.push("Log coverage is bounded; counts may be incomplete.");
    if (data.findings?.length) parts.push(...data.findings);
    const block=document.createElement("section");block.className="ai-health-summary";
    const title=document.createElement("h4");title.textContent="Technical summary · no AI required";
    const body=document.createElement("div");body.textContent=parts.join("\n");
    block.append(title,body);inspectData.append(block);
  }
  let focusedFeedId=null,focusFeedOnce=false;
  function renderFeed(data) {
    metric("Open alerts · all",data.open_alert_count,data.open_alert_count==null?"unknown":data.open_alert_count?"attention":"ok");
    metric("Retained incidents",data.retained_total);
    metric("Matching filter",data.matched);
    metric("Completed AI · all",data.analysis_count);
    metric("Anomaly monitor",data.monitor_status,data.monitor_status==="monitoring"?"ok":"unknown");
    metric("Recovery history",data.recovery_status,data.recovery_status==="observed"?"ok":"unknown");
    note("Last anomaly observation (local): "+localHealthTime(data.monitor_observed_utc)+" · Last recovery scan: "+localHealthTime(data.recovery_scan_utc));
    if(data.status!=="ok")note("One or more sources are stale, paused or unavailable. Retained incidents are not a complete record.");
    if(data.incident_overflow)note("Automatic AI queue previously reached capacity; some alerts were not analyzed.");
    const labels={maritime:"Maritime",aviation:"Aviation",station:"Station Health",recovery:"Receiver Recovery"};
    if(!data.entries.length)note("No retained incidents match this filter. This does not establish that no events occurred.");
    const selected=focusedFeedId&&data.entries.find(entry=>entry.id===focusedFeedId);
    if(focusedFeedId&&!selected)note("Selected episode is not in this retained view. It may have been removed from history.");
    const entries=selected?[selected,...data.entries.filter(entry=>entry!==selected)]:data.entries;
    for(const entry of entries){
      const card=document.createElement("article");card.className="ai-feed-entry";card.dataset.category=entry.category;
      if(entry.id)card.dataset.feedId=entry.id;
      if(entry===selected){card.classList.add("ai-focused-episode");card.tabIndex=-1;}
      const head=document.createElement("div");head.className="ai-feed-head";
      const title=document.createElement("strong");title.textContent=entry.title;
      const state=document.createElement("span");state.className="ai-feed-state";state.dataset.state=entry.state;
      state.textContent=(entry.state==="open" && entry.acknowledged?"OPEN · ACKNOWLEDGED":entry.state.replaceAll("_"," ").toUpperCase());
      head.append(title,state);card.append(head);
      const add=(text,cls)=>{const p=document.createElement("p");if(cls)p.className=cls;p.textContent=text;card.append(p);};
      add(labels[entry.category]+" · "+entry.source+" · "+localHealthTime(entry.time_utc)+" (local; "+(entry.category==="recovery"?"episode start":"latest retained transition")+")","ai-subtitle");
      add((entry.opening_retained?"Opening observation: ":"Retained observation: ")+entry.observation);
      if(entry.opened_utc && entry.opened_utc!==entry.time_utc)add("Opened: "+localHealthTime(entry.opened_utc),"ai-subtitle");
      if(entry.latest_detail && entry.latest_detail!==entry.observation)add("Latest transition: "+entry.latest_detail);
      for(const line of localVesselLines(entry))add("Local evidence: "+line);
      if(aisAvailable&&vesselReplayRule(entry.rule)&&(entry.local_vessels||[]).length){
        const actions=document.createElement("div");actions.className="ai-alert-actions";
        appendReplayActions(actions,entry);if(actions.childElementCount)card.append(actions);
      }
      if(entry.category==="recovery")add("Service: "+(entry.service||"Unavailable")+" · Attempts: "+display(entry.attempts)+" · Duration: "+numberUnit(entry.duration_seconds,"s"),"ai-subtitle");
      if(entry.analysis){
        const detail=document.createElement("details");detail.className="ai-feed-analysis";
        const summary=document.createElement("summary");summary.textContent="Automatic AI assessment · "+entry.analysis.status;
        detail.append(summary);
        if(entry.analysis.answer){const p=document.createElement("p");p.textContent=entry.analysis.answer;detail.append(p);}
        card.append(detail);
      }
      inspectData.append(card);
    }
    if(focusFeedOnce){
      focusFeedOnce=false;
      const card=inspectData.querySelector(".ai-focused-episode");
      if(card)requestAnimationFrame(()=>{if(view==="intelligence_feed"&&card.isConnected){card.scrollIntoView({block:"start"});card.focus({preventScroll:true});}});
    }
    if(data.matched>data.entries.length)note("Showing "+data.entries.length+" of "+data.matched+" matching retained incidents. Select a category to narrow the feed.");
    note(data.scope+" AI sees at most eight aggregate entries, not individual vessel evidence or previous generated answers.");
  }
  function renderObservation(data) {
    inspectMetrics.replaceChildren(); inspectData.textContent = "";
    rfCurrent=null;
    if (!data) return;
    const lines = [];
    inspectStatus.textContent = "Observed " + (["station_health","anomaly_detection"].includes(data.kind) ? localHealthTime(data.observed_utc) + " (local)" : data.observed_utc) + " · " + (data.status || "Read-only snapshot");
    if (data.kind === "intelligence_feed") { renderFeed(data); void refreshReplayAvailability(); return; }
    if (data.kind === "rf_optimization") { renderRF(data); return; }
    if (data.kind === "mission_advisor") { renderAdvisor(data); return; }
    if (data.kind === "daily_briefing") { renderBriefing(data); return; }
    if (data.kind === "anomaly_detection") { renderAnomaly(data); void refreshReplayAvailability(); return; }
    if (data.kind === "aviation") { renderAviation(data); return; }
    if (data.kind === "station_memory") { renderMemory(data); return; }
    if (data.kind === "reception_performance") { renderPerformance(data); return; }
    if (data.kind === "mission_analyst") { renderMissions(data); return; }
    if (data.kind === "station_health") {
      if(!adsbAvailable||!aisAvailable){const keep=name=>(adsbAvailable||name!=="ADS-B")&&(aisAvailable||name!=="AIS");data={...data,services:Object.fromEntries(Object.entries(data.services).filter(([name])=>keep(name))),events_last_hour:Object.fromEntries(Object.entries(data.events_last_hour).filter(([name])=>keep(name))),findings:data.findings.filter(line=>(adsbAvailable||!line.startsWith("ADS-B "))&&(aisAvailable||!line.startsWith("AIS ")))};}
      for (const [name, service] of Object.entries(data.services)) {
        metric(name, service.state, service.status);
        lines.push(name + ": " + service.state + " · restart count " + display(service.restart_count),
          "Decoder: " + service.reception.status + " · " + (service.reception.scope || "No active decoder observation"));
      }
      const recovery = data.recovery_history;
      if (recovery) {
        const day = recovery.windows?.["24h"];
        metric("Recovery history", recovery.status, recovery.status === "observed" ? "ok" : "unknown");
        if (day) {
          metric("Auto recoveries · 24h", day.automatic, day.automatic ? "attention" : "ok");
          metric("Runtime verified · 24h", day.verified + "/" + day.automatic, day.failed || day.unconfirmed ? "attention" : "ok");
        }
        if (recovery.status !== "observed") lines.push("Recovery history is unavailable or stale; do not infer a fault-free station.");
        if (day?.automatic) lines.push("Historical receiver incidents detected, even if services are currently running.");
        if (recovery.memory_pending) lines.push("Station Memory synchronization pending: " + recovery.memory_pending);
      }
      metric("USB identity", data.usb.status, data.usb.status);
      metric("History", data.database.status, data.database.status === "ok" && !data.database.latest_sample_stale ? "ok" : "attention");
      metric("Available RAM", numberUnit(data.resources.available_ram_gib, "GiB"));
      metric("CPU temperature", numberUnit(data.resources.cpu_temperature_c, "°C"));
      metric("Disk used", numberUnit(data.resources.disk_used_percent, "%"), data.resources.disk_used_percent == null ? "unknown" : data.resources.disk_used_percent >= 85 ? "attention" : "ok");
      metric("Log storage", numberUnit(data.resources.log_storage_gib, "GiB"), data.resources.log_storage_gib == null ? "unknown" : data.resources.log_storage_gib >= 2 ? "attention" : "ok");
      lines.push("", "USB devices (kernel identity, not transfer test)");
      for (const row of data.usb.receivers) lines.push(row.receiver + " · " + row.presence + " · " + display(row.port) + " · power " + display(row.power_control) + " · runtime " + display(row.runtime_status));
      lines.push("", "Disk free: " + numberUnit(data.resources.disk_free_gib, "GiB") + " · load/CPU: " + display(data.resources.load_1m_per_cpu),
        "Log storage (allocated blocks): SDRCC " + numberUnit(data.resources.sdrcc_log_gib, "GiB") +
          " · syslog " + numberUnit(data.resources.syslog_gib, "GiB") + " · persistent journal " + numberUnit(data.resources.journal_gib, "GiB"),
        "Reception database: " + display(data.database.samples) + " samples · last sample age " + numberUnit(data.database.latest_sample_age_seconds, "s"),
        "", "Recent visible log entries (last hour)");
      for (const [name, events] of Object.entries(data.events_last_hour)) {
        lines.push(name + ": " + events.status + (events.truncated ? " (bounded)" : ""));
        for (const [key, count] of Object.entries(events.counts || {})) if (count) lines.push("  " + key.replaceAll("_", " ") + ": " + count);
      }
      lines.push("", "Findings:", ...(data.findings.length ? data.findings : ["No advisory threshold triggered in available observations."]), "", data.scope);
    } else {
      const ais = data.ais, atis = data.atis;
      metric("Radius", data.radius_km + " km");
      metric("Validated targets", ais.validated_targets, ais.status === "ok" ? "ok" : "unknown");
      metric("Moving", ais.moving);
      metric("Stationary / slow", ais.stationary_or_slow);
      if(caps.atis){metric("ATIS decoded · 24h", atis.decoded);
      metric("ATIS AIS matched · 24h", atis.ais_matched);}
      note("AIS: "+ais.status+" · "+(ais.reason||data.scope||"Received observations only."));
      if(ais.status==="ok"){
        note("Freshness: ≤ "+ais.freshness_seconds+" s · speed unknown: "+ais.speed_unknown);
        const profiles=Object.entries(ais.by_profile||{}).sort((a,b)=>b[1]-a[1]||a[0].localeCompare(b[0]));
        const columns=document.createElement("div");columns.className="ai-maritime-columns";
        const chart=document.createElement("section");chart.className="ai-compare-group ai-vessel-profile-chart";
        const heading=document.createElement("strong");heading.textContent="Vessel profiles · received targets";chart.append(heading);
        const total=profiles.reduce((sum,[,count])=>sum+count,0);
        const max=Math.max(1,...profiles.map(([,count])=>count));
        for(const [profile,count] of profiles.slice(0,8)){
          const row=document.createElement("div");row.className="ai-compare-row";
          const label=document.createElement("span");label.textContent=profile.replaceAll("_"," ");
          const track=document.createElement("div");track.className="ai-compare-track";
          const bar=document.createElement("div");bar.className="ai-compare-bar";bar.style.width=(100*count/max)+"%";track.append(bar);
          const value=document.createElement("span");value.textContent=count+(total?" · "+(100*count/total).toFixed(1)+"%":"");
          row.append(label,track,value);chart.append(row);
        }
        if(!profiles.length){const p=document.createElement("p");p.textContent="No vessel profiles in this snapshot.";chart.append(p);}
        columns.append(chart);inspectData.append(columns);
        const all=document.createElement("details");all.className="ai-technical-details";
        const summary=document.createElement("summary");summary.textContent="All vessel profiles ("+profiles.length+")";all.append(summary);
        detailTable("Vessel profiles",["Profile","Targets"],profiles.map(([p,n])=>[p.replaceAll("_"," "),n]));
        all.append(inspectData.lastElementChild);columns.append(all);
        const nearest=document.createElement("details");nearest.className="ai-technical-details";
        const title=document.createElement("summary");title.textContent="Nearest ordinary vessel examples"+(ais.examples_limited?" (limited)":"");nearest.append(title);
        detailTable("Nearby vessels",["Vessel","Profile","Distance","Speed"],(ais.nearest_examples||[]).map(row=>[row.name,row.profile,numberUnit(row.distance_km,"km"),numberUnit(row.speed_knots,"kn")]));
        nearest.append(inspectData.lastElementChild);columns.append(nearest);
      }
      if(caps.atis){
        note("ATIS history (station-wide): "+atis.status);
        detailTable("ATIS / AIS correlation · last 24h",["Stage","Recorded events","Ratio"],[
          ["ATIS-like candidates",atis.candidates,"—"],["Decoded",atis.decoded,numberUnit(atis.decode_pct,"%")+" of candidates"],
          ["AIS matched",atis.ais_matched,numberUnit(atis.ais_match_pct,"%")+" of decoded"],
          ["Photos found",atis.photo_found,numberUnit(atis.photo_pct,"%")+" of decoded"],
          ["Decoded without recorded match",atis.decoded_without_match,"—"]
        ]).classList.add("ai-atis-correlation-table");
        note("Recorded events, not unique vessels or all voice transmissions. No per-channel data or confirmed speaker identification.");
      }
      return;
    }
    if (data.kind === "station_health" && data.recovery_history) {
      const recovery = data.recovery_history;
      healthSummary(data);
      if (Object.keys(recovery.windows || {}).length) {
        detailTable("Recovery history", ["Period","Automatic","Verified","Failed / attention","Unconfirmed","Manual"], Object.entries(recovery.windows).map(([period,row])=>[period,row.automatic,row.verified,row.failed,row.unconfirmed,row.manual]));
        detailTable("Recent receiver incidents", ["Time (local)","Receiver","Service","Outcome","Attempts","Recovery time","Nearby context"], recovery.recent.map(row=>[localHealthTime(row.time_utc),row.receiver,row.service || "—",row.outcome.replaceAll("_"," "),row.attempts || "—",row.seconds == null || row.outcome.startsWith("manual_") ? "—" : row.seconds + " s",row.context.join(" · ") || "—"]),3);
      }
      note(recovery.scope);
      note("Last history scan (local): " + localHealthTime(recovery.last_scan_utc) + (recovery.bounded ? " · log tail bounded" : ""));
      note("Optional technical MQTT alerts use the existing Anomaly Detection settings.");
      const pre=document.createElement("div");pre.style.whiteSpace="pre-wrap";pre.textContent=lines.join("\n");inspectData.append(pre);
    } else inspectData.textContent = lines.join("\n");
  }
  let lastHealthRead = 0, lastFeedRead = 0;
  const feedCategory=by("local-ai-feed-category");
  async function inspect(analyze = false, automatic = false) {
    if (view === "ask" || isOverviewView() || pending || !snapshot?.enabled || !snapshot?.installed || snapshot.busy) return;
    const kind = view;
    if (kind === "station_health") lastHealthRead = Date.now();
    if (kind === "anomaly_detection") lastAnomalyRead = Date.now();
    if (kind === "intelligence_feed") lastFeedRead = Date.now();
    const body = {kind, radius_km: Number(radius.value), mission_period: missionPeriod.value, memory_query:memoryFilter, memory_page:memoryPage, briefing_date:briefingDate.value, advisor_hours:Number(advisorHours.value), rf_id:rfId, feed_category:feedCategory.value};
    if (analyze) body.question = inspectQuestion.value.trim() || defaultQuestions[kind];
    epoch++; pending = true; inspecting = true; chatting = analyze; render(); schedule();
    const scroll = inspectData.scrollTop;
    inspectStatus.textContent = analyze ? "Collecting observations and analyzing..." : "Collecting observations...";
    if (analyze) {
      assessmentPanel.open=true;
      assessmentSnapshot=null;
      inspectAnswer.dataset.state = "pending";
      inspectAnswer.textContent = "Analyzing with local AI…";
    } else if (kind !== "station_health" && kind !== "anomaly_detection") {
      if(kind!=="intelligence_feed" || !automatic){
        inspectAnswer.textContent = "";
        inspectAnswer.removeAttribute("data-state");
      }
    }
    try {
      const data = await api("inspect", body);
      renderObservation(data.evidence);
      inspectData.scrollTop = automatic ? scroll : 0;
      if (analyze) {
        const answer = typeof data.answer === "string" ? data.answer.trim() : "";
        inspectAnswer.dataset.state = answer ? "complete" : "error";
        if (answer) {
          renderAIAnswer(inspectAnswer, answer, data.evidence?.kind==="anomaly_detection"?{...data,evidence:visibleAnomaly(data.evidence,adsbAvailable,aisAvailable)}:data);
          if(kind==="anomaly_detection") {
            assessmentSnapshot=data.evidence;
            const notice=document.createElement("div");notice.className="ai-assessment-stale";notice.hidden=true;
            inspectAnswer.prepend(notice);
          }
        } else inspectAnswer.textContent = "Local AI returned no answer. Retry Analyze with AI.";
        inspectAnswer.scrollTop = 0;
      }
    } catch (err) {
      if (err.evidence) {
        renderObservation(err.evidence);
        inspectData.scrollTop = automatic ? scroll : 0;
      }
      inspectStatus.textContent = err.message;
      if (analyze) {
        inspectAnswer.dataset.state = "error";
        inspectAnswer.textContent = "AI analysis failed: " + err.message + "\nRetry Analyze with AI. Technical observations remain available.";
      }
    } finally {
      epoch++; pending = false; inspecting = false; chatting = false; clearTimeout(timer); render(); await refresh();
    }
  }
  function switchView(next,options={}) {
    if (pending || next === view || !tabs.some(tab=>tab.dataset.aiView===next)) return;
    if(!["overview","settings"].includes(next)&&(!snapshot?.enabled||!snapshot?.installed||snapshot.busy))return;
    focusedFeedId=next==="intelligence_feed"?options.feedId||null:null;
    focusFeedOnce=!!focusedFeedId;
    if(focusedFeedId)feedCategory.value="all";
    if(view==="settings"&&next!=="settings")showGeographyClear(false);
    view = next;
    if(next==="settings"){void refreshResources();void refreshMarineSpeech();}
    overview.hidden=next!=="overview";settingsView.hidden=next!=="settings";
    by("local-ai-ask-view").hidden = next !== "ask";
    inspectView.hidden = next === "ask" || isOverviewView();
    if(!inspectView.hidden)detailSelect.value=next;
    assessmentPanel.open=false;
    by("local-ai-feed-category-field").hidden=next!=="intelligence_feed";
    by("local-ai-radius-field").hidden = next !== "maritime" && next !== "aviation";
    const radius200=by("local-ai-radius-200"); radius200.hidden=radius200.disabled=next!=="aviation";
    if(next==="maritime" && radius.value==="200") radius.value="100";
    memoryTools.hidden=next!=="station_memory";
    rfTools.hidden=next!=="rf_optimization";
    rfCurrent=null;
    // Monitoring and voice controls live in the separate Settings workspace.
    by("local-ai-briefing-date-field").hidden=next!=="daily_briefing";
    by("local-ai-advisor-hours-field").hidden=next!=="mission_advisor";
    anomalyDirty=false;
    by("local-ai-mission-period-field").hidden = next !== "mission_analyst";
    by("local-ai-inspect-title").textContent = viewNames[next] || "Station Health";
    primaryTabs.forEach(t => t.setAttribute("aria-pressed", String(t.dataset.aiView === primaryView(next))));
    assessmentSnapshot=null;
    inspectQuestion.value = ""; inspectAnswer.textContent = ""; inspectAnswer.removeAttribute("data-state"); renderObservation(null);
    inspectStatus.textContent = "Read-only observations.";
    if(isOverviewView()){lastOverviewRead=0;if(next==="settings")monitorPrefsReady=false;render();void readOverview();}
    else if(next!=="ask")inspect();
  }
  tabs.forEach(t => t.addEventListener("click", () => {
    if(t.dataset.overviewAlertId&&view==="overview"){focusOverviewAlert(t.dataset.overviewAlertId);return;}
    switchView(t.dataset.aiView);
  }));
  detailSelect.addEventListener("change",()=>switchView(detailSelect.value));
  inspectRefresh.addEventListener("click", () => inspect());
  feedCategory.addEventListener("change",()=>{focusedFeedId=null;focusFeedOnce=false;inspect();});
  inspectAnalyze.addEventListener("click", () => inspect(true));
  radius.addEventListener("change", () => inspect());
  missionPeriod.addEventListener("change", () => inspect());
  briefingDate.addEventListener("change", () => inspect());
  advisorHours.addEventListener("change", () => inspect());
  rfSelect.addEventListener("change",()=>{rfId=Number(rfSelect.value);rfCurrent=null;inspect();});
  rfRecord.addEventListener("click",()=>{if(confirm("Record the completed physical RF change now? This does not change receiver settings."))rfAction({action:"record",service:rfService.value,category:rfCategory.value,period:rfPeriod.value,title:rfTitle.value,details:rfDetails.value});});
  rfFinalize.addEventListener("click",()=>{if(rfCurrent&&confirm("Save this result permanently, including any insufficient data?"))rfAction({action:"finalize",id:rfCurrent.id});});
  rfDelete.addEventListener("click",()=>{if(rfCurrent&&confirm("Delete this experiment? The linked Station Memory note is retained."))rfAction({action:"delete",id:rfCurrent.id});});
  memorySearch.addEventListener("click",()=>{memoryFilter=memoryQuery.value.trim();memoryPage=1;inspect();});
  memoryQuery.addEventListener("keydown",event=>{if(event.key==="Enter"){event.preventDefault();memorySearch.click();}});
  memoryPrev.addEventListener("click",()=>{if(memoryPage>1){memoryPage--;inspect();}});
  memoryNext.addEventListener("click",()=>{if(memoryPage*10<memoryMatched){memoryPage++;inspect();}});
  memoryImport.addEventListener("click",()=>{if(confirm("Import classified receiver errors and recovery messages from the visible recent logs? Raw log content is not saved.")) memoryAction({action:"import"});});
  memoryAdd.addEventListener("click",()=>memoryAction({action:"add",entry_kind:memoryKind.value,title:memoryTitle.value,details:memoryDetails.value,outcome:memoryOutcome.value,pinned:memoryProtect.checked}));
  memoryExport.addEventListener("click",()=>memoryAction({action:"export"}));
  memoryCleanup.addEventListener("click",()=>{
    const days=Number(memoryAge.value);
    if(confirm("Delete ALL unprotected Station Memory entries older than "+days+" days? Not limited to the current search."))memoryAction({action:"delete_older",days});
  });
  memoryRetentionSave.addEventListener("click",()=>{
    const days=Number(memoryRetention.value);
    if(!days||confirm("Automatically delete unprotected entries older than "+days+" days? Protected notes are retained."))memoryAction({action:"retention",days});
  });
  memoryClear.addEventListener("click",()=>{
    const confirmation=prompt("Permanently remove every Station Memory entry, including protected notes? Export first if needed. Learned vessel behaviour, other databases and active alerts are unaffected. Type CLEAR ALL to confirm.");
    if(confirmation==="CLEAR ALL")memoryAction({action:"clear",confirmation});
  });
  async function api(path, body) {
    const res = await fetch("/api/local-ai/" + path, body === undefined
      ? {cache: "no-store"} : {method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify(body)});
    const data = await res.json();
    if (!res.ok) {
      const error = new Error(data.error || "Local AI request failed.");
      error.evidence = data.evidence;
      throw error;
    }
    return data;
  }
  const marineFields = ["model","language","threads","device","enabled","denoise","hallucination_filter","vocabulary","ais_context","vocabulary_profile","custom_vocabulary"];
  const marineNode = id => by("marine-asr-"+id);
  let marineState=null, marineDirty=false, marineReading=false, marineSaving=false, marineMessage="";
  const marineValue = key => ["enabled","denoise","hallucination_filter","vocabulary","ais_context"].includes(key)
    ? marineNode(key).checked : key==="threads" ? Number(marineNode(key).value) : marineNode(key).value;
  function paintMarineSpeech(data, force=false) {
    if(!marineState || !marineDirty || force){
      const threads=marineNode("threads");
      threads.replaceChildren(...Array.from({length:data.max_threads},(_,i)=>{
        const option=document.createElement("option");option.value=String(i+1);option.textContent=String(i+1);return option;
      }));
      for(const key of marineFields){
        const value=key==="enabled"?data.enabled:data.settings[key];
        if(typeof value==="boolean")marineNode(key).checked=value;else marineNode(key).value=String(value);
      }
    }
    marineState=data;
    for(const key of marineFields)marineNode(key).disabled=marineSaving;
    marineNode("regional-terms").textContent=(data.regional_terms||[]).join(", ");
    marineNode("regional-details").hidden=marineValue("vocabulary_profile")!=="rotterdam_rijnmond";
    marineNode("vocabulary_profile").disabled=marineSaving||!marineValue("vocabulary");
    marineNode("custom_vocabulary").disabled=marineSaving||!marineValue("vocabulary");
    const model=marineValue("model");
    const installed=!!data.models[model]?.installed;
    const selectedModel=data.models[model];
    if(marineNode("model-note")){
      const size=selectedModel?.mib;
      marineNode("model-note").textContent=(installed?"Installed":"Optional download")+(size!=null?" · Approx. "+(size>=1024?(size/1024).toFixed(1)+" GiB":size+" MiB"):"")+
        ". Multilingual. "+(size>=1000?"Advanced model: allow additional RAM/GPU memory and test throughput before continuous use.":"Speed and recognition depend on hardware and audio.")+
        " Only the saved model is used.";
    }
    const gpuMissing=marineValue("device")==="vulkan"&&!data.gpu_available;
    marineNode("device").querySelector('option[value="vulkan"]').disabled=!data.gpu_available;
    marineNode("device-note").textContent=data.gpu_available?"Vulkan GPU detected; Auto prefers GPU.":"No usable Vulkan GPU engine detected; Auto uses CPU.";

    const transfer=data.download;
    const downloading=transfer?.state==="downloading";
    marineNode("download").disabled=marineSaving||downloading||installed||!data.engine_installed;
    marineNode("save").disabled=marineSaving||!marineDirty||(marineValue("enabled")&&(!installed||!data.engine_installed||gpuMissing));
    marineNode("reset").disabled=marineSaving;
    const progress=marineNode("download-progress");
    progress.hidden=!downloading;progress.value=transfer?.percent||0;
    const state=!data.engine_installed?"Whisper engine not installed. Run prepare_marine_whisper.sh first."
      : downloading?"Downloading "+transfer.model+" · "+transfer.percent+"%"
      : transfer?.state==="error"?"Download failed: "+transfer.error
      : !installed?"Selected model is not installed."
      : data.enabled?"Active model: "+data.settings.model+" · "+(data.selected_backend==="vulkan"?"Vulkan GPU":"CPU")+" · "+data.settings.threads+" threads":"Speech recognition disabled.";
    marineNode("status").textContent=state+(marineDirty?" · Unsaved changes.":"")+(marineMessage?" · "+marineMessage:"");
  }
  async function refreshMarineSpeech(){
    if(!marineNode("settings")||view!=="settings"||!visible()||document.hidden||marineReading||marineSaving)return;
    marineReading=true;
    try{const data=await api("marine-speech");if(!marineSaving)paintMarineSpeech(data);}
    catch(err){marineNode("status").textContent=err.message;}
    finally{marineReading=false;}
  }
  async function marineAction(action){
    if(!marineState||marineSaving)return;
    const prefs=Object.fromEntries(marineFields.map(key=>[key,marineValue(key)]));
    if(action==="download"&&(!marineState.models[prefs.model]||!confirm("Download "+prefs.model+" (approx. "+marineState.models[prefs.model].mib+" MiB)? The active model will not change.")))return;
    marineSaving=true;marineMessage="";paintMarineSpeech(marineState);
    try{
      const data=await api("marine-speech",action==="save"?{action,settings:prefs}:{action,model:prefs.model});
      if(action==="save"){marineDirty=false;marineMessage="Settings saved.";}
      else marineMessage="Download requested. Save settings to activate the model after download.";
      marineSaving=false;paintMarineSpeech(data,action==="save");
    }catch(err){marineSaving=false;marineMessage=err.message;paintMarineSpeech(marineState);}
  }
  if(marineNode("settings")){
    for(const key of marineFields)marineNode(key).addEventListener(key==="custom_vocabulary"?"input":"change",()=>{marineDirty=true;marineMessage="";if(marineState)paintMarineSpeech(marineState);});
    marineNode("save").addEventListener("click",()=>marineAction("save"));
    marineNode("download").addEventListener("click",()=>marineAction("download"));
    marineNode("reset").addEventListener("click",()=>{
      if(!marineState)return;
      marineNode("model").value="small-q5_1";marineNode("threads").value=String(Math.min(2,marineState.max_threads));
      marineNode("language").value="auto";marineNode("device").value="auto";
      for(const key of ["denoise","vocabulary","ais_context"])marineNode(key).checked=false;
      marineNode("hallucination_filter").checked=true;
      marineDirty=true;marineMessage="Baseline restored; save to apply.";paintMarineSpeech(marineState);
    });
  }
  let resourceReading = false;
  function paintResources(data) {
    const node = by("local-ai-resource-usage");
    if (!node) return;
    const set = (id, value) => { by("local-ai-resource-" + id).textContent = value; };
    const cpu = value => Number.isFinite(value) ? value.toFixed(1) + "%" : "—";
    const ram = value => Number.isFinite(value) ? (value >= 1024**3 ? (value/1024**3).toFixed(2)+" GiB" : (value/1024**2).toFixed(1)+" MiB") : "—";
    const peak = (prefix, item) => {
      const c=item?.last_peak?.cpu_percent, r=item?.last_peak?.rss_bytes;
      set(prefix+"-cpu",cpu(c));set(prefix+"-ram",ram(r));
      for(const [suffix,value] of [["cpu",c],["ram",Number.isFinite(r)&&data?.ram_bytes>0?100*r/data.ram_bytes:null]]){
        const bar=by("local-ai-resource-"+prefix+"-"+suffix+"-bar");
        bar.hidden=!Number.isFinite(value);bar.value=Number.isFinite(value)?Math.min(100,Math.max(0,value)):0;
      }
    };
    peak("peak",data?.ai);
    const aiGpu=data?.ai?.active?data.ai.gpu_peak_active:data?.ai?.last_peak?.gpu_percent;
    const aiBar=by("local-ai-resource-peak-gpu-bar");
    set("peak-gpu",Number.isFinite(aiGpu)?cpu(aiGpu):"—");
    aiBar.hidden=!Number.isFinite(aiGpu);aiBar.value=Number.isFinite(aiGpu)?Math.min(100,Math.max(0,aiGpu)):0;
    peak("voice-peak",data?.voice);
    if (by("local-ai-resource-asr-peak-cpu")) {
      peak("asr-peak",data?.asr);
      const asr=data?.asr, gpu=asr?.active?asr.gpu_peak_active:asr?.last_peak?.gpu_percent;
      const bar=by("local-ai-resource-asr-peak-gpu-bar");
      set("asr-peak-gpu",Number.isFinite(gpu)?cpu(gpu):asr?.active?"Measuring…":"—");
      bar.hidden=!Number.isFinite(gpu);bar.value=Number.isFinite(gpu)?Math.min(100,Math.max(0,gpu)):0;
      set("asr-gpu-state",Number.isFinite(gpu)?(asr.active?"Current transcription peak":"Last transcription peak"):(asr?.active?"Waiting for GPU counters":"No GPU measurement"));
    }
    set("host-ram", ram(data?.ram_bytes));
  }
  async function refreshResources() {
    if (!by("local-ai-resource-usage") || view !== "settings" || !visible() || document.hidden || resourceReading) return;
    resourceReading = true;
    try {
      const data = await api("resources");
      if (view === "settings" && visible() && !document.hidden) paintResources(data);
    } catch (_) {
      if (view === "settings") paintResources(null);
    } finally { resourceReading = false; }
  }
  function paintBackend(s) {
    // Report the saved preference, not an unsaved dropdown value or a claim
    // about a running engine. Auto may temporarily choose CPU for Marine Speech.
    let label = "Checking…";
    if (s) {
      const mode = s.settings?.device || "auto";
      if (!s.installed) label = "Not installed";
      else if (mode === "cpu") label = "CPU";
      else if (mode === "vulkan") label = !s.gpu?.ready ? "Vulkan GPU unavailable"
        : s.gpu.runtime_error ? "Vulkan GPU · startup failed" : "Vulkan GPU";
      else label = s.gpu?.ready && !s.gpu.runtime_error
        ? "Auto · Vulkan GPU preferred" : "Auto · CPU";
    }
    by("local-ai-backend-summary").textContent = "Qwen3-4B · Local · " + label + " · No cloud";
    by("local-ai-backend-engine").textContent = "llama.cpp · " + label;
  }
  function render() {
    const s = snapshot;
    paintBackend(s);
    const busy = pending || !s || s.busy;
    install.hidden = !s || s.installed;
    install.style.display = install.hidden ? "none" : "";
    install.disabled = busy || !!s?.installed;
    toggle.disabled = busy || !s?.installed;
    remove.disabled = busy || !s || (!s.installed && !s.has_assets);
    question.disabled = send.disabled = period.disabled = busy || !s?.enabled || !s?.installed;
    newChat.disabled=pending;
    if(s && (!s.enabled || !s.installed) && conversation.length)clearConversation();
    vesselField.hidden = period.value !== "vessel";
    vesselQuery.disabled = question.disabled || vesselField.hidden;
    vesselPeriodField.hidden=vesselField.hidden;
    vesselPeriod.disabled=vesselQuery.disabled;
    chatMaritimeField.hidden=period.value!=="live_ais";
    chatMaritimeRadius.disabled=question.disabled||chatMaritimeField.hidden;
    chatAviationField.hidden=!adsbAvailable||period.value!=="live_adsb";
    chatAviationRadius.disabled=question.disabled||chatAviationField.hidden;
    inspectRefresh.disabled = inspectAnalyze.disabled = inspectQuestion.disabled = radius.disabled = missionPeriod.disabled = briefingDate.disabled = advisorHours.disabled = busy || !s?.enabled || !s?.installed;
    feedCategory.disabled=busy || !s?.enabled || !s?.installed;
    renderMemoryControls(busy || !s?.enabled || !s?.installed);
    renderRFControls(busy || !s?.enabled || !s?.installed);
    anomalyEnabled.disabled=anomalyMqtt.disabled=anomalyAuto.disabled=anomalyRecovery.disabled=anomalyAISRecovery.disabled=anomalySave.disabled=busy || !s?.enabled || !s?.installed || !monitorPrefsReady;
    paintGeography(s,busy);
    renderVoiceControls(s);
    restoreVoiceIfReady(s);
    if(s&&(!s.enabled||!s.installed)&&(voiceEnabled||voicePlaying))stopVoice("Off · Local AI unavailable.");
    if(view==="overview")renderOverview();
    for(const button of page.querySelectorAll("[data-anomaly-action]")) {
      if(!button.dataset.originalDisabled)button.dataset.originalDisabled=String(button.disabled);
      button.disabled=busy || !s?.enabled || !s?.installed || button.dataset.originalDisabled==="true";
    }
    tabs.forEach(t => { t.disabled = pending || (t.dataset.aiView!=="overview"&&t.dataset.aiView!=="settings"&&(!s||!s.enabled||!s.installed||s.busy)); });
    detailSelect.disabled=busy||!s?.enabled||!s?.installed;
    updateReplayLinks();
    if(view==="settings"&&(!s?.enabled||!s?.installed))monitorSettingsStatus.textContent="Enable Local AI to edit monitoring preferences.";
    if(!adsbAvailable)anomalyRecovery.disabled=true;
    if(!aisAvailable)anomalyAISRecovery.disabled=true;
    if (inspecting && chatting && s?.progress) inspectStatus.textContent = s.progress;
    toggle.textContent = s?.enabled ? "Disable Local AI" : "Enable Local AI";
    threads.disabled = tokens.disabled = memory.disabled = aiDevice.disabled = save.disabled = busy || !s?.installed;
    gpuInstall.disabled=busy||!s?.installed||!s?.gpu?.accessible;
    gpuInstall.textContent=s?.gpu?.ready?"Retest GPU engine":"Install & test GPU engine";
    aiDevice.querySelector('option[value="vulkan"]').disabled=!s?.gpu?.ready;
    const gpu=s?.gpu, profile=gpu?.profile;
    gpuStatus.textContent=profile?(profile.name+" · "+profile.offloaded_layers+" layers tested"+(profile.tokens_per_second?" · "+profile.tokens_per_second+" tokens/s":"")+(gpu.runtime_error?(s.settings?.device==="auto"?" · Auto CPU fallback: ":" · Last GPU startup error: ")+gpu.runtime_error:"")):gpu?.accessible?"GPU detected · Vulkan engine not tested":gpu?.detected?"GPU detected · render access unavailable":"No accessible hardware GPU";
    chatProgress.textContent = chatting ? (s?.progress || "Loading model...") : "";
    transfer.hidden = !s?.installing;
    cancel.disabled = pending || !s?.installing || s.cancelling ||
      !["connecting", "downloading"].includes(s.download?.stage);
    if (s?.installing) {
      const d = s.download;
      if (d?.total_bytes) {
        progress.value = Math.min(100, 100 * d.received_bytes / d.total_bytes);
      } else {
        progress.removeAttribute("value");
      }
      const info = d ? [
        d.file,
        mib(d.received_bytes) + (d.total_bytes ? " / " + mib(d.total_bytes) + " (" + Math.floor(Math.min(100, 100*d.received_bytes/d.total_bytes)) + "%)" : ""),
        d.stage === "downloading" ? mib(d.bytes_per_second) + "/s average" : d.stage,
        d.seconds_since_data > 10 ? "No new data for " + Math.floor(d.seconds_since_data) + "s" : ""
      ].filter(Boolean).join(" · ") : s.progress;
      transferText.textContent = s.cancelling ? "Cancelling download..." : info;
    }
    if (!s) return;
    for (const option of threads.options) option.disabled = Number(option.value) > s.max_threads;
    if (!dirty && s.settings) {
      threads.value = String(s.settings.threads);
      tokens.value = String(s.settings.max_tokens);
      memory.value = String(s.settings.address_space_gib ?? 7);
      aiDevice.value=s.settings.device||"auto";
    }
    badge.textContent = s.busy ? "BUSY" : s.installed ? (s.enabled ? "ENABLED" : "DISABLED") : "NOT INSTALLED";
    badge.dataset.state = s.busy ? "busy" : s.installed && s.enabled ? "enabled" : "disabled";
    const runtimeLabels = {standby:"Standby · engine starts on demand", loading:"Loading model", analyzing:"Analyzing", busy:"Busy", error:"Last analysis failed", disabled:"Disabled", not_installed:"Not installed"};
    const lastRun = s.last_inference;
    status.textContent = [s.progress || runtimeLabels[s.runtime_state] || (s.installed ? "Model and engine installed." : "AI is not installed."),
      lastRun?.state === "error" ? lastRun.error : lastRun?.state === "ok" ? "Last analysis: " + lastRun.elapsed_seconds + " s" + (lastRun.backend?" · "+(lastRun.backend==="vulkan"?"Vulkan GPU":lastRun.backend.toUpperCase()):"") + (lastRun.tokens_per_second?" · "+lastRun.tokens_per_second+" tokens/s":"") : "",
      s.ram_gib + " GiB RAM · " + s.available_gib + " GiB available · " + s.architecture,
      s.error || ""].filter(Boolean).join(" · ");
    installError.textContent = actionError || s.error || "";
  }
  let overviewAlertKey="",overviewActivityKey="";
  function setOverviewActionStatus(text,state="info"){
    const status=by("local-ai-overview-action-status");
    status.textContent=text;status.hidden=!text;status.dataset.actionState=state;
  }
  function focusOverviewAlert(id){
    const card=Array.from(by("local-ai-overview-alerts").querySelectorAll("[data-alert-id]")).find(el=>el.dataset.alertId===id);
    if(card){card.scrollIntoView({block:"start"});card.focus({preventScroll:true});}
    else{setOverviewActionStatus("Alert changed; refreshing current observations.");lastOverviewRead=0;void readOverview();}
  }
  function renderOverviewAlerts(data){
    const target=by("local-ai-overview-alerts");
    const active=data?.active||[];
    const key=active.length?JSON.stringify([active,data.status,active.map(e=>data.checks?.[e.rule]),(data.incident_jobs||[]).filter(job=>active.some(e=>e.id===job.id)),data.recheck]):"";
    if(key!==overviewAlertKey){
      const expanded=new Set(Array.from(target.querySelectorAll("[data-alert-id]")).filter(card=>card.querySelector("details")?.open).map(card=>card.dataset.alertId));
      target.replaceChildren();
      if(active.length)activeAlerts(data,target,true);
      for(const card of target.querySelectorAll("[data-alert-id]"))if(expanded.has(card.dataset.alertId))card.querySelector("details").open=true;
      overviewAlertKey=key;
    }
    target.hidden=!active.length;
  }
  function renderOverview(){
    const available=snapshot?.enabled&&snapshot?.installed;
    const data=available&&!overviewError?overviewData:null;
    const summary=overviewSummary(data);
    const hero=by("local-ai-overview-hero");
    hero.dataset.state=summary.state;
    by("local-ai-overview-state").textContent=!snapshot?"Checking station":!available?"Local AI "+(snapshot.installed?"disabled":"not installed"):overviewError?"Observations unavailable":overviewReading&&!data?"Checking station":summary.title;
    by("local-ai-overview-summary").textContent=!snapshot?"Reading station status.":!available?"Open Settings to install or enable Local AI.":overviewError||summary.summary;
    by("local-ai-overview-time").textContent=data?.observed_utc?"Observed "+localHealthTime(data.observed_utc)+" (local)":"No current observation";
    renderOverviewAlerts(data);
    const groups={
      station:["ais_service","adsb_service","ais_input","adsb_samples","usb_identity","ram","disk","log_storage","temperature","load"],
      maritime:["ais_motion","ais_course","ais_loop","ais_consistency","ais_density",
        ...["ais_persistent_turn","ais_erratic_course","ais_land_track","ais_structure_contact","ais_vessel_contact"].filter(k=>data?.checks?.[k]?.state!=="unknown"||(data?.active||[]).some(e=>e.rule===k))],
      aviation:["adsb_fields","adsb_density"],
      reception:["analytics","ais_rate","adsb_rate","adsb_drops"]
    };
    for(const el of overview.querySelectorAll("[data-ai-overview-status]")){
      const [label,state]=groupOverview(data,groups[el.dataset.aiOverviewStatus]||[],summary.fresh);
      const matching=(data?.active||[]).filter(e=>groups[el.dataset.aiOverviewStatus]?.includes(e.rule));
      const known=el.dataset.aiOverviewStatus==="maritime"&&summary.fresh?
        (data?.checks?.ais_course?.known_count||0)+(data?.checks?.ais_loop?.known_count||0):0;
      el.textContent=matching.length?matching.length+" open alert"+(matching.length===1?"":"s"):
        known?label+" · "+known+" known manoeuvre"+(known===1?"":"s"):label;el.dataset.state=state;
      const button=el.closest("button");
      if(matching.length)button.dataset.overviewAlertId=matching[0].id;
      else delete button.dataset.overviewAlertId;
    }
    const activity=by("local-ai-overview-activity");
    const history=(data?.history||[]).slice(0,3);
    const historyKey=JSON.stringify([!!data,history,(data?.active||[]).map(e=>e.id)]);
    if(historyKey!==overviewActivityKey){
      activity.replaceChildren();
      for(const event of history){
        const row=document.createElement("button"),title=document.createElement("strong"),sub=document.createElement("span");
        row.type="button";row.className="ai-recent-episode";row.dataset.episodeId=event.id;
        title.textContent=event.title||event.rule;
        sub.textContent=String(event.transition||"observation").replaceAll("_"," ")+" · "+localHealthTime(event.timestamp);
        row.append(title,sub);
        row.addEventListener("click",()=>{
          if((overviewData?.active||[]).some(e=>e.id===event.id))focusOverviewAlert(event.id);
          else switchView("intelligence_feed",{feedId:event.id});
        });
        activity.append(row);
      }
      if(!activity.childElementCount)activity.textContent=data?"No recent retained transitions.":"Waiting for observations.";
      overviewActivityKey=historyKey;
    }
    for(const button of activity.querySelectorAll("button"))button.disabled=pending||!available||!!snapshot?.busy;
    paintVoiceOverview();
  }
  async function readOverview(){
    if(!isOverviewView()||!visible()||document.hidden||overviewReading||pending||!snapshot?.enabled||!snapshot?.installed||snapshot.busy)return;
    overviewReading=true;lastOverviewRead=Date.now();
    const requestedView=view,requestEpoch=epoch;
    try{
      const data=await api("inspect",{kind:"anomaly_detection"});
      if(requestEpoch!==epoch||requestedView!==view)return;
      overviewData=visibleAnomaly(data.evidence,adsbAvailable,aisAvailable);
      overviewError="";
      applyMonitorPreferences(overviewData);
      if(view==="settings")monitorSettingsStatus.textContent=monitorPrefsReady?"Saved monitoring preferences.":"Monitoring preferences unavailable.";
    }catch(error){
      if(requestEpoch===epoch&&requestedView===view){
        overviewError=String(error.message||error);overviewData=null;monitorPrefsReady=false;
        if(view==="settings")monitorSettingsStatus.textContent=overviewError;
      }
    }finally{
      overviewReading=false;
      if(isOverviewView()){if(requestedView!==view)lastOverviewRead=0;render();if(view==="overview")void refreshReplayAvailability();}
    }
  }
  function schedule() {
    clearTimeout(timer);
    if (visible() && (!pending || chatting)) timer = setTimeout(refresh, chatting ? 800 : snapshot?.busy || !snapshot ? 2000 : 5000);
  }
  async function refresh() {
    if (!visible() || (pending && !chatting) || refreshing) return;
    refreshing = true;
    const requestEpoch = epoch;
    try {
      const next = await api("status");
      if (requestEpoch === epoch) { snapshot = next; render(); }
    } catch (err) {
      if (requestEpoch === epoch) { status.textContent = err.message; }
    } finally { refreshing = false; schedule(); }
    if(isOverviewView()&&Date.now()-lastOverviewRead>=(view==="settings"&&(overviewData?.maritime_geography?.status==="downloading"||overviewData?.maritime_geography?.adaptive?.state==="downloading")?5000:60000))void readOverview();
    if (visible() && (view === "station_health" || view === "anomaly_detection" || view === "intelligence_feed") && !pending && !snapshot?.busy &&
        snapshot?.enabled && snapshot?.installed && Date.now() - (view==="station_health"?lastHealthRead:view==="intelligence_feed"?lastFeedRead:lastAnomalyRead) >= 60000) {
      void inspect(false, true);
    }
  }
  async function act(action) {
    if (pending) return;
    epoch++; pending = true; render();
    actionError = "";
    try { snapshot = await api("action", {action}); dirty = false;lastOverviewRead=0;monitorPrefsReady=false;overviewData=null; }
    catch (err) { actionError = err.message; }
    finally { pending = false; render(); schedule(); }
  }
  install.addEventListener("click", () => {
    if (confirm("Download and verify Local AI and Qwen3-4B? Approximately 2.5 GB of model data.")) act("install");
  });
  gpuInstall.addEventListener("click",()=>{if(confirm("Install and test the separate Vulkan engine using the existing model? CPU engine stays installed."))act("install_gpu");});
  cancel.addEventListener("click", () => act("cancel_install"));
  toggle.addEventListener("click", () => act(snapshot?.enabled ? "disable" : "enable"));
  remove.addEventListener("click", () => {
    if (confirm("Remove the local AI model and engine? Receiver configuration is not affected.")) act("remove");
  });
  period.addEventListener("change",()=>{queryContext=null;renderConversation();render();});
  newChat.addEventListener("click",()=>{if(!pending)clearConversation();});
  send.addEventListener("click", async () => {
    const vesselMode = period.value === "vessel";
    const lookup = vesselQuery.value.trim();
    const q = question.value.trim() || (vesselMode ? "Summarize the vessel and its recent observed history." :
      period.value==="live_ais" ? "Summarize current maritime observations." :
      period.value==="live_adsb" ? "Summarize current aviation observations." :
      period.value==="adsb_compare" ? "Compare the observed ADS-B reception statistics." :
      period.value.startsWith("atis_") ? "Summarize the recorded ATIS decoding and AIS correlation statistics." : "");
    if (!q || pending || send.disabled) return;
    if (vesselMode && lookup.length < 2) {
      answer.textContent = "Enter a vessel name or 9-digit MMSI.";
      vesselQuery.focus();
      return;
    }
    epoch++; pending = true; chatting = true; answer.textContent = ""; showEvidence(null); render(); schedule();
    try {
      const requestMode=period.value;
      const data = await api("chat", {question: q, conversation, query_context:requestMode==="auto"?queryContext:null, reception_period: requestMode, ...(vesselMode ? {vessel_query: lookup,vessel_period:vesselPeriod.value} : {}), ...(period.value==="live_adsb"?{aviation_radius_km:Number(chatAviationRadius.value)}:{}), ...(period.value==="live_ais"?{maritime_radius_km:Number(chatMaritimeRadius.value)}:{})});
      renderAIAnswer(answer, data.answer, data);
      conversation=appendConversation(conversation,q,data.answer);
      queryContext=period.value===requestMode?nextQueryContext(requestMode,data):null;
      renderConversation();
      question.value="";
      answer.scrollTop = 0;
      showEvidence(data.evidence || (data.source ? {kind:"application_knowledge", entries:[data.source + " · direct answer (no model inference)"]} : null));
    }
    catch (err) { answer.textContent = err.message; showEvidence(err.evidence); }
    finally { epoch++; pending = false; chatting = false; clearTimeout(timer); render(); await refresh(); }
  });
  threads.addEventListener("change", () => { dirty = true; });
  tokens.addEventListener("change", () => { dirty = true; });
  memory.addEventListener("change", () => { dirty = true; });
  aiDevice.addEventListener("change",()=>{dirty=true;});
  save.addEventListener("click", async () => {
    if (pending) return;
    epoch++; pending = true; render();
    try {
      const data = await api("settings", {threads: Number(threads.value), max_tokens: Number(tokens.value), address_space_gib: Number(memory.value), device:aiDevice.value});
      snapshot.settings = data.settings;
      dirty = false;
      settingsResult.textContent = "AI settings saved.";
    } catch (err) { settingsResult.textContent = err.message; }
    finally { pending = false; render(); schedule(); }
  });
  window.addEventListener("sdrcc:tab-changed", event => {
    if (event.detail?.tab === "intelligence") { lastOverviewRead=0; refresh(); void refreshReplayAvailability(); }
    else clearTimeout(timer);
  });
  if(window.location?.hash==="#maritime-intelligence"){
    const openGeographySettings=()=>{
      document.querySelector('.tab-button[data-tab="intelligence"]')?.click();
      switchView("settings");
      geographyPanel?.scrollIntoView?.({block:"nearest"});
    };
    if(document.readyState==="complete")openGeographySettings();
    else window.addEventListener("load",openGeographySettings,{once:true});
  }
  render();
  setInterval(refreshResources, 2000);
  setInterval(refreshMarineSpeech, 2000);
  if (visible()) refresh();
  updateAnomalyBadge();
  setInterval(()=>{if(!document.hidden){updateAnomalyBadge();updateReplayLinks();void refreshReplayAvailability();}},30000);
  document.addEventListener("visibilitychange",()=>{if(!document.hidden){updateReplayLinks();if(visible()&&visibleReplayRoot()?.querySelector("[data-ais-replay-confirmed]"))void refreshReplayAvailability(true);}});
})();
