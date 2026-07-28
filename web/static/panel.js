let ACCOUNTS = [];
let CLASH = {groups:{}, currentGroup:'', currentNode:'', exit_ip:''};

function setText(id, value){
  const el = document.getElementById(id);
  if (el) el.textContent = value;
}
async function api(url, opts={}) {
  const res = await fetch(url, {
    headers: {'Content-Type':'application/json', ...(opts.headers||{})},
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || res.statusText || 'request failed');
  return data;
}
function toast(msg){
  const el=document.getElementById('toast');
  el.textContent=msg; el.style.display='block';
  setTimeout(()=>el.style.display='none', 2800);
}
function pill(el, text, cls){ el.className='pill '+cls; el.innerHTML=`<span class="dot"></span>${text}`; }
function short(s,n=22){ s=String(s||''); return s.length>n?s.slice(0,n)+'…':s; }
function esc(s){ return String(s??'').replace(/[&<>"']/g, c=>({ '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;' }[c])); }
function switchPanel(name){
  document.querySelectorAll('.panel').forEach(p => p.classList.toggle('active', p.id === `panel-${name}`));
  document.querySelectorAll('.nav-item').forEach(n => n.classList.toggle('active', n.dataset.panel === name));
  try { localStorage.setItem('grokAccPanel', name); } catch(e) {}
}

async function refreshStatus(){
  const s = await api('/api/status');
  const alive = !!(s.scheduler && s.scheduler.alive);
  pill(document.getElementById('alivePill'), alive?'调度运行中':'调度已停止', alive?'ok':'bad');
  document.getElementById('phase').textContent = (s.scheduler && s.scheduler.phase) || (alive?'running':'stopped');
  document.getElementById('phaseMsg').textContent = (s.scheduler && s.scheduler.message) || '';
  document.getElementById('accountCount').textContent = s.counts.accounts;
  document.getElementById('cpaCount').textContent = s.counts.cpa_auths;
  document.getElementById('logCount').textContent = s.counts.logs;
  document.getElementById('nextRun').textContent = (s.scheduler && s.scheduler.next_run_at) || (alive?'进行中/待定':'-');
  document.getElementById('intervalInfo').textContent = s.scheduler
    ? `interval=${s.scheduler.interval_sec||'-'}s jitter=±${s.scheduler.jitter_sec??'-'}s`
    : '';
  document.getElementById('pidInfo').textContent = alive ? `pid ${s.scheduler.pid}` : 'not running';
  document.getElementById('updatedAt').textContent = s.time || '';
  setText('navOverviewMeta', alive ? 'running' : 'idle');
  setText('navRegisterMeta', alive ? (s.scheduler?.phase || 'running') : 'stopped');
  setText('navAccountsMeta', `${s.counts.accounts}/${s.counts.cpa_auths}`);
  setText('navLogsMeta', String(s.counts.logs || 0));
  applyReauthStatus(s.reauth || {});
  // Do NOT overwrite scheduler inputs on every poll — that makes fields uneditable.
  // Prefs are loaded once via applySchedulerPrefs() / after save.
  const box = document.getElementById('summaryBox');
  const sch = s.scheduler || {};
  const pref = s.panel_state || {};
  box.innerHTML = `
    <div>phase</div><div>${esc(sch.phase||'-')}</div>
    <div>saved_prefs</div><div>interval=${esc(pref.interval_sec??'-')}s extra=${esc(pref.extra??'-')} threads=${esc(pref.threads??'-')}</div>
    <div>runtime_prefs</div><div>interval=${esc(sch.interval_sec??'-')}s extra=${esc(sch.extra??'-')} threads=${esc(sch.threads??'-')}</div>
    <div>last_rc</div><div>${esc(sch.last_rc??'-')}</div>
    <div>last_start</div><div>${esc(sch.last_started_at||'-')}</div>
    <div>last_end</div><div>${esc(sch.last_finished_at||'-')}</div>
    <div>last_log</div><div>${esc((sch.last_run_log||'').split('/').pop()||'-')}</div>
    <div>auto_rotate</div><div>${esc(pref.auto_rotate_node ? 'on' : 'off')}</div>
  `;
  if (s.panel_state) {
    if (!window.__prefsLoaded) {
      if (s.panel_state.clash_api) document.getElementById('clashApi').value = s.panel_state.clash_api;
      if (s.panel_state.clash_secret != null) document.getElementById('clashSecret').value = s.panel_state.clash_secret || '';
      document.getElementById('autoRotate').checked = !!s.panel_state.auto_rotate_node;
      applySchedulerPrefs(s.panel_state);
      applyReauthPrefs(s.panel_state);
      window.__prefsLoaded = true;
    }
  }
  if (s.clash) applyClash(s.clash);
}

function applyReauthStatus(r){
  const alive = !!r.alive;
  const stop = !!r.stop_requested;
  const text = alive ? (stop ? '补号停止中' : '补号运行中') : '补号已停止';
  pill(document.getElementById('reauthPill'), text, alive ? (stop ? 'warn' : 'ok') : 'bad');
  document.getElementById('reauthPidInfo').textContent = alive ? `pid ${r.pid}` : 'not running';
  setText('navReauthMeta', alive ? `${r.index??'-'}/${r.total??'-'}` : 'stopped');
  const summary = document.getElementById('reauthSummary');
  summary.innerHTML = `
    <div>phase</div><div>${esc(r.phase||'-')}</div>
    <div>progress</div><div>${esc(r.index??'-')} / ${esc(r.total??'-')} · ok=${esc(r.ok??0)} fail=${esc(r.fail??0)}</div>
    <div>current</div><div>${esc(r.current_email||'-')}</div>
    <div>message</div><div>${esc(r.message||'-')}</div>
    <div>updated</div><div>${esc(r.updated_at||'-')}</div>
    <div>worker</div><div>${esc((r.worker_log||'').split('/').pop()||'-')}</div>
  `;
}

function applyClash(c){
  CLASH = c || CLASH;
  const ok = !!(c && c.ok);
  pill(document.getElementById('clashPill'), ok?`Clash ${c.version||'OK'}`:'Clash 不可用', ok?'ok':'bad');
  document.getElementById('exitInfo').textContent = c.exit_ip || (ok?'未知':'不可用');
  document.getElementById('nodeInfo').textContent = c.current
    ? `${c.current.group||''} -> ${c.current.node||''}`
    : '-';
  document.getElementById('clashHint').textContent = ok
    ? `策略组 ${Object.keys(c.groups||{}).length} 个；当前 ${c.current?.group||'-'} → ${c.current?.node||'-'}`
    : (c && c.error) || '无法连接 Clash API';
  setText('navNetworkMeta', ok ? (c.current?.leaf || c.current?.node || 'OK') : 'down');
  const sel = document.getElementById('clashGroup');
  const groups = Object.keys(c.groups||{});
  const prev = sel.value || c.current?.group || '';
  sel.innerHTML = groups.map(g=>`<option value="${esc(g)}">${esc(g)} (${(c.groups[g].all||[]).length})</option>`).join('');
  if (prev && groups.includes(prev)) sel.value = prev;
  else if (c.current?.group && groups.includes(c.current.group)) sel.value = c.current.group;
  renderNodeOptions(c.current?.node);
}

function renderNodeOptions(preferred){
  const group = document.getElementById('clashGroup').value;
  const info = (CLASH.groups||{})[group] || {all:[], now:''};
  const sel = document.getElementById('clashNode');
  const nodes = info.all || [];
  sel.innerHTML = nodes.map(n=>`<option value="${esc(n)}">${esc(n)}</option>`).join('');
  const want = preferred || info.now || '';
  if (want && nodes.includes(want)) sel.value = want;
}

async function refreshClash(){
  const q = new URLSearchParams({
    api: document.getElementById('clashApi').value || '',
    secret: document.getElementById('clashSecret').value || '',
  });
  const c = await api('/api/clash/status?'+q.toString());
  applyClash(c);
}

async function switchSelectedNode(){
  const payload = {
    api: document.getElementById('clashApi').value,
    secret: document.getElementById('clashSecret').value,
    group: document.getElementById('clashGroup').value,
    node: document.getElementById('clashNode').value,
  };
  const r = await api('/api/clash/switch', {method:'POST', body:JSON.stringify(payload)});
  toast(`已切换: ${r.group} -> ${r.node}`);
  await refreshClash();
  await probeExit();
}

async function probeExit(){
  const q = new URLSearchParams({
    api: document.getElementById('clashApi').value || '',
    secret: document.getElementById('clashSecret').value || '',
  });
  const r = await api('/api/clash/exit-ip?'+q.toString());
  document.getElementById('exitInfo').textContent = r.ip || r.error || '未知';
  toast(r.ip ? `出口 IP: ${r.ip}` : (r.error || '探测失败'));
}

async function saveClashPrefs(){
  const payload = {
    clash_api: document.getElementById('clashApi').value,
    clash_secret: document.getElementById('clashSecret').value,
    auto_rotate_node: document.getElementById('autoRotate').checked,
    preferred_group: document.getElementById('clashGroup').value,
  };
  await api('/api/panel-state', {method:'POST', body:JSON.stringify(payload)});
  toast('Clash 偏好已保存');
}

function renderAccounts(){
  const q = (document.getElementById('accountFilter').value||'').trim().toLowerCase();
  const items = ACCOUNTS.filter(a => !q || String(a.email||'').toLowerCase().includes(q));
  document.getElementById('accountsMeta').textContent = `${items.length}/${ACCOUNTS.length}`;
  document.getElementById('accountsBody').innerHTML = items.map((a,i)=>`
    <tr>
      <td>${i+1}</td>
      <td class="mono">${esc(a.email)}</td>
      <td class="mono">${esc(a.password)}</td>
      <td class="mono" title="${esc(a.sso)}">${esc(short(a.sso,24))}</td>
      <td>${a.has_cpa?'✅':'—'}</td>
      <td><button class="ghost" onclick="navigator.clipboard.writeText('${esc(a.email)}----${esc(a.password)}----${esc(a.sso)}');toast('已复制账号行')">复制</button></td>
    </tr>
  `).join('') || `<tr><td colspan="6" class="muted">暂无账号</td></tr>`;
}

async function refreshAccounts(){
  const data = await api('/api/accounts');
  ACCOUNTS = data.items || [];
  renderAccounts();
}

async function refreshLogsList(){
  const data = await api('/api/logs');
  const sel = document.getElementById('logFile');
  const cur = sel.value;
  sel.innerHTML = (data.files||[]).map(f=>`<option value="${esc(f.name)}">${esc(f.name)}</option>`).join('');
  if (cur && [...sel.options].some(o=>o.value===cur)) sel.value=cur;
  else if (data.files?.[0]) sel.value = data.files[0].name;
  await loadLog();
}

async function loadLog(){
  const name = document.getElementById('logFile').value;
  if (!name){ document.getElementById('logBox').textContent='无日志'; return; }
  const data = await api('/api/logs/' + encodeURIComponent(name) + '?tail=300');
  const box = document.getElementById('logBox');
  box.textContent = data.content || '(empty)';
  box.scrollTop = box.scrollHeight;
}

async function refreshConfig(){
  const data = await api('/api/config');
  const c = data.config || {};
  for (const k of [
    'email_provider','defaultDomains','cloudflare_api_base','cloudflare_api_key','cloudflare_auth_mode','proxy','cpa_proxy',
    'reauth_target_source','cpamp_inspect_base','cpamp_inspect_path','cpamp_reauth_states',
    'grok2api_inspect_base','grok2api_inspect_provider','grok2api_inspect_status'
  ]) {
    if (document.getElementById(k)) document.getElementById(k).value = c[k] ?? '';
  }
  document.getElementById('cpa_export_enabled').value = String(c.cpa_export_enabled ?? true);
  document.getElementById('rawConfig').value = JSON.stringify(c, null, 2);
}

async function saveConfig(){
  const payload = {
    email_provider: document.getElementById('email_provider').value,
    defaultDomains: document.getElementById('defaultDomains').value,
    cloudflare_api_base: document.getElementById('cloudflare_api_base').value,
    cloudflare_api_key: document.getElementById('cloudflare_api_key').value,
    cloudflare_auth_mode: document.getElementById('cloudflare_auth_mode').value,
    proxy: document.getElementById('proxy').value,
    cpa_proxy: document.getElementById('cpa_proxy').value,
    cpa_export_enabled: document.getElementById('cpa_export_enabled').value === 'true',
  };
  await api('/api/config', {method:'POST', body:JSON.stringify(payload)});
  toast('配置已保存');
  await refreshConfig();
}

function reauthPayload(){
  return {
    reauth_target_source: document.getElementById('reauth_target_source').value,
    cpamp_inspect_base: document.getElementById('cpamp_inspect_base').value,
    cpamp_inspect_path: document.getElementById('cpamp_inspect_path').value,
    cpamp_reauth_states: document.getElementById('cpamp_reauth_states').value,
    grok2api_inspect_base: document.getElementById('grok2api_inspect_base').value,
    grok2api_inspect_provider: document.getElementById('grok2api_inspect_provider').value,
    grok2api_inspect_status: document.getElementById('grok2api_inspect_status').value,
    reauth_limit: Number(document.getElementById('reauth_limit').value||0),
    reauth_sleep: Number(document.getElementById('reauth_sleep').value||25),
    reauth_jitter: Number(document.getElementById('reauth_jitter').value||0),
    reauth_timeout: Number(document.getElementById('reauth_timeout').value||300),
    reauth_fallback_cache: document.getElementById('reauth_fallback_cache').checked,
    reauth_no_resume: document.getElementById('reauth_no_resume').checked,
    reauth_use_terminal: document.getElementById('reauth_use_terminal').checked,
  };
}
function applyReauthPrefs(st){
  if (!st) return;
  for (const k of ['reauth_limit','reauth_sleep','reauth_jitter','reauth_timeout']) {
    if (st[k] != null && document.getElementById(k)) document.getElementById(k).value = st[k];
  }
  for (const k of ['reauth_fallback_cache','reauth_no_resume','reauth_use_terminal']) {
    if (st[k] != null && document.getElementById(k)) document.getElementById(k).checked = !!st[k];
  }
}
async function refreshReauth(){
  const data = await api('/api/reauth');
  const c = data.config || {};
  const p = data.prefs || {};
  for (const k of ['reauth_target_source','cpamp_inspect_base','cpamp_inspect_path','cpamp_reauth_states','grok2api_inspect_base','grok2api_inspect_provider','grok2api_inspect_status']) {
    if (document.getElementById(k)) document.getElementById(k).value = c[k] ?? '';
  }
  applyReauthPrefs(p);
  applyReauthStatus(data.status || {});
}
async function saveReauthConfig(){
  await api('/api/reauth/config', {method:'POST', body:JSON.stringify(reauthPayload())});
  toast('补号设置已保存');
  await refreshReauth();
  await refreshConfig();
}
async function previewReauthTargets(){
  const box = document.getElementById('reauthPreview');
  box.textContent = '正在预览目标源…';
  try{
    const r = await api('/api/reauth/preview', {method:'POST', body:JSON.stringify(reauthPayload())});
    const sample = (r.sample||[]).slice(0,8).join(', ');
    box.textContent = r.source === 'local'
      ? r.message
      : `source=${r.source} count=${r.count} sample=${sample || '-'}`;
    toast(`预览完成：${r.count || 0} 个目标`);
  }catch(e){
    box.textContent = '预览失败：' + e.message;
    toast('预览失败: '+e.message);
  }
}
async function startReauth(){
  await saveReauthConfig();
  const r = await api('/api/reauth/start', {method:'POST', body:JSON.stringify(reauthPayload())});
  toast(r.message === 'already running' ? '补号已在运行' : '补号已启动');
  setTimeout(refreshAll, 900);
}
async function stopReauth(){
  await api('/api/reauth/stop', {method:'POST', body:'{}'});
  toast('已请求停止补号');
  setTimeout(refreshAll, 700);
}

function schedulerPayload(){
  return {
    interval_sec: Number(document.getElementById('intervalSec').value||1800),
    jitter_sec: Number(document.getElementById('jitterSec').value||300),
    extra: Number(document.getElementById('extra').value||1),
    threads: Number(document.getElementById('threads').value||1),
    mint_workers: Number(document.getElementById('threads').value||1),
    auto_rotate_node: document.getElementById('autoRotate').checked,
    clash_api: document.getElementById('clashApi').value,
    clash_secret: document.getElementById('clashSecret').value,
    preferred_group: document.getElementById('clashGroup').value,
  };
}
function applySchedulerPrefs(st){
  if (!st) return;
  if (st.interval_sec != null) document.getElementById('intervalSec').value = st.interval_sec;
  if (st.jitter_sec != null) document.getElementById('jitterSec').value = st.jitter_sec;
  if (st.extra != null) document.getElementById('extra').value = st.extra;
  if (st.threads != null) document.getElementById('threads').value = st.threads;
}
async function saveSchedulerPrefs(){
  const payload = schedulerPayload();
  await api('/api/scheduler/prefs', {method:'POST', body:JSON.stringify(payload)});
  toast(`调度参数已保存：间隔${payload.interval_sec}s / 每次${payload.extra} / 并发${payload.threads}`);
}
async function startScheduler(){
  const payload = schedulerPayload();
  await api('/api/scheduler/prefs', {method:'POST', body:JSON.stringify(payload)});
  const r = await api('/api/scheduler/start', {method:'POST', body:JSON.stringify(payload)});
  if (r.message === 'already running') toast('调度已在运行；若改了参数请点“按新参数重启”');
  else toast('调度已启动');
  setTimeout(refreshAll, 700);
}
async function stopScheduler(){
  await api('/api/scheduler/stop', {method:'POST', body:'{}'});
  toast('已停止调度');
  setTimeout(refreshAll, 700);
}
async function restartScheduler(){
  const payload = schedulerPayload();
  await api('/api/scheduler/prefs', {method:'POST', body:JSON.stringify(payload)});
  toast('参数已保存，正在重启调度…');
  await api('/api/scheduler/stop', {method:'POST', body:'{}'});
  // wait until dead
  for (let i=0;i<20;i++){
    await new Promise(r=>setTimeout(r,250));
    try{
      const s=await api('/api/status');
      if(!s.scheduler?.alive) break;
    }catch(e){}
  }
  const r = await api('/api/scheduler/start', {method:'POST', body:JSON.stringify(payload)});
  toast(`已重启：间隔${payload.interval_sec}s / 每次${payload.extra} / 并发${payload.threads}`);
  window.__prefsLoaded = true;
  setTimeout(refreshAll, 500);
}
async function runOnce(){
  const payload = schedulerPayload();
  await api('/api/scheduler/prefs', {method:'POST', body:JSON.stringify(payload)});
  await api('/api/run-once', {method:'POST', body:JSON.stringify(payload)});
  toast(`已触发单次注册 x${payload.extra}（并发${payload.threads}）`);
  setTimeout(refreshAll, 1000);
}
function switchMainTab(name){
  document.querySelectorAll('.tab').forEach(t=>t.classList.toggle('active', t.dataset.tab===name));
  document.getElementById('panelLog').style.display = name==='log'?'block':'none';
  document.getElementById('panelRawCfg').style.display = name==='rawcfg'?'block':'none';
}
async function refreshAll(){
  try{
    await Promise.all([refreshStatus(), refreshAccounts(), refreshLogsList(), refreshConfig(), refreshReauth()]);
  }catch(e){ toast('刷新失败: '+e.message); }
}
refreshAll();
try {
  const savedPanel = localStorage.getItem('grokAccPanel');
  if (savedPanel) switchPanel(savedPanel);
} catch(e) {}
setInterval(()=>{ if(!document.hidden) refreshStatus(); }, 4000);
setInterval(()=>{ if(!document.hidden) loadLog(); }, 8000);
