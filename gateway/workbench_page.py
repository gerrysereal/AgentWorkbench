"""Halaman HTML Workbench mandiri: workflow builder, benchmark lab, billing dashboard, tasks."""

from __future__ import annotations


def render_workbench_html() -> str:
    return """<!doctype html>
<html lang="id">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>AgentWorkbench — Workbench</title>
<style>
:root{--bg:#0b1020;--card:#141b32;--line:#26304d;--fg:#e6e9f2;--mut:#9aa4bf;--acc:#6ea8fe;--ok:#2ecc71;--err:#ff6b6b}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,Segoe UI,Roboto,sans-serif}
header{display:flex;gap:12px;align-items:center;padding:14px 20px;border-bottom:1px solid var(--line);flex-wrap:wrap}
h1{font-size:18px;margin:0}input,textarea,button{font:inherit;color:var(--fg);background:#0f1528;border:1px solid var(--line);border-radius:8px;padding:8px}
button{cursor:pointer}button.primary{background:var(--acc);color:#08101f;border:0;font-weight:600}button.ghost{background:transparent}
.wrap{padding:20px;display:grid;gap:16px;grid-template-columns:repeat(auto-fit,minmax(340px,1fr))}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px}
.card h2{font-size:14px;margin:0 0 10px;color:var(--mut);text-transform:uppercase;letter-spacing:.06em}
label{display:block;font-size:12px;color:var(--mut);margin:8px 0 4px}
input,textarea{width:100%}textarea{min-height:170px;font-family:ui-monospace,Consolas,monospace;font-size:12px}
.row{display:flex;gap:8px;flex-wrap:wrap}.row>*{flex:1}
.item{padding:8px;border:1px solid var(--line);border-radius:8px;margin-top:8px;font-size:13px}
.item b{color:var(--acc)}pre{white-space:pre-wrap;word-break:break-word;background:#0f1528;border:1px solid var(--line);border-radius:8px;padding:10px;max-height:360px;overflow:auto;font-size:12px}
.mut{color:var(--mut)}.ok{color:var(--ok)}.err{color:var(--err)}
</style>
</head>
<body>
<header>
  <h1>AgentWorkbench — Workbench</h1>
  <input id="token" placeholder="API key (x-api-key)" style="max-width:280px"/>
  <button class="ghost" onclick="saveToken()">Simpan token</button>
  <span id="status" class="mut">siap</span>
</header>
<div class="wrap">
  <section class="card">
    <h2>Visual Workflow Builder</h2>
    <label>Nama</label><input id="wf-name" value="Coding Pipeline"/>
    <label>Steps (JSON: id, prompt, depends_on, domain, max_tokens)</label>
    <textarea id="wf-steps">[
  {"id":"planner","prompt":"Rencanakan implementasi fitur login JWT: file, risiko, dan langkah uji."},
  {"id":"coder","depends_on":["planner"],"prompt":"Tulis implementasi berdasarkan rencana di atas."},
  {"id":"reviewer","depends_on":["coder"],"prompt":"Review kode di atas: bug, keamanan, dan perbaikan konkret."}
]</textarea>
    <div class="row" style="margin-top:10px">
      <button class="primary" onclick="saveWorkflow()">Simpan</button>
      <button onclick="refreshWorkflows()">Muat ulang</button>
    </div>
    <div id="wf-list"></div>
    <pre id="wf-json" style="display:none"></pre>
  </section>

  <section class="card">
    <h2>Benchmark Lab</h2>
    <label>Nama</label><input id="bm-name" value="Smoke Benchmark"/>
    <label>Cases (JSON: prompt, expect[], name, model)</label>
    <textarea id="bm-cases">[
  {"name":"sapa","prompt":"Jawab singkat: 2+2?","expect":["4"]},
  {"name":"kode","prompt":"Tulis fungsi Python add(a,b) satu baris.","expect":["def add"]}
]</textarea>
    <div class="row" style="margin-top:10px">
      <button class="primary" onclick="saveBenchmark()">Simpan</button>
      <button onclick="refreshBenchmarks()">Muat ulang</button>
    </div>
    <div id="bm-list"></div>
    <pre id="bm-json" style="display:none"></pre>
  </section>

  <section class="card">
    <h2>Cost Dashboard</h2>
    <div class="row">
      <button class="primary" onclick="refreshBilling()">Muat dashboard</button>
      <button onclick="refreshAnalytics()">Analytics</button>
    </div>
    <pre id="bill-json">Tekan "Muat dashboard".</pre>
  </section>

  <section class="card">
    <h2>Background Tasks</h2>
    <div class="row"><button class="primary" onclick="refreshTasks()">Muat tasks</button></div>
    <div id="task-list" class="mut">Belum dimuat.</div>
    <pre id="task-json" style="display:none"></pre>
  </section>
</div>
<script>
const $ = (id) => document.getElementById(id);
function saveToken(){ localStorage.setItem('aw_token', $('token').value.trim()); setStatus('token disimpan'); }
$('token').value = localStorage.getItem('aw_token') || '';
function setStatus(msg, cls){ $('status').textContent = msg; $('status').className = cls || 'mut'; }
function headers(){ const k = $('token').value.trim(); return {'Content-Type':'application/json', ...(k?{'x-api-key':k}:{})}; }
function esc(s){ return String(s).replace(/[&<>"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
async function api(path, opts={}){
  const res = await fetch(path, {...opts, headers:{...headers(), ...(opts.headers||{})}});
  const text = await res.text();
  let data; try { data = JSON.parse(text); } catch { data = {raw:text}; }
  if(!res.ok){ throw new Error(data.detail || (data.error && data.error.message) || res.status + ' ' + text.slice(0,200)); }
  return data;
}
async function refreshWorkflows(){
  try{
    const list = (await api('/v1/workflows')).workflows || [];
    $('wf-list').innerHTML = list.map(w=>`<div class="item"><b>${esc(w.name)}</b> <span class="mut">(${w.steps.length} step)</span><br/>
      <button class="ghost" onclick="runWorkflow('${w.id}')">Run</button>
      <button class="ghost" onclick="delWorkflow('${w.id}')">Hapus</button></div>`).join('') || '<div class="mut">Belum ada workflow.</div>';
  }catch(e){ setStatus(e.message,'err'); }
}
async function saveWorkflow(){
  try{
    const steps = JSON.parse($('wf-steps').value);
    const data = await api('/v1/workflows',{method:'POST',body:JSON.stringify({name:$('wf-name').value,steps})});
    setStatus('workflow disimpan: '+data.id,'ok'); refreshWorkflows();
  }catch(e){ setStatus('gagal simpan: '+e.message,'err'); }
}
async function runWorkflow(id){
  $('wf-json').style.display='block'; $('wf-json').textContent='menjalankan…';
  try{
    const data = await api(`/v1/workflows/${id}/run`,{method:'POST',body:JSON.stringify({model:'fast'})});
    $('wf-json').textContent = JSON.stringify(data,null,2); setStatus('workflow selesai','ok');
  }catch(e){ $('wf-json').textContent = e.message; setStatus('workflow gagal','err'); }
}
async function delWorkflow(id){ try{ await api(`/v1/workflows/${id}`,{method:'DELETE'}); refreshWorkflows(); }catch(e){ setStatus(e.message,'err'); } }

async function refreshBenchmarks(){
  try{
    const list = (await api('/v1/benchmarks')).benchmarks || [];
    $('bm-list').innerHTML = list.map(b=>`<div class="item"><b>${esc(b.name)}</b> <span class="mut">(${b.cases} case)</span><br/>
      <button class="ghost" onclick="runBenchmark('${b.id}')">Run</button>
      <button class="ghost" onclick="delBenchmark('${b.id}')">Hapus</button></div>`).join('') || '<div class="mut">Belum ada benchmark.</div>';
  }catch(e){ setStatus(e.message,'err'); }
}
async function saveBenchmark(){
  try{
    const cases = JSON.parse($('bm-cases').value);
    const data = await api('/v1/benchmarks',{method:'POST',body:JSON.stringify({name:$('bm-name').value,cases})});
    setStatus('benchmark disimpan: '+data.id,'ok'); refreshBenchmarks();
  }catch(e){ setStatus('gagal simpan: '+e.message,'err'); }
}
async function runBenchmark(id){
  $('bm-json').style.display='block'; $('bm-json').textContent='menjalankan…';
  try{
    const data = await api(`/v1/benchmarks/${id}/run`,{method:'POST',body:JSON.stringify({})});
    $('bm-json').textContent = JSON.stringify(data,null,2); setStatus('benchmark selesai','ok');
  }catch(e){ $('bm-json').textContent = e.message; setStatus('benchmark gagal','err'); }
}
async function delBenchmark(id){ try{ await api(`/v1/benchmarks/${id}`,{method:'DELETE'}); refreshBenchmarks(); }catch(e){ setStatus(e.message,'err'); } }

async function refreshBilling(){
  $('bill-json').textContent='memuat…';
  try{
    const [account, dash] = await Promise.all([api('/v1/billing/account'), api('/v1/billing/dashboard?days=30')]);
    $('bill-json').textContent = JSON.stringify({account, dashboard:dash},null,2); setStatus('billing dimuat','ok');
  }catch(e){ $('bill-json').textContent = e.message; setStatus(e.message,'err'); }
}
async function refreshAnalytics(){
  $('bill-json').textContent='memuat analytics…';
  try{ $('bill-json').textContent = JSON.stringify(await api('/v1/billing/analytics?days=30'),null,2); setStatus('analytics dimuat','ok'); }
  catch(e){ $('bill-json').textContent = e.message; setStatus(e.message,'err'); }
}
async function refreshTasks(){
  try{
    const list = (await api('/v1/tasks')).tasks || [];
    $('task-list').innerHTML = list.map(t=>`<div class="item"><b>${esc(t.kind)}</b> — ${esc(t.state)}<br/>
      <span class="mut">${esc(t.task_id)}</span></div>`).join('') || '<div class="mut">Belum ada task.</div>';
    setStatus('tasks dimuat','ok');
  }catch(e){ $('task-list').innerHTML = `<span class="err">${esc(e.message)}</span>`; setStatus(e.message,'err'); }
}
</script>
</body>
</html>"""