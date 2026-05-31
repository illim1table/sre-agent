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
  initSettings();
  loadReActDefaults();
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
    await loadSessionPolicy();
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

function getChatMode() {
  const execMode = document.querySelector('input[name="exec-mode"]:checked')?.value || 'llm';
  if (execMode === 'template') return 'template';
  const reactSettings = loadReActSettings();
  return reactSettings.enabled ? 'react' : 'llm';
}

function updateChatModeIndicator() {
  const indicator = document.getElementById('chat-mode-indicator');
  if (!indicator) return;
  const mode = getChatMode();
  if (mode === 'template') {
    indicator.textContent = '模板匹配';
    indicator.style.color = '#6b7280';
  } else if (mode === 'react') {
    indicator.textContent = 'LLM + ReAct';
    indicator.style.color = '#2563eb';
  } else {
    indicator.textContent = 'LLM 推理';
    indicator.style.color = '#7c3aed';
  }
}

async function sendChat() {
  const mode = getChatMode();
  if (mode === 'react') {
    await sendReactChat();
  } else {
    await sendOneShotChat();
  }
}

async function sendOneShotChat() {
  const message = document.getElementById('chat-message').value.trim();
  if (!message) return;

  if (!confirm('确定要发送此诊断请求吗？')) return;

  const namespace = document.getElementById('chat-namespace').value.trim();
  const environment = document.getElementById('chat-environment').value.trim();
  const ingressNs = document.getElementById('chat-ingress-ns').value.trim() || 'ingress-nginx';

  document.getElementById('btn-send').disabled = true;
  document.getElementById('btn-send').textContent = '发送中…';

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

    state.sessionId = data.session_id;
    state.currentSteps = data.steps || [];
    state.lastAgentMessage = data;
    document.getElementById('session-id-text').textContent = data.session_id;

    appendAgentMessage(data);
    renderStepsTable();
    populateToolResultSteps();
    await loadSessions();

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

  if (!confirm(`确定要批准并执行选中的 ${selected.length} 个步骤吗？`)) return;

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

  if (!confirm(`确定要拒绝选中的 ${selected.length} 个步骤吗？`)) return;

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

  if (!confirm(`确定要提交 Step ${stepNum} 的执行结果吗？`)) return;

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

  if (!confirm(`确定要执行命令 "${cmd}" 吗？`)) return;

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

// ── Settings ──

// ═══ Constants ═══

const PROVIDER_DEFAULTS = {
  deepseek: { baseUrl: 'https://api.deepseek.com/v1', model: 'deepseek-chat' },
  openai:   { baseUrl: 'https://api.openai.com/v1',   model: 'gpt-4o-mini' },
};

const POLICY_DEFAULTS = {
  blastRadius: 'single-deployment',
  allowedActions: ['read'],
  approvalRequired: ['scale', 'rollout_restart', 'rollout_undo', 'patch', 'apply', 'cordon', 'drain', 'delete', 'restart'],
  dryRunPreferred: true,
};

const REACT_DEFAULTS = {
  enabled: false,
  autoRead: true,
  maxIter: 10,
};

// ═══ Init ═══

function initSettings() {
  // ── Restore execution mode from localStorage (survives page refresh) ──
  const reactSettings = loadReActSettings();
  if (reactSettings.execMode) {
    const radio = document.querySelector(`input[name="exec-mode"][value="${reactSettings.execMode}"]`);
    if (radio) radio.checked = true;
  }

  // ── Apply execution mode UI state ──
  onExecModeChange();

  // ── Restore LLM config from localStorage ──
  const llmConfig = loadLLMConfig();
  if (llmConfig.provider) {
    document.getElementById('llm-provider').value = llmConfig.provider;
  }
  if (llmConfig.baseUrl) {
    const baseUrlEl = document.getElementById('llm-base-url');
    baseUrlEl.value = llmConfig.baseUrl;
    baseUrlEl.dataset.userEdited = '1';
  }
  if (llmConfig.model) {
    const modelEl = document.getElementById('llm-model');
    modelEl.value = llmConfig.model;
    modelEl.dataset.userEdited = '1';
  }
  if (llmConfig.apiKey) {
    document.getElementById('llm-api-key').value = llmConfig.apiKey;
  }

  // ── LLM Provider dropdown ──
  const providerSelect = document.getElementById('llm-provider');
  providerSelect.addEventListener('change', () => {
    const provider = providerSelect.value;
    const defaults = PROVIDER_DEFAULTS[provider] || {};
    const baseUrlEl = document.getElementById('llm-base-url');
    const modelEl = document.getElementById('llm-model');

    if (!baseUrlEl.dataset.userEdited) {
      baseUrlEl.value = defaults.baseUrl || '';
      baseUrlEl.placeholder = defaults.baseUrl || '自定义 Base URL';
    }
    if (!modelEl.dataset.userEdited) {
      modelEl.value = defaults.model || '';
      modelEl.placeholder = defaults.model || '模型名';
    }

    const keyField = document.getElementById('llm-api-key');
    keyField.disabled = false;
    keyField.placeholder = 'sk-...';
    saveLLMConfig();
  });

  document.getElementById('llm-base-url').addEventListener('input', function () {
    this.dataset.userEdited = this.value.trim() ? '1' : '';
    saveLLMConfig();
  });
  document.getElementById('llm-model').addEventListener('input', function () {
    this.dataset.userEdited = this.value.trim() ? '1' : '';
    saveLLMConfig();
  });

  document.getElementById('llm-api-key').addEventListener('input', function () {
    saveLLMConfig();
  });

  // ── ReAct Settings from localStorage ──
  // reactSettings already loaded above; re-use to avoid duplicate const
  document.getElementById('react-enabled').checked = reactSettings.enabled;
  document.getElementById('react-default-auto-read').checked = reactSettings.autoRead;
  document.getElementById('react-default-max-iter').value = reactSettings.maxIter;

  // Apply initial disabled state based on current exec mode
  const initialExecMode = document.querySelector('input[name="exec-mode"]:checked')?.value || 'template';
  if (initialExecMode === 'template') {
    document.getElementById('react-enabled').disabled = true;
    document.getElementById('react-enabled').checked = false;
    document.getElementById('react-disabled-hint').style.display = '';
    const toggleLabel = document.getElementById('react-toggle-label');
    toggleLabel.style.opacity = '0.45';
    toggleLabel.style.pointerEvents = 'none';
    document.getElementById('react-settings-body').style.display = 'none';
  }
  onReactEnabledChange();
  updateReActTabVisibility();

  // ── Listen for ReAct setting changes ──
  document.getElementById('react-enabled').addEventListener('change', () => {
    onReactEnabledChange();
    saveReActSettings();
  });
  document.getElementById('react-default-auto-read').addEventListener('change', () => saveReActSettings());
  document.getElementById('react-default-max-iter').addEventListener('change', () => saveReActSettings());

  // ── Policy init ──
  loadPolicyUI();
}

// ═══ Execution Mode ═══

function onExecModeChange() {
  const mode = document.querySelector('input[name="exec-mode"]:checked')?.value || 'llm';
  const llmCard = document.getElementById('settings-card-llm');
  const optionTemplate = document.getElementById('mode-option-template');
  const optionLLM = document.getElementById('mode-option-llm');
  const reactCheckbox = document.getElementById('react-enabled');
  const reactHint = document.getElementById('react-disabled-hint');
  const reactToggleLabel = document.getElementById('react-toggle-label');

  if (mode === 'template') {
    llmCard.classList.add('section-disabled');
    optionTemplate.classList.add('active');
    optionLLM.classList.remove('active');
    document.getElementById('llm-provider').value = 'deepseek';
    document.getElementById('llm-api-key').disabled = true;
    document.getElementById('llm-api-key').placeholder = '模板模式无需 API Key';
    // Disable ReAct toggle
    reactCheckbox.disabled = true;
    reactCheckbox.checked = false;
    reactHint.style.display = '';
    reactToggleLabel.style.opacity = '0.45';
    reactToggleLabel.style.pointerEvents = 'none';
    document.getElementById('react-settings-body').style.display = 'none';
  } else {
    llmCard.classList.remove('section-disabled');
    optionLLM.classList.add('active');
    optionTemplate.classList.remove('active');
    document.getElementById('llm-api-key').disabled = false;
    document.getElementById('llm-api-key').placeholder = 'sk-...';

    // Restore LLM config from localStorage (survives template→llm switch)
    const llmConfig = loadLLMConfig();
    if (llmConfig.provider) {
      document.getElementById('llm-provider').value = llmConfig.provider;
    }
    if (llmConfig.baseUrl) {
      const baseEl = document.getElementById('llm-base-url');
      baseEl.value = llmConfig.baseUrl;
      baseEl.dataset.userEdited = '1';
    }
    if (llmConfig.model) {
      const modelEl = document.getElementById('llm-model');
      modelEl.value = llmConfig.model;
      modelEl.dataset.userEdited = '1';
    }
    if (llmConfig.apiKey) {
      document.getElementById('llm-api-key').value = llmConfig.apiKey;
    }

    // Enable ReAct toggle
    reactCheckbox.disabled = false;
    reactHint.style.display = 'none';
    reactToggleLabel.style.opacity = '';
    reactToggleLabel.style.pointerEvents = '';
    onReactEnabledChange();
  }
  updateChatModeIndicator();
  updateReActTabVisibility();

  // Persist exec mode to localStorage so it survives page refresh
  try {
    const settings = loadReActSettings();
    settings.execMode = mode;
    localStorage.setItem('sre-agent-react-settings', JSON.stringify(settings));
  } catch (_) {}
}

// ═══ LLM Provider (existing logic, unchanged) ═══

function resetLLMConfigUI() {
  document.getElementById('llm-provider').value = 'deepseek';
  document.getElementById('llm-base-url').value = '';
  document.getElementById('llm-base-url').dataset.userEdited = '';
  document.getElementById('llm-api-key').value = '';
  document.getElementById('llm-api-key').disabled = true;
  document.getElementById('llm-api-key').placeholder = '模板模式无需 API Key';
  document.getElementById('llm-model').value = '';
  document.getElementById('llm-model').dataset.userEdited = '';
  document.getElementById('llm-key-status').textContent = '';
  document.getElementById('llm-key-status').className = 'key-status';
  document.getElementById('llm-feedback').textContent = '';
  document.getElementById('llm-feedback').className = 'settings-feedback';
  saveLLMConfig();
}

async function loadLLMConfig() {
  if (!state.sessionId) { resetLLMConfigUI(); return; }

  try {
    const res = await fetch('/v1/llm/config?session_id=' + encodeURIComponent(state.sessionId));
    if (!res.ok) { resetLLMConfigUI(); return; }
    const data = await res.json();

    document.getElementById('llm-provider').value = data.provider || 'deepseek';
    document.getElementById('llm-base-url').value = data.base_url || '';
    document.getElementById('llm-base-url').dataset.userEdited = data.base_url ? '1' : '';
    document.getElementById('llm-model').value = data.model || '';
    document.getElementById('llm-model').dataset.userEdited = data.model ? '1' : '';

    // Update execution mode radio — always LLM if we have a saved config
    document.querySelector('input[name="exec-mode"][value="llm"]').checked = true;
    onExecModeChange();

    const keyStatus = document.getElementById('llm-key-status');
    if (data.has_api_key) {
      keyStatus.textContent = 'API Key 已设置（仅内存）';
      keyStatus.className = 'key-status has-key';
    } else {
      keyStatus.textContent = '未设置 API Key';
      keyStatus.className = 'key-status';
    }

    const keyField = document.getElementById('llm-api-key');
    keyField.disabled = false;
    keyField.placeholder = 'sk-...';

    document.getElementById('llm-feedback').textContent = '';
    document.getElementById('llm-feedback').className = 'settings-feedback';
  } catch (e) {
    console.error('loadLLMConfig', e);
  }
}

async function saveLLMConfig() {
  if (!state.sessionId) { alert('请先创建一个 Session（发送一条消息即可自动创建）'); return; }

  if (!confirm('确定要保存 LLM 配置吗？')) return;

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

    document.getElementById('llm-key-status').textContent = data.has_api_key ? 'API Key 已设置（仅内存）' : '';
    document.getElementById('llm-key-status').className = data.has_api_key ? 'key-status has-key' : 'key-status';
    document.getElementById('llm-api-key').value = '';

    // Update execution mode — always LLM after saving config
    document.querySelector('input[name="exec-mode"][value="llm"]').checked = true;
    onExecModeChange();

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
    saveLLMConfig();

    feedback.textContent = 'API Key 已清除';
    feedback.className = 'settings-feedback success';
    setTimeout(() => { feedback.textContent = ''; feedback.className = 'settings-feedback'; }, 3000);
  } catch (e) {
    feedback.textContent = '清除失败: ' + e.message;
    feedback.className = 'settings-feedback error';
  }
}

// ═══ ReAct Settings (localStorage) ═══

function loadReActSettings() {
  try {
    const raw = localStorage.getItem('sre-agent-react-settings');
    if (raw) {
      const parsed = JSON.parse(raw);
      return { ...REACT_DEFAULTS, ...parsed };
    }
  } catch (_) {}
  return { ...REACT_DEFAULTS };
}

function saveReActSettings() {
  const settings = loadReActSettings();
  settings.enabled = document.getElementById('react-enabled').checked;
  settings.autoRead = document.getElementById('react-default-auto-read').checked;
  settings.maxIter = parseInt(document.getElementById('react-default-max-iter').value) || 10;
  try {
    localStorage.setItem('sre-agent-react-settings', JSON.stringify(settings));
  } catch (_) {}
  updateChatModeIndicator();
}

// ═══ LLM Config Persistence (localStorage) ═══

const LLM_CONFIG_DEFAULTS = {
  provider: '',
  baseUrl: '',
  model: '',
  apiKey: '',
};

function loadLLMConfig() {
  try {
    const raw = localStorage.getItem('sre-agent-llm-config');
    if (raw) {
      return { ...LLM_CONFIG_DEFAULTS, ...JSON.parse(raw) };
    }
  } catch (_) {}
  return { ...LLM_CONFIG_DEFAULTS };
}

function saveLLMConfig() {
  const config = {
    provider: document.getElementById('llm-provider').value,
    baseUrl: document.getElementById('llm-base-url').value.trim(),
    model: document.getElementById('llm-model').value.trim(),
    apiKey: document.getElementById('llm-api-key').value.trim(),
  };
  try {
    localStorage.setItem('sre-agent-llm-config', JSON.stringify(config));
  } catch (_) {}
}

function onReactEnabledChange() {
  const enabled = document.getElementById('react-enabled').checked;
  const body = document.getElementById('react-settings-body');
  if (enabled) {
    body.style.display = '';
  } else {
    body.style.display = 'none';
  }
  updateChatModeIndicator();
  updateReActTabVisibility();
}

function loadReActDefaults() {
  updateChatModeIndicator();
  updateReActTabVisibility();
}

function updateReActTabVisibility() {
  const execMode = document.querySelector('input[name="exec-mode"]:checked')?.value || 'template';
  const reactEnabled = document.getElementById('react-enabled').checked;
  const shouldShow = execMode === 'llm' && reactEnabled;
  const reactTab = document.querySelector('[data-tab="react-trace"]');
  if (reactTab) {
    reactTab.style.display = shouldShow ? '' : 'none';
  }
  // If ReAct Trace tab is currently active but should be hidden, switch to Chat
  if (!shouldShow && document.getElementById('panel-react-trace').classList.contains('active')) {
    switchToTab('chat');
  }
}

// ═══ Safety Policy UI ═══

function togglePolicyTag(el, group) {
  el.classList.toggle('active');
}

function getPolicyTags(prefix) {
  const tags = document.querySelectorAll(`#policy-${prefix}-tags .policy-tag.active`);
  return Array.from(tags).map(t => t.dataset.action);
}

function setPolicyTags(prefix, actions) {
  const tags = document.querySelectorAll(`#policy-${prefix}-tags .policy-tag`);
  tags.forEach(t => {
    if (actions.includes(t.dataset.action)) {
      t.classList.add('active');
    } else {
      t.classList.remove('active');
    }
  });
}

function loadPolicyUI() {
  // Start with defaults — actual session policy is loaded via loadSessionPolicy()
  document.getElementById('policy-blast-radius').value = POLICY_DEFAULTS.blastRadius;
  document.getElementById('policy-dry-run').checked = POLICY_DEFAULTS.dryRunPreferred;
  setPolicyTags('allowed', POLICY_DEFAULTS.allowedActions);
  setPolicyTags('approval', POLICY_DEFAULTS.approvalRequired);
}

async function loadSessionPolicy() {
  if (!state.sessionId) { loadPolicyUI(); return; }
  try {
    const res = await fetch('/v1/command', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: state.sessionId, command: '/policy show' }),
    });
    if (!res.ok) { loadPolicyUI(); return; }
    const data = await res.json();
    const parsed = data.parsed || {};

    if (parsed.max_blast_radius) {
      document.getElementById('policy-blast-radius').value = parsed.max_blast_radius;
    }
    if (parsed.allowed_actions) {
      setPolicyTags('allowed', parsed.allowed_actions);
    }
    if (parsed.approval_required) {
      setPolicyTags('approval', parsed.approval_required);
    }
    if (parsed.dry_run_preferred !== undefined) {
      document.getElementById('policy-dry-run').checked = parsed.dry_run_preferred;
    }
  } catch (e) {
    console.error('loadSessionPolicy', e);
  }
}

async function savePolicySettings() {
  if (!state.sessionId) {
    alert('请先创建一个 Session（发送一条消息即可自动创建）');
    return;
  }

  if (!confirm('确定要保存安全策略吗？此修改将立即生效。')) return;

  const blastRadius = document.getElementById('policy-blast-radius').value;
  const allowed = getPolicyTags('allowed').join(',');
  const approval = getPolicyTags('approval').join(',');
  const dryRun = document.getElementById('policy-dry-run').checked;

  const feedback = document.getElementById('policy-feedback');

  // Build /policy set commands — send multiple if needed
  const commands = [];
  commands.push(`/policy set max_blast_radius=${blastRadius}`);
  commands.push(`/policy set allowed_actions=${allowed || 'read'}`);
  commands.push(`/policy set approval_required=${approval || 'none'}`);
  commands.push(`/policy set dry_run_preferred=${dryRun}`);

  let allOk = true;
  for (const cmd of commands) {
    try {
      const res = await fetch('/v1/command', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: state.sessionId, command: cmd }),
      });
      if (!res.ok) {
        allOk = false;
        console.error('Policy command failed:', cmd);
      }
    } catch (e) {
      allOk = false;
      console.error('Policy command error:', cmd, e);
    }
  }

  if (allOk) {
    feedback.textContent = '策略已保存';
    feedback.className = 'settings-feedback success';
  } else {
    feedback.textContent = '部分策略保存失败，请查看控制台';
    feedback.className = 'settings-feedback error';
  }
  setTimeout(() => { feedback.textContent = ''; feedback.className = 'settings-feedback'; }, 3000);
}

function resetPolicyDefaults() {
  document.getElementById('policy-blast-radius').value = POLICY_DEFAULTS.blastRadius;
  document.getElementById('policy-dry-run').checked = POLICY_DEFAULTS.dryRunPreferred;
  setPolicyTags('allowed', POLICY_DEFAULTS.allowedActions);
  setPolicyTags('approval', POLICY_DEFAULTS.approvalRequired);

  const feedback = document.getElementById('policy-feedback');
  feedback.textContent = '已恢复默认值（需点击"保存策略"生效）';
  feedback.className = 'settings-feedback success';
  setTimeout(() => { feedback.textContent = ''; feedback.className = 'settings-feedback'; }, 3000);
}

// ═══════════════════════════════════════════════════════════════════════
// ReAct Autonomous Mode
// ═══════════════════════════════════════════════════════════════════════

let reactAbortController = null;

async function sendReactChat() {
  const message = document.getElementById('chat-message').value.trim();
  if (!message) return;

  if (!confirm('确定要启动 ReAct 自主诊断吗？')) return;

  const reactSettings = loadReActSettings();
  if (!reactSettings.enabled) {
    alert('ReAct 自主诊断已在 Settings 中禁用。请前往 Settings 面板启用后重试。');
    return;
  }

  const namespace = document.getElementById('chat-namespace').value.trim();
  const environment = document.getElementById('chat-environment').value.trim();
  const ingressNs = document.getElementById('chat-ingress-ns').value.trim() || 'ingress-nginx';
  const autoApproveRead = reactSettings.autoRead;
  const maxIter = reactSettings.maxIter;

  // UI prep
  document.getElementById('btn-send').disabled = true;
  document.getElementById('btn-send').textContent = 'ReAct 诊断中…';
  appendUserMessage(message);

  // Show ReAct panel
  switchToTab('react-trace');
  const liveView = document.getElementById('react-live-view');
  const empty = document.getElementById('react-trace-empty');
  const iterations = document.getElementById('react-iterations');
  const finalReport = document.getElementById('react-final-report');
  liveView.style.display = 'block';
  empty.style.display = 'none';
  iterations.innerHTML = '';
  finalReport.style.display = 'none';
  document.getElementById('react-final-content').innerHTML = '';

  setReactStatus('running', '诊断中…');

  // Abort previous
  if (reactAbortController) { reactAbortController.abort(); }
  reactAbortController = new AbortController();

  try {
    const res = await fetch('/v1/chat/react', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        session_id: state.sessionId || null,
        message: message,
        context: { namespace, environment, ingress_ns: ingressNs },
        max_iterations: maxIter,
        auto_approve_read: autoApproveRead,
      }),
      signal: reactAbortController.signal,
    });

    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText }));
      throw new Error(err.detail || `HTTP ${res.status}`);
    }

    // SSE reader
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      const lines = buffer.split('\n');
      buffer = lines.pop() || '';

      let eventType = '';
      let eventData = '';

      for (const line of lines) {
        if (line.startsWith('event: ')) {
          eventType = line.slice(7).trim();
        } else if (line.startsWith('data: ')) {
          eventData = line.slice(6);
        } else if (line === '' && eventType && eventData) {
          try {
            const data = JSON.parse(eventData);
            handleReactEvent(eventType, data);
          } catch (_) {}
          eventType = '';
          eventData = '';
        }
      }
    }
  } catch (e) {
    if (e.name !== 'AbortError') {
      const iterations = document.getElementById('react-iterations');
      iterations.innerHTML += `<div class="react-error">ReAct 循环失败: ${escapeHtml(e.message)}</div>`;
      setReactStatus('error', '失败');
    }
  } finally {
    document.getElementById('btn-send').disabled = false;
    document.getElementById('btn-send').textContent = '发送';
    document.getElementById('chat-message').value = '';
    reactAbortController = null;
    await loadSessions();
  }
}

function handleReactEvent(type, data) {
  const iterations = document.getElementById('react-iterations');

  switch (type) {
    case 'loop_start':
      state.sessionId = data.session_id;
      document.getElementById('session-id-text').textContent = data.session_id;
      break;

    case 'iteration_start':
      iterations.innerHTML += `
        <div class="react-iteration" id="iter-${data.iteration}">
          <div class="react-iter-header">
            <span class="iter-num">Iteration #${data.iteration}</span>
            <span class="iter-phase phase-think">Thinking</span>
          </div>
        </div>`;
      document.getElementById('react-trace-container').scrollTop =
        document.getElementById('react-trace-container').scrollHeight;
      break;

    case 'phase': {
      const iterEl = document.getElementById('iter-' + data.iteration);
      if (!iterEl) return;
      const phaseEl = iterEl.querySelector('.iter-phase');
      if (phaseEl) {
        phaseEl.textContent = data.phase;
        phaseEl.className = 'iter-phase phase-' + data.phase;
      }
      break;
    }

    case 'thought': {
      const iterEl = document.getElementById('iter-' + data.iteration);
      if (!iterEl) return;
      const existing = iterEl.querySelector('.react-thought');
      if (existing) existing.remove();
      const thought = document.createElement('div');
      thought.className = 'react-thought';
      thought.textContent = data.reasoning;
      // Insert after header
      const header = iterEl.querySelector('.react-iter-header');
      if (header) header.after(thought);
      else iterEl.appendChild(thought);
      break;
    }

    case 'action': {
      const iterEl = document.getElementById('iter-' + data.iteration);
      if (!iterEl) return;
      const action = data.action || {};
      const cmdOrQuery = action.cmd || action.query || '';
      const div = document.createElement('div');
      div.className = 'react-action';
      div.innerHTML = `<span class="action-label">  Action: ${escapeHtml(action.tool || '?')}</span>
        <div class="action-detail">
          <span class="action-tag tag-tool">${escapeHtml(action.tool || '?')}</span>
          <span class="action-tag tag-type">${escapeHtml(action.type || '?')}</span>
          <span class="action-tag tag-risk">${escapeHtml(action.risk || '?')}</span>
        </div>
        ${cmdOrQuery ? `<div class="tag-cmd" style="margin-top:6px">${escapeHtml(cmdOrQuery)}</div>` : ''}`;
      iterEl.appendChild(div);
      break;
    }

    case 'step_start': {
      const iterEl = document.getElementById('iter-' + data.iteration);
      if (!iterEl) return;
      const div = document.createElement('div');
      div.className = 'react-action';
      div.style.background = '#eff6ff';
      div.innerHTML = `<span class="action-label" style="color:#2563eb">  Executing: ${escapeHtml(data.cmd || '')}</span>`;
      iterEl.appendChild(div);
      break;
    }

    case 'observation':
    case 'step_result': {
      const iterEl = document.getElementById('iter-' + data.iteration);
      if (!iterEl) return;
      const exitOk = data.exit_code === 0;
      const div = document.createElement('div');
      div.className = 'react-observation';
      div.innerHTML = `<span class="obs-label">  Observation</span>
        <div class="obs-exit ${exitOk ? 'ok' : 'fail'}">exit_code: ${data.exit_code}</div>
        ${data.formatted ? `<pre>${escapeHtml(data.formatted)}</pre>` : ''}
        ${data.stdout_snippet ? `<pre>${escapeHtml(data.stdout_snippet)}</pre>` : ''}
        ${data.stderr_snippet ? `<pre style="border-left:3px solid var(--danger)">${escapeHtml(data.stderr_snippet)}</pre>` : ''}`;
      iterEl.appendChild(div);
      break;
    }

    case 'action_blocked': {
      const iterEl = document.getElementById('iter-' + data.iteration);
      if (!iterEl) return;
      iterEl.classList.add('blocked');
      const div = document.createElement('div');
      div.className = 'react-escalation';
      div.innerHTML = `<span class="esc-label">  Blocked by Policy</span>
        <div class="esc-detail">${escapeHtml(data.reason)}</div>`;
      iterEl.appendChild(div);
      break;
    }

    case 'escalation': {
      const iterEl = document.getElementById('iter-' + data.iteration);
      if (!iterEl) {
        // create a standalone escalation card
        iterations.innerHTML += `
          <div class="react-iteration escalation" id="iter-${data.iteration}">
            <div class="react-iter-header">
              <span class="iter-num">Iteration #${data.iteration}</span>
              <span class="iter-phase phase-escalate">Escalated</span>
            </div>
            <div class="react-escalation">
              <span class="esc-label">  Human Intervention Required</span>
              <div class="esc-detail"><strong>Reason:</strong> ${escapeHtml(data.reason || '')}</div>
              ${data.action_needed ? `<div class="esc-detail"><strong>Action Needed:</strong> ${escapeHtml(data.action_needed)}</div>` : ''}
              ${data.risk ? `<div class="esc-detail"><strong>Risk:</strong> ${escapeHtml(data.risk)}</div>` : ''}
            </div>
          </div>`;
      } else {
        iterEl.classList.add('escalation');
        const phase = iterEl.querySelector('.iter-phase');
        if (phase) { phase.textContent = 'Escalated'; phase.className = 'iter-phase phase-escalate'; }
        const div = document.createElement('div');
        div.className = 'react-escalation';
        div.innerHTML = `<span class="esc-label">  Human Intervention Required</span>
          <div class="esc-detail"><strong>Reason:</strong> ${escapeHtml(data.reason || '')}</div>
          ${data.action_needed ? `<div class="esc-detail"><strong>Action Needed:</strong> ${escapeHtml(data.action_needed)}</div>` : ''}`;
        iterEl.appendChild(div);
      }
      setReactStatus('escalated', '需人工介入');
      break;
    }

    case 'resolved': {
      const iterEl = document.getElementById('iter-' + data.iteration);
      if (!iterEl) {
        iterations.innerHTML += `
          <div class="react-iteration resolved" id="iter-${data.iteration}">
            <div class="react-iter-header">
              <span class="iter-num">Iteration #${data.iteration}</span>
              <span class="iter-phase phase-resolved">Resolved</span>
            </div>
            <div class="react-resolution">
              <span class="res-label">  Diagnosis Complete</span>
              Confidence: ${escapeHtml(data.confidence || 'medium')}
            </div>
          </div>`;
      } else {
        iterEl.classList.add('resolved');
        const phase = iterEl.querySelector('.iter-phase');
        if (phase) { phase.textContent = 'Resolved'; phase.className = 'iter-phase phase-resolved'; }
      }

      // Render final report
      if (data.sections) {
        renderReactFinalReport(data);
      }

      // Update steps
      if (data.steps && data.steps.length) {
        state.currentSteps = data.steps.map(s => ({ ...s, status: 'pending' }));
        renderStepsTable();
        populateToolResultSteps();
      }

      setReactStatus('resolved', `已解决 (confidence: ${data.confidence || 'medium'})`);
      break;
    }

    case 'error': {
      const iterEl = document.getElementById('iter-' + data.iteration);
      const el = iterEl || iterations;
      const div = document.createElement('div');
      div.className = 'react-error';
      div.textContent = 'Error: ' + (data.message || 'Unknown error');
      el.appendChild(div);
      break;
    }

    case 'loop_end':
      // final status already set by resolved/escalation/max_iterations
      document.getElementById('react-trace-container').scrollTop =
        document.getElementById('react-trace-container').scrollHeight;
      break;
  }
}

function setReactStatus(status, text) {
  const el = document.getElementById('react-status');
  el.textContent = text;
  el.className = 'react-status ' + status;
}

function renderReactFinalReport(data) {
  const container = document.getElementById('react-final-report');
  const content = document.getElementById('react-final-content');
  container.style.display = 'block';

  const sectionLabels = {
    A: '事件摘要', B: '补充信息', C: '止血建议', D: '证据采集计划',
    E: '决策树', F: '根因候选', G: '修复与改进', H: '执行计划',
  };

  let html = '';
  const sections = data.sections || {};
  for (const label of 'ABCDEFGH'.split('')) {
    const text = sections[label] || '';
    if (!text.trim()) continue;
    html += `<div class="section-block">
      <div class="section-label">${label}. ${sectionLabels[label] || ''}</div>
      <div class="section-body">${formatContent(text)}</div>
    </div>`;
  }
  content.innerHTML = html;
}

async function loadReactTrace() {
  if (!state.sessionId) {
    document.getElementById('react-trace-empty').style.display = 'block';
    return;
  }

  try {
    const res = await fetch('/v1/react/traces/' + encodeURIComponent(state.sessionId));
    if (!res.ok) {
      document.getElementById('react-trace-empty').style.display = 'block';
      return;
    }
    const data = await res.json();

    const iterations = document.getElementById('react-iterations');
    const empty = document.getElementById('react-trace-empty');
    const liveView = document.getElementById('react-live-view');

    if (!data.traces || !data.traces.length) {
      empty.style.display = 'block';
      liveView.style.display = 'none';
      return;
    }

    empty.style.display = 'none';
    liveView.style.display = 'block';
    iterations.innerHTML = '';

    for (const t of data.traces) {
      const decision = t.decision || 'continue';
      let borderClass = '';
      let phaseClass = 'phase-think';
      let phaseText = 'Continue';

      if (decision === 'resolved') {
        borderClass = ' resolved'; phaseClass = 'phase-resolved'; phaseText = 'Resolved';
      } else if (decision === 'escalate') {
        borderClass = ' escalation'; phaseClass = 'phase-escalate'; phaseText = 'Escalated';
      } else if (decision === 'blocked') {
        borderClass = ' blocked'; phaseClass = 'phase-escalate'; phaseText = 'Blocked';
      }

      const action = t.action || {};
      const cmdOrQuery = action.cmd || action.query || '';

      iterations.innerHTML += `
        <div class="react-iteration${borderClass}">
          <div class="react-iter-header">
            <span class="iter-num">Iteration #${t.iteration}</span>
            <span class="iter-phase ${phaseClass}">${phaseText}</span>
          </div>
          ${t.thought ? `<div class="react-thought">${escapeHtml(t.thought)}</div>` : ''}
          ${action.tool ? `
          <div class="react-action">
            <span class="action-label">  Action: ${escapeHtml(action.tool || '?')}</span>
            <div class="action-detail">
              <span class="action-tag tag-tool">${escapeHtml(action.tool || '?')}</span>
              <span class="action-tag tag-type">${escapeHtml(action.type || '?')}</span>
              <span class="action-tag tag-risk">${escapeHtml(action.risk || '?')}</span>
            </div>
            ${cmdOrQuery ? `<div class="tag-cmd" style="margin-top:6px">${escapeHtml(cmdOrQuery)}</div>` : ''}
          </div>` : ''}
          ${t.exit_code !== null && t.exit_code !== undefined ? `
          <div class="react-observation">
            <span class="obs-label">  Observation</span>
            <div class="obs-exit ${t.exit_code === 0 ? 'ok' : 'fail'}">exit_code: ${t.exit_code}</div>
            ${t.stdout_snippet ? `<pre>${escapeHtml(t.stdout_snippet)}</pre>` : ''}
            ${t.stderr_snippet ? `<pre style="border-left:3px solid var(--danger)">${escapeHtml(t.stderr_snippet)}</pre>` : ''}
          </div>` : ''}
        </div>`;
    }

    // Set status
    const lastTrace = data.traces[data.traces.length - 1];
    if (lastTrace.decision === 'resolved') setReactStatus('resolved', '已解决');
    else if (lastTrace.decision === 'escalate') setReactStatus('escalated', '需人工介入');
    else setReactStatus('running', `${data.total_iterations} 次迭代`);

  } catch (e) {
    console.error('loadReactTrace', e);
  }
}

function switchToTab(tabName) {
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  const tab = document.querySelector(`[data-tab="${tabName}"]`);
  if (tab) tab.classList.add('active');
  const panel = document.getElementById('panel-' + tabName);
  if (panel) panel.classList.add('active');
}
