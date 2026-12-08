"use strict";
const desktopWarning = new URLSearchParams(window.location.search).get("desktopWarning");
const isDesktopWarning = desktopWarning === window.location.origin + "/";
if (isDesktopWarning) {
  document.title = `CO₂ Desktop Dashboard (${desktopWarning})`;
}
const $ = id => document.getElementById(id);
const states = {
  WAITING:["Waiting for measurements","neutral"], WARMUP:["Collecting initial data","neutral"],
  MONITORING:["Monitoring","good"], HIGH_PENDING:["Checking elevated CO₂","warn"],
  OPEN_WINDOW:["Open the window to ventilate","warn"], OBSERVING:["Checking the effect of ventilation","neutral"],
  IMPROVING:["CO₂ is falling","good"], TARGET_REACHED:["CO₂ target reached","good"],
  VENTILATING:["Monitoring ventilation","neutral"], CHECK_VENTILATION:["Check ventilation","warn"],
  DATA_STALE:["Data is stale","bad"], ERROR:["Data collection stopped","bad"], WINDOW_CHANGED:["Window status updated","neutral"]
};
let sound = null, audio = null, noticeEnabled = false;
let openWindowActive = false, windowSoundPending = false;
let alertCursor = null, sessionId = null, mode = "live", historyData = null;
const timeText = t => new Date(t).toLocaleTimeString("en-GB", {timeZone:"Europe/London",hour12:false});
const number = (v, digits=0) => v == null ? "—" : Number(v).toFixed(digits);

function tone() {
  if (!sound || !audio) return;
  audio.resume().then(() => {
    const o = audio.createOscillator(), g = audio.createGain();
    o.connect(g); g.connect(audio.destination); o.frequency.value = 740;
    g.gain.setValueAtTime(0.10, audio.currentTime);
    g.gain.exponentialRampToValueAtTime(0.001, audio.currentTime + 0.4);
    o.start(); o.stop(audio.currentTime + 0.4);
  }).catch(() => { $("notice").textContent = "The browser could not play audio. Click the alert sound button again."; });
}
function playWindowSound() {
  const player = $("windowSound");
  windowSoundPending = false;
  player.currentTime = 0;
  player.play().catch(error => {
    if (error.name === "AbortError") return;
    if (error.name === "NotAllowedError" && openWindowActive && sound !== false) {
      windowSoundPending = true;
      sound = null;
      $("sound").textContent = "Enable alert sounds";
      $("notice").textContent = "Click Enable alert sounds to play the window warning.";
    } else {
      $("notice").textContent = "The window warning sound could not be played.";
    }
  });
}

$("sound").onclick = () => {
  sound = !sound;
  if (sound && !audio) audio = new (window.AudioContext || window.webkitAudioContext)();
  $("sound").textContent = sound ? "Disable alert sounds" : "Enable alert sounds";
  $("notice").textContent = sound ? "Alert sounds are on while this page is open." : "Alert sounds are off.";
  if (!sound) $("windowSound").pause();
  else if (windowSoundPending && openWindowActive) playWindowSound();
  else tone();
};
$("notify").onclick = async () => {
  if (!("Notification" in window)) { $("notice").textContent = "This browser does not support desktop notifications."; return; }
  const permission = await Notification.requestPermission();
  noticeEnabled = permission === "granted";
  $("notify").textContent = noticeEnabled ? "Desktop notifications enabled" : "Desktop notification permission denied";
  $("notice").textContent = noticeEnabled ? "Keep this page open to receive desktop notifications for new alerts." : "Alerts are still shown on this page.";
};
function showNotification(message) {
  if (noticeEnabled && Notification.permission === "granted") {
    try { new Notification(mode === "replay" ? "CO₂ Replay" : "CO₂ Ventilation Assistant", {body:message}); }
    catch (_) { $("notice").textContent = "Desktop notifications are unavailable. Check the alert history on this page."; }
  }
}
$("test").onclick = () => {
  tone(); showNotification("This is a test alert. Measurements and ventilation status are unaffected.");
  $("notice").textContent = "Test alert triggered. Enable sounds or desktop notifications to test them.";
};

function renderStatus(data) {
  mode = data.mode;
  const d = data.decision, sample = data.latest;
  if (sessionId !== data.session) {
    sessionId = data.session;
    alertCursor = null;
    openWindowActive = false;
    windowSoundPending = false;
    if (data.desktop_warning && sound === null) {
      $("notice").textContent = "Windows plays open-window alerts automatically.";
    }
  }
  const recommendOpening = d.state === "OPEN_WINDOW";
  const alerts = data.alerts || [];
  document.body.classList.toggle("open-window-warning", recommendOpening);
  const enteredWarning = recommendOpening && !openWindowActive;
  openWindowActive = recommendOpening;
  if (enteredWarning && !data.desktop_warning && sound !== false) playWindowSound();
  if (!recommendOpening) windowSoundPending = false;
  let [title, style] = states[d.state] || [d.state,"neutral"];
  if (data.status === "replay_complete") title = `Replay complete · ${title}`;
  $("stateTitle").textContent = title;
  $("statusCard").className = `status ${style}`;
  $("message").textContent = d.message;
  const connection = $("connection");
  connection.className = `badge ${data.fresh ? "good" : "bad"}`;
  connection.textContent = data.status === "replay_complete" ? "Replay complete" : data.fresh ? (mode === "replay" ? "Replay running" : "Live data available") : data.status === "error" ? "Data collection error" : sample ? "Data unavailable" : "Waiting for measurements";
  $("updated").textContent = sample ? `Last reading ${timeText(sample.timestamp)} (UK time)` : "Waiting for the first reading";
  $("mode").hidden = mode !== "replay";
  $("mode").textContent = `Historical replay at ${data.replay_speed}× speed. Recommendations apply to the recorded data.${data.status === "replay_complete" ? " Replay complete." : ""}`;
  $("co2").textContent = number(sample?.co2_ppm);
  $("temp").textContent = number(sample?.temperature_c, 1);
  $("humidity").textContent = number(sample?.humidity_pct, 1);
  $("average").textContent = `1-minute average ${number(d.mean_60s_ppm)} ppm${!data.fresh && mode === "live" && sample ? " · Last reading is stale" : ""}`;
  $("slope").textContent = d.slope_5min_ppm_min == null ? "—" : `${d.slope_5min_ppm_min > 0 ? "+" : ""}${number(d.slope_5min_ppm_min,1)}`;
  $("trend").textContent = d.slope_5min_ppm_min == null ? "Waiting for enough recent data" : d.slope_5min_ppm_min < -2 ? "Falling" : d.slope_5min_ppm_min > 2 ? "Rising" : "Fairly steady";
  // First poll and refresh never sound all historical alerts again.
  if (alertCursor !== null) {
    for (const a of alerts) {
      if (a.id <= alertCursor) continue;
      if (a.state !== "OPEN_WINDOW") tone();
      showNotification(a.message);
    }
  }
  alertCursor = alerts.length ? alerts[alerts.length-1].id : 0;
  $("alertCount").textContent = `${alerts.length} ${alerts.length === 1 ? "alert" : "alerts"}`;
  const list = $("alerts"); list.replaceChildren();
  if (!alerts.length) { const li=document.createElement("li");li.className="muted";li.textContent="No alerts yet";list.append(li); }
  for (const a of [...alerts].reverse()) {
    const li=document.createElement("li"), t=document.createElement("time"), p=document.createElement("span");
    t.textContent=timeText(a.timestamp);p.textContent=a.message;li.append(t,p);list.append(li);
  }
}

function renderChart(data) {
  historyData = data;
  const holder=$("chart"), points=data.points || [];
  if (!points.length) { holder.innerHTML='<div class="empty">The chart will appear when readings arrive.</div>';return; }
  const W=1000,H=285,L=58,R=18,T=18,B=38;
  const times=points.map(p=>Date.parse(p.timestamp));
  let xmin=times[0],xmax=times[times.length-1]; if(xmax-xmin<60000)xmin=xmax-60000;
  const values=points.map(p=>p.co2_ppm);
  const ymin=Math.max(0,Math.floor((Math.min(800,...values)-40)/50)*50);
  const ymax=Math.ceil((Math.max(1000,...values)+40)/50)*50;
  const x=t=>L+(t-xmin)/(xmax-xmin)*(W-L-R), y=v=>T+(ymax-v)/(ymax-ymin)*(H-T-B);
  const ns="http://www.w3.org/2000/svg", svg=document.createElementNS(ns,"svg");
  svg.setAttribute("viewBox",`0 0 ${W} ${H}`);svg.setAttribute("preserveAspectRatio","none");
  function el(tag,attrs,text){const e=document.createElementNS(ns,tag);for(const[k,v]of Object.entries(attrs))e.setAttribute(k,v);if(text!=null)e.textContent=text;svg.append(e);return e;}
  // Events supply sub-sample timing; sample state supplies a fallback.
  const changes=[];
  for(const p of points) changes.push({t:Date.parse(p.timestamp),order:1,state:p.window_open});
  for(const e of data.events || []) {
    if(["boot","device_time_reset","data_stale"].includes(e.event)) changes.push({t:Date.parse(e.timestamp),order:0,state:null});
    else if(e.window_open != null) changes.push({t:Date.parse(e.timestamp),order:0,state:e.window_open});
  }
  changes.sort((a,b)=>a.t-b.t||a.order-b.order);
  let open=null;
  const shade=(a,b)=>{a=Math.max(a,xmin);b=Math.min(b,xmax);if(b>a)el("rect",{x:x(a),y:T,width:x(b)-x(a),height:H-T-B,fill:"#c2e4cc",opacity:"0.6"});};
  for(const c of changes){if(c.state===1&&open===null)open=c.t;else if(c.state!==1&&open!==null){shade(open,c.t);open=null;}}
  if(open!==null)shade(open,xmax);
  for(let i=0;i<=4;i++){const v=ymin+(ymax-ymin)*i/4;el("line",{x1:L,x2:W-R,y1:y(v),y2:y(v),stroke:"#e2e9e2"});el("text",{x:L-9,y:y(v)+4,"text-anchor":"end",fill:"#7c8a80","font-size":11},Math.round(v));}
  for(const v of [800,1000]){el("line",{x1:L,x2:W-R,y1:y(v),y2:y(v),stroke:v===1000?"#caa765":"#91b89c","stroke-dasharray":"5 5"});}
  let path="";
  for(let i=0;i<points.length;i++){
    const broken=i===0||points[i].segment!==points[i-1].segment||times[i]-times[i-1]>=20000;
    path+=`${broken?"M":"L"}${x(times[i]).toFixed(2)},${y(values[i]).toFixed(2)} `;
  }
  el("path",{d:path,fill:"none",stroke:"#278258","stroke-width":2,"vector-effect":"non-scaling-stroke"});
  if(points.length===1)el("circle",{cx:x(times[0]),cy:y(values[0]),r:3,fill:"#278258"});
  for(let i=0;i<=4;i++){const t=xmin+(xmax-xmin)*i/4;el("text",{x:x(t),y:H-10,"text-anchor":i===0?"start":i===4?"end":"middle",fill:"#7c8a80","font-size":11},timeText(t).slice(0,5));}
  el("text",{x:L,y:12,fill:"#7c8a80","font-size":10},"ppm");
  holder.replaceChildren(svg);
}

async function getJSON(url){const response=await fetch(url,{cache:"no-store",signal:AbortSignal.timeout(4500)});if(!response.ok)throw new Error(`HTTP ${response.status}`);return response.json();}
async function poll(){
  try {
    const [status,history]=await Promise.all([getJSON("/api/status"),getJSON(`/api/history?minutes=${$("range").value}`)]);
    renderStatus(status);renderChart(history);
  }catch(error){
    document.body.classList.remove("open-window-warning");
    $("connection").className="badge bad";$("connection").textContent="Local API disconnected";
    $("statusCard").className="status bad";$("stateTitle").textContent="Latest status unavailable";
    $("message").textContent="Check that server.py is running. The readings and chart show the last available data.";
  }finally{setTimeout(poll,2000);}
}
$("range").onchange=async()=>{try{renderChart(await getJSON(`/api/history?minutes=${$("range").value}`));}catch(_){}};
poll();
