PAGE = b'''<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Exposure | Fleet operations</title>
<style>
:root{color-scheme:dark;background:#101522;color:#e6edf8;font:16px system-ui,sans-serif}
body{max-width:72rem;margin:0 auto;padding:clamp(1rem,4vw,3rem)}h1{margin:.25rem 0 1.5rem}
input,button,select{font:inherit;color:inherit;background:#202e46;border:1px solid #507099;border-radius:.45rem;padding:.55rem .8rem}
button{cursor:pointer}button:disabled{opacity:.55;cursor:default}label{display:inline-block;margin:.3rem .4rem .3rem 0}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(8rem,1fr));gap:.7rem;margin:1.5rem 0}
.kpis div{background:#192334;border-radius:.6rem;padding:1rem}.kpis b{display:block;font-size:1.65rem}
.table{overflow:auto;margin-top:1rem}table{width:100%;border-collapse:collapse;text-align:left}
th,td{padding:.65rem;border-bottom:1px solid #334059;white-space:nowrap}th{color:#aac0dd}
td span{border-radius:1rem;background:#214a51;padding:.25rem .65rem}.overdue{background:#664619}.exploited{background:#733044}
[role=alert]{color:#ffadba}[hidden]{display:none!important}
</style>
<main><header><small>FLEET OPERATIONS</small><h1>Exposure dashboard</h1></header>
<form><label>Ops token <input type="text" data-testid="dashboard-token" autocomplete="off"></label>
<button data-testid="dashboard-open">Open</button><button type="button" data-testid="dashboard-refresh" disabled>Refresh</button></form>
<p data-testid="dashboard-error" role="alert" hidden></p>
<section id="fleet" hidden>
<div class="kpis"><div>Day<b data-testid="summary-day"></b></div>
<div>Open<b data-testid="summary-open-exposures"></b></div><div>Overdue<b data-testid="summary-overdue"></b></div>
<div>Exploited<b data-testid="summary-exploited-open"></b></div><div>Risk<b data-testid="summary-risk"></b></div></div>
<label>Ecosystem <select data-testid="exposures-ecosystem"><option value="">All ecosystems</option>
<option value="plain">plain</option><option value="wren">wren</option><option value="heron">heron</option><option value="crane">crane</option></select></label>
<div class="table"><table><thead><tr><th>Deployment</th><th>Advisory</th><th>Package</th><th>Version</th><th>Due</th><th>State</th></tr></thead>
<tbody data-testid="exposures"></tbody></table></div></section></main>
<script>
const by = id => document.querySelector(`[data-testid="${id}"]`);
const fleet = document.querySelector('#fleet'), error = by('dashboard-error');
const select = by('exposures-ecosystem'), rows = by('exposures'), refresh = by('dashboard-refresh');
let token, generation = 0;
async function get(path, headers) {
  const response = await fetch(path, {headers, cache:'no-store'});
  const body = await response.json();
  if (!response.ok) throw new Error(body.error?.message || 'Unable to read fleet');
  return body;
}
async function load() {
  const request = ++generation;
  const headers = {Authorization: `Bearer ${token}`};
  const query = new URLSearchParams({limit:'50'});
  if (select.value) query.set('ecosystem', select.value);
  try {
    const [summary, result] = await Promise.all([get('/summary', headers), get('/exposures?' + query, headers)]);
    if (request !== generation) return;
    for (const key of ['day','open_exposures','overdue','exploited_open','risk'])
      by('summary-' + key.replaceAll('_','-')).textContent = summary[key];
    rows.replaceChildren();
    for (const item of result.exposures) {
      const row = rows.insertRow();
      const id = `exposure-${item.deployment_id}/${item.advisory_id}`;
      row.dataset.testid = id;
      row.insertCell().textContent = item.deployment_id;
      row.insertCell().textContent = item.advisory_id;
      for (const [key, value] of Object.entries({package:`${item.ecosystem} ${item.package}`, version:item.version, due:item.fix_by})) {
        const cell = row.insertCell();
        cell.dataset.testid = id + '-' + key;
        cell.textContent = value;
      }
      const badge = document.createElement('span');
      badge.className = badge.textContent = item.exploited ? 'exploited' : item.overdue ? 'overdue' : 'open';
      badge.dataset.testid = id + '-state';
      row.insertCell().append(badge);
    }
    error.hidden = true;
    fleet.hidden = false;
    refresh.disabled = false;
  } catch (failure) {
    if (request !== generation) return;
    fleet.hidden = true;
    rows.replaceChildren();
    error.textContent = failure.message;
    error.hidden = false;
  }
}
document.querySelector('form').addEventListener('submit', event => {
  event.preventDefault();
  fleet.hidden = true;
  token = by('dashboard-token').value;
  load();
});
refresh.addEventListener('click', load);
select.addEventListener('change', load);
</script></html>'''
