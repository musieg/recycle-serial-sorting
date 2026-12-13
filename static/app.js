/* 回收设备串码查询与分拣工具 — 前端 SPA */
(function () {
'use strict';
var $ = function (s, r) { return (r || document).querySelector(s);};
var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s));};
var esc = function (s) {
return String(s == null? '': s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
};
/* 状态图标（SVG，替代 emoji；与导航首页同一套线条风格） */
var SVG_OK = '<svg viewBox="0 0 24 24" fill="none" stroke="#16a34a" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="8.5"/><path d="M8 12.5l2.7 2.7L16.5 9"/></svg>';
var SVG_WARN = '<svg viewBox="0 0 24 24" fill="none" stroke="#d97706" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 4.5 21 19.5H3z"/><path d="M12 10v4.5"/><circle cx="12" cy="17.2" r="1" fill="#d97706" stroke="none"/></svg>';
var SVG_ERR = '<svg viewBox="0 0 24 24" fill="none" stroke="#dc2626" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="8.5"/><path d="M9 9l6 6M15 9l-6 6"/></svg>';

var me = null; // {phone,name,role}
var currentPage = 'scan';
var recPage = 1;
var recPer = 50;
var recSerial = '';
var recResult = '';
var recDate = '';
var recUserId = '';
var recSelected = {};
var recFilterSig = '';
var statUserId = null;
var allStatsCache = [];
var dimScope = null;

/* 侧边栏「工具」区的四个子工具是外部独立页面，不随本仓库提供。
   如需启用，把 src 改成你自己部署的地址（相对路径或完整 URL），
   例如 src: 'https://example.com/tools/check/index.html'。
   src 为空时点击只会提示未配置，不会打开任何页面。 */
var TOOLS = {
check: { title: '废旧设备入库扫码核对', src: ''},
split: { title: '分拣工作量统计&按箱号拆分', src: ''},
extract: { title: '设备条码批量提取', src: ''},
excel: { title: 'Excel 列提取 & 分片导出', src: ''}
};

var FIELD_ALIAS = {
serial: ['串码', '串 码', '序列号', 'SN', 'sn', 'Sn', 'sN', 'SN码', 'sn码', '串号'],
device_type: ['设备类型', '类型', '设备类别', '类别'],
device_model: ['设备型号', '型号'],
supplier: ['供应商', '供货商', '厂商'],
status: ['状态', '设备状态'],
remark: ['备注', '说明']
};
var FIELD_LABEL = { serial: '串码', device_type: '设备类型', device_model: '设备型号', supplier: '供应商', status: '状态', remark: '备注'};

/* MAC 地址归一化（与服务端 normalize_mac 同一条规则）：去掉 : - . 和空格后
恰好 12 位十六进制字符时，返回 AA:BB:CC:DD:EE:FF（大写、冒号分隔）；否则原样返回（已去空格+大写）。*/
function normalizeMac(v) {
var s = String(v == null? '': v).trim().toUpperCase();
var h = s.split(':').join('').split('-').join('').split('.').join('').split(' ').join('');
if (/^[0-9A-F]{12}$/.test(h)) {
return h.slice(0, 2) + ':' + h.slice(2, 4) + ':' + h.slice(4, 6) + ':' + h.slice(6, 8) + ':' + h.slice(8, 10) + ':' + h.slice(10, 12);
}
return s;
}
function fmtNum(n) {
var s = String(n), out = '';
while (s.length > 3) { out = ',' + s.slice(-3) + out; s = s.slice(0, -3); }
return s + out;
}
function api(path, opts) {
opts = opts || {};
opts.credentials = 'include';
opts.headers = opts.headers || {};
if (opts.body && typeof opts.body === 'object') {
opts.body = JSON.stringify(opts.body);
opts.headers['Content-Type'] = 'application/json';
}
return fetch('./api/' + path, opts).then(function (r) { return r.json().catch(function () { return { ok: false, error: '网络错误'};});});
}

function setMsg(el, text, kind) {
if (!el) return;
el.textContent = text || '';
el.className = 'scan-msg' + (kind? ' ' + kind: '');
}

/* ---------- 提示音 ---------- */
var beepAudioContext = null;
function getBeepAudioContext() {
var AudioCtx = window.AudioContext || window.webkitAudioContext;
if (!AudioCtx) return null;
if (!beepAudioContext || beepAudioContext.state === 'closed') {
beepAudioContext = new AudioCtx();
}
if (beepAudioContext.state === 'suspended') {
beepAudioContext.resume().catch(function () {});
}
return beepAudioContext;
}
function playToneSequence(tones) {
try {
var ctx = getBeepAudioContext();
if (!ctx) return;
var now = ctx.currentTime + 0.01;
tones.forEach(function (item) {
var start = now + (item.delay || 0);
var duration = item.duration || 0.16;
var frequency = item.frequency || 1000;
var volume = item.volume || 0.28;
var type = item.type || 'square';
var oscillator = ctx.createOscillator();
var gainNode = ctx.createGain();
oscillator.type = type;
oscillator.frequency.setValueAtTime(frequency, start);
gainNode.gain.setValueAtTime(0.0001, start);
gainNode.gain.exponentialRampToValueAtTime(volume, start + 0.008);
gainNode.gain.exponentialRampToValueAtTime(volume * 0.9, start + duration * 0.45);
gainNode.gain.exponentialRampToValueAtTime(0.0001, start + duration);
oscillator.connect(gainNode);
gainNode.connect(ctx.destination);
oscillator.start(start);
oscillator.stop(start + duration);
});
} catch (e) { /* 静默失败 */ }
}
function playSuccessBeep() {
playToneSequence([
{ frequency: 880, duration: 0.12, delay: 0, volume: 0.9, type: 'sine' },
{ frequency: 1318, duration: 0.12, delay: 0.09, volume: 0.9, type: 'sine' }
]);
}
function playNotFoundBeep() {
playToneSequence([{ frequency: 392, duration: 0.22, delay: 0, volume: 0.9, type: 'sine' }]);
}
function playDupBeep() {
playToneSequence([
{ frequency: 659, duration: 0.10, delay: 0, volume: 0.9, type: 'sine' },
{ frequency: 659, duration: 0.10, delay: 0.15, volume: 0.9, type: 'sine' }
]);
}

/* ---------- 背景跟随鼠标 ---------- */
document.addEventListener('pointermove', function (e) {
var r = document.documentElement;
r.style.setProperty('--mx', e.clientX + 'px');
r.style.setProperty('--my', e.clientY + 'px');
}, { passive: true});

/* ---------- 登录 ---------- */
function refreshCaptcha() {
var img = $('#captchaImg');
if (img) img.src = './captcha.png?r=' + Date.now();
}
function showLogin() {
$('#loginView').hidden = false;
$('#appView').hidden = true;
refreshCaptcha();
var p = $('#loginPhone');
var savedPhone = null;
try { savedPhone = localStorage.getItem('recycle_last_phone'); } catch (e) { savedPhone = null; }
if (p) {
if (savedPhone) {
p.value = savedPhone;
var pw = $('#loginPw');
if (pw) pw.focus(); else p.focus();
} else {
p.focus();
}
}
}
function showApp() {
$('#loginView').hidden = true;
$('#appView').hidden = false;
$('#topUser').textContent = me.name + '（' + me.phone + '）';
$('#roleBadge').textContent = me.role === 'admin'? '管理员': '普通用户';
var isAdmin = me.role === 'admin';
$('#adminNavLabel').hidden =!isAdmin;
$('#adminNavItem').hidden =!isAdmin;
$('#allStatsCard').hidden =!isAdmin;
showPage('scan');
}
function initLogin() {
var img = $('#captchaImg');
if (img) img.addEventListener('click', refreshCaptcha);
$('#loginForm').addEventListener('submit', function (e) {
e.preventDefault();
var err = $('#loginErr');
err.hidden = true;
var btn = $('#loginBtn');
btn.disabled = true; btn.textContent = '登录中…';
api('login', {
method: 'POST',
body: {
phone: $('#loginPhone').value.trim(),
password: $('#loginPw').value,
captcha: $('#loginCaptcha').value.trim(),
remember: $('#loginRemember').checked
}
}).then(function (res) {
btn.disabled = false; btn.textContent = '登 录';
if (res && res.ok) {
me = res.user;
try { localStorage.setItem('recycle_last_phone', $('#loginPhone').value.trim()); } catch (e) {}
$('#loginPw').value = '';
$('#loginCaptcha').value = '';
showApp();
} else {
err.textContent = (res && res.error) || '登录失败，请重试';
err.hidden = false;
$('#loginCaptcha').value = '';
refreshCaptcha();
}
}).catch(function () {
btn.disabled = false; btn.textContent = '登 录';
err.textContent = '网络请求失败，请检查网络后重试';
err.hidden = false;
refreshCaptcha();
});
});
$('#logoutBtn').addEventListener('click', function () {
api('logout', { method: 'POST'}).then(function () { me = null; showLogin();});
});
}

/* ---------- 导航 ---------- */
var PAGE_TITLES = { scan: '扫码装箱', import: '导入管理', stats: '扫码统计', records: '扫码记录', admin: '用户管理'};
function showPage(name) {
currentPage = name;
$$('.page').forEach(function (p) { p.hidden = true;});
var page = $('#page-' + name);
if (page) page.hidden = false;
$$('#sideNav a').forEach(function (a) {
a.classList.toggle('active', a.getAttribute('data-page') === name);
});
$('#topTitle').textContent = PAGE_TITLES[name] || '';
if (name === 'scan') { loadOverview(); loadBoxState();}
if (name === 'import') { loadBatches(); refreshClearSummary();}
if (name === 'stats') { loadStats(); if (me && me.role === 'admin') loadAllStats();}
if (name === 'records') { loadRecords();}
if (name === 'admin') { loadUsers();}
if (name === 'scan') { var si = $('#scanInput'); if (si) si.focus();}
}
function initNav() {
$$('#sideNav a').forEach(function (a) {
a.addEventListener('click', function (e) {
e.preventDefault();
var toolKey = a.getAttribute('data-tool');
if (toolKey && TOOLS[toolKey]) {
if (TOOLS[toolKey].src) {
window.open(TOOLS[toolKey].src, '_blank', 'noopener');
} else {
alert('该子工具未配置：请在 static/app.js 的 TOOLS 中填入你自己部署的地址。');
}
return;
}
showPage(a.getAttribute('data-page'));
});
});
}

/* ---------- 侧边栏一键隐藏/显示 ---------- */
function applyNavCollapsed(collapsed) {
var layout = $('#appView');
if (layout) layout.classList.toggle('nav-collapsed', !!collapsed);
try { localStorage.setItem('recycle-nav-collapsed', collapsed ? '1' : '0'); } catch (e) {}
}
function initNavToggle() {
var btn = $('#navToggle');
if (!btn) return;
btn.addEventListener('click', function () {
var layout = $('#appView');
var collapsed = layout ? !layout.classList.contains('nav-collapsed') : false;
applyNavCollapsed(collapsed);
});
var saved = null;
try { saved = localStorage.getItem('recycle-nav-collapsed'); } catch (e) {}
if (saved === '1') applyNavCollapsed(true);
}

/* ---------- 密码强度（大写+小写+数字，至少 6 位） ---------- */
function validPwClient(pw) {
if (!pw || pw.length < 6) return false;
return /[A-Z]/.test(pw) && /[a-z]/.test(pw) && /[0-9]/.test(pw);
}
var PW_HINT = '密码须同时包含大写字母、小写字母和数字，至少 6 位。';

/* ---------- 扫码 ---------- */
var lastScannedGroup = '';
var currentResultSerial = '';
var lastScanRes = null;
var totalDevices = null;
var currentBoxes = {};
var allBoxesVisible = false;
function loadOverview() {
api('overview').then(function (res) {
if (!res ||!res.ok) return;
$('#ovLoaded').textContent = res.totalDevices || 0;
totalDevices = res.totalDevices || 0;
var last = res.lastScan;
$('#ovLastSerial').textContent = last && last.serial? last.serial: '-';
$('#ovLastResult').textContent = last? (last.result === 'found'? '查询成功': '未找到'): '-';
$('#ovQueryCount').textContent = (res.myScanCount || 0) + ' / 2500';
renderBoxList(res.boxes || {});
renderInventory(res.inventory || []);
if (!lastScannedGroup) {
var keys = Object.keys(res.boxes || {});
if (keys.length) {
lastScannedGroup = keys[0];
setPackingPanel(lastScannedGroup, res.boxes[lastScannedGroup]);
}
}
});
}
function renderInventory(inv) {
var el = $('#invList');
if (!el) return;
if (!inv.length) { el.innerHTML = '<span class="muted">暂无设备</span>'; return;}
el.innerHTML = inv.map(function (it) {
return '<span class="inv-chip">' + esc(it.device_type || '未分类') + '：' + it.count + ' 台</span>';
}).join('');
}
function renderBoxList(boxes) {
currentBoxes = boxes || {};
var el = $('#boxStateList');
var keys = Object.keys(boxes || {});
if (!keys.length) { el.innerHTML = '<span class="muted">暂无分组箱号，扫码后自动建立。</span>';}
else {
el.innerHTML = keys.map(function (g) {
return '<span class="box-chip" data-group="' + esc(g) + '" data-box="' + esc(boxes[g]) + '" title="点击查看该箱内物品"><span class="box-chip-group">' + esc(g) + '</span><span class="box-chip-box"><span class="box-chip-label">当前箱</span> ' + esc(boxes[g]) + '</span></span>';
}).join('');
$$('.box-chip', el).forEach(function (chip) {
chip.addEventListener('click', function () {
loadBoxItems(chip.getAttribute('data-group'), chip.getAttribute('data-box'));
});
});
}
}
function setPackingPanel(group, boxNo, count) {
var g = group || '';
if (!g) {
$('#packCurrentGroup').textContent = '-';
$('#packCurrentBoxNo').textContent = '-';
$('#packCurrentBoxLabel').textContent = '-';
$('#packCurrentBoxCount').textContent = '0';
syncBoxInput('');
return;
}
var box = boxNo || currentBoxes[g] || '1';
// Keep the cached box in sync with the panel so the input shows the box
// actually in use. Otherwise a manual override leaves the old box in the
// input and the next same-group scan would switch the box back.
currentBoxes[g] = box;
$('#packCurrentGroup').textContent = g;
$('#packCurrentBoxNo').textContent = box;
$('#packCurrentBoxLabel').textContent = g + '-箱号' + box;
if (typeof count === 'number') {
$('#packCurrentBoxCount').textContent = String(count);
} else {
api('box-items?group=' + encodeURIComponent(g) + '&box=' + encodeURIComponent(box)).then(function (res) {
if (res && res.ok) $('#packCurrentBoxCount').textContent = String(res.count);
});
}
syncBoxInput(g);
}
function syncBoxInput(group) {
var input = $('#customBoxNoInput');
var sel = $('#boxHistorySelect');
if (!group) {
input.value = '';
if (sel) { sel.innerHTML = '<option value="">暂无历史箱号</option>'; sel.value = '';}
return;
}
input.value = currentBoxes[group] || '';
loadBoxHistory(group);
}
function loadBoxHistory(group) {
var sel = $('#boxHistorySelect');
if (!sel) return;
api('box-history?group=' + encodeURIComponent(group)).then(function (res) {
if (!res ||!res.ok ||!res.boxes.length) {
sel.innerHTML = '<option value="">暂无历史箱号</option>';
sel.value = '';
return;
}
sel.innerHTML = '<option value="">选择历史箱号</option>' + res.boxes.map(function (b) {
return '<option value="' + esc(b) + '">' + esc(b) + '</option>';
}).join('');
sel.value = '';
});
}
function loadBoxItems(group, box) {
api('box-items?group=' + encodeURIComponent(group) + '&box=' + encodeURIComponent(box)).then(function (res) {
var panel = $('#boxContents');
if (!res ||!res.ok) { panel.hidden = true; return;}
panel.hidden = false;
$$('.box-chip').forEach(function (c) {
c.classList.toggle('active', c.getAttribute('data-group') === group && c.getAttribute('data-box') === box);
});
var html = '<div class="card-title">箱内物品：' + esc(group) + ' · ' + esc(box) + '（共 ' + res.count + ' 件） ' +
'<button type="button" class="btn btn-ghost" id="boxExportBtn" style="height:34px;padding:0 12px;font-size:13px;margin-left:8px">导出装箱清单 CSV</button></div>';
if (!res.items.length) {
html += '<span class="muted">该箱暂无物品</span>';
} else {
html += '<div class="tbl-wrap"><table class="tbl"><thead><tr><th>箱内序号</th><th>串码</th><th>型号</th><th>供应商</th><th>状态</th><th>装箱人</th><th>装箱时间</th></tr></thead><tbody>' +
res.items.map(function (it) {
return '<tr><td>' + it.box_seq + '</td><td>' + esc(it.serial) + '</td><td>' + esc(it.device_model || '-') + '</td><td>' + esc(it.supplier || '-') + '</td><td>' + esc(it.status || '-') + '</td><td>' + esc(it.packed_by || '-') + '</td><td>' + esc((it.packed_at || '').slice(0, 19).replace('T', ' ')) + '</td></tr>';
}).join('') + '</tbody></table></div>';
}
panel.innerHTML = html;
var eb = $('#boxExportBtn');
if (eb) eb.addEventListener('click', function () { exportBoxCsv(res);});
});
}
function exportBoxCsv(res) {
var lines = [['箱内序号', '串码', '型号', '供应商', '状态', '装箱人', '装箱时间']];
res.items.forEach(function (it) {
lines.push([it.box_seq, it.serial, it.device_model || '', it.supplier || '', it.status || '', it.packed_by || '', (it.packed_at || '').slice(0, 19).replace('T', ' ')]);
});
var csv = '\ufeff' + lines.map(function (row) {
return row.map(function (v) {
var s = String(v == null? '': v);
return /[",\n]/.test(s)? '"' + s.replace(/"/g, '""') + '"': s;
}).join(',');
}).join('\n');
var blob = new Blob([csv], { type: 'text/csv;charset=utf-8'});
var a = document.createElement('a');
a.href = URL.createObjectURL(blob);
a.download = 'box-' + res.group + '-' + res.box + '.csv';
document.body.appendChild(a);
a.click();
setTimeout(function () { URL.revokeObjectURL(a.href); a.remove();}, 500);
}
function loadBoxState() {
api('box-state').then(function (res) {
if (res && res.ok) renderBoxList(res.boxes || {});
});
}
function renderScanResult(res, serial) {
var card = $('#scanResult');
card.hidden = false;
currentResultSerial = (res.ok && res.device) ? res.device.serial : serial;
if (res.ok) {
var d = res.device;
var cls = res.alreadyPacked? 'dup': 'found';
var title = res.alreadyPacked? SVG_WARN + ' 重复扫码：该设备已装箱': SVG_OK + ' 查询成功，已登记装箱';
var packTimeText = res.packTime ? String(res.packTime).slice(0, 19).replace('T', ' ') : '';
var boxInfo = res.alreadyPacked
? '该设备已装入 <span class="result-box-label">【' + esc(res.boxLabel) + '】</span>；箱内序号：' + res.boxSeq + (packTimeText ? '；首次装箱时间：' + packTimeText : '')
: '请放入 <span class="result-box-label">【' + esc(res.boxLabel) + '】</span>；本箱内序号：' + res.boxSeq;
card.className = 'card result-card ' + cls;
card.innerHTML = '<div class="result-title">' + title + '</div>' +
'<div class="result-grid">' +
'<div><b>原始扫码</b>' + esc(res.rawScan || serial) + '</div>' +
'<div><b>匹配方式</b>' + esc(res.matchTypeLabel || '-') + '</div>' +
'<div><b>串码</b>' + esc(d.serial) + '</div>' +
'<div class="result-field-wide"><b>备注</b><span style="font-weight:700">' + esc(d.remark || '-') + '</span></div>' +
'<div><b>供应商</b>' + esc(d.supplier || '-') + '</div>' +
'<div><b>设备类型</b>' + esc(d.device_type || '-') + '</div>' +
'<div><b>设备型号</b>' + esc(d.device_model || '-') + '</div>' +
'<div class="result-field-wide"><b>分类组</b>' + esc(res.group || '-') + '</div></div>' +
'<div class="result-box">' + boxInfo + '</div>';
} else {
card.className = 'card result-card notfound';
card.innerHTML = '<div class="result-title">' + SVG_ERR + ' 未找到该串码</div>' +
'<div class="result-grid">' +
'<div><b>原始扫码</b>' + esc(res.rawScan || serial) + '</div>' +
'<div><b>匹配方式</b>' + esc(res.matchTypeLabel || '-') + '</div>' +
'<div><b>串码</b>' + esc(serial) + '</div>' +
'<div><b>备注</b><span style="color:#dc2626;font-weight:700">未找到</span></div></div>' +
'<div class="result-box">无法装箱：未找到该设备</div>' +
'<div>串码 <b>' + esc(serial) + '</b> 不在设备库中，请核对后重新扫码，或先导入该设备资料。</div>';
}
}
function doScan(rawInput) {
var msg = $('#scanMsg');
if (totalDevices === 0) { setMsg(msg, '请先导入设备资料', 'err'); return; }
var boxNo = ($('#customBoxNoInput').value || '').trim();
// The input box number belongs to the group currently on display; send it so
// the server can ignore it when the scanned item is from a different group.
var currentGroup = lastScannedGroup || '';
// MAC 地址先归一化再发送（服务端也会归一化，这里保证显示一致）；二维码内容（含 =，如 cmei=/sn=）原样发送，由服务端提取。
var serialToSend = (String(rawInput).indexOf('=') >= 0) ? rawInput : normalizeMac(rawInput);
api('scan', { method: 'POST', body: { serial: serialToSend, boxNo: boxNo || undefined, currentGroup: currentGroup || undefined}}).then(function (res) {
if (!res) { setMsg(msg, '网络请求失败', 'err'); return;}
if (res.ok) {
lastScanRes = res;
renderScanResult(res, rawInput);
lastScannedGroup = res.group;
var moveNote = (res.moved && res.moved.serial) ? '；最近一条记录（' + res.moved.serial + '）已移入新箱' : '';
if (res.alreadyPacked) {
setMsg(msg, '重复扫码：该设备已装入 ' + res.boxLabel + '（箱内序号 ' + res.boxSeq + '），请勿重复放箱', 'warn');
setMsg($('#packingMsg'), '请勿重复放箱：' + res.device.serial + ' 已在 ' + res.boxLabel + moveNote, 'warn');
playDupBeep();
} else {
setMsg(msg, '查询成功，已登记装箱（' + (res.matchTypeLabel || '') + '）', 'ok');
if (res.boxConflict) {
setMsg($('#packingMsg'), '箱号 ' + res.boxConflict.boxNo + ' 已被 ' + res.boxConflict.otherName + ' 使用，已装入你自己的当前箱 ' + res.boxLabel + '（本箱第 ' + res.boxSeq + ' 台）', 'warn');
} else {
setMsg($('#packingMsg'), '装箱成功：' + res.device.serial + ' → ' + res.boxLabel + '（本箱第 ' + res.boxSeq + ' 台）' + moveNote, 'ok');
}
playSuccessBeep();
}
setPackingPanel(res.group, res.boxNo, res.boxCount);
} else if (res.reason === 'not_found') {
renderScanResult(res, rawInput);
setMsg(msg, '未找到该串码：' + (res.serial || rawInput), 'err');
playNotFoundBeep();
} else {
setMsg(msg, res.error || '扫码失败', 'err');
}
loadOverview();
}).catch(function () { setMsg(msg, '网络请求失败', 'err');});
}
function clearResult() {
setMsg($('#scanMsg'), '', '');
setMsg($('#packingMsg'), '', '');
var card = $('#scanResult');
card.hidden = true;
card.innerHTML = '';
$('#scanInput').value = '';
$('#scanInput').focus();
}
function applyBoxSetResult(res, group, boxNo, verb) {
currentBoxes[group] = boxNo;
var moveNote = (res.moved && res.moved.serial) ? '（已将最近一条记录 ' + res.moved.serial + ' 移入新箱）' : '';
setMsg($('#packingMsg'), verb + '：' + group + ' → 箱号 ' + boxNo + moveNote, 'ok');
if (res.moved && res.moved.serial && lastScanRes && currentResultSerial === res.moved.serial) {
lastScanRes.boxNo = res.moved.boxNo;
lastScanRes.boxSeq = res.moved.boxSeq;
lastScanRes.boxLabel = res.moved.boxLabel;
renderScanResult(lastScanRes, res.moved.serial);
}
setPackingPanel(group, boxNo);
loadOverview();
var si = $('#scanInput'); if (si) si.focus();
}
function postBoxState(group, boxNo, verb) {
api('box-state', { method: 'POST', body: { group: group, boxNo: boxNo}}).then(function (res) {
if (res && res.ok) { applyBoxSetResult(res, group, boxNo, verb); return;}
if (res && res.boxConflict) {
if (window.confirm('箱号 ' + res.boxConflict.boxNo + ' 已被 ' + res.boxConflict.otherName + ' 使用，是否继续使用？\n\n继续后，该箱号会同时被两个账号使用，箱内序号各自独立。')) {
api('box-state', { method: 'POST', body: { group: group, boxNo: boxNo, force: true}}).then(function (res2) {
if (res2 && res2.ok) { applyBoxSetResult(res2, group, boxNo, verb); }
else { setMsg($('#packingMsg'), (res2 && res2.error) || '切换失败', 'err'); }
});
} else {
setMsg($('#packingMsg'), '已取消，未切换箱号', 'warn');
}
return;
}
setMsg($('#packingMsg'), (res && res.error) || '切换失败', 'err');
});
}
function setCurrentGroupBoxNo() {
var group = lastScannedGroup;
var boxNo = ($('#customBoxNoInput').value || '').trim().toUpperCase();
if (!group) { setMsg($('#packingMsg'), '当前没有可设置的分类组，请先扫码成功一台设备', 'err'); return;}
if (!boxNo) { setMsg($('#packingMsg'), '请输入箱号', 'err'); return;}
postBoxState(group, boxNo, '已设置');
}
function applySelectedHistoryBoxNo() {
var group = lastScannedGroup;
var sel = $('#boxHistorySelect');
if (!group) { setMsg($('#packingMsg'), '当前没有可切换历史箱号的分类组，请先扫码成功一台设备', 'err'); return;}
if (!sel ||!sel.value) { setMsg($('#packingMsg'), '请先选择历史箱号', 'err'); return;}
postBoxState(group, sel.value, '已切换');
}
function toggleAllBoxState() {
var panel = $('#allBoxState');
allBoxesVisible =!allBoxesVisible;
if (!allBoxesVisible) { panel.hidden = true; panel.innerHTML = ''; return;}
api('box-state/all').then(function (res) {
if (!res ||!res.ok ||!res.groups.length) {
panel.hidden = false;
panel.innerHTML = '<div class="state-item"><div class="state-item-title">暂无分类箱号</div><div>请先扫码成功后再查看。</div></div>';
return;
}
panel.hidden = false;
panel.innerHTML = res.groups.map(function (g) {
var others = (g.others || []).map(function (o) { return '箱号 ' + o.boxNo + '（' + o.ownerName + '）'; }).join('、');
return '<div class="state-item"><div class="state-item-title">' + esc(g.group) + '</div>' +
'当前箱号：' + esc(g.currentBoxNo) + '<br>箱标识：' + esc(g.boxLabel) + '<br>当前箱已扫数量：' + g.count +
'<br>历史箱号：' + esc((g.history || []).slice(0, 6).join('、') || '-') +
(others ? '<br>其他人正在用：' + esc(others) : '') + '</div>';
}).join('');
});
}
function resetCurrentGroupBox() {
var group = lastScannedGroup;
if (!group) { setMsg($('#packingMsg'), '当前没有可重置的分类组，请先扫码成功一台设备', 'err'); return;}
if (!window.confirm('确认要重置「' + group + '」的当前箱号吗？\n\n将恢复为默认箱号 1，已装箱的设备不受影响。')) return;
api('box-state/reset', { method: 'POST', body: { group: group}}).then(function (res) {
if (res && res.ok) {
currentBoxes[group] = '1';
setMsg($('#packingMsg'), '已重置：' + group + ' → 箱号 1', 'ok');
setPackingPanel(group, '1');
loadOverview();
var si = $('#scanInput'); if (si) si.focus();
} else {
setMsg($('#packingMsg'), (res && res.error) || '重置失败', 'err');
}
});
}
function resetAllGroupBoxes() {
if (!window.confirm('确认要重置你自己的所有分类箱号吗？\n\n这会清空：\n- 你自己的全部分箱号设置\n- 你自己的全部装箱记录（设备恢复为未装箱）\n\n其他账号的箱号与装箱记录不受影响；扫码记录与每日统计不受影响。')) return;
api('box-state/reset-all', { method: 'POST', body: {}}).then(function (res) {
if (res && res.ok) {
currentBoxes = {};
lastScannedGroup = '';
setPackingPanel('');
setMsg($('#packingMsg'), '已清空你自己的所有分类箱号、历史箱号及装箱记录', 'ok');
loadOverview();
var si = $('#scanInput'); if (si) si.focus();
} else {
setMsg($('#packingMsg'), (res && res.error) || '重置失败', 'err');
}
});
}
var changeBoxSerial = '';
function openChangeBoxModal() {
var modal = $('#changeBoxModal');
if (!modal) return;
modal.hidden = false;
var cand = currentResultSerial || '';
if (!cand || cand === '-') {
var lastSerial = $('#ovLastSerial').textContent;
if (lastSerial && lastSerial!== '-') cand = lastSerial;
}
var inp = $('#changeBoxSerialInput');
inp.value = cand;
resetChangeBoxModal(false);
setTimeout(function () { inp.focus();}, 50);
}
function resetChangeBoxModal(clearInput) {
if (clearInput!== false) $('#changeBoxSerialInput').value = '';
$('#changeBoxGroupName').textContent = '-';
$('#changeBoxCurrentBoxNo').textContent = '-';
$('#changeBoxCurrentBoxLabel').textContent = '-';
var sel = $('#changeBoxTargetSelect');
sel.innerHTML = '<option value="">请先查询当前箱信息</option>';
sel.value = '';
setMsg($('#changeBoxMsg'), '请输入已装箱设备串码后查询', '');
}
function closeChangeBoxModal() {
$('#changeBoxModal').hidden = true;
var si = $('#scanInput');
if (si) si.focus();
}
function loadChangeBoxInfo() {
var serial = ($('#changeBoxSerialInput').value || '').trim().toUpperCase();
var sel = $('#changeBoxTargetSelect');
if (!serial) {
setMsg($('#changeBoxMsg'), '请输入串码', 'err');
$('#changeBoxGroupName').textContent = '-';
$('#changeBoxCurrentBoxNo').textContent = '-';
$('#changeBoxCurrentBoxLabel').textContent = '-';
sel.innerHTML = '<option value="">请先查询当前箱信息</option>';
return;
}
api('packed?serial=' + encodeURIComponent(serial)).then(function (res) {
if (!res ||!res.ok) {
setMsg($('#changeBoxMsg'), '该串码尚未装箱，无法更换箱号', 'err');
$('#changeBoxGroupName').textContent = '-';
$('#changeBoxCurrentBoxNo').textContent = '-';
$('#changeBoxCurrentBoxLabel').textContent = '-';
sel.innerHTML = '<option value="">无可选目标箱号</option>';
return;
}
changeBoxSerial = serial;
$('#changeBoxGroupName').textContent = res.group;
$('#changeBoxCurrentBoxNo').textContent = res.boxNo;
$('#changeBoxCurrentBoxLabel').textContent = res.boxLabel;
var targets = (res.boxes || []).filter(function (b) { return b!== res.boxNo;});
if (!targets.length) {
sel.innerHTML = '<option value="">当前分类组没有其它已存在箱号</option>';
setMsg($('#changeBoxMsg'), '该设备当前在 ' + res.boxLabel + '，但当前分类组没有其它可切换的现有箱号', 'warn');
return;
}
sel.innerHTML = '<option value="">请选择目标箱号</option>' + targets.map(function (b) {
return '<option value="' + esc(b) + '">' + esc(b) + '</option>';
}).join('');
sel.value = '';
setMsg($('#changeBoxMsg'), '已找到设备当前箱信息，请选择目标箱号', 'ok');
});
}
function submitChangeBox() {
var serial = ($('#changeBoxSerialInput').value || '').trim().toUpperCase();
var target = $('#changeBoxTargetSelect').value || '';
if (!serial) { setMsg($('#changeBoxMsg'), '请输入串码', 'err'); return;}
if (!target) { setMsg($('#changeBoxMsg'), '请选择目标箱号', 'err'); return;}
api('move-packed', { method: 'POST', body: { serial: serial, targetBoxNo: target}}).then(function (res) {
if (res && res.ok) {
setMsg($('#changeBoxMsg'), '更换成功：' + serial + ' 从箱号 ' + res.oldBoxNo + ' → ' + res.boxNo, 'ok');
setMsg($('#packingMsg'), '已更换箱号：' + serial + ' → ' + res.boxLabel, 'ok');
if (lastScanRes && currentResultSerial === serial) {
lastScanRes.boxNo = res.boxNo;
lastScanRes.boxSeq = res.boxSeq;
lastScanRes.boxLabel = res.boxLabel;
renderScanResult(lastScanRes, serial);
}
loadOverview();
setTimeout(closeChangeBoxModal, 400);
} else {
setMsg($('#changeBoxMsg'), (res && res.error) || '更换失败', 'err');
}
});
}
function initScan() {
var input = $('#scanInput');
input.addEventListener('keydown', function (e) {
if (e.key === 'Enter') {
e.preventDefault();
var v = input.value.trim();
if (!v) { setMsg($('#scanMsg'), '请先扫描或输入串码', 'err'); input.focus(); return;}
input.value = '';
doScan(v);
input.focus();
}
});
$('#scanNowBtn').addEventListener('click', function () {
var v = input.value.trim();
if (!v) { setMsg($('#scanMsg'), '请先扫描或输入串码', 'err'); input.focus(); return;}
input.value = '';
doScan(v);
input.focus();
});
$('#clearResultBtn').addEventListener('click', clearResult);
$('#setBoxBtn').addEventListener('click', setCurrentGroupBoxNo);
$('#applyHistBtn').addEventListener('click', applySelectedHistoryBoxNo);
$('#viewAllBoxesBtn').addEventListener('click', toggleAllBoxState);
$('#resetGroupBtn').addEventListener('click', resetCurrentGroupBox);
$('#resetAllBtn').addEventListener('click', resetAllGroupBoxes);
$('#openChangeBoxBtn').addEventListener('click', openChangeBoxModal);
$('#closeChangeBoxBtn').addEventListener('click', closeChangeBoxModal);
$('#cancelChangeBoxBtn').addEventListener('click', closeChangeBoxModal);
$('#changeBoxMask').addEventListener('click', closeChangeBoxModal);
$('#loadChangeBoxInfoBtn').addEventListener('click', loadChangeBoxInfo);
$('#submitChangeBoxBtn').addEventListener('click', submitChangeBox);
$('#changeBoxSerialInput').addEventListener('keydown', function (e) {
if (e.key === 'Enter') { e.preventDefault(); loadChangeBoxInfo();}
});
/* 点击空白处回到扫码框（原版单机工具的行为，保证连续扫码不用反复点输入框） */
document.addEventListener('click', function (e) {
if (currentPage !== 'scan') return;
var m = $('#changeBoxModal');
if (m && !m.hidden) return;
var t = e.target;
if (!t || !t.closest) return;
if (t.closest('input,select,textarea,button,a,.modal-panel')) return;
var si = $('#scanInput');
if (si) si.focus();
});
document.addEventListener('keydown', function (e) {
if (e.key === 'Escape') {
var m = $('#changeBoxModal');
if (m &&!m.hidden) closeChangeBoxModal();
}
});
}

/* ---------- 导入 ---------- */
var wb = null, wbFileName = '', wbHeaders = [], wbRows = [], wbHeaderMap = {}, wbSheetName = '';
var importState = null; // 分批导入断点续传状态：{chunks, chunkIndex, batchId, total, dupWithin, chunkCount, rowsDone}
var IMPORT_CHUNK_SIZE = 2000;
var IMPORT_CHUNK_TIMEOUT_MS = 60000;
// 导入分片默认走同源相对路径 ./api/import。
// 若部署环境对大请求体有限制、需要让导入改走另一个入口，可把
// IMPORT_BASE 设为该入口的地址（origin + 挂载前缀，无尾部斜杠），
// 例如 'https://example.com/recycle'；同时服务端须配置
// RECYCLE_CORS_ORIGINS 允许页面所在源、必要时 RECYCLE_COOKIE_DOMAIN。
var IMPORT_BASE = '';
function normalizeHeaderName(name) {
return String(name || '').replace(/\s+/g, '').trim().toLowerCase();
}
function detectHeader(rows) {
// Mirrors the original tool: try the first 5 rows, score each by how many known
// fields its cells match, and prefer a row that has a serial column.
var maxTry = Math.min(5, rows.length);
var best = null;
for (var i = 0; i < maxTry; i++) {
var row = rows[i] || [];
var matched = 0;
var hasSerial = false;
for (var j = 0; j < row.length; j++) {
var n = normalizeHeaderName(row[j]);
if (!n) continue;
var field = null;
Object.keys(FIELD_ALIAS).forEach(function (f) {
if (field) return;
for (var k = 0; k < FIELD_ALIAS[f].length; k++) {
if (n === normalizeHeaderName(FIELD_ALIAS[f][k])) { field = f; break; }
}
});
if (field) {
matched++;
if (field === 'serial') hasSerial = true;
}
}
if (!best || matched > best.score || (matched === best.score && hasSerial && !best.hasSerial)) {
best = { index: i, score: matched, hasSerial: hasSerial };
}
}
if (best && best.hasSerial) return best.index;
// Fall back to the first row containing a serial alias (within 20 rows).
for (var i2 = 0; i2 < Math.min(rows.length, 20); i2++) {
var r2 = rows[i2] || [];
for (var j2 = 0; j2 < r2.length; j2++) {
var v2 = String(r2[j2] == null? '': r2[j2]).trim();
if (FIELD_ALIAS.serial.indexOf(v2) >= 0) return i2;
}
}
return 0;
}
function buildHeaderMap(headers) {
var map = {};
headers.forEach(function (h, idx) {
var n = normalizeHeaderName(h);
if (!n) return;
Object.keys(FIELD_ALIAS).forEach(function (f) {
if (map[f] != null) return;
for (var k = 0; k < FIELD_ALIAS[f].length; k++) {
if (n === normalizeHeaderName(FIELD_ALIAS[f][k])) { map[f] = idx; break; }
}
});
});
return map;
}
function rowsToObjects(aoa, headerIdx, map) {
var out = [];
var headers = aoa[headerIdx] || [];
for (var i = headerIdx + 1; i < aoa.length; i++) {
var row = aoa[i] || [];
var obj = { serial: '', device_type: '', device_model: '', supplier: '', status: '', remark: ''};
Object.keys(map).forEach(function (f) {
var v = row[map[f]];
var s = v == null? '': String(v).trim();
obj[f] = s;
});
// MAC 地址归一化（预览即显示标准形式，发给服务端的也是标准形式）。
if (map.serial != null) { obj.serial = normalizeMac(obj.serial); }
// Keep the original row (all columns, keyed by the original header text) so the
// Excel export can reproduce the original columns (mirrors the original tool's __raw).
// Empty rows are kept too — the server classifies them (empty vs invalid), like the original.
var raw = {};
for (var j = 0; j < headers.length; j++) {
var h = String(headers[j] == null? '': headers[j]).trim();
if (!h) continue;
raw[h] = (j === map.serial) ? obj.serial : row[j];
}
obj.raw = raw;
out.push(obj);
}
return out;
}
function renderMapPreview(headers, map) {
var el = $('#mapPreview');
var parts = Object.keys(FIELD_LABEL).map(function (f) {
var idx = map[f];
var col = idx == null? '（未匹配）': '← “' + esc(String(headers[idx])) + '”';
return '<b>' + FIELD_LABEL[f] + '</b> ' + col;
});
el.innerHTML = '字段映射：' + parts.join('　·　');
el.hidden = false;
}
function renderPreview(rows) {
var head = $('#previewHead'), body = $('#previewBody');
var cols = ['serial', 'device_type', 'device_model', 'supplier', 'status', 'remark'];
head.innerHTML = '<tr>' + cols.map(function (f) { return '<th>' + FIELD_LABEL[f] + '</th>';}).join('') + '</tr>';
body.innerHTML = rows.slice(0, 10).map(function (r) {
return '<tr>' + cols.map(function (f) { return '<td>' + esc(r[f] || '') + '</td>';}).join('') + '</tr>';
}).join('');
$('#previewWrap').hidden = false;
$('#importCount').textContent = '共 ' + rows.length + ' 行数据（串码为空的行将跳过）';
}
function loadBatches() {
api('import/batches').then(function (res) {
var tb = $('#batchBody');
if (!res ||!res.ok ||!res.batches.length) { tb.innerHTML = '<tr><td colspan="10" class="muted">暂无导入记录</td></tr>'; return;}
tb.innerHTML = res.batches.map(function (b) {
return '<tr><td>' + esc((b.imported_at || '').slice(0, 19).replace('T', ' ')) + '</td><td>' + esc(b.filename) + '</td>' +
'<td>' + esc(b.sheet_name) + '</td><td>' + esc(b.imported_by) + '</td><td>' + b.total + '</td><td>' + b.valid + '</td>' +
'<td>' + b.dupWithin + '</td><td>' + (b.dupOverwrite? '<span class="badge bad">' + b.dupOverwrite + '</span>': '0') + '</td>' +
'<td>' + b.skippedEmpty + '</td><td>' + b.skippedInvalid + '</td></tr>';
}).join('');
});
}
/* ---------- 清空全部导入资料（管理员，危险操作） ---------- */
function clearCountsTotal(c) {
return (c.devices || 0) + (c.batches || 0) + (c.scanRecords || 0) + (c.packedItems || 0) +
(c.dailyStatsDays || 0) + (c.boxGroups || 0) + (c.boxHistory || 0);
}
function clearCountsText(c) {
return '设备 ' + c.devices + ' 条、导入批次 ' + c.batches + ' 个、扫码记录 ' + c.scanRecords +
' 条、装箱记录 ' + c.packedItems + ' 条、扫码统计 ' + c.dailyStatsDays + ' 天、箱状态 ' +
c.boxGroups + ' 组、箱历史 ' + c.boxHistory + ' 条';
}
function refreshClearSummary() {
var card = $('#clearDataCard');
if (!card) return;
var isAdmin = me && me.role === 'admin';
card.hidden = !isAdmin;
if (!isAdmin) return;
api('import/clear').then(function (res) {
if (!res || !res.ok) return;
$('#clearDataSummary').textContent = '当前：' + clearCountsText(res.counts);
});
}
function initClearData() {
var btn = $('#clearDataBtn');
if (!btn) return;
btn.addEventListener('click', function () {
var msg = $('#clearDataMsg');
setMsg(msg, '', '');
api('import/clear').then(function (res) {
if (!res || !res.ok) { setMsg(msg, (res && res.error) || '获取数据失败', 'err'); return; }
var c = res.counts;
if (clearCountsTotal(c) === 0) { setMsg(msg, '当前没有可清空的导入资料。', 'ok'); return; }
var NL = String.fromCharCode(10);
var text = '清空全部导入资料（不可恢复）' + NL + NL + '将删除：' + NL +
'设备：' + c.devices + ' 条' + NL +
'导入批次：' + c.batches + ' 个' + NL +
'扫码记录：' + c.scanRecords + ' 条' + NL +
'装箱记录：' + c.packedItems + ' 条' + NL +
'扫码统计：' + c.dailyStatsDays + ' 天' + NL +
'箱状态：' + c.boxGroups + ' 组' + NL +
'箱历史：' + c.boxHistory + ' 条' + NL + NL +
'用户账号与登录状态不受影响。确定要清空吗？';
if (!window.confirm(text)) return;
btn.disabled = true; btn.textContent = '清空中…';
api('import/clear', { method: 'POST', body: { confirm: true } }).then(function (r2) {
btn.disabled = false; btn.textContent = '清空全部导入资料';
if (r2 && r2.ok) {
setMsg(msg, '已清空：' + clearCountsText(r2.deleted) + '。', 'ok');
loadBatches();
refreshClearSummary();
} else {
setMsg(msg, (r2 && r2.error) || '清空失败', 'err');
}
});
});
});
}
function initImport() {
var fileInput = $('#excelFile');
var tplBtn = $('#templateBtn');
if (tplBtn) tplBtn.addEventListener('click', function () { downloadCsvUrl('./api/import/template', 'import-template.csv'); });
fileInput.addEventListener('change', function () {
var file = fileInput.files && fileInput.files[0];
if (!file) return;
wbFileName = file.name;
var reader = new FileReader();
reader.onload = function (e) {
importState = null;
setMsg($('#importMsg'), '正在解析文件…（大文件可能需要几秒）', 'ok');
// setTimeout 让“正在解析”先画出来，再做同步解析，避免界面卡住无反馈。
setTimeout(function () {
try {
wb = XLSX.read(e.target.result, { type: 'array'});
} catch (err) {
setMsg($('#importMsg'), '文件解析失败：' + err.message, 'err');
return;
}
var sel = $('#sheetSelect');
sel.disabled = false;
sel.innerHTML = wb.SheetNames.map(function (n) { return '<option value="' + esc(n) + '">' + esc(n) + '</option>';}).join('');
setMsg($('#importMsg'), '已读取文件「' + wbFileName + '」，请选择工作表', 'ok');
sel.dispatchEvent(new Event('change'));
}, 30);
};
reader.readAsArrayBuffer(file);
});
$('#sheetSelect').addEventListener('change', function () {
if (!wb) return;
importState = null;
hideImportProgress();
setMsg($('#importMsg'), '正在解析工作表…（大文件可能需要几秒）', 'ok');
setTimeout(function () {
wbSheetName = $('#sheetSelect').value;
var ws = wb.Sheets[wbSheetName];
var aoa = XLSX.utils.sheet_to_json(ws, { header: 1, defval: ''});
var headerIdx = detectHeader(aoa);
wbHeaders = aoa[headerIdx] || [];
wbHeaderMap = buildHeaderMap(wbHeaders);
wbRows = rowsToObjects(aoa, headerIdx, wbHeaderMap);
if (wbHeaderMap.serial == null) {
setMsg($('#importMsg'), '未在表头中找到串码列（支持：' + FIELD_ALIAS.serial.join('、') + '），请检查工作表', 'err');
$('#previewWrap').hidden = true;
$('#mapPreview').hidden = true;
return;
}
renderMapPreview(wbHeaders, wbHeaderMap);
renderPreview(wbRows);
setMsg($('#importMsg'), '工作表「' + wbSheetName + '」已解析，共 ' + fmtNum(wbRows.length) + ' 行', 'ok');
}, 30);
});
function showImportProgress(rowsDone, total, chunkIdx, chunkCount) {
var wrap = $('#importProgress');
if (!wrap) return;
wrap.hidden = false;
var pct = total > 0 ? Math.floor(rowsDone * 100 / total) : 0;
if (pct > 100) pct = 100;
$('#importProgressFill').style.width = pct + '%';
$('#importProgressText').textContent = '已导入 ' + fmtNum(rowsDone) + ' / ' + fmtNum(total) + ' 行（' + pct + '%）· 正在发送第 ' + chunkIdx + ' / ' + chunkCount + ' 批';
}
function hideImportProgress() {
var wrap = $('#importProgress');
if (!wrap) return;
wrap.hidden = true;
$('#importProgressFill').style.width = '0%';
$('#importProgressText').textContent = '';
}
function dedupImportRows(rows) {
// 文件内按串码去重，保留最后一条；统计口径与服务端一致。
var bySerial = {}, order = [];
var skippedEmpty = 0, skippedInvalid = 0;
rows.forEach(function (row) {
var s = normalizeMac(row.serial);
if (!s) {
var vals = [row.device_type, row.device_model, row.supplier, row.status, row.remark];
var allBlank = true;
for (var k = 0; k < vals.length; k++) { if (String(vals[k] || '').trim() !== '') { allBlank = false; break; } }
if (allBlank) skippedEmpty++; else skippedInvalid++;
return;
}
if (!(s in bySerial)) order.push(s);
bySerial[s] = row;
});
var deduped = order.map(function (s) { return bySerial[s]; });
var dupWithin = rows.length - skippedEmpty - skippedInvalid - deduped.length;
if (dupWithin < 0) dupWithin = 0;
return { deduped: deduped, dupWithin: dupWithin, skippedEmpty: skippedEmpty, skippedInvalid: skippedInvalid };
}
function postImportChunk(body) {
// 导入分片请求（默认同源，见 IMPORT_BASE 说明）；每批 60 秒超时；
// 超时或断网时 fetch 会 reject，调用方按失败处理。
var ctrl = new AbortController();
var timer = setTimeout(function () { ctrl.abort(); }, IMPORT_CHUNK_TIMEOUT_MS);
return fetch((IMPORT_BASE ? IMPORT_BASE + '/api/import' : './api/import'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), credentials: 'include', signal: ctrl.signal }).then(function (r) { return r.json().catch(function () { return { ok: false, error: '网络错误' }; }); }).then(function (res) {
clearTimeout(timer);
return res;
}, function (err) {
clearTimeout(timer);
throw err;
});
}
function runChunkedImport(btn) {
var st = importState;
var box = $('#importResult');
function failImport(chunkNo, reason) {
btn.disabled = false; btn.textContent = '确认导入';
hideImportProgress();
var msg = '导入失败：第 ' + chunkNo + ' / ' + st.chunkCount + ' 批' + reason + '；已导入 ' + fmtNum(st.rowsDone) + ' 行。点击“确认导入”可从第 ' + chunkNo + ' 批继续。';
setMsg($('#importMsg'), msg, 'err');
box.hidden = false;
box.className = 'import-result warn';
box.textContent = msg;
}
function sendNext(i) {
if (i >= st.chunkCount) {
var res = st.lastRes;
btn.disabled = false; btn.textContent = '确认导入';
hideImportProgress();
importState = null;
box.hidden = false;
if (!res || !res.ok) {
box.className = 'import-result warn';
box.textContent = '导入失败：' + ((res && res.error) || '未知错误');
setMsg($('#importMsg'), '导入失败：' + ((res && res.error) || '未知错误'), 'err');
return;
}
var hasWarn = res.warnings && res.warnings.length;
box.className = 'import-result ' + (hasWarn? 'warn': 'ok');
var html = '<b>导入完成</b>：总行数 ' + fmtNum(res.total) + ' · 有效 ' + fmtNum(res.valid) + ' 条 · 文件内重复 ' + fmtNum(res.dupWithin) + ' 条 · 覆盖旧记录 ' + fmtNum(res.dupOverwrite) + ' 条 · 空行 ' + fmtNum(res.skippedEmpty) + ' 条 · 无效 ' + fmtNum(res.skippedInvalid) + ' 条';
if (hasWarn) html += '<br>' + SVG_WARN + ' ' + res.warnings.map(esc).join('<br>' + SVG_WARN + ' ');
box.innerHTML = html;
setMsg($('#importMsg'), '导入完成，已写入 ' + fmtNum(res.valid) + ' 条设备资料', 'ok');
loadBatches(); loadOverview();
return;
}
var chunk = st.chunks[i];
var body = { rows: chunk, chunkIndex: i + 1, chunkCount: st.chunkCount };
if (i === 0 && !st.batchId) {
body.filename = wbFileName; body.sheetName = wbSheetName;
body.total = st.total; body.dupWithin = st.dupWithin;
body.skippedEmpty = st.skippedEmpty; body.skippedInvalid = st.skippedInvalid;
} else {
body.batchId = st.batchId;
}
showImportProgress(st.rowsDone, st.total, i + 1, st.chunkCount);
postImportChunk(body).then(function (res) {
if (!res || !res.ok) {
failImport(i + 1, '，' + ((res && res.error) || '服务器返回错误'));
return;
}
st.batchId = res.batchId;
st.lastRes = res;
st.rowsDone += chunk.length;
st.chunkIndex = i + 1;
showImportProgress(st.rowsDone, st.total, i + 1, st.chunkCount);
sendNext(i + 1);
}, function (err) {
var reason = (err && err.name === 'AbortError') ? '，请求超时（超过 ' + (IMPORT_CHUNK_TIMEOUT_MS / 1000) + ' 秒无响应）' : '，网络请求失败';
failImport(i + 1, reason);
});
}
sendNext(st.chunkIndex);
}
$('#importBtn').addEventListener('click', function () {
if (!wbRows.length) { setMsg($('#importMsg'), '没有可导入的数据', 'err'); return;}
var btn = $('#importBtn');
if (btn.disabled) return;
if (importState && importState.rows === wbRows) {
// 断点续传：从失败的那一批继续，用同一个 batchId。
btn.disabled = true; btn.textContent = '导入中…';
$('#importResult').hidden = true;
runChunkedImport(btn);
return;
}
var dd = dedupImportRows(wbRows);
var chunks = [];
for (var i = 0; i < dd.deduped.length; i += IMPORT_CHUNK_SIZE) {
chunks.push(dd.deduped.slice(i, i + IMPORT_CHUNK_SIZE));
}
if (!chunks.length) { chunks.push([]); }
importState = { chunks: chunks, chunkIndex: 0, batchId: 0, total: wbRows.length, dupWithin: dd.dupWithin, skippedEmpty: dd.skippedEmpty, skippedInvalid: dd.skippedInvalid, chunkCount: chunks.length, rowsDone: 0, rows: wbRows, lastRes: null };
btn.disabled = true; btn.textContent = '导入中…';
$('#importResult').hidden = true;
runChunkedImport(btn);
});
}

/* ---------- 统计 ---------- */
function statCard(label, v, sub) {
return '<div class="stat-card"><div class="stat-label">' + esc(label) + '</div>' +
'<div class="stat-num">' + v.total + ' <span style="font-size:16px;color:var(--muted)">/ 成功 ' + v.success + '</span></div>' +
'<div class="stat-sub">' + esc(sub || '') + ' · 未找到 ' + v.notFound + '</div></div>';
}
function loadStats() {
api('stats/mine').then(function (res) {
if (!res ||!res.ok) return;
$('#myStatsGrid').innerHTML =
statCard('今日扫码', res.today, '今天') +
statCard('本周扫码', res.week, '周一至今') +
statCard('本月扫码', res.month, '本月至今');
});
}
/* ---------- 扫码记录（独立页，分页加载） ---------- */
function recQuery(page) {
var qs = 'history?page=' + page + '&per=' + recPer;
if (me && me.role === 'admin') {
if (recUserId) qs += '&userId=' + encodeURIComponent(recUserId);
else qs += '&mine=0';
} else {
qs += '&mine=1';
}
if (recSerial) qs += '&serial=' + encodeURIComponent(recSerial);
if (recResult) qs += '&result=' + encodeURIComponent(recResult);
if (recDate) qs += '&date=' + encodeURIComponent(recDate);
return qs;
}
function loadRecords() {
var isAdmin = me && me.role === 'admin';
var sig = [recUserId, recSerial, recResult, recDate].join('|');
if (sig !== recFilterSig) { recFilterSig = sig; recSelected = {}; updateRecDeleteBtn(); }
$('#recUserField').hidden = !isAdmin;
var sel = $('#recUserSel');
if (isAdmin && sel.options.length <= 1) {
api('admin/users').then(function (res) {
if (!res ||!res.ok) return;
sel.innerHTML = '<option value="">全部人员</option>' + res.users.map(function (u) {
return '<option value="' + u.id + '">' + esc(u.name) + '（' + esc(u.phone) + '）</option>';
}).join('');
if (recUserId) sel.value = recUserId;
});
}
api(recQuery(recPage)).then(function (res) {
var head = $('#recHead'), tb = $('#recBody');
var userCol = isAdmin;
head.innerHTML = '<tr><th><input type="checkbox" id="recSelectAll" title="全选本页"></th><th>时间</th>' + (userCol? '<th>用户</th>': '') + '<th>串码</th><th>结果</th><th>分组</th><th>箱号</th><th>箱内序号</th><th>供应商</th></tr>';
if (res && res.ok && !res.rows.length && recPage > 1) { recPage--; loadRecords(); return; }
if (!res ||!res.ok ||!res.rows.length) {
tb.innerHTML = '<tr><td colspan="' + (userCol? 9: 8) + '" class="muted">暂无记录</td></tr>';
$('#recPageInfo').textContent = '';
return;
}
tb.innerHTML = res.rows.map(function (r) {
return '<tr><td><input type="checkbox" class="rec-row-check" data-id="' + r.id + '" data-uid="' + r.user_id + '"></td><td>' + esc((r.scanned_at || '').slice(0, 19).replace('T', ' ')) + '</td>' +
(userCol? '<td>' + esc(r.user_name || '-') + '</td>': '') +
'<td>' + esc(r.serial) + '</td>' +
'<td>' + (r.result === 'found'? '<span class="badge ok">成功</span>': '<span class="badge bad">未找到</span>') + '</td>' +
'<td>' + esc(r.group_name || '-') + '</td><td>' + esc(r.box_no || '-') + '</td>' +
'<td>' + (r.box_seq == null? '-': r.box_seq) + '</td><td>' + esc(r.supplier || '-') + '</td></tr>';
}).join('');
var pages = Math.max(1, Math.ceil(res.total / res.per));
$('#recPageInfo').textContent = '第 ' + res.page + ' / ' + pages + ' 页（共 ' + res.total + ' 条，每页 ' + res.per + ' 条）';
bindRecCheckboxes();
updateRecDeleteBtn();
});
}
/* ---------- 扫码记录多选删除 ---------- */
function syncRecSelectAll() {
var all = $('#recSelectAll');
if (!all) return;
var boxes = $$('.rec-row-check');
all.checked = boxes.length > 0 && boxes.every(function (cb) { return cb.checked; });
}
function updateRecDeleteBtn() {
var btn = $('#recDeleteBtn');
if (!btn) return;
var n = Object.keys(recSelected).length;
btn.disabled = n === 0;
btn.textContent = n > 0 ? '删除所选（' + n + '）' : '删除所选';
}
function bindRecCheckboxes() {
var all = $('#recSelectAll');
var boxes = $$('.rec-row-check');
boxes.forEach(function (cb) {
cb.checked = !!recSelected[cb.getAttribute('data-id')];
cb.addEventListener('change', function () {
var id = cb.getAttribute('data-id');
if (cb.checked) recSelected[id] = parseInt(cb.getAttribute('data-uid'), 10);
else delete recSelected[id];
syncRecSelectAll();
updateRecDeleteBtn();
});
});
if (all) {
all.addEventListener('change', function () {
boxes.forEach(function (cb) {
cb.checked = all.checked;
var id = cb.getAttribute('data-id');
if (all.checked) recSelected[id] = parseInt(cb.getAttribute('data-uid'), 10);
else delete recSelected[id];
});
updateRecDeleteBtn();
});
}
syncRecSelectAll();
}
function deleteSelectedRecords() {
var ids = Object.keys(recSelected).map(function (x) { return parseInt(x, 10); });
if (!ids.length) return;
var NL = String.fromCharCode(10);
var hasOther = !!(me && me.id != null && ids.some(function (id) { return recSelected[String(id)] !== me.id; }));
var text = '删除所选的 ' + ids.length + ' 条扫码记录吗？此操作不可恢复，仅删除记录本身，不会影响已装箱的设备。';
if (hasOther) text += NL + '其中包含其他人员的记录。';
if (!window.confirm(text)) return;
var btn = $('#recDeleteBtn');
btn.disabled = true; btn.textContent = '删除中…';
api('history/delete', { method: 'POST', body: { ids: ids } }).then(function (res) {
if (res && res.ok) {
recSelected = {};
var msg = '已删除 ' + res.deleted + ' 条记录。';
if (res.skipped) msg += '其中 ' + res.skipped + ' 条因无权限或不存在，未删除。';
setMsg($('#recMsg'), msg, 'ok');
loadRecords();
} else {
setMsg($('#recMsg'), (res && res.error) || '删除失败', 'err');
}
updateRecDeleteBtn();
});
}
function recExportUrl() {
var qs = 'history/export?';
if (me && me.role === 'admin') {
if (recUserId) qs += 'userId=' + encodeURIComponent(recUserId);
else qs += 'mine=0';
} else {
qs += 'mine=1';
}
if (recSerial) qs += '&serial=' + encodeURIComponent(recSerial);
if (recResult) qs += '&result=' + encodeURIComponent(recResult);
if (recDate) qs += '&date=' + encodeURIComponent(recDate);
if (exportDedupOn()) qs += '&dedup=1';
return './api/' + qs;
}
/* ---------- 导出查询结果（Excel，按备注分子表；“2年内”再按供应商拆分） ---------- */
function matchTypeLabel(t) {
return { cmei: '二维码提取 CMEI', sn: '二维码提取 SN', andlinksn: '二维码提取 AndlinkSN', raw: '直接串码' }[t] || '直接串码';
}
function safeSheetName(name) {
var n = String(name || '未分组').replace(/[\/\?\*\[\]\:]/g, '_');
if (n.length > 28) n = n.slice(0, 28);
return n || '未分组';
}
function formatDateForFile(d) {
function p(n) { return String(n).padStart(2, '0'); }
return d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate()) + '_' + p(d.getHours()) + p(d.getMinutes()) + p(d.getSeconds());
}
function formatWorksheetDateColumns(ws, headerOrder) {
if (!ws || !ws['!ref'] || !headerOrder || !headerOrder.length) return;
var range = XLSX.utils.decode_range(ws['!ref']);
headerOrder.forEach(function (header, colIndex) {
if (header !== '对比时间' && header !== '装箱时间' && header !== '扫描时间') return;
for (var r = 1; r <= range.e.r; r++) {
var addr = XLSX.utils.encode_cell({ r: r, c: colIndex });
var cell = ws[addr];
if (!cell) continue;
if (cell.v instanceof Date) { cell.t = 'd'; cell.z = 'yyyy-mm-dd hh:mm:ss'; }
else if (typeof cell.v === 'string' && cell.v.trim()) {
var d = new Date(cell.v);
if (!isNaN(d.getTime())) { cell.v = d; cell.t = 'd'; cell.z = 'yyyy-mm-dd hh:mm:ss'; }
} else if (typeof cell.v === 'number') { cell.t = 'n'; cell.z = 'yyyy-mm-dd hh:mm:ss'; }
}
});
}
function buildExportRow(r) {
var dt = r.scanned_at ? new Date(r.scanned_at.replace(' ', 'T')) : null;
var isFound = r.result === 'found';
if (!isFound) {
// Mirrors the original tool's not-found export row (fixed 12 columns).
return {
'对比时间': dt,
'查询结果': '未找到',
'原始扫码内容': r.raw_scan || r.serial,
'匹配方式': matchTypeLabel(r.match_type || 'raw'),
'匹配串码': r.serial,
'串码': r.serial,
'备注': '',
'分类组': '',
'箱号': '',
'箱标识': '',
'箱内序号': '',
'装箱时间': ''
};
}
// Found: the original export row starts with the original Excel columns
// (item.__raw, in their original order), then the computed columns.
var row = {};
var raw = r.raw || null;
if (raw && typeof raw === 'object' && Object.keys(raw).length) {
Object.keys(raw).forEach(function (k) { row[k] = raw[k]; });
} else {
// Fallback for records imported before raw columns were stored.
row['串码'] = r.serial;
row['设备类型'] = r.device_type || '';
row['设备型号'] = r.device_model || '';
row['供应商'] = r.supplier || '';
row['状态'] = r.status || '';
row['备注'] = r.remark || '';
}
row['对比时间'] = dt;
row['查询结果'] = '查询成功';
row['原始扫码内容'] = r.raw_scan || r.serial;
row['匹配方式'] = matchTypeLabel(r.match_type || 'raw');
row['匹配串码'] = r.serial;
row['分类组'] = r.group_name || '';
row['箱号'] = r.box_no || '';
row['箱标识'] = r.box_label || '';
row['箱内序号'] = (r.box_seq == null ? '' : r.box_seq);
row['装箱时间'] = dt;
return row;
}
function recExportDataQuery() {
var qs = 'history/export-data?';
if (me && me.role === 'admin') {
if (recUserId) qs += 'userId=' + encodeURIComponent(recUserId);
else qs += 'mine=0';
} else {
qs += 'mine=1';
}
if (recSerial) qs += '&serial=' + encodeURIComponent(recSerial);
if (recResult) qs += '&result=' + encodeURIComponent(recResult);
if (recDate) qs += '&date=' + encodeURIComponent(recDate);
return qs;
}
function exportDedupOn() {
var chk = $('#recDedupChk');
return !chk || chk.checked;
}
function dedupExportRows(rows) {
var seen = {};
return (rows || []).filter(function (r) {
var k = r.serial || '';
if (seen[k]) return false;
seen[k] = true;
return true;
});
}
function exportRecordsXlsx() {
var btn = $('#recExportRecXlsxBtn');
btn.disabled = true; btn.textContent = '导出中…';
api(recExportDataQuery()).then(function (res) {
btn.disabled = false; btn.textContent = '导出 Excel';
if (!res || !res.ok || !res.rows.length) { alert('暂无记录可导出'); return; }
var total = res.rows.length;
var srcRows = exportDedupOn() ? dedupExportRows(res.rows) : res.rows;
var header = ['扫描时间', '串码', '查询结果', '分类组', '箱号', '箱标识', '箱内序号', '扫描人', '备注/供应商'];
var rows = srcRows.map(function (r) {
var who = r.user_name ? r.user_name + (r.user_phone ? '（' + r.user_phone + '）' : '') : (r.user_phone || '-');
var remarkSupplier = [r.remark || '', r.supplier || ''].filter(function (x) { return x; }).join(' / ');
return {
'扫描时间': (r.scanned_at || '').slice(0, 19).replace('T', ' '),
'串码': r.serial || '',
'查询结果': r.result === 'found' ? '成功' : '未找到',
'分类组': r.group_name || '',
'箱号': r.box_no || '',
'箱标识': r.box_label || '',
'箱内序号': (r.box_seq == null ? '' : r.box_seq),
'扫描人': who,
'备注/供应商': remarkSupplier
};
});
var wb = XLSX.utils.book_new();
var ws = XLSX.utils.json_to_sheet(rows, { header: header, cellDates: true });
formatWorksheetDateColumns(ws, header);
XLSX.utils.book_append_sheet(wb, ws, '扫码记录');
XLSX.writeFile(wb, '扫码记录_' + formatDateForFile(new Date()) + '.xlsx', { cellDates: true });
var removed = total - srcRows.length;
if (exportDedupOn() && removed > 0) setMsg($('#recMsg'), '已导出 ' + srcRows.length + ' 条记录（已去重：原 ' + total + ' 条，重复串码保留最后一次）', 'ok');
else if (exportDedupOn()) setMsg($('#recMsg'), '已导出 ' + srcRows.length + ' 条记录', 'ok');
else setMsg($('#recMsg'), '已导出 ' + srcRows.length + ' 条记录（未去重）', 'ok');
}).catch(function () {
btn.disabled = false; btn.textContent = '导出 Excel';
alert('导出失败，请重试');
});
}
function exportQueryResultsXlsx() {
var btn = $('#recExportXlsxBtn');
btn.disabled = true; btn.textContent = '导出中…';
api(recExportDataQuery()).then(function (res) {
btn.disabled = false; btn.textContent = '导出查询结果';
if (!res || !res.ok || !res.rows.length) { alert('暂无查询记录可导出'); return; }
var total = res.rows.length;
var srcRows = exportDedupOn() ? dedupExportRows(res.rows) : res.rows;
var grouped = {};
srcRows.forEach(function (r) {
var remark = (r.remark || '').trim() || '无备注';
var supplier = (r.supplier || '').trim() || '未分厂家';
var key = remark === '2年内' ? '2年内_' + supplier : remark;
if (!grouped[key]) grouped[key] = [];
grouped[key].push(buildExportRow(r));
});
var wb = XLSX.utils.book_new();
Object.keys(grouped).forEach(function (key) {
var rows = grouped[key];
var headerSet = [];
rows.forEach(function (row) {
Object.keys(row).forEach(function (k) { if (headerSet.indexOf(k) < 0) headerSet.push(k); });
});
var normalized = rows.map(function (row) {
var o = {};
headerSet.forEach(function (h) { o[h] = row[h] !== undefined ? row[h] : ''; });
return o;
});
var ws = XLSX.utils.json_to_sheet(normalized, { header: headerSet, cellDates: true });
formatWorksheetDateColumns(ws, headerSet);
XLSX.utils.book_append_sheet(wb, ws, safeSheetName(key));
});
var fileName = '查询结果_装箱导出_' + formatDateForFile(new Date()) + '.xlsx';
XLSX.writeFile(wb, fileName, { cellDates: true });
var removed = total - srcRows.length;
if (exportDedupOn() && removed > 0) setMsg($('#recMsg'), '已导出 ' + srcRows.length + ' 条记录（已去重：原 ' + total + ' 条，重复串码保留最后一次）', 'ok');
else if (exportDedupOn()) setMsg($('#recMsg'), '已导出 ' + srcRows.length + ' 条记录', 'ok');
else setMsg($('#recMsg'), '已导出 ' + srcRows.length + ' 条记录（未去重）', 'ok');
}).catch(function () {
btn.disabled = false; btn.textContent = '导出查询结果';
alert('导出失败，请重试');
});
}
function initRecords() {
$('#recPrev').addEventListener('click', function () { if (recPage > 1) { recPage--; loadRecords();}});
$('#recNext').addEventListener('click', function () { recPage++; loadRecords();});
$('#recSearchBtn').addEventListener('click', function () {
recSerial = ($('#recSerial').value || '').trim().toUpperCase();
recResult = $('#recResult').value || '';
recDate = $('#recDate').value || '';
recPage = 1;
loadRecords();
});
$('#recClearBtn').addEventListener('click', function () {
$('#recSerial').value = ''; $('#recResult').value = ''; $('#recDate').value = '';
recSerial = ''; recResult = ''; recDate = '';
recPage = 1;
loadRecords();
});
$('#recExportBtn').addEventListener('click', function () { downloadCsvUrl(recExportUrl()); });
$('#recDeleteBtn').addEventListener('click', deleteSelectedRecords);
$('#recExportXlsxBtn').addEventListener('click', exportQueryResultsXlsx);
$('#recExportRecXlsxBtn').addEventListener('click', exportRecordsXlsx);
$('#recUserSel').addEventListener('change', function () {
recUserId = $('#recUserSel').value || '';
recPage = 1;
loadRecords();
});
}

/* ---------- 数据维度（本周 / 本月 / 累计，点击加载） ---------- */
function loadDim(scope) {
dimScope = scope;
$$('#dimTabs .dim-tab').forEach(function (t) { t.classList.toggle('active', t.getAttribute('data-scope') === scope);});
var box = $('#dimContent');
box.innerHTML = '<div class="dim-placeholder">加载中…</div>';
var qs = 'stats/range?scope=' + scope;
if (me && me.role === 'admin' && statUserId) qs += '&userId=' + statUserId;
api(qs).then(function (res) {
if (!res ||!res.ok) { box.innerHTML = '<div class="dim-placeholder">加载失败，请重试</div>'; return;}
var t = res.totals;
if (scope === 'all') {
var html = '<div class="dim-summary">累计扫码 <b>' + t.total + '</b> 次 · 成功 <b>' + t.success + '</b> 次 · 未找到 <b>' + t.notFound + '</b> 次' +
(res.firstDate? ' · 首次扫码 ' + esc(res.firstDate): '') + '</div>';
if (res.users && res.users.length) {
html += '<div class="tbl-wrap"><table class="tbl"><thead><tr><th>姓名</th><th>手机号</th><th>累计扫码</th><th>成功</th><th>未找到</th><th>首次扫码</th></tr></thead><tbody>' +
res.users.map(function (u) {
return '<tr><td>' + esc(u.name) + '</td><td>' + esc(u.phone) + '</td><td>' + u.total + '</td><td>' + u.success + '</td><td>' + u.notFound + '</td><td>' + esc(u.firstDate || '-') + '</td></tr>';
}).join('') + '</tbody></table></div>';
}
box.innerHTML = html;
return;
}
var label = scope === 'week'? '本周': '本月';
var max = 1;
(res.daily || []).forEach(function (d) { if (d.total > max) max = d.total;});
var bars = '<div class="daily-bars">' + (res.daily || []).map(function (d) {
var h = d.total? Math.max(4, Math.round(d.total / max * 100)): 2;
return '<div class="daily-bar" style="height:' + h + 'px" title="' + d.date + '：' + d.total + ' / 成功 ' + d.success + '"></div>';
}).join('') + '</div>';
box.innerHTML = '<div class="dim-summary">' + label + '（' + esc(res.start) + ' 至 ' + esc(res.end) + '）扫码 <b>' + t.total + '</b> 次 · 成功 <b>' + t.success + '</b> 次 · 未找到 <b>' + t.notFound + '</b> 次</div>' +
bars +
'<div class="tbl-wrap" style="margin-top:10px"><table class="tbl"><thead><tr><th>日期</th><th>扫码总数</th><th>成功</th><th>未找到</th></tr></thead><tbody>' +
(res.daily || []).slice().reverse().map(function (d) {
return '<tr><td>' + d.date + '</td><td>' + d.total + '</td><td>' + d.success + '</td><td>' + d.notFound + '</td></tr>';
}).join('') + '</tbody></table></div>';
});
}
function loadAllStats() {
api('stats/all').then(function (res) {
var tb = $('#allStatsBody');
if (!res ||!res.ok ||!res.users.length) { tb.innerHTML = '<tr><td colspan="6" class="muted">暂无用户</td></tr>'; return;}
allStatsCache = res.users;
tb.innerHTML = res.users.map(function (u) {
return '<tr data-uid="' + u.user_id + '" style="cursor:pointer" title="点击查看该人员的记录与明细"><td>' + esc(u.name) + '</td><td>' + esc(u.phone) + '</td>' +
'<td>' + u.today.total + ' / ' + u.today.success + '</td>' +
'<td>' + u.week.total + ' / ' + u.week.success + '</td>' +
'<td>' + u.month.total + ' / ' + u.month.success + '</td>' +
'<td>' + (u.active? '<span class="badge ok">启用</span>': '<span class="badge gray">停用</span>') +
(u.role === 'admin'? ' <span class="badge admin">管理员</span>': '') + '</td></tr>';
}).join('');
var sel = $('#statUserSel');
var cur = sel.value;
sel.innerHTML = '<option value="">请选择人员…</option>' + res.users.map(function (u) {
return '<option value="' + u.user_id + '">' + esc(u.name) + '（' + esc(u.phone) + '）</option>';
}).join('');
if (cur) sel.value = cur;
$$('#allStatsBody tr[data-uid]').forEach(function (tr) {
tr.addEventListener('click', function () {
var uid = parseInt(tr.getAttribute('data-uid'), 10);
sel.value = String(uid);
statUserId = uid;
loadStatUserDetail();
});
});
/* 今日扫码排行 */
var ranked = res.users.slice().sort(function (a, b) { return b.today.total - a.today.total;});
var withScans = ranked.filter(function (u) { return u.today.total > 0;});
var rb = $('#rankBody');
$('#rankCard').hidden = false;
if (!withScans.length) {
rb.innerHTML = '<tr><td colspan="5" class="muted">今日暂无扫码</td></tr>';
} else {
rb.innerHTML = withScans.slice(0, 10).map(function (u, i) {
return '<tr><td><span class="rank-num">' + (i + 1) + '</span></td><td>' + esc(u.name) + '</td><td>' + esc(u.phone) + '</td><td>' + u.today.total + '</td><td>' + u.today.success + '</td></tr>';
}).join('');
}
});
}
function loadStatUserDetail() {
var wrap = $('#statUserDetail');
var viewing = $('#statUserViewing');
if (!statUserId) { wrap.hidden = true; viewing.textContent = ''; return;}
var u = null;
for (var i = 0; i < allStatsCache.length; i++) if (allStatsCache[i].user_id === statUserId) { u = allStatsCache[i]; break; }
if (!u) { wrap.hidden = true; viewing.textContent = ''; return;}
viewing.textContent = '正在查看：' + u.name + '（' + u.phone + '）';
$('#statUserGrid').innerHTML =
statCard(u.name + ' · 今日扫码', u.today, '今天') +
statCard(u.name + ' · 本周扫码', u.week, '周一至今') +
statCard(u.name + ' · 本月扫码', u.month, '本月至今');
wrap.hidden = false;
if (dimScope) loadDim(dimScope);
}
function downloadCsvUrl(url, filename) {
var a = document.createElement('a');
a.href = url;
a.download = filename || 'scan-history.csv';
a.target = '_blank';
a.rel = 'noopener';
document.body.appendChild(a);
a.click();
document.body.removeChild(a);
}
function initStats() {
$$('#dimTabs .dim-tab').forEach(function (t) {
t.addEventListener('click', function () { loadDim(t.getAttribute('data-scope')); });
});
$('#statUserSel').addEventListener('change', function () {
var v = $('#statUserSel').value;
statUserId = v ? parseInt(v, 10) : null;
loadStatUserDetail();
});
$('#statUserGoRecords').addEventListener('click', function () {
if (!statUserId) return;
recUserId = String(statUserId);
recPage = 1;
showPage('records');
});
}

/* ---------- 用户管理 ---------- */
function loadUsers() {
api('admin/users').then(function (res) {
var tb = $('#userBody');
if (!res ||!res.ok) { tb.innerHTML = '<tr><td colspan="6" class="muted">加载失败</td></tr>'; return;}
tb.innerHTML = res.users.map(function (u) {
return '<tr><td>' + esc(u.phone) + '</td><td>' + esc(u.name) + '</td>' +
'<td>' + (u.role === 'admin'? '<span class="badge admin">管理员</span>': '普通用户') + '</td>' +
'<td>' + (u.active? '<span class="badge ok">启用</span>': '<span class="badge gray">停用</span>') + '</td>' +
'<td>' + esc((u.created_at || '').slice(0, 19).replace('T', ' ')) + '</td>' +
'<td><button type="button" class="btn btn-ghost" style="height:34px;padding:0 12px;font-size:13px" data-act="reset" data-id="' + u.id + '">重置密码</button> ' +
'<button type="button" class="btn btn-ghost" style="height:34px;padding:0 12px;font-size:13px" data-act="toggle" data-id="' + u.id + '" data-active="' + u.active + '">' + (u.active? '停用': '启用') + '</button></td></tr>';
}).join('');
$$('#userBody button[data-act]').forEach(function (btn) {
btn.addEventListener('click', function () {
var id = btn.getAttribute('data-id');
var act = btn.getAttribute('data-act');
if (act === 'reset') {
var np = window.prompt('请输入该用户的新密码（须同时包含大写字母、小写字母和数字，至少 6 位）：');
if (!np) return;
if (!validPwClient(np)) { setMsg($('#addUserMsg'), PW_HINT, 'err'); return; }
api('admin/users/' + id + '/password', { method: 'POST', body: { password: np}}).then(function (r) {
if (r && r.ok) { setMsg($('#addUserMsg'), '密码已重置', 'ok'); loadUsers();}
else setMsg($('#addUserMsg'), (r && r.error) || '重置失败', 'err');
});
} else {
var target = btn.getAttribute('data-active') === '1'? 0: 1;
api('admin/users/' + id + '/active', { method: 'POST', body: { active: target}}).then(function (r) {
if (r && r.ok) { setMsg($('#addUserMsg'), target? '已启用该用户': '已停用该用户', 'ok'); loadUsers();}
else setMsg($('#addUserMsg'), (r && r.error) || '操作失败', 'err');
});
}
});
});
});
}
function initAdmin() {
$('#addUserForm').addEventListener('submit', function (e) {
e.preventDefault();
if (!validPwClient($('#nuPw').value)) {
setMsg($('#addUserMsg'), PW_HINT, 'err');
return;
}
api('admin/users', { method: 'POST', body: {
phone: $('#nuPhone').value.trim(), name: $('#nuName').value.trim(),
password: $('#nuPw').value, role: $('#nuRole').value}}).then(function (res) {
if (res && res.ok) {
setMsg($('#addUserMsg'), '用户已添加：' + res.user.name + '（' + res.user.phone + '）', 'ok');
$('#addUserForm').reset();
loadUsers();
} else {
setMsg($('#addUserMsg'), (res && res.error) || '添加失败', 'err');
}
});
});
$('#myPwForm').addEventListener('submit', function (e) {
e.preventDefault();
if (!validPwClient($('#newPw').value)) {
setMsg($('#myPwMsg'), PW_HINT, 'err');
return;
}
api('me/password', { method: 'POST', body: {
oldPassword: $('#oldPw').value, newPassword: $('#newPw').value}}).then(function (res) {
if (res && res.ok) {
setMsg($('#myPwMsg'), '密码已修改', 'ok');
$('#myPwForm').reset();
} else {
setMsg($('#myPwMsg'), (res && res.error) || '修改失败', 'err');
}
});
});
}

/* ---------- 启动 ---------- */
function init() {
initLogin(); initNav(); initNavToggle(); initScan(); initImport(); initClearData(); initStats(); initRecords(); initAdmin();
api('me').then(function (res) {
if (res && res.ok && res.user) { me = res.user; showApp();}
else showLogin();
}).catch(function () { showLogin();});
}
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
else init();
})();
