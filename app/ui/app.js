// ── State ──
const state = {
  sessionId: null,
  sessions: [],
  currentSteps: [],       // latest /v1/chat steps
  lastAgentMessage: null, // full /v1/chat response
  deleteMode: false,
  selectedForDelete: new Set(),
};

// ── Init ──
document.addEventListener('DOMContentLoaded', () => {
  initTabs();
  loadSessions();
  initLLMSettings();
});

// ── Tab switching ──
function initTabs() {
  document.querySelectorAll('.tab').forEach(tab => {
    tab.addEventListener('click', () => {
      document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
      document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
      tab.classList.add('active');
      document.getElementById('panel-' + tab.dataset.tab).classList.add('active');
    });
  });
}

// ── Session Management ──
async function loadSessions() {
  try {
    const res = await fetch('/v1/sessions');
    const data = await res.json();
    state.sessions = data.sessions || [];
    renderSessionList();
    if (state.sessions.length > 0 && !state.sessionId) {
      selectSession(state.sessions[0].id);
    }
  } catch (e) {
    console.error('loadSessions', e);
  }
}

function renderSessionList() {
  const container = document.getElementById('session-list-items');
  if (!state.sessions.length) {
    container.innerHTML = '<div class="empty-hint" style="color:inherit;opacity:.4;padding:12px">暂无会话</div>';
    return;
  }
  container.innerHTML = state.sessions.map(s => {
    const active = s.id === state.sessionId ? ' active' : '';
    const statusClass = s.status === 'active' ? 'status-completed' : (s.status === 'aborted' ? 'status-rejected' : '');
    const shortId = s.id.substring(0, 8);
    const time = parseTime(s.updated_at);
    const checked = state.selectedForDelete.has(s.id) ? ' checked' : '';
    const deleteCheckbox = state.deleteMode
      ? `<input type="checkbox" class="session-delete-checkbox" ${checked} data-id="${s.id}">`
      : '';
    return `<div class="session-item${active}${state.deleteMode ? ' delete-mode' : ''}" data-id="${s.id}">
      ${deleteCheckbox}
      <div class="sid">${shortId}… <span class="${statusClass}">[${s.status}]</span></div>
      <div class="meta">${time}</div>
    </div>`;
  }).join('');

  // Bind click handlers for delete mode
  if (state.deleteMode) {
    container.querySelectorAll('.session-delete-checkbox').forEach(cb => {
      cb.addEventListener('click', e => {
        e.stopPropagation();
        toggleSessionCheck(cb.dataset.id, cb.checked);
      });
    });
    container.querySelectorAll('.session-item').forEach(item => {
      item.addEventListener('click', () => {
        const cb = item.querySelector('.session-delete-checkbox');
        if (cb) {
          cb.checked = !cb.checked;
          toggleSessionCheck(item.dataset.id, cb.checked);
        }
      });
    });
  }

  updateDeleteUI();
}

function parseTime(ts) {
  if (!ts) return '';
  if (!/[+\-Z]/.test(ts.slice(-6))) ts += '+00:00';
  return new Date(ts).toLocaleString('zh-CN');
}

async function selectSession(id) {
  state.sessionId = id;
  document.getElementById('session-id-text').textContent = id;
  renderSessionList();
  await loadSessionDetail(id);
  await loadLLMConfig();
}

async function loadSessionDetail(id) {
  try {
    const res = await fetch('/v1/sessions/' + id);
    const data = await res.json();
    state.currentSteps = data.steps || [];
    renderChatHistory(data.messages || []);
    renderStepsTable();
    populateToolResultSteps();
  } catch (e) {
    console.error('loadSessionDetail', e);
  }
}

function newSession() {
  state.sessionId = null;
  state.currentSteps = [];
  state.lastAgentMessage = null;
  document.getElementById('session-id-text').textContent = '(新建中…)';
  document.getElementById('chat-output').innerHTML = '<div class="empty-hint">新建会话已就绪。请发送告警。</div>';
  document.getElementById('steps-tbody').innerHTML = '';
  document.getElementById('steps-empty').style.display = 'block';
  document.getElementById('approval-result').style.display = 'none';
  document.getElementById('tool-result-feedback').className = '';
  document.getElementById('tool-result-feedback').style.display = 'none';
  document.getElementById('command-result').classList.remove('show');
  resetLLMConfigUI();
  renderSessionList();
}

function copySessionId() {
  if (state.sessionId) {
    navigator.clipboard.writeText(state.sessionId).then(() => {
      const el = document.getElementById('session-id-text');
      const orig = el.textContent;
      el.textContent = '已复制!';
      setTimeout(() => el.textContent = orig, 1500);
    });
  }
}

function toggleDeleteMode() {
  state.deleteMode = !state.deleteMode;
  state.selectedForDelete.clear();

  const btn = document.getElementById('btn-delete-mode');
  const bar = document.getElementById('delete-action-bar');
  const newBtn = document.getElementById('btn-new-session');

  if (state.deleteMode) {
    btn.textContent = '退出删除';
    btn.classList.add('active');
    bar.style.display = '';
    newBtn.style.display = 'none';
    // 退出当前选中的 session
    if (state.sessionId) {
      state.sessionId = null;
      document.getElementById('session-id-text').textContent = '(删除模式…)';
      document.getElementById('chat-output').innerHTML = '<div class="empty-hint">删除模式中，请勾选要删除的会话。</div>';
    }
  } else {
    btn.textContent = '删除 Session';
    btn.classList.remove('active');
    bar.style.display = 'none';
    newBtn.style.display = '';
  }
  renderSessionList();
}

function toggleSessionCheck(id, checked) {
  if (checked) {
    state.selectedForDelete.add(id);
  } else {
    state.selectedForDelete.delete(id);
  }
  updateDeleteUI();
}

function updateDeleteUI() {
  const count = document.getElementById('delete-count');
  const btn = document.getElementById('btn-delete-confirm');
  if (count) {
    const n = state.selectedForDelete.size;
    count.textContent = `已选 ${n} 项`;
    btn.disabled = n === 0;
  }
}

async function confirmDeleteSessions() {
  if (state.selectedForDelete.size === 0) return;

  const ids = Array.from(state.selectedForDelete);
  if (!confirm(`确定要删除选中的 ${ids.length} 个会话吗？此操作不可撤销。`)) return;

  let failed = 0;
  for (const id of ids) {
    try {
      const res = await fetch('/v1/sessions/' + encodeURIComponent(id), { method: 'DELETE' });
      if (!res.ok) {
        failed++;
        console.error('删除失败:', id);
      }
    } catch (e) {
      failed++;
      console.error('删除失败:', id, e);
    }
  }

  // 退出删除模式
  state.deleteMode = false;
  state.selectedForDelete.clear();
  const btn = document.getElementById('btn-delete-mode');
  const bar = document.getElementById('delete-action-bar');
  const newBtn = document.getElementById('btn-new-session');
  btn.textContent = '删除 Session';
  btn.classList.remove('active');
  bar.style.display = 'none';
  newBtn.style.display = '';

  await loadSessions();

  if (failed > 0) {
    alert(`删除完成，${failed} 个会话删除失败，请查看控制台。`);
  }
}

function cancelDeleteMode() {
  state.deleteMode = false;
  state.selectedForDelete.clear();
  const btn = document.getElementById('btn-delete-mode');
  const bar = document.getElementById('delete-action-bar');
  const newBtn = document.getElementById('btn-new-session');
  btn.textContent = '删除 Session';
  btn.classList.remove('active');
  bar.style.display = 'none';
  newBtn.style.display = '';
  renderSessionList();
  // 自动选中第一个 session
  if (state.sessions.length > 0 && !state.sessionId) {
    selectSession(state.sessions[0].id);
  }
}

// ── Chat ──
async function sendChat() {
  const message = document.getElementById('chat-message').value.trim();
  if (!message) return;

  const namespace = document.getElementById('chat-namespace').value.trim();
  const environment = document.getElementById('chat-environment').value.trim();
  const ingressNs = document.getElementById('chat-ingress-ns').value.trim() || 'ingress-nginx';

  document.getElementById('btn-send').disabled = true;
  document.getElementById('btn-send').textContent = '发送中…';

  // Show user message immediately
  appendUserMessage(message);

  try {
    const res = await fetch('/v1/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        session_id: state.sessionId || null,
        message: message,
        context: { namespace, environment, ingress_ns: ingressNs },
      }),
    });
    if (!res.ok) {
      const err = await res.json();
      throw new Error(err.detail || res.statusText);
    }
    const data = await res.json();

    // Update state
    state.sessionId = data.session_id;
    state.currentSteps = data.steps || [];
    state.lastAgentMessage = data;
    document.getElementById('session-id-text').textContent = data.session_id;

    // Render
    appendAgentMessage(data);
    renderStepsTable();
    populateToolResultSteps();
    await loadSessions(); // refresh session list

    document.getElementById('chat-message').value = '';
  } catch (e) {
    appendError('Chat 请求失败: ' + e.message);
  } finally {
    document.getElementById('btn-send').disabled = false;
    document.getElementById('btn-send').textContent = '发送';
  }
}

function appendUserMessage(text) {
  const output = document.getElementById('chat-output');
  const div = document.createElement('div');
  div.className = 'user-message';
  div.innerHTML = `<div class="header">You</div><div>${escapeHtml(text)}</div>`;
  output.appendChild(div);
  output.scrollTop = output.scrollHeight;
}

function appendAgentMessage(data) {
  const output = document.getElementById('chat-output');
  const div = document.createElement('div');
  div.className = 'agent-message';
  div.id = 'agent-msg-' + Date.now();

  const sections = data.sections || {};
  const sectionLabels = {
    A: '事件摘要', B: '补充信息', C: '止血建议', D: '证据采集计划',
    E: '决策树', F: '根因候选', G: '修复与改进', H: '执行计划',
  };

  let html = '<div class="header">SRE Agent 诊断报告</div>';
  for (const label of 'ABCDEFGH'.split('')) {
    const content = sections[label] || '';
    if (!content.trim()) continue;
    html += `<div class="section-block">
      <div class="section-label">${label}. ${sectionLabels[label] || ''}</div>
      <div class="section-body">${formatContent(content)}</div>
    </div>`;
  }
  div.innerHTML = html;
  output.appendChild(div);
  output.scrollTop = output.scrollHeight;
}

function appendError(text) {
  const output = document.getElementById('chat-output');
  const div = document.createElement('div');
  div.className = 'user-message';
  div.style.background = '#fef2f2';
  div.style.border = '1px solid #fecaca';
  div.innerHTML = `<div class="header" style="color:var(--danger)">Error</div><div>${escapeHtml(text)}</div>`;
  output.appendChild(div);
  output.scrollTop = output.scrollHeight;
}

function renderChatHistory(messages) {
  const output = document.getElementById('chat-output');
  output.innerHTML = '';
  if (!messages.length) {
    output.innerHTML = '<div class="empty-hint">暂无消息。请发送告警开始诊断。</div>';
    return;
  }
  for (const m of messages) {
    if (m.role === 'user') {
      appendUserMessage(m.content);
    } else if (m.role === 'agent') {
      appendAgentMessage({
        sections: m.sections || {},
        full_response: m.content,
      });
    }
  }
}

// ── Content Formatting ──
function formatContent(text) {
  if (!text) return '';
  let html = escapeHtml(text);

  // Detect code blocks (indented lines with cmd: query: or kubectl/promql/logql)
  html = html.replace(/((?:cmd|query):\s*.+)/g, '<code>$1</code>');
  html = html.replace(/(kubectl\s+[^\n]+)/g, '<code>$1</code>');

  // PromQL/LogQL queries
  html = html.replace(/((?:sum|histogram_quantile|rate|avg)\s*\([^\n]*\)[^\n]*)/g, '<code>$1</code>');
  html = html.replace(/(\{[^}]*\}\s*\|=.*)/g, '<code>$1</code>');

  // [STEP n] blocks
  html = html.replace(/(\[STEP \d+\][^\n]*)/g, '<strong style="color:var(--primary)">$1</strong>');

  // Bold risk levels
  html = html.replace(/【([^】]+)】/g, '<strong>【$1】</strong>');

  return html;
}

function escapeHtml(text) {
  const div = document.createElement('div');
  div.textContent = text;
  return div.innerHTML;
}

function copyCmd(btn) {
  const code = btn.parentElement.querySelector('code');
  if (!code) return;
  navigator.clipboard.writeText(code.textContent).then(() => {
    btn.textContent = '✓';
    btn.classList.add('copied');
    setTimeout(() => {
      btn.textContent = '⎘';
      btn.classList.remove('copied');
    }, 1500);
  });
}

// ── Steps Table ──
function renderStepsTable() {
  const tbody = document.getElementById('steps-tbody');
  const empty = document.getElementById('steps-empty');
  const table = document.getElementById('steps-table');

  if (!state.currentSteps.length) {
    tbody.innerHTML = '';
    empty.style.display = 'block';
    table.style.display = 'none';
    document.getElementById('resolution-banner').style.display = 'none';
    return;
  }
  empty.style.display = 'none';
  table.style.display = '';

  tbody.innerHTML = state.currentSteps.map(s => {
    const cmdOrQuery = s.cmd || s.query || '';
    const riskClass = 'risk-' + (s.risk || 'low');
    const statusClass = 'status-' + (s.status || 'pending');
    const result = s.result || null;
    let resultHtml = '';
    if (result && result.exit_code !== undefined) {
      const ok = result.exit_code === 0;
      const badgeClass = ok ? 'result-ok' : 'result-fail';
      const label = ok ? 'exit 0' : ('exit ' + result.exit_code);
      const stdoutPreview = (result.stdout || result.stderr || '').substring(0, 100);
      resultHtml = `<span class="result-badge ${badgeClass}" title="${escapeHtml(stdoutPreview)}" onclick="event.stopPropagation();toggleResultRow(this)">${label} ▾</span>`;
    } else if (s.status === 'completed' || s.status === 'failed') {
      resultHtml = '<span class="result-badge result-none">无输出</span>';
    } else {
      resultHtml = '<span class="result-pending">—</span>';
    }
    const resultDetail = result ? JSON.stringify(result, null, 2) : '';

    return `<tr class="step-row" data-step="${s.step_number}" data-result-detail="${escapeHtml(resultDetail)}">
      <td><input type="checkbox" class="step-checkbox" data-step="${s.step_number}" ${s.status === 'approved' ? 'checked' : ''}></td>
      <td>${s.step_number}</td>
      <td>${escapeHtml(s.type || '')}</td>
      <td>${escapeHtml(s.tool || '')}</td>
      <td class="${riskClass}">${escapeHtml(s.risk || '')}</td>
      <td>${escapeHtml(s.scope || '')}</td>
      <td class="cmd-cell"><div class="cmd-wrapper"><code>${escapeHtml(cmdOrQuery)}</code>${cmdOrQuery ? `<button class="btn-copy-cmd" onclick="event.stopPropagation();copyCmd(this)" title="复制">&#x2398;</button>` : ''}</div></td>
      <td>${escapeHtml((s.success_criteria || '').substring(0, 80))}${(s.success_criteria || '').length > 80 ? '…' : ''}</td>
      <td>${escapeHtml((s.rollback || 'none').substring(0, 60))}${(s.rollback || '').length > 60 ? '…' : ''}</td>
      <td class="${statusClass}">${escapeHtml(s.status || 'pending')}</td>
      <td class="result-cell">${resultHtml}</td>
    </tr>`;
  }).join('');

  renderResolutionBanner();
}

function toggleResultRow(el) {
  const row = el.closest('tr');
  const stepNum = row.dataset.step;
  const existing = row.nextElementSibling;
  if (existing && existing.classList.contains('result-detail-row')) {
    existing.remove();
    el.textContent = el.textContent.replace('▴', '▾');
    return;
  }
  el.textContent = el.textContent.replace('▾', '▴');
  const detail = row.dataset.resultDetail || '';
  let detailHtml = '';
  try {
    const obj = JSON.parse(detail);
    detailHtml = formatResultDetail(obj);
  } catch (_) {
    detailHtml = '<pre>' + escapeHtml(detail) + '</pre>';
  }
  const detailRow = document.createElement('tr');
  detailRow.className = 'result-detail-row';
  detailRow.innerHTML = `<td colspan="11"><div class="result-detail-content">${detailHtml}</div></td>`;
  row.after(detailRow);
}

function formatResultDetail(result) {
  if (!result) return '<em>无执行结果</em>';
  let html = '';
  if (result.exit_code !== undefined) {
    const ok = result.exit_code === 0;
    html += `<div class="result-field"><strong>Exit Code:</strong> <span class="${ok ? 'status-completed' : 'status-failed'}">${result.exit_code}</span></div>`;
  }
  if (result.stdout) {
    html += `<div class="result-field"><strong>stdout:</strong><pre>${escapeHtml(result.stdout)}</pre></div>`;
  }
  if (result.stderr) {
    html += `<div class="result-field"><strong>stderr:</strong><pre class="result-stderr">${escapeHtml(result.stderr)}</pre></div>`;
  }
  if (result.error) {
    html += `<div class="result-field"><strong>Error:</strong> <span class="status-failed">${escapeHtml(result.error)}</span></div>`;
  }
  if (result.summary) {
    html += `<div class="result-field"><strong>Summary:</strong> <pre>${escapeHtml(JSON.stringify(result.summary, null, 2))}</pre></div>`;
  }
  if (result.executed_at || result.received_at) {
    html += `<div class="result-field"><strong>Time:</strong> ${escapeHtml(result.executed_at || result.received_at)}</div>`;
  }
  return html;
}

function renderResolutionBanner() {
  const banner = document.getElementById('resolution-banner');
  const steps = state.currentSteps;
  if (!steps.length) {
    banner.style.display = 'none';
    return;
  }

  const total = steps.length;
  const completed = steps.filter(s => s.status === 'completed').length;
  const failed = steps.filter(s => s.status === 'failed').length;
  const pending = steps.filter(s => s.status === 'pending' || s.status === 'approved').length;
  const rejected = steps.filter(s => s.status === 'rejected').length;

  let cssClass = 'banner-info';
  let icon = '⏳';
  let title = '诊断进行中';
  let detail = `已完成 ${completed}/${total} 个步骤`;

  if (total > 0 && failed === 0 && pending === 0 && rejected === 0) {
    cssClass = 'banner-resolved';
    icon = '✅';
    title = '诊断通过 — 问题已解决';
    detail = `全部 ${completed} 个步骤执行成功，exit_code=0`;
  } else if (failed > 0) {
    cssClass = 'banner-failed';
    icon = '❌';
    title = '发现问题 — 需要进一步排查';
    detail = `${failed} 个步骤执行失败，${completed} 个成功，${pending} 个待执行`;
    const failedSteps = steps.filter(s => s.status === 'failed').map(s => 'Step ' + s.step_number).join(', ');
    detail += `。失败步骤: ${failedSteps}`;
  } else if (rejected > 0 && completed === 0 && failed === 0) {
    cssClass = 'banner-rejected';
    icon = '🚫';
    title = '步骤已被拒绝';
    detail = `${rejected} 个步骤被拒绝，未执行任何操作`;
  }

  banner.style.display = 'block';
  banner.className = 'resolution-banner ' + cssClass;
  banner.innerHTML = `<span class="banner-icon">${icon}</span><div><strong>${title}</strong><p>${detail}</p></div>`;
}

function selectAllSteps() {
  document.querySelectorAll('.step-checkbox').forEach(cb => cb.checked = true);
}

function deselectAllSteps() {
  document.querySelectorAll('.step-checkbox').forEach(cb => cb.checked = false);
}

function toggleAllSteps(el) {
  document.querySelectorAll('.step-checkbox').forEach(cb => cb.checked = el.checked);
}

function getSelectedSteps() {
  const checked = [];
  document.querySelectorAll('.step-checkbox:checked').forEach(cb => {
    checked.push(parseInt(cb.dataset.step));
  });
  return checked.sort((a, b) => a - b);
}

// ── Approve / Reject ──
async function approveSteps() {
  if (!state.sessionId) { alert('请先选择一个 Session'); return; }
  const selected = getSelectedSteps();
  if (!selected.length) { alert('请至少勾选一个步骤'); return; }

  const ticket = document.getElementById('approve-ticket').value.trim();
  const reason = document.getElementById('approve-reason').value.trim();

  let cmd = '/approve steps=' + selected.join(',');
  if (ticket) cmd += ' ticket=' + ticket;
  if (reason) cmd += ' reason="' + reason + '"';

  await executeCommand(cmd);
}

async function rejectSteps() {
  if (!state.sessionId) { alert('请先选择一个 Session'); return; }
  const selected = getSelectedSteps();
  if (!selected.length) { alert('请至少勾选一个步骤'); return; }
  await executeCommand('/reject steps=' + selected.join(',') + ' reason="用户拒绝"');
}

async function executeCommand(cmd) {
  try {
    const res = await fetch('/v1/command', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: state.sessionId, command: cmd }),
    });

    if (!res.ok) {
      let errMsg = `HTTP ${res.status}`;
      try {
        const err = await res.json();
        errMsg = err.detail || errMsg;
      } catch (_) {
        const text = await res.text();
        errMsg = text.substring(0, 200) || errMsg;
      }
      throw new Error(errMsg);
    }

    const data = await res.json();

    if (data.action === 'approve') {
      // Show approval result
      const resultDiv = document.getElementById('approval-result');
      resultDiv.style.display = 'block';
      document.getElementById('approval-events').textContent = JSON.stringify(data.events, null, 2);
      document.getElementById('approval-manifest').textContent = data.message || '';

      // Update step statuses in state
      if (data.execution_plan) {
        for (const ep of data.execution_plan) {
          const existing = state.currentSteps.find(s => s.step_number === ep.step_number);
          if (existing) {
            existing.status = ep.status;
            if (ep.result) existing.result = ep.result;
          }
        }
        renderStepsTable();
        populateToolResultSteps();
      }
      // Reload from API to get full results
      await loadSessionDetail(state.sessionId);
    } else if (data.action === 'reject') {
      alert(data.message || '已拒绝');
      await loadSessionDetail(state.sessionId);
    } else if (data.action === 'policy_show' || data.action === 'policy_set') {
      const resultDiv = document.getElementById('command-result');
      resultDiv.classList.add('show');
      resultDiv.textContent = JSON.stringify(data.parsed || data.message, null, 2);
    } else {
      // pause, resume, abort
      alert(data.message || data.action);
      await loadSessions();
    }

    return data;
  } catch (e) {
    alert('Command 失败: ' + e.message);
  }
}

// ── Tool Result ──
function populateToolResultSteps() {
  const select = document.getElementById('tool-result-step');
  select.innerHTML = '<option value="">-- 选择 Step --</option>';
  for (const s of state.currentSteps) {
    if (s.status === 'approved' || s.status === 'completed' || s.status === 'failed') {
      const label = `Step ${s.step_number} [${s.status}] ${(s.cmd || s.query || '').substring(0, 60)}`;
      select.innerHTML += `<option value="${s.step_number}">${escapeHtml(label)}</option>`;
    }
  }
}

async function submitToolResult() {
  if (!state.sessionId) { alert('请先选择一个 Session'); return; }
  const stepNum = parseInt(document.getElementById('tool-result-step').value);
  if (!stepNum) { alert('请选择一个 Step'); return; }

  const exitCode = parseInt(document.getElementById('tool-result-exit-code').value) || 0;
  const stdout = document.getElementById('tool-result-stdout').value;
  const stderr = document.getElementById('tool-result-stderr').value;

  const feedback = document.getElementById('tool-result-feedback');
  feedback.className = '';
  feedback.style.display = 'none';

  try {
    const res = await fetch('/v1/tool_result', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        session_id: state.sessionId,
        step: stepNum,
        exit_code: exitCode,
        stdout: stdout,
        stderr: stderr,
      }),
    });
    const data = await res.json();

    feedback.className = 'success';
    feedback.style.display = 'block';
    feedback.textContent = `Step ${stepNum} 结果已提交。post_check 决策: ${data.observation || ''}`;

    // If there's a next round response, append it to chat
    if (data.next_round) {
      state.currentSteps = data.next_round.steps || [];
      state.lastAgentMessage = data.next_round;
      appendAgentMessage(data.next_round);
      renderStepsTable();
      populateToolResultSteps();

      // Switch to chat tab to show the new response
      document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
      document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
      document.querySelector('[data-tab="chat"]').classList.add('active');
      document.getElementById('panel-chat').classList.add('active');
    }

    // Update step status and refresh
    await loadSessionDetail(state.sessionId);
  } catch (e) {
    feedback.className = 'error';
    feedback.style.display = 'block';
    feedback.textContent = 'Tool Result 提交失败: ' + e.message;
  }
}

// ── Command Panel ──
async function sendCommand() {
  if (!state.sessionId) { alert('请先选择一个 Session'); return; }
  const cmd = document.getElementById('command-input').value.trim();
  if (!cmd) return;

  const resultDiv = document.getElementById('command-result');
  try {
    const res = await fetch('/v1/command', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: state.sessionId, command: cmd }),
    });

    if (!res.ok) {
      let errMsg = `HTTP ${res.status}`;
      try {
        const err = await res.json();
        errMsg = err.detail || errMsg;
      } catch (_) {
        const text = await res.text();
        errMsg = text.substring(0, 200) || errMsg;
      }
      throw new Error(errMsg);
    }

    const data = await res.json();

    resultDiv.classList.add('show');
    resultDiv.textContent = JSON.stringify(data, null, 2);

    // If policy was changed, reload session
    if (data.action === 'policy_set' || data.action === 'policy_show') {
      // keep showing result
    }
    if (data.action === 'pause' || data.action === 'resume' || data.action === 'abort') {
      await loadSessions();
    }

    document.getElementById('command-input').value = '';
  } catch (e) {
    resultDiv.classList.add('show');
    resultDiv.textContent = 'Error: ' + e.message;
  }
}

// ── LLM Settings ──
const PROVIDER_DEFAULTS = {
  local:    { baseUrl: '',                         model: '' },
  deepseek: { baseUrl: 'https://api.deepseek.com/v1', model: 'deepseek-chat' },
  openai:   { baseUrl: 'https://api.openai.com/v1',   model: 'gpt-4o-mini' },
};

function initLLMSettings() {
  const providerSelect = document.getElementById('llm-provider');
  providerSelect.addEventListener('change', () => {
    const provider = providerSelect.value;
    const defaults = PROVIDER_DEFAULTS[provider] || {};
    const baseUrlEl = document.getElementById('llm-base-url');
    const modelEl = document.getElementById('llm-model');

    // Auto-fill defaults unless user has typed a custom value
    if (!baseUrlEl.dataset.userEdited) {
      baseUrlEl.value = defaults.baseUrl || '';
      baseUrlEl.placeholder = defaults.baseUrl || '自定义 Base URL';
    }
    if (!modelEl.dataset.userEdited) {
      modelEl.value = defaults.model || '';
      modelEl.placeholder = defaults.model || '模型名';
    }

    // Toggle api key field
    const keyField = document.getElementById('llm-api-key');
    if (provider === 'local') {
      keyField.disabled = true;
      keyField.placeholder = 'local 无需 API Key';
    } else {
      keyField.disabled = false;
      keyField.placeholder = 'sk-...';
    }
  });

  // Track manual edits
  document.getElementById('llm-base-url').addEventListener('input', function () {
    this.dataset.userEdited = this.value.trim() ? '1' : '';
  });
  document.getElementById('llm-model').addEventListener('input', function () {
    this.dataset.userEdited = this.value.trim() ? '1' : '';
  });
}

function resetLLMConfigUI() {
  document.getElementById('llm-provider').value = 'local';
  document.getElementById('llm-base-url').value = '';
  document.getElementById('llm-base-url').dataset.userEdited = '';
  document.getElementById('llm-api-key').value = '';
  document.getElementById('llm-api-key').disabled = true;
  document.getElementById('llm-api-key').placeholder = 'local 无需 API Key';
  document.getElementById('llm-model').value = '';
  document.getElementById('llm-model').dataset.userEdited = '';
  document.getElementById('llm-key-status').textContent = '';
  document.getElementById('llm-key-status').className = 'key-status';
  document.getElementById('llm-feedback').textContent = '';
  document.getElementById('llm-feedback').className = 'settings-feedback';
}

async function loadLLMConfig() {
  if (!state.sessionId) { resetLLMConfigUI(); return; }

  try {
    const res = await fetch('/v1/llm/config?session_id=' + encodeURIComponent(state.sessionId));
    if (!res.ok) { resetLLMConfigUI(); return; }
    const data = await res.json();

    document.getElementById('llm-provider').value = data.provider || 'local';
    document.getElementById('llm-base-url').value = data.base_url || '';
    document.getElementById('llm-base-url').dataset.userEdited = data.base_url ? '1' : '';
    document.getElementById('llm-model').value = data.model || '';
    document.getElementById('llm-model').dataset.userEdited = data.model ? '1' : '';

    // Key status
    const keyStatus = document.getElementById('llm-key-status');
    if (data.has_api_key) {
      keyStatus.textContent = 'API Key 已设置（仅内存）';
      keyStatus.className = 'key-status has-key';
    } else {
      keyStatus.textContent = data.provider !== 'local' ? '未设置 API Key' : '';
      keyStatus.className = 'key-status';
    }

    // Toggle key field
    const keyField = document.getElementById('llm-api-key');
    if (data.provider === 'local') {
      keyField.disabled = true;
      keyField.placeholder = 'local 无需 API Key';
    } else {
      keyField.disabled = false;
      keyField.placeholder = 'sk-...';
    }

    document.getElementById('llm-feedback').textContent = '';
    document.getElementById('llm-feedback').className = 'settings-feedback';
  } catch (e) {
    console.error('loadLLMConfig', e);
  }
}

async function saveLLMConfig() {
  if (!state.sessionId) { alert('请先创建一个 Session（发送一条消息即可自动创建）'); return; }

  const provider = document.getElementById('llm-provider').value;
  const baseUrl = document.getElementById('llm-base-url').value.trim();
  const apiKey = document.getElementById('llm-api-key').value.trim();
  const model = document.getElementById('llm-model').value.trim();

  const feedback = document.getElementById('llm-feedback');

  try {
    const body = {
      session_id: state.sessionId,
      provider: provider,
      base_url: baseUrl,
      model: model,
    };
    if (apiKey) { body.api_key = apiKey; }

    const res = await fetch('/v1/llm/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      const err = await res.json();
      throw new Error(err.detail || res.statusText);
    }
    const data = await res.json();

    // Update UI
    document.getElementById('llm-key-status').textContent = data.has_api_key ? 'API Key 已设置（仅内存）' : '';
    document.getElementById('llm-key-status').className = data.has_api_key ? 'key-status has-key' : 'key-status';

    // Clear key field after save (don't show it)
    document.getElementById('llm-api-key').value = '';

    feedback.textContent = '配置已保存' + (data.has_api_key ? '（含 API Key）' : '');
    feedback.className = 'settings-feedback success';
    setTimeout(() => { feedback.textContent = ''; feedback.className = 'settings-feedback'; }, 3000);
  } catch (e) {
    feedback.textContent = '保存失败: ' + e.message;
    feedback.className = 'settings-feedback error';
  }
}

async function clearAPIKey() {
  if (!state.sessionId) return;

  const feedback = document.getElementById('llm-feedback');
  try {
    const provider = document.getElementById('llm-provider').value;
    const baseUrl = document.getElementById('llm-base-url').value.trim();
    const model = document.getElementById('llm-model').value.trim();

    const res = await fetch('/v1/llm/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        session_id: state.sessionId,
        provider: provider,
        base_url: baseUrl,
        model: model,
        api_key: '',
      }),
    });
    if (!res.ok) {
      const err = await res.json();
      throw new Error(err.detail || res.statusText);
    }

    document.getElementById('llm-api-key').value = '';
    document.getElementById('llm-key-status').textContent = 'API Key 已清除';
    document.getElementById('llm-key-status').className = 'key-status';

    feedback.textContent = 'API Key 已清除';
    feedback.className = 'settings-feedback success';
    setTimeout(() => { feedback.textContent = ''; feedback.className = 'settings-feedback'; }, 3000);
  } catch (e) {
    feedback.textContent = '清除失败: ' + e.message;
    feedback.className = 'settings-feedback error';
  }
}
