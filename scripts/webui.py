#!/usr/bin/env python3
"""Zophiel ML-стенд: TensorBoard-класс интерфейс реального состояния системы.

Вкладки (все данные живые из БД, без декоративных случайностей):
  PIPELINE   — полная схема подпроцессов: 36 источников, стадии конвейера с реальными
               счётчиками/длительностями/статусами (ок/устарел/ошибка/выполняется),
               рёбра с фактическими объёмами, лента последних запусков.
  ТРАССЫ     — каждый недавний item по стадиям: сбор→дедуп→префильтр(причина)→вектор→
               новизна→класс(уверенность)→кластер→CVE/KEV-обогащение.
  PROJECTOR  — реальная PCA-проекция эмбеддингов с настоящими kNN-рёбрами графа,
               раскраска класс/кластер/новизна; + состав текущего графа (Q, кластеры).
  ОБУЧЕНИЕ   — история моделей: эмбеддер (baseline/ft acc, принятие) и классификатор
               (val_f1 по версиям, гейтинг).
  ТЕЛЕМЕТРИЯ — ветка B: kev.added (60д), семейства ThreatFox суток, детектор.

  python scripts/webui.py [--port 8787] -> http://127.0.0.1:8787
"""

import argparse
import json
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from common import ROOT  # noqa: F401

from zophiel import config

DB = str(config.db_path())

PAGE = r"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<title>Zophiel ML-стенд</title>
<style>
:root{--bg:#16191d;--pn:#1d2126;--ln:#2c333b;--tx:#c9d3dd;--dim:#77828e;
--ac:#4f9cf9;--ok:#43b581;--wr:#e8a03c;--er:#e0564a}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--tx);font:12px/1.5 -apple-system,'Segoe UI',Roboto,sans-serif}
header{display:flex;align-items:center;gap:14px;padding:10px 16px;border-bottom:1px solid var(--ln)}
header h1{font-size:14px;letter-spacing:.12em;color:#fff}
header .k{color:var(--dim);font-size:11px;margin-right:10px}
header .k b{color:var(--ac);font-size:13px;font-variant-numeric:tabular-nums}
nav{display:flex;gap:2px;margin-left:auto}
nav button{background:none;border:1px solid var(--ln);border-bottom:none;color:var(--dim);
padding:6px 14px;cursor:pointer;font-size:12px;border-radius:6px 6px 0 0}
nav button.on{background:var(--pn);color:#fff;border-color:var(--ac)}
section{display:none;padding:12px 16px;height:calc(100vh - 92px);overflow:auto}
section.on{display:block}
.pan{background:var(--pn);border:1px solid var(--ln);border-radius:10px;padding:10px;margin-bottom:12px}
.pan h3{font-size:12px;color:#fff;letter-spacing:.08em;text-transform:uppercase;margin-bottom:8px}
.pan h3 span{color:var(--dim);text-transform:none;letter-spacing:0;font-weight:400}
svg text{font:10px ui-monospace,Menlo,monospace}
table{border-collapse:collapse;width:100%;font-size:11px;font-family:ui-monospace,Menlo,monospace}
th{color:var(--dim);text-align:left;font-weight:400;padding:3px 6px;border-bottom:1px solid var(--ln)}
td{padding:3px 6px;border-bottom:1px solid #232a31;white-space:nowrap;overflow:hidden;
text-overflow:ellipsis;max-width:260px}
.celldot{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:4px;vertical-align:-1px}
.st-OK{background:var(--ok)}.st-STALE{background:var(--wr)}.st-ERROR{background:var(--er)}
.st-ACT{background:var(--ac);animation:pul 1s infinite}@keyframes pul{50%{opacity:.35}}
.dg{fill:#1d2126;stroke:#2c333b;rx:6}
#ptip{position:fixed;display:none;background:#10151af2;border:1px solid var(--ln);
border-radius:8px;padding:6px 10px;color:var(--tx);max-width:380px;pointer-events:none;
font-size:11px;z-index:9;font-family:ui-monospace,Menlo,monospace}
.legend{color:var(--dim);font-size:10px;margin-top:6px}
canvas{width:100%;height:520px;display:block}
#tr-score{display:grid;grid-template-columns:110px repeat(9,72px);gap:3px;font-size:10px}
#tr-score div{background:#20262c;border-radius:4px;padding:3px 5px;text-align:center;color:var(--dim)}
#tr-score div b{display:block;color:var(--tx);font-size:11px}
</style></head><body>
<header>
 <h1>ZOPHIEL ML-СТЕНД</h1>
 <span class="k">items <b id="k1">…</b></span><span class="k">канонич. <b id="k2">…</b></span>
 <span class="k">кластеры <b id="k3">…</b></span><span class="k">алерты <b id="k4">…</b></span>
 <span class="k">энкодер <b id="k5">…</b></span><span class="k">класс-р <b id="k6">…</b></span>
 <nav>
  <button data-t="pipe" class="on">PIPELINE</button>
  <button data-t="trace">ТРАССЫ ITEMS</button>
  <button data-t="proj">PROJECTOR</button>
  <button data-t="train">ОБУЧЕНИЕ</button>
  <button data-t="tel">ТЕЛЕМЕТРИЯ</button>
  <button data-t="lc">KILL-CHAIN</button>
 </nav>
</header>

<section id="s-pipe" class="on">
 <div class="pan"><h3>Схема подпроцессов <span id="pipe-legend"></span></h3>
  <svg id="dag" style="width:100%;height:560px"></svg></div>
 <div class="pan"><h3>Лента последних запусков (реальный планировщик)</h3>
  <table id="runs"></table></div>
 <div class="pan"><h3>Качество алертов (alert_quality) <span id="aq-note"></span></h3>
  <table id="aq"></table></div>
</section>

<section id="s-trace">
 <div class="pan"><h3>Прохождение items по стадиям <span>— каждое поле = факт в БД</span></h3>
  <div id="tr-score"></div>
  <table id="trace"></table></div>
</section>

<section id="s-proj">
 <div class="pan"><h3>PCA-проекция эмбеддингов + реальные kNN-рёбра
  <span id="pj-info"></span></h3>
  <div style="margin-bottom:6px">
  <button class="tb" onclick="COLOR='cls'">по классу</button>
  <button class="tb" onclick="COLOR='cid'">по кластеру</button>
  <button class="tb" onclick="COLOR='nov'">по новизне</button>
  <button class="tb" onclick="COLOR='lex'">по лексике</button>
   <button class="tb" onclick="EDGES=!EDGES">рёбра kNN вкл/выкл</button>
   <style>.tb{background:#20262c;border:1px solid var(--ln);color:var(--tx);
   border-radius:6px;padding:3px 10px;cursor:pointer;font-size:11px;margin-right:4px}</style>
  </div><canvas id="pjc"></canvas>
  <div class="legend">точка = реальный item; рёбра = реальные ближайшие соседи (косинус);
  наведение — заголовок/класс/кластер/новизна</div></div>
</section>

<section id="s-train">
 <div class="pan"><h3>Эмбеддер: раунды дообучения (holdout triplet-acc)</h3>
  <svg id="temb" style="width:100%;height:220px"></svg></div>
 <div class="pan"><h3>Классификатор: версии (val macro-F1, гейтинг)</h3>
  <svg id="tcls" style="width:100%;height:220px"></svg></div>
</section>

<section id="s-tel">
 <div class="pan"><h3>KEV: добавления/сутки (60 дней, ветка B)</h3>
  <svg id="kev" style="width:100%;height:180px"></svg></div>
 <div class="pan"><h3>ThreatFox: топ семейств суток</h3><table id="tf"></table></div>
 <div class="pan"><h3>Детектор ветки B: последние алерты known_pattern</h3>
  <table id="det"></table></div>
</section>

<section id="s-lc">
 <div class="pan"><h3>KILL-CHAIN: стадии 1-5 × треки (атакующие/защитники)</h3>
  <div id="lc-bars" style="display:flex;gap:8px;margin:6px 0"></div>
  <table id="lc"></table></div>
 <div class="pan"><h3>Последние переходы</h3><table id="lc-ev"></table></div>
</section>

<div id="ptip"></div>
<script>
const $=id=>document.getElementById(id);
const stColor=s=>s==='OK'?'var(--ok)':s==='ERROR'?'var(--er)':s==='ACT'?'var(--ac)':'var(--wr)';
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>{
 document.querySelectorAll('nav button').forEach(x=>x.classList.remove('on'));
 b.classList.add('on');
 document.querySelectorAll('section').forEach(s=>s.classList.remove('on'));
 $('s-'+({pipe:'pipe',trace:'trace',proj:'proj',train:'train',tel:'tel',lc:'lc'})[b.dataset.t]).classList.add('on');
 if(b.dataset.t==='proj')drawProj()});
function el(n,at){const e=document.createElementNS('http://www.w3.org/2000/svg',n);
 for(const k in at)e.setAttribute(k,at[k]);return e}
/* ---------- PIPELINE ---------- */
function drawDag(d){
 const svg=$('dag');svg.innerHTML='';
 const W=svg.clientWidth||1200,H=560;
 const colX=[10,250,470,700,920];
 const lane=(title,x)=>{const t=el('text',{x:x+4,y:14,fill:'#77828e'});
  t.textContent=title;svg.appendChild(t);
  svg.appendChild(el('line',{x1:x,y1:20,x2:x,y2:H-6,stroke:'#232a31'}))};
 ['ИСТОЧНИКИ','СБОР','ОБРАБОТКА','АНАЛИЗ','ВЫХОД'].forEach((t,i)=>lane(t,colX[i]));
 // источники: сетка
 let y=34;
 const groups={};
 d.sources.forEach(s=>(groups[s.type]=groups[s.type]||[]).push(s));
 Object.entries(groups).forEach(([g,ss])=>{
  const gt=el('text',{x:colX[0]+8,y,fill:'#4f9cf9'});gt.textContent=g.toUpperCase()+
   ' ('+ss.length+')';svg.appendChild(gt);y+=14;
  ss.forEach((s,i)=>{const yy=y+i*16;
   svg.appendChild(el('rect',{x:colX[0]+8,y:yy-9,width:190,height:13,rx:3,
    fill:'#20262c',stroke:s.status==='error'?'var(--er)':'#2c333b'}));
   const dot=el('rect',{x:colX[0]+11,y:yy-6,width:7,height:7,rx:2,class:'st-'+s.status});
   svg.appendChild(dot);
   const t=el('text',{x:colX[0]+22,y:yy+3,fill:'#aeb9c4'});t.textContent=
    s.name.slice(0,20)+' '+s.items3d;svg.appendChild(t)});
  y+=ss.length*16+10});
 // стадии
 const st={
  collect:[colX[1],50],fetch_telemetry:[colX[1],140],hot_watch:[colX[1],230],
  dedup_semantic:[colX[2],50],embed:[colX[2],140],cleanup_semantic:[colX[2],230],
  enrich_items:[colX[2],320],
  novelty:[colX[3],40],novelty_in_class:[colX[3],115],graph_clusters:[colX[3],190],
  trend_engine:[colX[3],265],emerging_topics:[colX[3],340],run_detector:[colX[3],415],
  backtest_events:[colX[4],120],success_cases:[colX[4],260]};
 const byName={};d.stages.forEach(s=>byName[s.stage]=s);
 Object.entries(st).forEach(([name,[x,yy]])=>{
  const s=byName[name]||{status:'—'};
  svg.appendChild(el('rect',{x,y:yy-16,width:190,height:34,rx:6,fill:'#1d2126',
   stroke:s.status==='ACT'?'var(--ac)':s.status==='ERROR'?'var(--er)':'#2c333b',
   'stroke-width':s.status==='ACT'?2:1}));
  const dot=el('circle',{cx:x+10,cy:yy+1,r:4,class:'st-'+(s.status||'STALE')});
  svg.appendChild(dot);
  const t=el('text',{x:x+20,y:yy-2,fill:'#fff'});t.textContent=name;svg.appendChild(t);
  const m=el('text',{x:x+20,y:yy+11,fill:'#77828e'});
  m.textContent=s.status==='—'?'нет данных':
   (s.seen?`seen ${s.seen} new ${s.new_} ${s.dur_s?s.dur_s+'с':''}`:s.status)+
   ' · '+(s.age_s<90?'только что':Math.round(s.age_s/60)+'м назад');
  svg.appendChild(m)});
 // рёбра
 [[colX[0]+200,colX[1],null],[colX[1]+190,colX[2],null],[colX[2]+190,colX[3],null],
  [colX[3]+190,colX[4],null]].forEach(([x1,x2])=>{
  const p=el('path',{d:`M${x1},${H/2} C${x1+40},${H/2} ${x2-40},${H/2} ${x2},${H/2}`,
   fill:'none',stroke:'#3a4550','stroke-width':2,'stroke-dasharray':'6 6'});
  svg.appendChild(p);p.appendChild(el('animate',{attributeName:'stroke-dashoffset',
   from:'24',to:'0',dur:'1.4s',repeatCount:'indefinite'}))});
 $('pipe-legend').textContent=`стадий активных: ${
  d.stages.filter(s=>s.status==='ACT').length} · ошибок: ${
  d.stages.filter(s=>s.status==='ERROR').length} · источников с ошибками: ${
  d.sources.filter(s=>s.status==='error').length}`;
 $('runs').innerHTML='<tr><th>время</th><th>стадия</th><th>seen</th><th>new</th><th>dup</th>'+
  '<th>ошибки</th><th>заметки</th></tr>'+d.runs.map(r=>
  `<tr><td class="dim">${r.started_at}</td><td>${r.stage}</td><td>${r.items_seen}</td>`+
  `<td>${r.items_new}</td><td>${r.items_dup}</td><td>${r.errors}</td>`+
  `<td class="dim">${(r.notes||'').slice(0,60)}</td></tr>`).join('');
 if(d.alertq){const q=d.alertq;
  const rate=q.noise_rate!=null?Math.round(q.noise_rate*100)+'%':'n/a';
  $('aq').innerHTML='<tr><th>подтверждено (CORROBORATED)</th><th>шум (NOISE)</th>'+
   '<th>ждут окна +7д (PENDING)</th><th>шум-рейт ветки A (text)</th><th>всего алертов</th></tr>'+
   `<tr><td><span class="celldot st-OK"></span>${q.corr}</td>`+
   `<td><span class="celldot st-ERROR"></span>${q.noise}</td>`+
   `<td><span class="celldot st-STALE"></span>${q.pending}</td>`+
   `<td><b>${rate}</b></td><td>${q.total}</td></tr>`;
  $('aq-note').textContent=`— text-алертов ${q.text}, состарилось ${q.mature}; пересчёт ${q.recalc_at}`}
 }
/* ---------- TRACE ---------- */
function drawTrace(d){
 const cols=['item','дедуп','префильтр','вектор','новизна','класс','кластер','CVE','KEV'];
 $('tr-score').innerHTML='<div style="text-align:left">стадия</div>'+cols.slice(1).map(c=>
  `<div>${c}</div>`).join('')+
  `<div style="text-align:left"><b>${d.tot.trace}</b> в трассе</div>`+
  [`<div><b>${d.tot.dup}</b></div>`,`<div><b>${d.tot.pass}/${d.tot.block}</b></div>`,
   `<div><b>${d.tot.vec}</b></div>`,`<div><b>${d.tot.nov??'—'}</b></div>`,
   `<div><b>${d.tot.cls}</b></div>`,`<div><b>${d.tot.clu}</b></div>`,
   `<div><b>${d.tot.cve}</b></div>`,`<div><b style="color:var(--er)">${d.tot.kev}</b></div>`].join('');
 $('trace').innerHTML='<tr><th>время</th><th>источник</th><th>заголовок</th><th>дедуп</th>'+
  '<th>префильтр</th><th>вектор</th><th>новизна</th><th>класс (conf)</th><th>кластер</th>'+
  '<th>CVE/KEV</th></tr>'+d.items.map(it=>{
  const dot=(ok,warn)=>`<span class="celldot st-${ok?'OK':warn?'STALE':'ERROR'}"></span>`;
  return `<tr><td class="dim">${it.ts.slice(5,16)}</td><td>${it.src.slice(0,14)}</td>
   <td>${it.title.slice(0,64)}</td>
   <td>${it.is_dup?dot(0)+'дубл':dot(1)}</td>
   <td>${it.passed?dot(1)+(it.reason||'').slice(0,14):dot(0,1)+(it.reason||'').slice(0,16)}</td>
   <td>${it.has_vec?dot(1):dot(0,1)}</td>
   <td>${it.nov!=null?it.nov.toFixed(3):'—'}</td>
   <td>${it.cls?it.cls+' ('+it.conf.toFixed(2)+')':'—'}</td>
   <td>${it.cid!=null?'c'+it.cid:'—'}</td>
   <td>${it.cves?it.cves+(it.kev?' '+dot(0)+'KEV':''):''}</td></tr>`}).join('')}
/* ---------- PROJECTOR ---------- */
let PJ=null,COLOR='cls',EDGES=true;
function drawProj(){
 const cv=$('pjc'),g=cv.getContext('2d');
 cv.width=cv.clientWidth*devicePixelRatio;cv.height=cv.clientHeight*devicePixelRatio;
 g.setTransform(devicePixelRatio,0,0,devicePixelRatio,0,0);
 const W=cv.clientWidth,H=cv.clientHeight;
 g.fillStyle='#16191d';g.fillRect(0,0,W,H);
 if(!PJ)return;
 const xs=PJ.points.map(p=>p.x),ys=PJ.points.map(p=>p.y);
 const x0=Math.min(...xs),x1=Math.max(...xs),y0=Math.min(...ys),y1=Math.max(...ys);
 const px=x=>40+(x-x0)/(x1-x0||1)*(W-80),py=y=>20+(y-y0)/(y1-y0||1)*(H-60);
 const CLS=['#4f9cf9','#43b581','#e8a03c','#e0564a','#a66bbf','#4fc3d9','#c8d64b','#77828e'];
 if(EDGES){g.strokeStyle='#2c333b';g.globalAlpha=.5;g.lineWidth=.5;
  PJ.edges.forEach(([a,b])=>{g.beginPath();g.moveTo(px(xs[a]),py(ys[a]));
   g.lineTo(px(xs[b]),py(ys[b]));g.stroke()});g.globalAlpha=1}
 PJ.points.forEach(p=>{let c;
  if(COLOR==='cls')c=CLS[PJ.classes.indexOf(p.cls)%8]||'#77828e';
  else if(COLOR==='cid')c=CLS[p.cid%8];
  else if(COLOR==='lex'){const t=Math.min(1,(p.lex||0)/.6);c=`rgb(${Math.round(70+185*t)},${Math.round(130-60*t)},${Math.round(200-120*t)})`}
  else{const t=Math.min(1,(p.nov||0)/.4);c=`rgb(${Math.round(70+185*t)},${Math.round(130-60*t)},${Math.round(200-120*t)})`}
  g.beginPath();g.arc(px(p.x),py(p.y),2.3,0,7);g.fillStyle=c;g.fill()});
 cv.onmousemove=e=>{const r=cv.getBoundingClientRect();const mx=e.clientX-r.left,my=e.clientY-r.top;
  const tip=$('ptip');let best=null,bd=81;
  PJ.points.forEach(p=>{const dx=px(p.x)-mx,dy=py(p.y)-my,d=dx*dx+dy*dy;
   if(d<bd){bd=d;best=p}});
  if(best){tip.style.display='block';
   tip.style.left=Math.min(e.clientX+14,innerWidth-380)+'px';
   tip.style.top=(e.clientY+12)+'px';
   tip.innerHTML=`<b>${(best.title||'').slice(0,70)}</b><br>`+
    `cls=${best.cls} · c${best.cid} · nov=${(best.nov??0).toFixed(3)}`+
    (best.novc!=null?` · novC=${best.novc.toFixed(3)}`:'')+
    (best.lex!=null?` · lex=${best.lex.toFixed(3)}`:'')}
  else tip.style.display='none'};
 cv.onmouseleave=()=>$('ptip').style.display='none';
 $('pj-info').textContent=`— прогон ${PJ.run_id.slice(0,16)} · ${PJ.points.length} точек · `+
  `${PJ.n_clusters} кластеров · Q=${PJ.modularity}`}
/* ---------- TRAINING ---------- */
function bars(svgId,rows,val,max){const svg=$(svgId);svg.innerHTML='';
 const W=svg.clientWidth||1100,H=200;
 rows.forEach((r,i)=>{const x=40+i*(W-90)/Math.max(rows.length-1,1);
  const h=(r[val]/max)*(H-70);
  svg.appendChild(el('rect',{x:x-14,y:H-40-h,width:28,height:h,rx:3,
   fill:r.adopted?'var(--ok)':(r.rejected?'#5b4242':'#31465c')}));
  const t=el('text',{x:x-14,y:H-26,fill:'#77828e'});
  t.textContent=r.label;svg.appendChild(t);
  const v=el('text',{x:x-14,y:H-46-h,fill:'#fff'});
  v.textContent=r[val].toFixed?r[val].toFixed(3):r[val];svg.appendChild(v);
  if(r.adopted){const m=el('text',{x:x-8,y:H-52-h,fill:'var(--ok)'});m.textContent='✓';
   svg.appendChild(m)}})}
function drawTrain(d){
 bars('temb',d.embedder.map(r=>({...r,label:'r'+(r.round||r.step||''),ft_acc:r.ft_acc,
  rejected:!r.adopted})),Math.max(...d.embedder.map(r=>r.ft_acc||0))*1.02||1);
 bars('tcls',d.classifier.map(r=>({...r,label:'v'+r.version,val_f1:r.val_f1,
  rejected:false})),Math.max(...d.classifier.map(r=>r.val_f1))*1.05||1)}
/* ---------- TELEMETRY ---------- */
function drawTel(d){
 const svg=$('kev');svg.innerHTML='';const W=svg.clientWidth||1100,H=180;
 const max=Math.max(...d.kev.map(x=>x[1]),5);
 d.kev.forEach((v,i)=>{const x=30+i*(W-60)/Math.max(d.kev.length-1,1);
  const h=v[1]/max*(H-50);
  svg.appendChild(el('rect',{x:x-3,y:H-30-h,width:6,height:h,fill:
   v[1]>=25?'var(--er)':'#31465c'}))});
 $('tf').innerHTML='<tr><th>семейство</th><th>IOC за сутки</th></tr>'+d.tf.map(r=>
  `<tr><td>${r[0]}</td><td>${r[1]}</td></tr>`).join('');
 $('det').innerHTML='<tr><th>время</th><th>алерт</th><th>статус</th></tr>'+d.det.map(r=>
  `<tr><td class="dim">${r.created_at.slice(5,16)}</td><td>${r.title.slice(0,80)}</td>`+
  `<td><span class="celldot st-${r.status==='confirmed'?'OK':r.status==='dismissed'?'ERROR':'STALE'}"></span>${r.status}</td></tr>`).join('')}
/* ---------- главный цикл ---------- */
async function tick(){
 try{
  const p=await(await fetch('/api/pipeline')).json();
  $('k1').textContent=p.totals.items;$('k2').textContent=p.totals.canon;
  $('k4').textContent=p.totals.alerts;$('k5').textContent=p.totals.encoder;
  $('k6').textContent=p.totals.cls_acc;
  drawDag(p);
  const t=await(await fetch('/api/trace')).json();
  $('k3').textContent=t.tot.clusters_all??'…';drawTrace(t);
  const pr=await(await fetch('/api/projector')).json();
  if(pr.points&&( !PJ||PJ.run_id!==pr.run_id||PJ.points.length!==pr.points.length))PJ=pr;
  if(document.querySelector('#s-proj.on'))drawProj();
  const tr=await(await fetch('/api/training')).json();drawTrain(tr);
  const tl=await(await fetch('/api/telemetry')).json();drawTel(tl);
  const lc=await(await fetch('/api/lifecycle')).json();drawLc(lc);
 }catch(e){console.warn('tick:',e)}}
function drawLc(d){
 const names={1:'1 ПРЕДСКАЗАНО',2:'2 ОБНАРУЖЕНО',3:'3 ПИШУТ КОД',4:'4 ПУБЛИЧНО',5:'5 ЭКСПЛУАТАЦИЯ'};
 $('lc-bars').innerHTML=[1,2,3,4,5].map(s=>
  `<div style="flex:1;text-align:center"><div style="font-size:20px;color:var(--ac)">${d.by_stage[s]||0}</div><div class="dim">${names[s]}</div></div>`).join('');
 $('lc').innerHTML='<tr><th>CVE</th><th>стадия</th><th>защитники</th><th>продукт/деталь</th></tr>'+
  d.rows.slice(0,40).map(r=>{
   const ds={unknown:'не знают',aware:'узнали',patched:'фикс выпущен',widespread:'почти у всех'}[r.defender_state]||r.defender_state;
   return `<tr><td>${r.cve}</td><td><b>${r.stage}</b></td><td>${ds}</td><td class="dim">${(r.product||'').slice(0,70)}</td></tr>`}).join('');
 $('lc-ev').innerHTML='<tr><th>время</th><th>CVE</th><th>событие</th><th>детали</th></tr>'+
  d.events.slice(0,25).map(e=>`<tr><td class="dim">${e.ts.slice(5,16)}</td><td>${e.cve}</td>`+
   `<td>${e.kind==='stage'?'стадия→'+e.value:e.kind+'→'+e.value}</td><td class="dim">${(e.detail||'').slice(0,90)}</td></tr>`).join('');}
tick();setInterval(tick,4000);
</script></body></html>"""


def _coerce(o):
    try:
        return dict(o)
    except Exception:
        return str(o)


def _age_seconds(ts):
    from datetime import datetime, timezone

    try:
        dt = datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds()
    except Exception:
        return 1e9


_PL_CACHE = {"t": 0.0, "data": None}


def _alertq(db):
    """Качество алертов: CORROBORATED/NOISE/PENDING — те же запросы, что
    scripts/alert_quality.py (инлайн-пересчёт для дашборда; полный прогон с
    отчётом docs/alert_quality.md делает maintain каждые 2ч)."""
    from datetime import datetime, timedelta

    latest = db.execute(
        "SELECT run_id FROM graph_runs WHERE json_extract(params,'$.period') IS NULL "
        "ORDER BY built_at DESC LIMIT 1").fetchone()["run_id"]
    corr = noise = pend = text_n = total = 0
    for a in db.execute("SELECT created_at, source_type, meta FROM alerts ORDER BY id"):
        total += 1
        if a["source_type"] in ("hot_incident", "known_pattern"):
            corr += 1                      # триггер — внешняя телеметрия
            continue
        text_n += 1
        try:
            d = datetime.strptime(a["created_at"][:19], "%Y-%m-%dT%H:%M:%S")
        except Exception:
            continue
        plus7 = (d + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%S")
        v = "NOISE"
        if datetime.utcnow() - d < timedelta(days=7):
            v = "PENDING"
        cid = json.loads(a["meta"] or "{}").get("cluster")
        if cid is not None:
            grew = db.execute(
                """SELECT COUNT(*) n FROM graph_clusters gc
                   JOIN items i ON i.id=gc.item_id
                   WHERE gc.run_id=? AND gc.cluster=?
                     AND i.published_at > ? AND i.published_at <= ?""",
                (latest, cid, a["created_at"], plus7)).fetchone()["n"]
            if grew >= 5:
                v = "CORROBORATED"
            elif db.execute(
                    """SELECT COUNT(*) n FROM cve_facts f
                       WHERE f.kev_date IS NOT NULL AND f.kev_date > ?
                         AND f.cve IN (SELECT cve FROM enrichment e
                                       JOIN graph_clusters gc ON gc.item_id=e.item_id
                                       WHERE gc.run_id=? AND gc.cluster=?)""",
                    (a["created_at"][:10], latest, cid)).fetchone()["n"]:
                v = "CORROBORATED"
        if v == "CORROBORATED":
            corr += 1
        elif v == "PENDING":
            pend += 1
        else:
            noise += 1
    mature = text_n - pend
    return {"total": total, "corr": corr, "noise": noise, "pending": pend,
            "text": text_n, "mature": mature,
            "noise_rate": (noise / mature) if mature else None,
            "recalc_at": datetime.utcnow().strftime("%H:%MZ")}


def api_pipeline():
    # дашборд тикает каждые 4с — пересчитывать счётчики по 220к items незачем
    import time as _time

    if _PL_CACHE["data"] and _time.time() - _PL_CACHE["t"] < 15:
        return _PL_CACHE["data"]
    db = sqlite3.connect(DB, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        sources = []
        for r in db.execute(
                """SELECT s.name, s.type, s.last_status, s.error_count,
                          (SELECT COUNT(*) FROM items i WHERE i.first_source_id=s.id
                            AND i.fetched_at >= strftime('%Y-%m-%dT%H:%M:%SZ','now','-3 day')) n
                   FROM sources s WHERE s.enabled=1"""):
            sources.append({
                "name": r["name"], "type": r["type"], "items3d": r["n"],
                "status": "error" if (r["last_status"] or "").startswith("error") else "ok"})
        stages = []
        for r in db.execute(
                """SELECT stage, started_at, finished_at, items_seen, items_new, items_dup,
                          errors FROM run_metrics
                   WHERE id IN (SELECT MAX(id) FROM run_metrics GROUP BY stage)"""):
            started, finished = r["started_at"], r["finished_at"]
            age = _age_seconds(started)
            active = finished is None or finished < started
            status = "ACT" if active and age < 600 else (
                "ERROR" if r["errors"] else ("OK" if age < 3 * 3600 else "STALE"))
            try:
                from datetime import datetime

                dur = (datetime.strptime(finished[:19], "%Y-%m-%dT%H:%M:%S")
                       - datetime.strptime(started[:19], "%Y-%m-%dT%H:%M:%S")).total_seconds()
            except Exception:
                dur = None
            stages.append({"stage": r["stage"], "started_at": started, "seen": r["items_seen"],
                           "new_": r["items_new"], "dur_s": dur, "age_s": age, "status": status})
        runs = [dict(r) for r in db.execute(
            "SELECT started_at, stage, items_seen, items_new, items_dup, errors, notes "
            "FROM run_metrics ORDER BY id DESC LIMIT 14")]
        reg = ROOT / "models" / "embeddings_registry.json"
        enc = "bge-small-ft"
        if reg.exists():
            a = [x for x in json.loads(reg.read_text()).get("runs", []) if x.get("adopted")]
            if a:
                enc = f"ft-v{len(a)} acc {a[-1].get('ft_acc', '?')}"
        cl = ROOT / "models" / "registry.json"
        clacc = "—"
        if cl.exists():
            ms = json.loads(cl.read_text()).get("models", [])
            if ms:
                best = max(ms, key=lambda m: m["val_f1"])
                clacc = f"v{best['version']} F1 {best['val_f1']}"
        totals = {
            "items": db.execute("SELECT COUNT(*) FROM items").fetchone()[0],
            "canon": db.execute(
                "SELECT COUNT(*) FROM items WHERE is_duplicate=0").fetchone()[0],
            "alerts": db.execute(
                "SELECT COUNT(*) FROM alerts WHERE status='new'").fetchone()[0],
            "encoder": enc, "cls_acc": clacc,
        }
        out = {"sources": sources, "stages": stages, "runs": runs, "totals": totals,
               "alertq": _alertq(db)}
        _PL_CACHE.update({"t": _time.time(), "data": out})
        return out
    finally:
        db.close()


_TR_CACHE = {"t": 0.0, "data": None}


def api_trace():
    # инференс классификатора на 40 items — не быстрее раза в 10с
    import time as _time

    if _TR_CACHE["data"] and _time.time() - _TR_CACHE["t"] < 10:
        return _TR_CACHE["data"]
    db = sqlite3.connect(DB, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        items = []
        rows = db.execute(
            """SELECT i.id, i.title, i.fetched_at ts, i.is_duplicate, i.passed_prefilter,
                      i.prefilter_reason, i.vector IS NOT NULL has_vec, i.novelty,
                      i.novelty_in_class, s.name src FROM items i
               JOIN sources s ON s.id=i.first_source_id
               WHERE i.fetched_at >= strftime('%Y-%m-%dT%H:%M:%SZ','now','-6 hour')
               ORDER BY i.id DESC LIMIT 40""").fetchall()
        ids = [r["id"] for r in rows]
        run = db.execute(
            "SELECT run_id FROM graph_runs WHERE json_extract(params,'$.period') IS NULL "
            "ORDER BY built_at DESC LIMIT 1").fetchone()["run_id"]
        for r in rows:
            cid = db.execute(
                "SELECT cluster FROM graph_clusters WHERE run_id=? AND item_id=?",
                (run, r["id"])).fetchone()
            enr = db.execute(
                "SELECT COUNT(*) n, SUM(kev) k, GROUP_CONCAT(cve) cves FROM enrichment "
                "WHERE item_id=? AND cve!=''", (r["id"],)).fetchone()
            items.append({
                "id": r["id"], "ts": r["ts"], "src": r["src"], "title": r["title"] or "",
                "is_dup": r["is_duplicate"], "passed": r["passed_prefilter"],
                "reason": r["prefilter_reason"] or "", "has_vec": r["has_vec"],
                "nov": r["novelty"], "novc": r["novelty_in_class"],
                "cid": cid["cluster"] if cid else None,
                "cves": enr["n"] or 0, "kev": bool(enr["k"]),
                "cls": None, "conf": 0.0})
        # класс реальным инференсом для items с вектором
        try:
            import numpy as np

            from zophiel.classify import load_classifier, predict_batch

            model, _ = load_classifier()
            vr = [r for r in rows if r["has_vec"]]
            X = np.zeros((len(vr), 384), dtype=np.float32)
            for k, r in enumerate(vr):
                v = np.frombuffer(db.execute(
                    "SELECT vector FROM items WHERE id=?", (r["id"],)).fetchone()[0],
                    dtype=np.float16).astype(np.float32)
                n = np.linalg.norm(v)
                X[k] = v / n if n else v
            if len(vr):
                labels, conf = predict_batch(model, X)
                for r, lab, cf in zip(vr, labels, conf):
                    for it in items:
                        if it["id"] == r["id"]:
                            it["cls"], it["conf"] = lab, float(cf)
        except Exception as e:
            print("trace cls:", e)
        tot = {
            "trace": len(items),
            "dup": sum(1 for i in items if i["is_dup"]),
            "pass": sum(1 for i in items if i["passed"]),
            "block": sum(1 for i in items if not i["passed"] and i["reason"]),
            "vec": sum(1 for i in items if i["has_vec"]),
            "nov": round(sum(i["nov"] or 0 for i in items) / max(len(items), 1), 3),
            "cls": sum(1 for i in items if i["cls"]),
            "clu": sum(1 for i in items if i["cid"] is not None),
            "cve": sum(1 for i in items if i["cves"]),
            "kev": sum(1 for i in items if i["kev"]),
            "clusters_all": db.execute(
                "SELECT COUNT(DISTINCT cluster) FROM graph_clusters WHERE run_id=?",
                (run,)).fetchone()[0],
        }
        out = {"items": items, "tot": tot}
        _TR_CACHE.update({"t": _time.time(), "data": out})
        return out
    finally:
        db.close()


_PJ_CACHE = {"run_id": None, "data": None}


def api_projector():
    db = sqlite3.connect(DB, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        import numpy as np

        run = db.execute(
            "SELECT run_id, n_clusters, modularity FROM graph_runs "
            "WHERE json_extract(params,'$.period') IS NULL "
            "ORDER BY built_at DESC LIMIT 1").fetchone()
        run_id = run["run_id"]
        if _PJ_CACHE["run_id"] == run_id and _PJ_CACHE["data"]:
            return _PJ_CACHE["data"]
        rows = db.execute(
            f"""SELECT gc.cluster cid, i.id, i.title, i.novelty, i.novelty_in_class,
                      i.novelty_lex, i.vector
                FROM graph_clusters gc JOIN items i ON i.id=gc.item_id
                WHERE gc.run_id='{run_id}' AND i.vector IS NOT NULL
                ORDER BY RANDOM() LIMIT 3000""").fetchall()
        X = np.zeros((len(rows), 384), dtype=np.float32)
        for i, r in enumerate(rows):
            v = np.frombuffer(r["vector"], dtype=np.float16).astype(np.float32)
            n = np.linalg.norm(v)
            X[i] = v / n if n else v
        # PCA через SVD
        Xc = X - X.mean(0)
        U, S, Vt = np.linalg.svd(Xc, full_matrices=False)
        pts2 = Xc @ Vt[:2].T
        # kNN-рёбра внутри выборки (реальные соседи)
        edges = []
        if len(X) > 10:
            sim = X @ X.T
            for i in range(len(X)):
                row = sim[i]
                row[i] = -2
                for j in np.argpartition(row, -2)[-2:]:
                    if row[j] >= 0.6:
                        edges.append([int(i), int(j)])
        try:
            from zophiel.classify import load_classifier, predict_batch

            labels, _ = predict_batch(load_classifier()[0], X)
        except Exception:
            labels = ["?"] * len(X)
        classes = sorted(set(labels))
        points = [{"x": float(pts2[i, 0]), "y": float(pts2[i, 1]),
                   "cid": rows[i]["cid"], "nov": rows[i]["novelty"],
                   "novc": rows[i]["novelty_in_class"], "lex": rows[i]["novelty_lex"], "cls": labels[i],
                   "title": (rows[i]["title"] or "")[:80]} for i in range(len(X))]
        data = {"run_id": run_id, "points": points, "edges": edges[:1800],
                "classes": classes, "n_clusters": run["n_clusters"],
                "modularity": run["modularity"]}
        _PJ_CACHE.update({"run_id": run_id, "data": data})
        return data
    finally:
        db.close()


def api_training():
    emb = ROOT / "models" / "embeddings_registry.json"
    cl = ROOT / "models" / "registry.json"
    embedder = json.loads(emb.read_text()).get("runs", []) if emb.exists() else []
    classifier = json.loads(cl.read_text()).get("models", []) if cl.exists() else []
    return {"embedder": embedder, "classifier": classifier}


def api_lifecycle():
    """Kill-chain борд: все CVE на стадиях 1-5 с обоими треками."""
    conn = sqlite3.connect(DB, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT cve, stage, defender_state, product, stage_ts "
            "FROM vuln_lifecycle ORDER BY stage DESC, updated_at DESC").fetchall()
        evs = conn.execute(
            "SELECT ts, cve, kind, value, detail FROM lifecycle_events "
            "ORDER BY id DESC LIMIT 40").fetchall()
        return {"rows": [dict(r) for r in rows],
                "events": [dict(r) for r in evs],
                "by_stage": {s: sum(1 for r in rows if r["stage"] == s)
                             for s in (1, 2, 3, 4, 5)}}
    finally:
        conn.close()


def api_telemetry():
    db = sqlite3.connect(DB, timeout=30)
    try:
        kev = [[r[0], r[1]] for r in db.execute(
            "SELECT ts, value FROM telemetry_series WHERE series='kev.added' "
            "ORDER BY ts DESC LIMIT 60")][::-1]
        tf = [[r[0], int(r[1])] for r in db.execute(
            "SELECT substr(series,4), value FROM telemetry_series WHERE series LIKE 'tf.%' "
            "AND ts=date('now') ORDER BY value DESC LIMIT 10")]
        det = [{"created_at": r[0], "title": r[1], "status": r[2]} for r in db.execute(
            "SELECT created_at, title, status FROM alerts "
            "WHERE source_type='known_pattern' ORDER BY id DESC LIMIT 6")]
        return {"kev": kev, "tf": tf, "det": det}
    finally:
        db.close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj):
        body = json.dumps(obj, ensure_ascii=False, default=_coerce).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        routes = {
            "/": lambda: ("html", PAGE.encode()),
            "/api/pipeline": lambda: ("json", api_pipeline()),
            "/api/trace": lambda: ("json", api_trace()),
            "/api/projector": lambda: ("json", api_projector()),
            "/api/training": lambda: ("json", api_training()),
            "/api/telemetry": lambda: ("json", api_telemetry()),
            "/api/lifecycle": lambda: ("json", api_lifecycle()),
        }
        path = self.path.split("?")[0]
        fn = routes.get(path)
        if not fn:
            self.send_response(404)
            self.end_headers()
            return
        try:
            kind, body = fn()
            if kind == "json":
                body = json.dumps(body, ensure_ascii=False, default=_coerce).encode()
        except Exception as e:
            body = json.dumps({"error": f"{type(e).__name__}: {e}"}).encode()
            kind = "json"
        self.send_response(200)
        self.send_header("Content-Type",
                         "text/html; charset=utf-8" if kind == "html"
                         else "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8787)
    args = ap.parse_args()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Zophiel ML-стенд: http://127.0.0.1:{args.port}")
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
