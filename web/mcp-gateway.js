'use strict';
// State contains redacted configuration only. Never retain backend tokens in storage.
window.CodePierGateway = (() => {
  let state = null;
  let root = '',
    workspaceId = '';
  const inventoryRoot = '/api/mcp-gateway';
  const field = (name, label, extra = '') =>
    `<label class="field">${esc(label)}<input name="${name}" ${extra}></label>`;
  const section = (title, body) =>
    `<section class="panel"><div class="panel-head"><h2>${esc(title)}</h2></div><div class="panel-body">${body}</div></section>`;
  const options = (items, key = 'label') =>
    items.map((item) => `<option value="${esc(item.id)}">${esc(item[key])}</option>`).join('');
  const accountLabel = (id) => state?.accounts.find((account) => account.id === id)?.label || id;
  const manageable = (account) =>
    !!account &&
    (account.owner_user_id === state.user_id || (account.sharing === 'space' && state.space_admin));
  const protocolLabel = (p) =>
    ({
      auto: 'Auto-detect',
      streamable_http: 'Streamable HTTP (2024-11-05 / 2025-11-25)',
      stateless_http: 'Stateless HTTP (2026-07-28)',
    })[p] || p;
  const bindingProfilesHTML = (b) => {
    const used = b.profiles || [];
    if (!used.length)
      return '<div class="gw-pill-row"><span class="gw-pill muted">Not enabled on any Profile</span></div>';
    return `<div class="gw-pill-row">${used
      .map((p) => {
        const mode = p.loading === 'on_demand' ? 'On-Demand' : 'Always Loaded';
        const cls = p.loading === 'on_demand' ? 'on-demand' : 'always';
        return `<span class="gw-pill ${cls}">Profile: ${esc(p.label)} · ${mode} (${p.tool_count})</span>`;
      })
      .join('')}</div>`;
  };
  const authSummary = (a) => {
    const mode = a.auth_type || 'bearer';
    const base =
      mode === 'api_key'
        ? `API Key (${a.auth_header || 'X-API-Key'})`
        : { bearer: 'Bearer', basic: 'Basic', none: '无认证' }[mode] || mode;
    const extra = a.extra_header_names?.length ? ` + ${a.extra_header_names.join(', ')}` : '';
    return base + extra;
  };
  function parseExtraHeaders(raw) {
    const out = {};
    for (const line of (raw || '').split('\n')) {
      const trimmed = line.trim();
      if (!trimmed) continue;
      const idx = trimmed.indexOf(':');
      if (idx <= 0) {
        const err = new Error('额外请求头格式须为 Header: Value');
        throw Object.assign(err, { status: 400 });
      }
      out[trimmed.slice(0, idx).trim()] = trimmed.slice(idx + 1).trim();
    }
    return out;
  }
  function clearSecrets(rootNode) {
    $$('input[type="password"], [data-gw-secret]', rootNode).forEach((input) => {
      input.value = '';
    });
  }
  function reset() {
    state = null;
  }

  async function html(spaceId) {
    if (!spaceId) throw new Error('MCP 服务需要明确的工作空间页面。');
    workspaceId = spaceId;
    root = '/api/spaces/' + encodeURIComponent(spaceId) + '/mcp-gateway';
    const session = S.session,
      space = location.hash,
      sequence = S.renderSeq;
    const value = await api(root);
    if (session !== S.session || space !== location.hash || sequence !== S.renderSeq) return '';
    state = value;
    if (!state.enabled)
      return (
        heading('MCP Services', 'EXTERNAL MCP', '') +
        notice(
          '尚未启用。实例管理员需配置 CODEPIER_MCP_GATEWAY=1 并重启 Hub。现有 MCP 与 IAM 不受影响。',
        )
      );
    return `<div id="gateway-page">${heading(
      'MCP Services',
      'CONNECT / REVIEW / DELEGATE',
      '独立帐户 · 明确发布 · Profile 开关控制',
      `${state.instance_admin ? '<button class="btn primary" data-gw="connector">添加 MCP 服务</button>' : ''}<button class="btn" data-gw="account">连接后端帐户</button><a class="btn" href="#spaces/${encodeURIComponent(spaceId)}/profiles">Profiles · MCP Tools</a>`,
    )}
      ${notice('外部工具保留原始 schema，以“命名空间__工具”发布。可在 Profile 中按服务切换 Always Loaded（直接显示在工具列表）或 On-Demand（按需加载）。')}
      ${section('已批准的服务', state.connectors.map((c) => `<div class="grant-row"><div><strong>${esc(c.label)}</strong> · ${c.enabled ? '启用' : '暂停'}<p class="mono gw-wrap">${esc(c.endpoint)}</p><small>${esc(protocolLabel(c.protocol))}${c.protocol === 'auto' && c.negotiated_protocol ? ` · Detected: ${esc(protocolLabel(c.negotiated_protocol))}` : ''}${c.allow_http ? ' · 显式内网 HTTP' : ' · HTTPS'}</small></div>${state.instance_admin ? `<button class="btn small" data-gw-toggle="connectors" data-id="${esc(c.id)}" data-version="${c.version}" data-enabled="${c.enabled ? '1' : '0'}">${c.enabled ? '暂停' : '恢复'}</button>` : ''}</div>`).join('') || empty('先由实例管理员添加固定 MCP endpoint。'))}
      ${section('账号与凭据', state.accounts.map((a) => `<div class="grant-row"><div><strong>${esc(a.label)}</strong> · ${a.sharing === 'space' ? '空间共享' : '个人私有'} · ${a.enabled ? '启用' : '暂停'}<p class="mono gw-wrap">${esc(a.id)}</p><small>服务：${esc(state.connectors.find((c) => c.id === a.connector_id)?.label || '未提供')} · 认证：${esc(authSummary(a))} · ${a.catalog_hash ? '已有发现目录，仍需明确发布' : '尚未发现当前帐户的工具'}</small></div>${manageable(a) ? `<div class="actions"><button class="btn small" data-gw-discover="${esc(a.id)}">发现 / 审核工具</button><button class="btn small" data-gw-account="${esc(a.id)}">更新凭据</button><button class="btn small" data-gw-toggle="accounts" data-id="${esc(a.id)}" data-version="${a.version}" data-enabled="${a.enabled ? '1' : '0'}">${a.enabled ? '暂停' : '恢复'}</button></div>` : ''}</div>`).join('') || empty('凭据加密存放在 Hub，不会回传到页面。'))}
      ${section('已发布工具', state.bindings.map((b) => `<div class="grant-row"><div><strong>${esc(b.alias)}__…</strong> · ${esc(accountLabel(b.account_id))} · ${b.enabled ? '启用' : '暂停'}<p class="mono gw-wrap">${esc(b.id)}</p><p class="gw-wrap">${b.tools.map(esc).join(' · ')}</p>${bindingProfilesHTML(b)}</div><div class="actions"><button class="btn small" data-resource-detail="${esc(b.id)}" data-resource-type="mcp">资源详情</button>${state.space_admin ? `<button class="btn small primary" data-gw-profile="${esc(b.id)}">Profile Tool Access</button>` : ''}${manageable(state.accounts.find((a) => a.id === b.account_id)) ? `<button class="btn small" data-gw-toggle="bindings" data-id="${esc(b.id)}" data-version="${b.version}" data-enabled="${b.enabled ? '1' : '0'}">${b.enabled ? '暂停' : '恢复'}</button>` : ''}</div></div>`).join('') || empty('在帐户的工具发现窗口选择工具并发布命名空间。'))}
      ${section('我的连接委派', `<p class="form-note">每条工作空间连接都必须明确同意外部 MCP 委派。下列同意只影响该连接；撤销不影响其本地 CodePier 项目权限。</p>${state.grants.map((g) => `<div class="grant-row"><div><strong>${esc(g.label)}</strong><p class="mono gw-wrap">${esc(g.id)}</p><small>${g.consent_version ? '已明确同意外部 MCP 委派' : '尚未同意'}</small></div><button class="btn small" data-gw-consent="${esc(g.id)}">${g.consent_version ? '撤销外部委派' : '查看政策并同意'}</button></div>`).join('') || empty('先在这个工作空间选择 Profile 建立 MCP 连接。')}`)}
      ${section('最近调用', `<p class="form-note">最多显示 50 条私有调用摘要，不包含原始参数、凭据或结果。unknown 不等于未执行，必须核对原回执，不能自动重发。</p>${state.calls.map((c) => `<div class="grant-row"><div><strong>${esc(c.tool)}</strong> · ${esc(c.state)}<p class="mono gw-wrap">${esc(c.id)}</p><small>${esc(timeText(c.created))}${c.error_code ? ' · ' + esc(c.error_code) : ''}</small></div></div>`).join('') || empty('尚无外部 MCP 调用。')}`)}</div>`;
  }

  function form(title, body, save) {
    const session = S.session,
      space = location.hash;
    const dialog = modal(
      title,
      `<form id="gw-form">${body}<p id="gw-status" class="form-note" role="status"></p></form>`,
      '<button class="btn ghost" data-action="close-modal">取消</button><button class="btn primary" type="submit" form="gw-form">确认保存</button>',
      body.includes('gw-tools') || body.includes('name="networks"'),
    );
    const node = $('#gw-form', dialog);
    node.onsubmit = async (event) => {
      event.preventDefault();
      if (
        node.dataset.submission === 'uncertain' ||
        session !== S.session ||
        space !== location.hash ||
        !dialog.isConnected
      )
        return;
      const button = $('button[type="submit"]', dialog);
      await busy(button, async () => {
        if (!node.reportValidity()) return;
        $('#gw-status', dialog).textContent = '正在处理…';
        try {
          await save(node);
          if (session !== S.session || space !== location.hash || !dialog.isConnected) return;
          $('#gw-status', dialog).textContent = '已保存，正在刷新配置…';
          clearSecrets(node);
          if (title === '审核工具并发布')
            (S.managementTabs || (S.managementTabs = {}))['mcp-gateway'] = 'tools';
          if (S.page === 'spaces' || (S.page === 'resources' && S.resourceTab === 'mcp'))
            await renderPage(false);
          if (session !== S.session || space !== location.hash || !dialog.isConnected) return;
          closeModal(dialog);
          toast('MCP 配置已保存');
        } catch (error) {
          if (session === S.session && space === location.hash && dialog.isConnected) {
            const uncertain =
              error.code === 'NETWORK_UNCERTAIN' ||
              [408, 500, 502, 503, 504].includes(error.status);
            node.dataset.submission = uncertain ? 'uncertain' : 'rejected';
            $('#gw-status', dialog).textContent = uncertain
              ? '保存结果尚未确认，已锁定重复提交。请关闭并刷新配置核对原结果；凭据不会保留，不能把空输入自动当作新的无认证配置。'
              : error.message;
            $('#gw-status', dialog).classList.add('error-text');
          }
        } finally {
          clearSecrets(node);
        }
      });
      if (dialog.isConnected && node.dataset.submission === 'uncertain') button.disabled = true;
    };
    return dialog;
  }
  const post = (path, body) =>
    api((path === '/connectors' ? inventoryRoot : root) + path, {
      method: 'POST',
      body: JSON.stringify(body),
      requestTimeout: 50000,
    });

  function newConnector() {
    form(
      '批准一个 MCP 服务',
      `${field('label', '服务名称', 'required maxlength="80"')}${field('endpoint', '固定 MCP endpoint', 'required type="url" placeholder="https://mcp.example/mcp"')}<label class="field">Protocol<select name="protocol"><option value="auto">Auto-detect (Recommended)</option><option value="streamable_http">Streamable HTTP (MCP 2024-11-05 / 2025-11-25)</option><option value="stateless_http">Stateless HTTP (MCP 2026-07-28)</option></select></label><label class="field">额外批准的内网 CIDR（每行一项）<textarea name="networks" rows="3" placeholder="10.0.100.30/32"></textarea></label><label class="check"><input type="checkbox" name="allow_http">明确允许这些内网地址使用 HTTP</label><p class="form-note">endpoint 不可原地替换；禁止凭据 URL、查询串、重定向和未批准内网。更换服务须建立新连接。</p>`,
      (node) =>
        post('/connectors', {
          label: node.elements.label.value,
          endpoint: node.elements.endpoint.value,
          protocol: node.elements.protocol.value,
          networks: node.elements.networks.value
            .split('\n')
            .map((x) => x.trim())
            .filter(Boolean),
          allow_http: node.elements.allow_http.checked,
        }),
    );
  }

  function bindAuthFields(dialog) {
    const f = $('#gw-form', dialog);
    if (!f?.elements.auth_type || !f.elements.auth_header) return;
    const sync = () => {
      const mode = f.elements.auth_type.value;
      const headerLabel = f.elements.auth_header.closest('label');
      if (headerLabel) headerLabel.hidden = mode !== 'api_key';
      f.elements.auth_header.disabled = mode !== 'api_key';
    };
    f.elements.auth_type.onchange = sync;
    sync();
  }

  function newAccount() {
    const available = state.connectors.filter((c) => c.enabled);
    if (!available.length) return toast('需要先添加可用 MCP 服务', true);
    const dialog = form(
      '连接后端帐户',
      `<label class="field">服务<select name="connector_id">${options(available)}</select></label>${field('label', '帐户名称', 'required maxlength="80"')}<label class="field">认证方式<select name="auth_type"><option value="bearer">Bearer Token（标准 Authorization）</option><option value="api_key">自定义 API Key Header（如 Google Stitch X-Goog-Api-Key）</option><option value="basic">HTTP Basic（user:password）</option><option value="none">无主认证（公开服务或仅用附加请求头）</option></select></label>${field('auth_header', 'API Key Header 名称', 'value="X-Goog-Api-Key" maxlength="128" placeholder="X-Goog-Api-Key"')}${field('token', '后端凭据（Bearer / API Key / user:password，无认证留空）', 'type="password" autocomplete="new-password" maxlength="8192"')}<label class="field">附加静态请求头（可选，每行 Header: Value，加密存储）<textarea name="extra_headers" data-gw-secret rows="2" maxlength="8192" placeholder="X-Goog-User-Project: my-project"></textarea></label>${state.space_admin ? '<label class="check"><input type="checkbox" name="shared">明确作为空间共享服务帐户</label>' : ''}<p class="form-note">不是 CodePier 或客户端 token。支持 Bearer、自定义 API Key Header（如 X-Goog-Api-Key）与加密附加请求头；禁止覆盖 Host/Cookie/MCP 协议控制头。</p>`,
      (node) => {
        const authType = node.elements.auth_type.value;
        const tok = node.elements.token.value;
        const body = {
          connector_id: node.elements.connector_id.value,
          label: node.elements.label.value,
          auth_type: authType,
          token: authType === 'none' ? '' : tok,
          extra_headers: parseExtraHeaders(node.elements.extra_headers.value),
          sharing: node.elements.shared?.checked ? 'space' : 'private',
        };
        if (authType === 'api_key')
          body.auth_header = node.elements.auth_header.value.trim() || 'X-API-Key';
        return post('/accounts', body);
      },
    );
    bindAuthFields(dialog);
  }

  function rotateAccount(id) {
    const account = state.accounts.find((item) => item.id === id);
    const currentType = account?.auth_type || 'bearer';
    const savedHeader = currentType === 'api_key' ? account?.auth_header : '';
    const currentHeader = savedHeader || 'X-Goog-Api-Key';
    const dialog = form(
      '更新后端凭据',
      `<label class="field">认证方式<select name="auth_type"><option value="bearer" ${currentType === 'bearer' ? 'selected' : ''}>Bearer Token（标准 Authorization）</option><option value="api_key" ${currentType === 'api_key' ? 'selected' : ''}>自定义 API Key Header</option><option value="basic" ${currentType === 'basic' ? 'selected' : ''}>HTTP Basic（user:password）</option><option value="none" ${currentType === 'none' ? 'selected' : ''}>无主认证</option></select></label>${field('auth_header', 'API Key Header 名称', `value="${esc(currentHeader)}" maxlength="128"`)}${field('token', '新的后端凭据（不修改主凭据可留空）', 'type="password" autocomplete="new-password" maxlength="8192"')}<label class="check"><input type="checkbox" name="replace_headers">同时更新附加静态请求头（不勾选则保留现有附加请求头）</label><label class="field">附加静态请求头（每行 Header: Value，留空并勾选上方将清空）<textarea name="extra_headers" data-gw-secret rows="2" maxlength="8192" placeholder="X-Goog-User-Project: my-project"></textarea></label><label class="check"><input type="checkbox" name="clear_token">明确移除当前主凭据，改用无认证连接</label><p class="form-note">凭据变更后暂停目录可用性；重新发现工具确认 schema 后才能使用。</p>`,
      (node) => {
        const clear = node.elements.clear_token.checked;
        const replaceHeaders = node.elements.replace_headers.checked;
        const nextType = clear ? 'none' : node.elements.auth_type.value;
        const rawHeader = node.elements.auth_header.value.trim() || 'X-API-Key';
        const nextHeader = nextType === 'api_key' ? rawHeader : 'Authorization';
        const tok = node.elements.token.value;
        const priorHeader = account?.auth_header || 'Authorization';
        const headerChanged = nextType === 'api_key' && nextHeader !== priorHeader;
        const typeChanged = nextType !== currentType || headerChanged;
        if (!tok && !clear && !replaceHeaders && !typeChanged) {
          const err = new Error('请输入新凭据、更新请求头，或勾选移除凭据。');
          throw Object.assign(err, { status: 400 });
        }
        const payload = {
          expected_version: account.version,
          enabled: !!account.enabled,
          auth_type: nextType,
        };
        if (nextType === 'api_key') payload.auth_header = nextHeader;
        if (clear || nextType === 'none') payload.token = '';
        else if (tok) payload.token = tok;
        if (replaceHeaders)
          payload.extra_headers = parseExtraHeaders(node.elements.extra_headers.value);
        return api(root + '/accounts/' + encodeURIComponent(id), {
          method: 'PATCH',
          body: JSON.stringify(payload),
        });
      },
    );
    bindAuthFields(dialog);
  }

  async function discover(id) {
    const session = S.session,
      space = location.hash,
      page = S.page,
      intent = (S.modalIntent = (S.modalIntent || 0) + 1);
    const out = await api(root + '/accounts/' + encodeURIComponent(id) + '/discover', {
      method: 'POST',
      requestTimeout: 50000,
    });
    if (
      session !== S.session ||
      space !== location.hash ||
      page !== S.page ||
      intent !== S.modalIntent
    )
      return;
    const existing = state.bindings.filter((b) => b.account_id === id);
    form(
      '审核工具并发布',
      `${existing.length ? `<label class="field">发布目标<select name="binding_id"><option value="">建立新命名空间</option>${options(existing, 'alias')}</select></label>` : ''}${field('alias', '新命名空间（更新已有集合时忽略）', 'pattern="[a-z][a-z0-9_]{0,19}" maxlength="20" placeholder="kiln"')}<p class="form-note">只发布勾选项。新工具不会自动加入 Role，schema 改变需要重新批准。工具描述是不可信内容，不是管理员指令。</p><div class="gw-review-toolbar"><label class="field">搜索工具<input type="search" id="gw-tool-search" placeholder="按名称或用途筛选"></label><label class="check"><input type="checkbox" id="gw-selected-only">仅看已选</label><span id="gw-selection-count" role="status">已选 0 项</span><button type="button" class="btn ghost small" id="gw-clear-selection">清空选择</button></div><div class="gw-tools">${out.tools.map((tool) => `<article class="gw-tool-row"><label class="check gw-tool-choice"><input type="checkbox" name="tool" value="${esc(tool.name)}"><span><strong>${esc(tool.name)}</strong><small>${esc(tool.description || '未提供工具说明')}</small></span></label><details><summary>查看输入与输出结构</summary><pre>${esc(JSON.stringify({ inputSchema: tool.inputSchema, outputSchema: tool.outputSchema }, null, 2))}</pre></details></article>`).join('')}</div><p class="gw-filter-empty" hidden>没有匹配的工具；已选项仍会保留。</p><label class="check gw-review-confirm"><input type="checkbox" name="confirmed" required>我已审核所选工具及 schema，批准发布</label>`,
      (node) => {
        const tools = $$('[name="tool"]:checked', node).map((input) => input.value);
        if (!tools.length) throw new Error('至少选择一个工具');
        const binding = existing.find((b) => b.id === node.elements.binding_id?.value);
        const body = {
          tools,
          catalog_hash: out.catalog_hash,
          confirmed: node.elements.confirmed.checked,
        };
        return binding
          ? post('/bindings/' + encodeURIComponent(binding.id) + '/publish', {
              ...body,
              expected_version: binding.version,
            })
          : post('/bindings', { ...body, account_id: id, alias: node.elements.alias.value });
      },
    );
    const dialog = $('.modal'),
      node = $('#gw-form', dialog);
    const search = $('#gw-tool-search', node),
      onlySelected = $('#gw-selected-only', node);
    const refresh = () => {
      const query = search.value.trim().toLocaleLowerCase();
      let visible = 0;
      const selected = $$('[name="tool"]:checked', node).length;
      $$('.gw-tool-row', node).forEach((row) => {
        row.hidden =
          !row.textContent.toLocaleLowerCase().includes(query) ||
          (onlySelected.checked && !$('[name="tool"]', row).checked);
        if (!row.hidden) visible++;
      });
      $('#gw-selection-count', node).textContent = `已选 ${selected} / ${out.tools.length} 项`;
      $('.gw-filter-empty', node).hidden = visible > 0;
    };
    search.oninput = refresh;
    onlySelected.onchange = refresh;
    $$('[name="tool"]', node).forEach((input) => {
      input.onchange = refresh;
    });
    $('#gw-clear-selection', node).onclick = () => {
      $$('[name="tool"]', node).forEach((input) => {
        input.checked = false;
      });
      refresh();
    };
    refresh();
  }

  async function configureProfile(id) {
    const session = S.session,
      page = location.hash,
      space = workspaceId,
      intent = (S.modalIntent = (S.modalIntent || 0) + 1);
    const base = '/api/spaces/' + encodeURIComponent(space) + '/profiles';
    const binding = state.bindings.find((x) => x.id === id),
      profiles = (await api(base)).profiles;
    // The shared HTTP guard rejects another workspace/login. A newer editor
    // on the same page is a separate boundary: never replace its draft with
    // this earlier lookup, even when both requests were authorized.
    if (
      session !== S.session ||
      page !== location.hash ||
      space !== workspaceId ||
      intent !== S.modalIntent
    )
      return;
    if (!profiles.length) throw new Error('先在这个工作空间建立 Profile。');
    const key = 'profile-mcp-' + uid();
    const d = form(
      'External MCP Tool Access · ' + binding.alias,
      `<label class="field">Profile<select name="profile_id">${options(profiles)}</select></label><label class="field">Tool Loading Mode<select name="loading"><option value="always">Always Loaded — Show ${esc(binding.alias)}__* in Tool List</option><option value="on_demand">On-Demand — Hide from Tool List, Load Only When Requested</option></select></label><div class="gw-quick-actions"><button type="button" class="btn ghost small" data-gw-tools-all>Select All</button><button type="button" class="btn ghost small" data-gw-tools-none>Clear</button></div>${binding.tools.map((t) => `<label class="check"><input name="tool" type="checkbox" value="${esc(t)}">${esc(t)}</label>`).join('')}${state.space_admin ? '<label class="check"><input name="sync_own_member" type="checkbox" checked>Also allow selected tools in my Member Limit</label>' : ''}<p class="form-note">Uncheck all tools to turn off ${esc(binding.alias)} on this Profile. Connection holders still give explicit delegation consent.</p>`,
      async (f) => {
        const p = profiles.find((x) => x.id === f.elements.profile_id.value),
          tools = $$('[name="tool"]:checked', f).map((x) => x.value),
          loading = f.elements.loading.value;
        const rules = (p.policy.connector_rules || []).filter((r) => r.binding_id !== id);
        if (tools.length) {
          const nextRule = { binding_id: id, tools };
          if (loading === 'on_demand') nextRule.loading = 'on_demand';
          rules.push(nextRule);
        }
        const saved = await api(base + '/' + p.id, {
          method: 'PUT',
          body: JSON.stringify({
            label: p.label,
            enabled: p.enabled,
            policy: { ...p.policy, connector_rules: rules },
            expected_version: p.version,
            idempotency_key: key,
          }),
        });
        if (state.space_admin && f.elements.sync_own_member?.checked && tools.length) {
          const membersUrl = '/api/spaces/' + encodeURIComponent(space) + '/members';
          const membersOut = await api(membersUrl);
          const own = (membersOut.members || []).find(
            (m) => m.user_id === state.user_id && m.source === 'manual',
          );
          const hasAll = (own?.policy?.connector_rules || []).some((r) => r.all_connectors);
          if (own && !hasAll) {
            const prevRules = own.policy?.connector_rules || [];
            const ownOther = prevRules.filter((r) => r.binding_id !== id);
            const ownMatching = prevRules.filter((r) => r.binding_id === id);
            const ownExisting = ownMatching.flatMap((r) => r.tools || []);
            const mergedTools = [...new Set([...ownExisting, ...tools])];
            const ownRule = { binding_id: id, tools: mergedTools };
            if (loading === 'on_demand') ownRule.loading = 'on_demand';
            const nextPolicy = { ...own.policy, connector_rules: [...ownOther, ownRule] };
            await api(membersUrl + '/' + encodeURIComponent(state.user_id), {
              method: 'PUT',
              body: JSON.stringify({
                active: !!own.active,
                policy: nextPolicy,
                expected_version: own.version,
                idempotency_key: key + '-member',
              }),
            });
          }
        }
        return saved;
      },
    );
    const f = $('#gw-form', d),
      update = () => {
        const p = profiles.find((x) => x.id === f.elements.profile_id.value);
        const matching = (p.policy.connector_rules || []).filter((x) => x.binding_id === id);
        const tools = new Set(matching.flatMap((x) => x.tools));
        const isOnDemand = matching.some((x) => x.loading === 'on_demand');
        f.elements.loading.value = isOnDemand ? 'on_demand' : 'always';
        $$('[name="tool"]', f).forEach((n) => (n.checked = tools.has(n.value)));
      };
    $('[data-gw-tools-all]', f).onclick = () => {
      $$('[name="tool"]', f).forEach((n) => (n.checked = true));
    };
    $('[data-gw-tools-none]', f).onclick = () => {
      $$('[name="tool"]', f).forEach((n) => (n.checked = false));
    };
    f.elements.profile_id.onchange = update;
    update();
  }

  async function consent(id) {
    const grant = state.grants.find((item) => item.id === id);
    if (grant.consent_version)
      return form(
        '撤销外部 MCP 委派',
        '<p>后续工具调用与结果读取将重新检查并拒绝。已在外部执行的操作无法由撤权回滚。</p>',
        () => api(root + '/grants/' + encodeURIComponent(id) + '/consent', { method: 'DELETE' }),
      );
    const session = S.session,
      space = location.hash,
      page = S.page,
      intent = (S.modalIntent = (S.modalIntent || 0) + 1);
    const profile = await api(
      '/api/spaces/' +
        encodeURIComponent(workspaceId) +
        '/profiles/' +
        encodeURIComponent(grant.profile_id),
    );
    if (
      session !== S.session ||
      space !== location.hash ||
      page !== S.page ||
      intent !== S.modalIntent
    )
      return;
    form(
      '明确同意外部 MCP 委派',
      `<p>此连接将按 ${esc(profile.label)} 的连接同意范围内、经批准的 connector_rules 使用外部帐户。后端工具可能产生写入和执行副作用；不是本机项目权限的简单延伸。</p><pre class="gw-wrap">${esc(JSON.stringify(grant.consent_mode === 'fixed' ? grant.fixed_tools : profile.policy.connector_rules || [], null, 2))}</pre><label class="check"><input name="confirmed" type="checkbox" required>我理解并同意上述外部 MCP 委派</label>`,
      (node) =>
        post('/grants/' + encodeURIComponent(id) + '/consent', {
          confirmed: node.elements.confirmed.checked,
          expected_profile_version: profile.version,
        }),
    );
  }

  function bind() {
    $$('[data-gw]').forEach((button) => {
      button.onclick = () => (button.dataset.gw === 'connector' ? newConnector() : newAccount());
    });
    $$('[data-gw-account]').forEach((button) => {
      button.onclick = () => rotateAccount(button.dataset.gwAccount);
    });
    $$('[data-gw-discover]').forEach((button) => {
      button.onclick = () => busy(button, () => discover(button.dataset.gwDiscover));
    });
    $$('[data-gw-profile]').forEach((button) => {
      button.onclick = () => busy(button, () => configureProfile(button.dataset.gwProfile));
    });
    $$('[data-gw-consent]').forEach((button) => {
      button.onclick = () => busy(button, () => consent(button.dataset.gwConsent));
    });
    $$('[data-gw-toggle]').forEach((button) => {
      button.onclick = () =>
        form(
          button.dataset.enabled === '1' ? '暂停连接能力' : '恢复连接能力',
          '<p>此变更影响所有使用该配置的连接；不会自动重发、取消或回滚外部操作。</p>',
          () =>
            api(
              (button.dataset.gwToggle === 'connectors' ? inventoryRoot : root) +
                '/' +
                button.dataset.gwToggle +
                '/' +
                encodeURIComponent(button.dataset.id),
              {
                method: 'PATCH',
                body: JSON.stringify({
                  enabled: button.dataset.enabled !== '1',
                  expected_version: Number(button.dataset.version),
                }),
              },
            ),
        );
    });
  }
  async function inventoryHTML() {
    root = '';
    workspaceId = '';
    const out = await api(inventoryRoot + '/connectors');
    state = {
      connectors: out.connectors,
      accounts: [],
      bindings: [],
      grants: [],
      calls: [],
      instance_admin: !!S.identity?.instance_admin,
    };
    return section(
      'MCP 服务资源库',
      `${state.instance_admin ? '<button class="btn primary" data-gw="connector">添加 MCP 服务</button>' : ''}${out.connectors.map((x) => `<div class="grant-row"><div><strong>${esc(x.label)}</strong><p class="gw-wrap">${esc(x.endpoint)}</p></div></div>`).join('') || empty('尚无服务。')}<p>进入具体工作空间建立后端账号、发布工具，并配置 Profile 权限。</p>`,
    );
  }
  return { html, inventoryHTML, bind, reset };
})();
