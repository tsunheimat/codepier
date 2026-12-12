'use strict';
// Workspace IDs here are explicit page/resource addresses, never login state.
window.CodePierSpaces = (() => {
  const enc = encodeURIComponent;
  const field = (name, label, value = '', attrs = '') =>
    `<label class="field">${esc(label)}<input name="${name}" value="${esc(value ?? '')}" ${attrs}></label>`;
  const select = (name, label, choices, value = '', attrs = '') =>
    `<label class="field">${esc(label)}<select name="${name}" ${attrs}>${choices.map(([id, text]) => `<option value="${esc(id)}" ${String(id) === String(value) ? 'selected' : ''}>${esc(text)}</option>`).join('')}</select></label>`;
  const check = (name, label, on = false) =>
    `<label class="check"><input type="checkbox" name="${name}" ${on ? 'checked' : ''}>${esc(label)}</label>`;
  const textArea = (name, label, value = '', attrs = '') =>
    `<label class="field">${esc(label)}<textarea name="${name}" rows="5" ${attrs}>${esc(value)}</textarea></label>`;
  const multi = (name, label, choices, selected = []) =>
    `<fieldset class="ws-options"><legend>${esc(label)}</legend>${choices.map(([id, text]) => `<label class="check"><input type="checkbox" name="${name}" value="${esc(id)}" ${selected.includes(id) ? 'checked' : ''}>${esc(text)}</label>`).join('') || '<p class="form-note">没有可用选项。</p>'}</fieldset>`;
  const values = (form, name) =>
    [...form.querySelectorAll(`input[name="${name}"]:checked`)].map((n) => n.value);
  const options = (rows = [], label = 'name') =>
    rows.map((r) => [r.id, r[label] || r.alias || r.label || r.id]);
  const pretty = (value) =>
    `<pre class="code-box ws-json">${esc(JSON.stringify(value, null, 2))}</pre>`;
  const panel = (title, body, actions = '') =>
    `<section class="panel"><div class="panel-head"><h2>${esc(title)}</h2><div class="actions">${actions}</div></div><div class="panel-body">${body}</div></section>`;
  const button = (action, title, id = '', attrs = '') =>
    `<button type="button" class="btn small" data-ws-action="${action}" data-id="${esc(id)}" ${attrs}>${esc(title)}</button>`;
  const row = (title, detail, actions = '') =>
    `<article class="grant-row"><div><h3>${esc(title)}</h3><div class="form-note ws-wrap">${detail}</div></div><div class="actions">${actions}</div></article>`;
  const root = (id) => '/api/spaces/' + enc(id);
  const change = (old, body, key) => ({
    ...body,
    expected_version: old?.version || 0,
    idempotency_key: key,
  });
  const save = (url, body, update = false) =>
    api(url, {
      method: update ? 'PUT' : 'POST',
      body: JSON.stringify(body),
      requestTimeout: 50000,
    });
  const route = () => {
    const [path] = location.hash.slice(1).split('?');
    const parts = path.split('/');
    return { id: parts[0] === 'spaces' ? parts[1] || '' : '', tab: parts[2] || 'projects' };
  };
  let snapshot = null;
  const tabs = [
    ['projects', 'Projects'],
    ['sources', 'Folder / Storage Pool'],
    ['devices', 'Devices'],
    ['execution', 'Execution · 测试路由'],
    ['vps', 'VPS'],
    ['profiles', 'Profiles'],
    ['connections', 'MCP Connections'],
    ['members', '成员与权限'],
    ['mcp', 'MCP Services'],
  ];
  const titles = Object.fromEntries(tabs);
  const manage = (space, capability) =>
    space.management?.includes(capability) || space.management?.includes('workspace');
  const newKey = () => 'workspace-' + uid();

  function vpsScope(policy, emptyConsent = false) {
    const rules = policy?.vps_rules || [];
    if (rules.some((rule) => rule.all_vps)) return 'VPS 策略范围：全部当前及未来';
    const count = new Set(rules.flatMap((rule) => rule.vps || [])).size;
    if (count) return 'VPS 策略范围：' + count + ' 项（连接状态另计）';
    return (
      'VPS 策略范围：0 项' +
      (emptyConsent ? ' · 固定连接未获 VPS 授权。核对成员与 Profile 后，重新授权新连接。' : '')
    );
  }

  function viewIntent() {
    const login = S.session,
      page = location.hash,
      modalId = S.modalIntent || 0;
    return () => login === S.session && page === location.hash && modalId === (S.modalIntent || 0);
  }
  function form(title, body, submit, setup = null, done = null) {
    const login = S.session,
      page = location.hash;
    let key = newKey();
    const d = modal(
      title,
      `<form id="workspace-form">${body}<p data-ws-status role="status"></p></form>`,
      '<button class="btn ghost" data-action="close-modal">取消</button><button class="btn primary" type="submit" form="workspace-form">保存</button>',
      true,
    );
    const f = $('#workspace-form', d),
      status = $('[data-ws-status]', d),
      b = $('button[type="submit"]', d);
    const current = () => d.isConnected && login === S.session && page === location.hash;
    let submitted = null,
      attemptedValues = null;
    f.onsubmit = (event) => {
      event.preventDefault();
      if (!current() || f.dataset.saving || f.dataset.uncertain || !f.reportValidity()) return;
      const values = JSON.stringify([...new FormData(f).entries()]);
      if (attemptedValues !== null && attemptedValues !== values) {
        status.textContent =
          '原保存结果尚未核实；不能使用原保存键提交修改后的配置。请先核对原校验回执。';
        return;
      }
      attemptedValues = values;
      f.dataset.saving = 'true';
      void busy(b, async () => {
        try {
          status.textContent = '正在校验并保存…';
          const value = await submit(f, key, submitted);
          if (!current()) return;
          await closeModal(d);
          // Logout, another editor or explicit navigation may have happened
          // during history traversal. Never resurrect the old form's view.
          if (login !== S.session || page !== location.hash || $('.modal')) return;
          if (done) await done(value);
          else {
            await renderPage(false);
            toast('已保存');
          }
        } catch (error) {
          if (!current()) return;
          if (error.code === 'VALIDATION_PENDING') {
            // This validation is an operation receipt, not a second submission.
            submitted = { operation_id: error.operation_id };
            status.innerHTML = `目录校验尚未完成。保留表单不变，完成后按同一个保存键继续。${button('receipt', '查看校验', error.operation_id)}`;
            $('[data-ws-action="receipt"]', status).onclick = () =>
              operationDetail(error.operation_id);
          } else {
            status.textContent =
              error.message + (error.operation_id ? ' · ' + error.operation_id : '');
            if (
              error.code === 'NETWORK_UNCERTAIN' ||
              [408, 500, 502, 503, 504].includes(error.status)
            ) {
              f.dataset.uncertain = 'true';
              status.textContent += '。结果不确定：关闭并刷新列表核对，不自动重新创建。';
            } else {
              // Definite rejection is not an accepted mutation. The next
              // explicit save receives a fresh key; no background replay.
              attemptedValues = null;
              submitted = null;
              key = newKey();
            }
            if (error.operation_id) {
              // A command's terminal failure is still an original operation,
              // not a missing submission. Keep an explicit observation entry;
              // viewing it never resubmits the command or changes its target.
              const receipt = document.createElement('button');
              receipt.type = 'button';
              receipt.className = 'btn small';
              receipt.dataset.wsErrorReceipt = error.operation_id;
              receipt.textContent = '查看原操作结果';
              receipt.onclick = () => operationDetail(error.operation_id);
              status.append(' ', receipt);
            }
          }
        } finally {
          delete f.dataset.saving;
        }
      }).finally(() => {
        if (f.dataset.uncertain) b.disabled = true;
      });
    };
    setup?.(f, d);
    return d;
  }

  function projectCollection(projects, { editable = false, workspaceLabels = false } = {}) {
    if (!projects.length)
      return empty('进入工作空间，先导入 Folder 或 Storage Pool 再建立 Project。');
    const cards = projects
      .map((p) => {
        const search = [
          p.alias,
          p.description,
          p.root,
          p.device_name,
          workspaceLabels ? p.workspace?.label : '',
        ]
          .filter(Boolean)
          .join(' ')
          .toLocaleLowerCase();
        return `<article class="panel workspace-project-row" data-cp-key="project:${esc(p.id)}" data-project-row data-project-search="${esc(search)}">
        <header class="workspace-project-head"><span class="project-index" aria-hidden="true">${icon('folder')}</span><div><span class="project-cover-label">PROJECT</span><h3>${esc(p.alias)}</h3>${p.description ? `<p>${esc(p.description)}</p>` : ''}</div>${onlineBadge(p.online)}</header>
        <div class="workspace-project-path"><span>工作空间目录</span><code title="${esc(p.root || '')}">${esc(p.root || '来源不可用')}</code></div>
        <dl class="workspace-project-facts"><div><dt>来源设备</dt><dd>${esc(p.device_name || '未解析')}</dd></div><div><dt>文件权限</dt><dd>${p.mode === 'write' ? '可编辑' : '只读'}</dd></div><div><dt>工作空间</dt><dd>${workspaceLabels ? esc(p.workspace?.label || '') : '当前页面的工作空间'}</dd></div></dl>
        <footer class="workspace-project-actions"><div class="actions"><button class="btn" data-project-detail="${esc(p.id)}">项目详情</button><button class="btn primary" data-action="open-project" data-id="${esc(p.id)}">工作台 ${icon('arrow')}</button></div>${editable ? button('project', '目录 / 设置', p.id, `aria-label="编辑 ${esc(p.alias)} 的工作空间目录"`) : ''}</footer>
      </article>`;
      })
      .join('');
    return (
      `<div class="project-search workspace-project-search"><label for="project-query">${icon('search')}<input id="project-query" type="search" aria-label="筛选项目" placeholder="搜索项目、设备或路径"></label><small id="project-count" role="status"></small></div>
      <section class="workspace-project-collection">${cards}<div class="empty panel" id="project-no-match" hidden><p>没有匹配的项目</p><button type="button" class="btn ghost small" data-ui="clear-project-query">清除筛选</button></div></section>` +
      uiHelp(
        '工作空间目录与权限',
        'Project 引用工作空间中的一个文件来源及其根目录或子目录。可选执行设备来自该来源的映射；权限由成员和 Profile 决定，默认设备不可用时不会自动换机。',
      )
    );
  }

  async function executionSpaces() {
    const out = await api('/api/spaces');
    return panel(
      'Test routing · 测试路由',
      out.spaces
        .filter((s) => manage(s, 'resources'))
        .map((s) =>
          row(
            s.label,
            '配置所有当前和未来项目的默认测试策略，查看项目覆盖。',
            `<a class="btn" href="#spaces/${enc(s.id)}/execution">管理测试路由</a>`,
          ),
        )
        .join('') || empty('需要工作空间资源管理权限。'),
    );
  }

  const executionPath = (space, id) =>
    (id ? '/api/projects/' + enc(id) : root(space.id)) + '/execution';
  const clientStates = {
    disabled: 'RCH 未启用',
    missing: '找不到可执行文件',
    incompatible: '客户端不兼容',
    unverified: '尚未检查客户端',
    ready: '可提交 · 尚需验证工作目录与 Worker',
    offline: 'Runner 离线',
    unavailable: 'Runner 不可用',
    device: '使用常规执行设备',
  };
  function routeSummary(route) {
    const sources = (route.hooks || []).map(
      (h) => (h.source === 'space' ? '工作空间' : '项目') + ' / ' + h.name,
    );
    const pin = route.rch;
    const provider = {
      rch: 'RCH · 禁止本机回退',
      device: 'Runner',
      denied: '已拒绝',
      conflict: '策略冲突',
    }[route.provider];
    return `<strong>${esc(provider)}</strong> · ${esc(sources.join(' + ') || (route.error ? route.error : '默认'))}
      ${pin ? `<br>Worker · ${esc(pin.worker || '自动')} · Profile · ${esc(pin.profile || '自动')} · ${esc(pin.mode)}` : ''}
      ${route.device_id ? `<br>Runner · ${esc(route.device_name)} <code>${esc(route.device_id)}</code>` : ''}
      ${route.readiness ? `<br>${esc(clientStates[route.readiness])}${pin && route.workspace === 'shared' ? ' · 共享工作区' : ''}` : ''}
      ${route.message ? `<p role="alert">${esc(route.message)}</p>` : ''}`;
  }
  function executionPage(data) {
    const hooks = data.settings.hooks.filter((h) => h.actions.includes('test'));
    return panel(
      'Test routing · 测试路由',
      `<p>工作空间默认策略适用于当前及未来项目。只有显式测试请求受此规则约束，普通 Shell 命令不会被重新分类。</p>
      <p class="form-note">${esc(hooks.map((h) => h.name + ' · ' + h.handler).join('，') || '无工作空间测试规则')} · ${data.settings.tests.length} 个命名测试 · v${data.version}</p>
      <p>代理可直接提交 argv。保存和预览不会执行测试。「运行验证」会单独提交一次 <code>hostname</code>。<a href="#resources/devices">Devices → Runner 设置</a></p>
      <div data-test-routes>${
        data.routes
          .map((r) =>
            row(
              r.alias,
              routeSummary(r) +
                (r.last_verified
                  ? `<p>上次已确认的面板执行 · ${esc(timeText(r.last_verified.updated))} ${button('test-receipt', '查看回执', r.last_verified.id)}</p>`
                  : r.provider === 'rch'
                    ? '<p>尚无已确认的面板执行</p>'
                    : ''),
              button('edit-execution', '项目策略', r.id) +
                (r.provider === 'rch'
                  ? button(
                      'verify-test',
                      '运行验证',
                      r.id,
                      ['offline', 'missing', 'disabled', 'incompatible', 'unavailable'].includes(
                        r.readiness,
                      )
                        ? 'disabled'
                        : '',
                    )
                  : ''),
            ),
          )
          .join('') || empty('新建项目后将自动继承工作空间策略。')
      }</div>`,
      button('edit-execution', '工作空间策略'),
    );
  }

  async function verifyTest(id) {
    // A resource refresh may replace the clicked row before admission returns.
    // Bind the receipt to this dialog and login instead of that transient node.
    const dialog = modal(
      'RCH · 运行验证',
      '<p role="status">正在提交 hostname…</p>',
      '<button class="btn" data-resume-verification hidden>核对原请求</button>',
    );
    const current = viewIntent(),
      key = newKey(),
      resume = $('[data-resume-verification]', dialog);
    let operation;
    const observe = async () => {
      if (!current() || !dialog.isConnected) return;
      try {
        if (!operation) {
          const receipt = await post(executionPath(null, id) + '/verify', { idempotency_key: key });
          operation = receipt.operation_id;
        }
        if (current() && dialog.isConnected) await operationDetail(operation);
      } catch (error) {
        if (!current() || !dialog.isConnected) return;
        operation ||= error.operation_id;
        $('[role="status"]', dialog).textContent = error.message + ' · ' + (operation || key);
        resume.hidden = !operation && error.status >= 400 && error.status < 500;
      }
    };
    resume.onclick = () => busy(resume, observe);
    await observe();
  }

  async function executionEditor(space, id, warning = '') {
    const intent = viewIntent(),
      url = executionPath(space, id);
    const [saved, parent] = await Promise.all([
      api(url + '?details=true'),
      id ? api(executionPath(space)) : null,
    ]);
    if (!intent()) return;
    const settings = saved.settings;
    const inherited = parent?.settings;
    const rules = settings.hooks.flatMap((h, i) =>
      h.actions.length === 1 && h.actions[0] === 'test' ? [[String(i), h.name]] : [],
    );
    const inheritedTasks = (inherited?.tests || [])
      .map((task) =>
        row(
          task.name,
          `${esc(task.description)} · <code>${esc(json(task.argv))}</code> · ${esc(task.cwd)} · ${task.timeout_seconds}s`,
          `<button type="button" class="btn small" data-override="${esc(task.name)}">覆盖</button>`,
        ),
      )
      .join('');
    const d = modal(
      '测试路由 · ' + (id ? saved.routes[0].alias : space.label),
      `<form id="workspace-form" class="test-editor">
      <p class="form-note">${id ? '项目规则不能移除工作空间要求。同名测试会覆盖继承的定义。' : '适用于此工作空间的所有当前及未来项目。'} 保存不会启动测试。</p>
      ${
        inherited
          ? `<h3>继承的规则</h3>${esc(
              inherited.hooks
                .filter((h) => h.actions.includes('test'))
                .map((h) => h.name + ' · ' + h.handler + ' · ' + (h.rch?.worker || '自动'))
                .join('，') || '无',
            )}`
          : ''
      }
      ${select('rule', '编辑测试规则', [...rules, ['new', '新增规则']], rules[0]?.[0] || 'new')}
      <div data-test-hook></div>
      <p class="form-note">要求 RCH 时禁止本机回退。Worker 和 Profile 留空表示自动选择。仅修改所选规则，保留其他规则和高级选项。</p>
      ${inheritedTasks ? `<h3>继承的命名测试</h3>${inheritedTasks}` : ''}
      <h3>${id ? '项目' : '工作空间'}命名测试</h3>
      <div data-tests></div>
      <button type="button" class="btn" data-add-test>添加测试</button>
      <p data-test-status role="status">${esc(warning)}</p><div data-review></div></form>`,
      `<button class="btn ghost" data-action="close-modal">取消</button>
       <button class="btn" data-preview>预览变更</button>
       <button class="btn primary" data-save-tests disabled>保存</button>`,
      true,
    );
    const f = $('#workspace-form', d),
      v = f.elements,
      review = $('[data-review]', d),
      saveButton = $('[data-save-tests]', d),
      status = $('[data-test-status]', d),
      list = $('[data-tests]', d),
      current = viewIntent();
    let approved = null,
      revision = 0;
    function invalidate() {
      revision++;
      approved = null;
      saveButton.disabled = true;
      review.replaceChildren();
      status.textContent = '预览影响范围后保存。';
    }
    function drawHook() {
      const h = settings.hooks[v.rule.value];
      $('[data-test-hook]', f).innerHTML =
        select(
          'handler',
          '执行策略',
          [
            ['', id ? '无项目规则 · 保留继承' : '不要求 RCH'],
            ['require_rch', 'Require RCH for tests · 要求 RCH'],
            ['deny', '拒绝测试'],
          ],
          h?.handler || '',
        ) +
        '<div data-rch-options class="test-fields">' +
        field(
          'worker',
          'Worker',
          h?.rch?.worker,
          'maxlength="100" pattern="[a-zA-Z0-9_.\\-]*" placeholder="自动"',
        ) +
        field(
          'profile',
          'Profile',
          h?.rch?.profile,
          'maxlength="100" pattern="[a-zA-Z0-9_.\\-]*" placeholder="自动"',
        ) +
        '</div>' +
        field('reason', '拒绝原因', h?.reason, 'maxlength="300"');
      v.handler.onchange = () => {
        $('[data-rch-options]', f).hidden = v.handler.value !== 'require_rch';
        v.reason.parentElement.hidden = v.handler.value !== 'deny';
        v.worker.disabled = v.profile.disabled = v.handler.value !== 'require_rch';
      };
      v.handler.onchange();
    }
    drawHook();
    v.rule.onchange = drawHook;
    const argument = (value) =>
      `<div class="test-arg">${textArea('arg', '参数', value, 'maxlength="8192"')}<button type="button" class="btn small" data-remove-arg>移除参数</button></div>`;
    function addTest(task = {}, index = -1) {
      list.insertAdjacentHTML(
        'beforeend',
        `<fieldset data-test-index="${index}"><legend>命名测试</legend>
        <div class="test-fields">${field('test_name', '名称', task.name, 'required maxlength="80"')}
        ${field('cwd', '相对工作目录', task.cwd || '.', 'required maxlength="1024"')}
        ${field('timeout', '超时秒数', task.timeout_seconds ?? 3600, 'type="number" required min="1" max="86400"')}</div>
        ${textArea('description', '说明', task.description, 'maxlength="500"')}
        <p class="form-note">首项是可执行文件。每项只传递一个参数，保留空格和空参数。</p>
        <div data-argv>${(task.argv || ['']).map(argument).join('')}</div>
        <div class="actions"><button type="button" class="btn small" data-add-arg>添加参数</button>
        <button type="button" class="btn small danger" data-remove-test>移除测试</button></div></fieldset>`,
      );
    }
    settings.tests.forEach(addTest);
    f.dataset.address = location.hash;
    f.oninput = f.onchange = (event) => {
      const group = event.target.closest('[data-test-index]');
      if (group) group.dataset.changed = 'true';
      invalidate();
    };
    f.onsubmit = (event) => event.preventDefault();
    f.onclick = (event) => {
      const b = event.target.closest('button');
      if (!b) return;
      const group = b.closest('[data-test-index]');
      if (group) group.dataset.changed = 'true';
      if (b.hasAttribute('data-add-test')) addTest();
      if (b.dataset.override) {
        const existing = $$('[name="test_name"]', f).find((el) => el.value === b.dataset.override);
        if (existing) return existing.focus();
        addTest(inherited.tests.find((t) => t.name === b.dataset.override));
      }
      if (b.hasAttribute('data-remove-test')) group.remove();
      if (b.hasAttribute('data-add-arg'))
        $('[data-argv]', group).insertAdjacentHTML('beforeend', argument(''));
      if (b.hasAttribute('data-remove-arg')) b.closest('.test-arg').remove();
      invalidate();
      d.dataset.editorDirty = 'true';
    };
    function draft() {
      const hooks = [...settings.hooks],
        i = v.rule.value,
        h = hooks[i];
      if (v.handler.value) {
        let name = 'remote-tests';
        for (let n = 2; hooks.some((entry) => entry.name === name); n++) name = 'remote-tests-' + n;
        const rule = { ...(h || { name, actions: ['test'] }), handler: v.handler.value };
        if (rule.handler === 'require_rch')
          rule.rch = {
            mode: 'job',
            require_remote: true,
            ...h?.rch,
            worker: v.worker.value,
            profile: v.profile.value,
          };
        else rule.reason = v.reason.value;
        if (h) hooks[i] = rule;
        else hooks.push(rule);
      } else if (h) hooks.splice(Number(i), 1);
      const tests = $$('[data-test-index]', list).map((group) => {
        const original = settings.tests[group.dataset.testIndex];
        // Textareas normalize CRLF. Do not rewrite a reviewed argv when the
        // administrator only edits a rule or another test.
        if (original && !group.dataset.changed) return original;
        const get = (name) => $('[name="' + name + '"]', group).value;
        const argv = $$('[name="arg"]', group).map((el) => el.value);
        if (!argv[0]?.trim()) throw new Error('每个测试都需要可执行文件。');
        return {
          ...original,
          name: get('test_name'),
          description: get('description'),
          cwd: get('cwd'),
          timeout_seconds: Number(get('timeout')),
          argv,
        };
      });
      return { ...settings, hooks, tests };
    }
    const stale = async (error) => {
      if (!current() || !d.isConnected) return;
      if (error.code === 'VERSION_CHANGED') {
        await executionEditor(space, id, '版本冲突，已重新读取保存的设置。请重新核对修改。');
      } else status.textContent = error.message;
    };
    $('[data-preview]', d).onclick = (event) =>
      busy(event.currentTarget, async () => {
        if (!current() || !f.reportValidity()) return;
        invalidate();
        const seq = revision;
        try {
          const next = draft();
          const out = await post(url + '/preview', {
            expected_version: saved.version,
            settings: next,
          });
          if (!current() || !d.isConnected || revision !== seq) return;
          const conflict = out.routes.some((r) => r.provider === 'conflict');
          const changes = ['hooks', 'tests'].flatMap((key) => {
            const before = settings[key],
              after = next[key];
            const updated = after.filter((x) => !before.some((y) => json(y) === json(x)));
            const removed = before.filter((x) => !after.some((y) => x.name === y.name));
            return [
              ...updated.map((x) => '新增或修改 · ' + x.name),
              ...removed.map((x) => '移除 · ' + x.name),
            ];
          });
          review.innerHTML = `<h3>审核变更 · v${saved.version}</h3><p>${esc(changes.join('，') || '没有变更')}</p>
          <h3>影响范围 · ${out.routes.length} 个项目${id ? '' : '及未来项目'}</h3>${out.routes.map((r) => row(r.alias, routeSummary(r))).join('')}`;
          status.textContent = conflict ? '策略冲突，未保存。' : '预览完成，未启动测试。';
          if (!conflict && changes.length) {
            approved = change(saved, { settings: next }, newKey());
            saveButton.disabled = false;
          }
          status.scrollIntoView({ block: 'nearest' });
        } catch (error) {
          await stale(error);
        }
      });
    saveButton.onclick = () =>
      busy(saveButton, async () => {
        if (!current() || !approved || !d.isConnected) return;
        const body = approved;
        for (const control of f.elements) control.disabled = true;
        $('[data-preview]', d).disabled = true;
        try {
          await save(url, body, true);
          if (!current() || !d.isConnected) return;
          await closeModal(d);
          if (route().id === space.id) await renderPage(false);
          toast('已保存，未启动测试。');
        } catch (error) {
          await stale(error);
          if (d.isConnected) {
            for (const control of f.elements) control.disabled = false;
            $('[data-preview]', d).disabled = false;
            v.handler.onchange();
          }
        }
      });
  }

  async function html() {
    const address = route(),
      login = S.session,
      page = location.hash,
      renderSeq = S.renderSeq;
    const editor = $('.test-editor');
    if (editor && editor.dataset.address !== page) await closeModal(editor.closest('.modal'));
    if (!address.id) {
      const out = await api('/api/spaces');
      if (login !== S.session || page !== location.hash || renderSeq !== S.renderSeq) return '';
      snapshot = { spaces: out.spaces };
      return `<div id="workspace-page">${heading('工作空间', 'WORKSPACES', '把资源放进工作空间，配置映射、成员和连接权限。', button('new-space', '新建工作空间'))}${panel('工作空间', out.spaces.map((x) => row(x.label, '资源和 MCP 连接独立绑定到这个工作空间。', `<a class="btn primary" href="#spaces/${enc(x.id)}">打开</a>`)).join('') || empty('先建立一个工作空间。'))}</div>`;
    }
    const space = await api(root(address.id));
    const allowedTabs = tabs.filter(
      ([id]) =>
        !['members', 'sources', 'devices', 'execution', 'mcp'].includes(id) ||
        manage(space, id === 'members' ? 'members' : 'resources'),
    );
    if (!allowedTabs.some(([id]) => id === address.tab))
      throw new Error('这个工作空间没有提供该管理页面。');
    let data, content;
    if (address.tab === 'execution') {
      data = await api(root(space.id) + '/execution?details=true');
      content = executionPage(data);
    } else if (address.tab === 'mcp') {
      content =
        (await CodePierGateway.html(space.id)) + (await CodePierExternalPlugins.html(space.id));
    } else {
      data = await api(root(space.id) + '/' + address.tab);
      const rows = data[address.tab] || [];
      const editable = manage(
        space,
        address.tab === 'profiles'
          ? 'profiles'
          : address.tab === 'members'
            ? 'members'
            : 'resources',
      );
      let add =
        address.tab !== 'connections' && editable
          ? button('new-' + address.tab, '添加 ' + titles[address.tab]) +
            (address.tab === 'members' && editable ? button('invite', '建立邀请') : '')
          : '';
      if (address.tab === 'projects') content = projectCollection(rows, { editable });
      if (address.tab === 'sources')
        content = rows
          .map((x) =>
            row(
              x.name,
              `${x.enabled ? '已启用' : '已停用'} · ${esc(x.source_kind)} · ${esc(x.device_path || x.subpath)} · ${x.mode === 'write' ? '可写' : '只读'} · ${x.allow_tasks ? '允许命令' : '不允许命令'}<br>${(x.views || []).map((v) => `${esc(v.device_name)} → <code>${esc(v.root)}</code>`).join('<br>')}<br>文件设备：${esc(x.files_device_id || '不可用')} · Shell 默认：${esc(x.default_device_id || '不可用')}（${esc(x.shell_origin || '')}）${x.unavailable ? '<br>' + esc(x.unavailable.message) : ''}`,
              button('source', '编辑', x.id) +
                (editable && x.enabled ? button('deactivate-source', '停用', x.id) : '') +
                button('browse', '浏览', x.id) +
                button('remove-source', '移除', x.id),
            ),
          )
          .join('');
      if (address.tab === 'devices')
        content = rows
          .map((x) =>
            row(
              x.name,
              `${x.online ? '在线' : '离线'} · ${x.info?.platform ? esc(x.info.platform) : ''}`,
              button('device-detail', '设备详情', x.id),
            ),
          )
          .join('');
      if (address.tab === 'vps')
        content = rows
          .map((x) =>
            row(
              x.name,
              `${esc(x.host_alias)} · ${esc(x.status)}${x.execution_blocker ? ' · ' + esc(x.execution_blocker) : ''} · ${esc({ top_level: '顶层 VPS', project_only: '仅 Project 类别', both: '顶层与 Project 类别' }[x.display_mode])}<br>${x.projects.map((p) => esc(p.alias)).join(' · ')}${x.runner_name ? '<br>Runner：' + esc(x.runner_name) + ' / ' + esc(x.host_alias) : ''}`,
              (editable ? button('remove-vps', '移除', x.id) : '') +
                (x.can_execute ? button('vps-command', '运行命令', x.id) : ''),
            ),
          )
          .join('');
      if (address.tab === 'profiles')
        content = rows
          .map((x) =>
            row(
              x.label,
              `${x.enabled ? '启用' : '停用'} · v${x.version} · ${vpsScope(x.policy)}<details><summary>资源与操作权限</summary>${pretty(x.policy)}</details>`,
              editable ? button('profile', '编辑权限', x.id) : '',
            ),
          )
          .join('');
      if (address.tab === 'connections')
        content = rows
          .map((x) =>
            row(
              x.name,
              `${esc(x.profile?.label || '')} · ${esc(x.status)} · ${x.consent_mode === 'live' ? '明确同意跟随 Profile' : '固定同意范围'} · 到期 ${esc(timeText(x.expires))}${x.status === 'active' ? '<br>' + vpsScope(x.permissions, x.fixed_without_vps) : ''}<details><summary>有效权限 / 连接身份</summary><code>${esc(x.id)}</code>${pretty(x.permissions)}</details>${x.unavailable_reason ? '<p>' + esc(x.unavailable_reason) + '</p>' : ''}`,
              x.status !== 'revoked'
                ? button('plugin-consent', '外部插件动作同意', x.id) +
                    button('revoke', '撤销', x.id)
                : '',
            ),
          )
          .join('');
      if (address.tab === 'members') {
        content = rows
          .map((x) =>
            row(
              x.display_name || x.username,
              `${esc(x.source)} · ${x.active && !x.blocked ? '有效' : '暂停'}<details><summary>直接成员权限</summary>${pretty(x.policy)}</details>`,
              (x.source === 'manual' ? button('member', '编辑直接权限', x.user_id) : '') +
                button(
                  'suspend-member',
                  x.blocked ? '恢复成员' : '暂停成员',
                  x.user_id,
                  `data-blocked="${x.blocked ? '1' : '0'}"`,
                ),
            ),
          )
          .join('');
        if (editable) {
          const invited = await api(root(space.id) + '/invites');
          data.invitations = invited.invitations;
          content +=
            '<h3>工作空间邀请</h3>' +
            invited.invitations
              .map((invite) =>
                row(
                  invite.used_by ? '已使用的邀请' : '待接受的邀请',
                  `到期 ${esc(timeText(invite.expires))}<details><summary>邀请授予的直接权限</summary>${pretty(invite.policy)}</details>`,
                  invite.used_by
                    ? ''
                    : button(
                        'revoke-invite',
                        '撤销邀请',
                        invite.id,
                        `data-ws-invite="${esc(invite.id)}"`,
                      ),
                ),
              )
              .join('');
        }
      }
      if (editable && ['vps', 'devices'].includes(address.tab)) {
        data.selection = await api(
          root(space.id) + '/' + (address.tab === 'vps' ? 'vps-selection' : 'device-selection'),
        );
        const projects =
          address.tab === 'vps' ? (await api(root(space.id) + '/projects')).projects : [];
        if (login !== S.session || page !== location.hash || renderSeq !== S.renderSeq) return '';
        content = CodePierWorkspaceSelections.html(space, address.tab, data.selection, projects);
        add = '';
      } else {
        CodePierWorkspaceSelections.reset();
      }
      content = panel(
        titles[address.tab],
        content || empty(address.tab === 'connections' ? '尚无 MCP 连接。' : '尚无项目。'),
        add,
      );
      if (address.tab === 'connections') {
        const settings = await api('/api/settings');
        data.mcp_url = settings.mcp_url;
        content =
          panel(
            'MCP 连接设置',
            select(
              'mcp_auth_mode',
              '连接方式',
              [
                ['oauth', 'OAuth（Gemini / ChatGPT）'],
                ['token', '访问令牌（PAT）'],
              ],
              'oauth',
              'id="workspace-mcp-mode"',
            ) +
              field(
                'mcp_endpoint',
                'MCP Server URL',
                settings.mcp_url,
                'id="workspace-mcp-url" readonly spellcheck="false"',
              ) +
              '<div class="actions">' +
              button('copy-mcp-url', '复制 MCP 地址') +
              '</div>' +
              '<div id="workspace-mcp-oauth-setup"><p class="form-note">在客户端添加此地址并选择 OAuth / 动态客户端注册（DCR）。登录后选择工作空间和 Profile。</p>' +
              '<p class="form-note">Gemini Apps：在「已连接的应用」添加自定义应用，粘贴公开 HTTPS 地址。Hub 默认支持 Google 生成的回调地址。Gemini CLI 可使用 <code>/mcp auth</code>。</p></div>' +
              '<div id="workspace-mcp-token-setup" hidden><p class="form-note">创建令牌后，将它作为客户端的 Bearer 凭据。</p>' +
              button('new-connections', '创建访问令牌') +
              '</div>' +
              '<p class="form-note">不要添加 authorization=role、space 或 profile 参数。更换 Hub 数据库后，请新建客户端连接，不要仅重连旧 OAuth 注册。</p>',
          ) + content;
      }
    }
    if (login !== S.session || page !== location.hash || renderSeq !== S.renderSeq) return '';
    snapshot = { space, address, data };
    const pending = new URLSearchParams(location.search).get('authorize');
    return `<div id="workspace-page">${heading(space.label, 'WORKSPACE', '资源先进入工作空间；Project 只使用文件来源已提供的设备。', `<a class="btn" href="#spaces">全部工作空间</a>${manage(space, 'workspace') ? button('settings', '工作空间设置') : ''}`)}<nav class="product-tabs" aria-label="工作空间设置">${allowedTabs.map(([id, label]) => `<a class="btn ${address.tab === id ? 'primary' : 'ghost'}" href="#spaces/${enc(space.id)}/${id}" ${address.tab === id ? 'aria-current="page"' : ''}>${esc(label)}</a>`).join('')}</nav>${pending && address.tab === 'profiles' ? notice(`建立 Profile 后仍需返回确认授权。${button('return-consent', '返回 MCP 授权', pending)}`) : ''}${content}</div>`;
  }

  async function chooseSpace(title, proceed) {
    const out = await api('/api/spaces');
    if (!out.spaces.length) throw new Error('先建立工作空间，然后分配资源。');
    const d = modal(
      title,
      select(
        'space',
        '工作空间',
        [['', '请选择工作空间'], ...options(out.spaces, 'label')],
        '',
        'required',
      ),
      '<button class="btn ghost" data-action="close-modal">取消</button><button class="btn primary" id="workspace-next">继续</button>',
    );
    $('#workspace-next', d).onclick = () =>
      busy($('#workspace-next', d), async () => {
        const id = $('select', d).value;
        if (!id) throw new Error('请选择工作空间。');
        await closeModal(d);
        await proceed(id);
      });
  }
  async function newSpace() {
    form(
      '新建工作空间',
      field('label', '名称', '', 'required maxlength="100"'),
      (f, key) => post('/api/spaces', { label: f.elements.label.value, idempotency_key: key }),
      null,
      async (x) => {
        await CodePierIdentity.refresh();
        await navigate('spaces/' + enc(x.id));
      },
    );
  }
  async function settings(space) {
    form(
      '工作空间设置',
      field('label', '名称', space.label, 'required maxlength="100"') +
        check('active', '启用工作空间', !!space.active),
      (f, key) =>
        save(
          root(space.id),
          change(space, { label: f.elements.label.value, active: f.elements.active.checked }, key),
          true,
        ),
    );
  }

  async function sourceEditor(space, old = null) {
    const current = viewIntent();
    const [folders, pools] = await Promise.all([api('/api/folders'), api('/api/storage-pools')]);
    if (!current()) return;
    let mapRows = [],
      load = 0;
    const d = form(
      old ? '编辑文件来源' : '导入 Folder / Storage Pool',
      field('name', '名称', old?.name, 'required maxlength="100"') +
        select(
          'source_kind',
          '来源类型',
          [
            ['folder', 'Folder · 单设备目录'],
            ['storage', 'Storage Pool · 共享存储'],
          ],
          old?.source_kind || 'folder',
          old ? 'disabled' : '',
        ) +
        '<div data-folder-resource>' +
        select(
          'folder_resource_id',
          'Folder 资源',
          [['', '请选择'], ...options(folders.folders.filter((x) => x.enabled))],
          old?.folder_resource_id,
          old ? 'disabled' : '',
        ) +
        '</div>' +
        '<div data-pool-resource>' +
        select(
          'pool_id',
          'Storage Pool 资源',
          [['', '请选择'], ...options(pools.pools.filter((x) => x.enabled))],
          old?.pool_id,
          old ? 'disabled' : '',
        ) +
        '<div data-source-mappings></div><div data-source-defaults></div></div>' +
        field('subpath', '提供的根目录或子目录', old?.subpath || '.', 'required maxlength="4096"') +
        select(
          'mode',
          '文件访问',
          [
            ['read', '只读'],
            ['write', '可写'],
          ],
          old?.mode || 'read',
        ) +
        check('allow_tasks', '允许命令执行', !!old?.allow_tasks) +
        check('enabled', '启用', old ? !!old.enabled : true) +
        notice(
          'Folder 与 Storage Pool 都可直接作为 Project 来源。映射设备无需另外加入工作空间；导入不会授予独立设备访问权，也不会挂载或同步文件。',
        ),
      (f, key) => {
        const v = f.elements,
          pool = v.source_kind.value === 'storage';
        if (pool && !values(f, 'mapping_ids').length) throw new Error('至少选择一个来源映射。');
        const files =
          pool && v.files_mode.value === 'custom'
            ? { mode: 'custom', device_id: v.files_device_id.value }
            : { mode: 'inherit' };
        const shell =
          pool && v.shell_mode.value === 'custom'
            ? {
                mode: 'custom',
                default_device_id: v.default_device_id.value,
                allowed_device_ids: values(f, 'allowed_device_ids'),
              }
            : { mode: pool ? v.shell_mode.value : 'inherit' };
        return save(
          root(space.id) + '/sources' + (old ? '/' + enc(old.id) : ''),
          change(
            old,
            {
              name: v.name.value,
              source_kind: v.source_kind.value,
              ...(pool
                ? { pool_id: v.pool_id.value, mapping_ids: values(f, 'mapping_ids') }
                : { folder_resource_id: v.folder_resource_id.value }),
              subpath: v.subpath.value,
              mode: v.mode.value,
              allow_tasks: v.allow_tasks.checked,
              enabled: v.enabled.checked,
              files,
              shell,
            },
            key,
          ),
          !!old,
        );
      },
    );
    const f = $('form', d),
      v = f.elements;
    const updateDefaults = () => {
      const pool = pools.pools.find((x) => x.id === v.pool_id.value);
      const selected = mapRows.filter((x) => values(f, 'mapping_ids').includes(x.id));
      const executable = selected.filter(
        (x) =>
          x.shell_capable &&
          (!pool?.shell_allowed_device_ids.length ||
            pool.shell_allowed_device_ids.includes(x.device_id)),
      );
      const prior = {
        filesMode: v.files_mode?.value ?? old?.files?.mode ?? 'inherit',
        fs: v.files_device_id?.value ?? old?.files?.device_id ?? '',
        shellMode: v.shell_mode?.value ?? old?.shell?.mode ?? 'inherit',
        shell: v.default_device_id?.value ?? old?.shell?.default_device_id ?? '',
        allowed: v.allowed_device_ids
          ? values(f, 'allowed_device_ids')
          : old?.shell?.allowed_device_ids || [],
      };
      const name = (id) => mapRows.find((x) => x.device_id === id)?.device_name || id || '未配置';
      $('[data-source-defaults]', d).innerHTML =
        select(
          'files_mode',
          '文件设备',
          [
            ['inherit', '继承 Pool：' + name(pool?.default_fs_device_id)],
            ['custom', '覆盖'],
          ],
          prior.filesMode,
        ) +
        '<div data-files-custom>' +
        select(
          'files_device_id',
          '文件设备覆盖',
          [
            ['', '请选择'],
            ...selected
              .filter((x) => v.mode.value !== 'write' || x.writable)
              .map((x) => [x.device_id, x.device_name]),
          ],
          prior.fs,
        ) +
        '</div>' +
        select(
          'shell_mode',
          'Shell 设置',
          [
            ['inherit', '继承 Pool：' + name(pool?.default_shell_device_id)],
            ['custom', '覆盖'],
            ['disabled', '停用'],
          ],
          prior.shellMode,
        ) +
        '<div data-shell-custom>' +
        select(
          'default_device_id',
          '默认 Shell 设备',
          [['', '请选择'], ...executable.map((x) => [x.device_id, x.device_name])],
          prior.shell,
        ) +
        multi(
          'allowed_device_ids',
          'Shell 允许设备（不选即来源内全部符合条件的映射）',
          executable.map((x) => [x.device_id, x.device_name]),
          prior.allowed,
        ) +
        '</div><p data-default-message class="form-note"></p>';
      const update = () => {
        const fsCustom = v.files_mode.value === 'custom',
          shellCustom = v.shell_mode.value === 'custom';
        $('[data-files-custom]', d).hidden = !fsCustom;
        v.files_device_id.required = fsCustom;
        $('[data-shell-custom]', d).hidden = !shellCustom;
        v.default_device_id.required = shellCustom;
        const missing = [];
        if (!fsCustom && !selected.some((x) => x.device_id === pool?.default_fs_device_id))
          missing.push('已排除 Pool 文件默认设备，请选择覆盖或恢复该映射。');
        if (
          v.allow_tasks.checked &&
          v.shell_mode.value === 'inherit' &&
          !executable.some((x) => x.device_id === pool?.default_shell_device_id)
        )
          missing.push('已排除 Pool Shell 默认设备，请选择覆盖或恢复该映射。');
        $('[data-default-message]', d).textContent = missing.join(' ');
        v.pool_id.setCustomValidity(missing.join(' '));
      };
      v.files_mode.onchange = update;
      v.shell_mode.onchange = update;
      update();
    };
    const loadMappings = async () => {
      const ticket = ++load,
        id = v.pool_id.value;
      mapRows = [];
      $('[data-source-mappings]', d).replaceChildren();
      $('[data-source-defaults]', d).replaceChildren();
      if (!id) return;
      const out = await api('/api/storage-pools/' + enc(id) + '/mappings');
      if (!d.isConnected || ticket !== load || v.source_kind.value !== 'storage') return;
      mapRows = out.mappings.filter((x) => x.available);
      $('[data-source-mappings]', d).innerHTML = multi(
        'mapping_ids',
        '提供的设备映射',
        mapRows.map((x) => [x.id, x.device_name + ' → ' + x.path]),
        old?.mapping_ids || mapRows.map((x) => x.id),
      );
      $$('input[name="mapping_ids"]', d).forEach((n) => (n.onchange = updateDefaults));
      updateDefaults();
    };
    const updateKind = () => {
      const pool = v.source_kind.value === 'storage';
      $('[data-folder-resource]', d).hidden = pool;
      $('[data-pool-resource]', d).hidden = !pool;
      v.folder_resource_id.required = !pool;
      v.folder_resource_id.disabled = pool || !!old;
      v.pool_id.required = pool;
      $$('input, select', $('[data-pool-resource]', d)).forEach((n) => {
        n.disabled = !pool || (n.name === 'pool_id' && !!old);
      });
      if (!pool) v.pool_id.setCustomValidity('');
      if (v.mode.value !== 'write') {
        v.allow_tasks.checked = false;
        v.allow_tasks.disabled = true;
      } else v.allow_tasks.disabled = false;
      if (pool && v.pool_id.value) updateDefaults();
    };
    v.source_kind.onchange = updateKind;
    v.mode.onchange = updateKind;
    v.allow_tasks.onchange = () => {
      if (v.source_kind.value === 'storage') updateDefaults();
    };
    v.pool_id.onchange = () => void loadMappings().catch((e) => toast(e.message, true));
    updateKind();
    await loadMappings();
    return d;
  }
  async function browse(space, folder, path = '.') {
    const data = await settled(
      api(
        root(space.id) + '/sources/' + enc(folder.id) + '/browse?' + new URLSearchParams({ path }),
      ),
    );
    modal(
      '文件来源 · ' + folder.name,
      pretty(data) + notice('Project 可绑定根目录 “.” 或其中一个相对子目录。'),
    );
  }
  async function projectEditor(id = null, spaceId = '') {
    const current = viewIntent();
    if (!id && !spaceId)
      return chooseSpace('Project 所属工作空间', (chosen) => projectEditor(null, chosen));
    let old = null;
    if (id) {
      await loadBasics();
      if (!current()) return;
      old = S.projects.find((p) => p.id === id);
      if (!old) throw new Error('Project 不存在或不可访问。');
      spaceId = old.workspace?.id;
    }
    if (!spaceId) throw new Error('无法定位 Project 的工作空间；请从工作空间打开该项目。');
    const folders = (await api(root(spaceId) + '/sources')).sources.filter((x) => x.enabled);
    if (!current()) return;
    if (!folders.length)
      throw new Error('先在这个工作空间导入 Folder 或 Storage Pool，再建立 Project。');
    form(
      old ? '编辑 Project' : '新建 Project',
      field('alias', '项目名称', old?.alias, 'required maxlength="100"') +
        field('description', '说明', old?.description, 'maxlength="2000"') +
        select('source_id', '工作空间文件来源', options(folders), old?.source_id, 'required') +
        field(
          'subpath',
          '根目录或相对子目录',
          old?.subpath || '.',
          'required maxlength="4096" aria-describedby="project-subpath-help"',
        ) +
        '<p class="form-note" id="project-subpath-help">使用工作空间文件来源的相对子目录；“.” 使用来源根目录，不能越出范围。</p>' +
        '<div data-folder-preview class="form-note"></div>' +
        notice(
          '每个 Project 只引用一个 Folder 或 Storage Pool 来源。使用 “.” 绑定根目录；不能越出来源范围。',
        ),
      (f, key) =>
        save(
          old ? '/api/projects/' + enc(id) : root(spaceId) + '/projects',
          change(
            old,
            {
              alias: f.elements.alias.value,
              description: f.elements.description.value,
              source_id: f.elements.source_id.value,
              subpath: f.elements.subpath.value,
            },
            key,
          ),
          !!old,
        ),
      (f, d) => {
        const preview = () => {
          const x = folders.find((x) => x.id === f.elements.source_id.value);
          $('[data-folder-preview]', d).innerHTML = (x?.views || [])
            .map((v) => `${esc(v.device_name)} → <code>${esc(v.logical_root || v.root)}</code>`)
            .join('<br>');
        };
        f.elements.source_id.onchange = preview;
        preview();
      },
    );
  }
  async function projectDetail(id) {
    const current = viewIntent();
    await loadBasics();
    if (!current()) return;
    const old = S.projects.find((x) => x.id === id);
    if (!old) throw new Error('Project 不可访问。');
    const result = await api('/api/projects/' + enc(id) + '/vps');
    if (!current()) return;
    const d = modal(
      'Project · ' + old.alias,
      `<p>${esc(old.description)}</p><dl class="kv"><dt>工作目录</dt><dd><code>${esc(old.root)}</code></dd><dt>工作空间</dt><dd>${esc(old.workspace?.label || '')}</dd></dl>` +
        panel(
          'VPS',
          result.vps
            .map((v) =>
              row(
                v.name,
                `SSH Alias：${esc(v.host_alias)} · ${esc(v.status)}${v.execution_blocker ? ' · ' + esc(v.execution_blocker) : ''}`,
                v.can_execute ? button('project-vps-command', '运行命令', v.id) : '',
              ),
            )
            .join('') || empty('没有在这个 Project 类别显示的 VPS。'),
        ),
      `<button class="btn" data-ws-project-folder>文件来源</button><button class="btn" data-ws-project-shell>Shell</button><button class="btn" data-ws-project-artifacts>产物 / 下载</button><button class="btn primary" data-ws-project-tools>开发工具</button>`,
      true,
    );
    $('[data-ws-project-folder]', d).onclick = async () => {
      await closeModal(d);
      await projectEditor(id);
    };
    $('[data-ws-project-shell]', d).onclick = async () => {
      await closeModal(d);
      await shellEditor(old.workspace?.id, id);
    };
    $('[data-ws-project-artifacts]', d).onclick = async () => {
      await closeModal(d);
      await navigate('project/' + enc(id) + '/artifacts');
    };
    $('[data-ws-project-tools]', d).onclick = async () => {
      await closeModal(d);
      await navigate('project/' + enc(id) + '/tools');
    };
    $$('[data-ws-action="project-vps-command"]', d).forEach(
      (b) =>
        (b.onclick = () => {
          closeModal(d);
          void commandVPS(
            result.vps.find((x) => x.id === b.dataset.id),
            id,
          );
        }),
    );
  }
  async function shellEditor(spaceId, projectId = '') {
    const url = '/api/projects/' + enc(projectId) + '/shell';
    const state = await api(url);
    const devices = state.devices;
    const old = state.settings;
    form(
      'Project Shell',
      select(
        'mode',
        '执行设置',
        [
          ['inherit', '继承文件来源'],
          ['custom', '自定义'],
          ['disabled', '停用'],
        ],
        old.mode,
      ) +
        '<div data-custom-shell>' +
        select(
          'default_device_id',
          '默认执行设备',
          [['', '请选择'], ...options(devices)],
          old.default_device_id || '',
        ) +
        multi(
          'allowed_device_ids',
          '允许的设备（不选＝该来源提供的全部可用选项）',
          options(devices),
          old.allowed_device_ids,
        ) +
        '</div>' +
        (state.resolved
          ? `<details><summary>当前解析结果</summary>${pretty(state.resolved)}</details>`
          : '') +
        (state.resolved_error ? notice(esc(state.resolved_error.message)) : '') +
        notice('自定义只选择文件来源提供的设备。默认设备不可用时失败，不自动切换。'),
      (f, key) => {
        const custom = f.elements.mode.value === 'custom';
        return save(
          url,
          change(
            state,
            {
              settings: {
                mode: f.elements.mode.value,
                ...(custom
                  ? {
                      default_device_id: f.elements.default_device_id.value,
                      allowed_device_ids: values(f, 'allowed_device_ids'),
                    }
                  : {}),
              },
            },
            key,
          ),
          true,
        );
      },
      (f, d) => {
        const update = () => {
          const on = f.elements.mode.value === 'custom';
          $('[data-custom-shell]', d).hidden = !on;
          f.elements.default_device_id.required = on;
        };
        f.elements.mode.onchange = update;
        update();
      },
    );
  }

  async function folderInventoryEditor(old = null) {
    const current = viewIntent(),
      inventory = await api('/api/devices');
    if (!current()) return;
    form(
      old ? '编辑 Folder 资源' : '新增 Folder 资源',
      field('name', '名称', old?.name, 'required maxlength="100"') +
        select(
          'device_id',
          '设备',
          options(inventory.devices),
          old?.device_id,
          old ? 'disabled' : 'required',
        ) +
        field('device_path', '设备绝对路径', old?.device_path, 'required maxlength="4096"') +
        select(
          'mode',
          '文件能力',
          [
            ['read', '只读'],
            ['write', '可写'],
          ],
          old?.mode || 'read',
        ) +
        check('allow_tasks', '允许命令执行', !!old?.allow_tasks) +
        check('enabled', '启用', old ? !!old.enabled : true) +
        notice(
          '一个 Folder 只指向一个设备目录。保存由 Runner 验证路径和能力；随后可导入工作空间并缩小子目录范围。',
        ),
      (f, key) =>
        save(
          '/api/folders' + (old ? '/' + enc(old.id) : ''),
          change(
            old,
            {
              name: f.elements.name.value,
              device_id: f.elements.device_id.value,
              device_path: f.elements.device_path.value,
              mode: f.elements.mode.value,
              allow_tasks: f.elements.allow_tasks.checked,
              enabled: f.elements.enabled.checked,
            },
            key,
          ),
          !!old,
        ),
      (f) => {
        const update = () => {
          f.elements.allow_tasks.disabled = f.elements.mode.value !== 'write';
          if (f.elements.allow_tasks.disabled) f.elements.allow_tasks.checked = false;
        };
        f.elements.mode.onchange = update;
        update();
      },
    );
  }
  async function poolEditor(old = null) {
    const current = viewIntent();
    const inventory = await api('/api/devices');
    const rows = old ? (await api('/api/storage-pools/' + enc(old.id) + '/mappings')).mappings : [];
    if (!current()) return;
    const devices = inventory.devices.filter((x) => x.enabled);
    const d = form(
      old ? '编辑 Storage Pool' : '新增 Storage Pool',
      field('name', '名称', old?.name, 'required maxlength="100"') +
        field(
          'abstract_base',
          '逻辑根路径',
          old?.abstract_base || '/storage/',
          'required maxlength="4096"',
        ) +
        (!old
          ? '<fieldset class="ws-options"><legend>设备路径映射</legend>' +
            devices
              .map(
                (x) =>
                  check('mapping_device', '纳入 ' + x.name, false).replace(
                    'name="mapping_device"',
                    `name="mapping_device" value="${esc(x.id)}"`,
                  ) +
                  field(
                    'mapping_path_' + x.id,
                    x.name + ' 的绝对路径',
                    '',
                    'maxlength="4096" data-pool-path="' + esc(x.id) + '"',
                  ),
              )
              .join('') +
            '</fieldset>'
          : '') +
        '<div data-pool-defaults></div>' +
        check('enabled', '启用', old ? !!old.enabled : true) +
        (!old
          ? check(
              'confirmed_same_storage',
              '我已确认各设备映射的是同一份共享数据，不是独立 Git clone',
            )
          : '') +
        notice(
          'Pool 拥有独立的文件和 Shell 默认设备。工作空间可继承或覆盖；离线默认设备不会触发自动换机。',
        ),
      (f, key) =>
        save(
          '/api/storage-pools' + (old ? '/' + enc(old.id) : ''),
          change(
            old,
            {
              name: f.elements.name.value,
              abstract_base: f.elements.abstract_base.value,
              enabled: f.elements.enabled.checked,
              default_fs_device_id: f.elements.default_fs_device_id.value,
              default_shell_device_id: f.elements.default_shell_device_id.value,
              shell_allowed_device_ids: values(f, 'shell_allowed_device_ids'),
              ...(!old
                ? {
                    confirmed_same_storage: f.elements.confirmed_same_storage.checked,
                    mappings: values(f, 'mapping_device').map((id) => ({
                      device_id: id,
                      path: f.elements['mapping_path_' + id].value,
                    })),
                  }
                : {}),
            },
            key,
          ),
          !!old,
        ),
    );
    const f = $('form', d);
    const update = () => {
      const selected = old
        ? rows.filter((x) => x.available)
        : values(f, 'mapping_device').map((id) => ({
            device_id: id,
            device_name: devices.find((x) => x.id === id).name,
            shell_capable: devices.find((x) => x.id === id).info?.shell_enabled !== false,
          }));
      const executable = selected.filter((x) => x.shell_capable);
      const fs = f.elements.default_fs_device_id?.value ?? old?.default_fs_device_id ?? '';
      const shell = f.elements.default_shell_device_id?.value ?? old?.default_shell_device_id ?? '';
      const allowed = f.elements.shell_allowed_device_ids
        ? values(f, 'shell_allowed_device_ids')
        : old?.shell_allowed_device_ids || [];
      $('[data-pool-defaults]', d).innerHTML =
        select(
          'default_fs_device_id',
          'Pool 文件默认设备',
          [['', '请选择'], ...selected.map((x) => [x.device_id, x.device_name])],
          fs,
          'required',
        ) +
        select(
          'default_shell_device_id',
          'Pool Shell 默认设备',
          [['', '请选择'], ...executable.map((x) => [x.device_id, x.device_name])],
          shell,
          'required',
        ) +
        multi(
          'shell_allowed_device_ids',
          'Shell 允许设备（不选即全部符合条件的映射）',
          executable.map((x) => [x.device_id, x.device_name]),
          allowed,
        );
      if (!old)
        $$('[data-pool-path]', d).forEach((n) => {
          n.required = values(f, 'mapping_device').includes(n.dataset.poolPath);
          n.disabled = !n.required;
        });
    };
    if (!old) {
      f.elements.confirmed_same_storage.required = true;
      $$('[name="mapping_device"]', d).forEach((n) => (n.onchange = update));
    }
    update();
  }
  async function mappings(pool) {
    const [data, inventory] = await Promise.all([
      api('/api/storage-pools/' + enc(pool.id) + '/mappings'),
      api('/api/devices'),
    ]);
    const d = modal(
      '存储映射 · ' + pool.name,
      data.mappings
        .map((x) =>
          row(
            x.device_name,
            `<code>${esc(x.path)}</code> · ${x.enabled ? '启用' : '停用'}`,
            button('mapping-edit', '编辑', x.id) + button('mapping-remove', '移除', x.id),
          ),
        )
        .join('') || empty('先在设备上挂载相同的存储，再添加路径映射。'),
      '<button class="btn ghost" data-action="close-modal">关闭</button><button class="btn primary" data-new-mapping>添加映射</button>',
      true,
    );
    const editor = (old = null) => {
      closeModal(d);
      form(
        '设备路径映射',
        select(
          'device_id',
          '设备',
          options(inventory.devices),
          old?.device_id,
          old ? 'disabled' : 'required',
        ) +
          field('path', '设备上的真实绝对路径', old?.path, 'required maxlength="4096"') +
          check('enabled', '启用', old ? !!old.enabled : true) +
          check(
            'confirmed_same_storage',
            '我已确认各设备映射的是同一份共享数据，不是独立 Git clone',
          ) +
          notice('系统将通过这台设备校验目录。不会挂载文件系统或同步内容。'),
        (f, key) =>
          save(
            '/api/storage-pools/' + enc(pool.id) + '/mappings' + (old ? '/' + enc(old.id) : ''),
            change(
              old,
              {
                device_id: f.elements.device_id.value,
                path: f.elements.path.value,
                enabled: f.elements.enabled.checked,
                confirmed_same_storage: f.elements.confirmed_same_storage.checked,
              },
              key,
            ),
            !!old,
          ),
        (f) => {
          f.elements.confirmed_same_storage.required = true;
        },
        () => mappings(pool),
      );
    };
    $('[data-new-mapping]', d).onclick = () => editor();
    $$('[data-ws-action="mapping-edit"]', d).forEach(
      (b) => (b.onclick = () => editor(data.mappings.find((x) => x.id === b.dataset.id))),
    );
    $$('[data-ws-action="mapping-remove"]', d).forEach(
      (b) =>
        (b.onclick = () =>
          busy(b, async () => {
            const x = data.mappings.find((x) => x.id === b.dataset.id);
            if (!confirm('仅移除映射登记？实物文件不会被删除。')) return;
            await api(
              '/api/storage-pools/' +
                enc(pool.id) +
                '/mappings/' +
                enc(x.id) +
                '?expected_version=' +
                x.version,
              { method: 'DELETE' },
            );
            closeModal(d);
            await mappings(pool);
          })),
    );
  }
  function deactivateSource(space, old) {
    const fields = Object.fromEntries(
      [
        'name',
        'source_kind',
        'folder_resource_id',
        'pool_id',
        'mapping_ids',
        'subpath',
        'mode',
        'files',
        'shell',
      ].map((key) => [key, old[key]]),
    );
    return form(
      '停用文件来源',
      `<p>${esc(old.name)}</p>` +
        notice(
          '停用后，这个来源不再接受新的文件或命令请求。已运行的命令仍需查看原操作回执；停用不会确认远端进程已经停止。',
        ),
      (_form, key) =>
        save(
          root(space.id) + '/sources/' + enc(old.id),
          change(old, { ...fields, allow_tasks: !!old.allow_tasks, enabled: false }, key),
          true,
        ),
    );
  }
  function policyEditorHTML(policy = {}, member = false) {
    return (
      (member
        ? multi(
            'manage',
            '直接管理权限',
            ['workspace', 'members', 'profiles', 'resources', 'connections', 'audit'].map((x) => [
              x,
              x,
            ]),
            policy.manage || [],
          )
        : '') +
      check('raw_policy', '直接使用完整 JSON 策略（复杂规则不自动转换）') +
      '<p data-policy-status class="form-note" role="status"></p><fieldset class="ws-policy-visual" data-policy-pairs aria-label="可视化资源权限"></fieldset>' +
      '<details aria-label="高级策略配置"><summary>高级策略（外部 MCP / 插件 / 精确选择器）</summary>' +
      textArea(
        'policy_extra',
        '完整策略 JSON',
        JSON.stringify(policy, null, 2),
        'spellcheck="false"',
      ) +
      '<p class="form-note">可视化模式保存 Project/VPS 选择；外部工具、文件来源委派等其他规则保留。JSON 模式以完整 JSON 为准，不使用可视化选择。</p></details>'
    );
  }
  async function bindPolicy(f, space, policy = {}) {
    const login = S.session;
    const [projects, vps] = await Promise.all([
      api(root(space.id) + '/projects'),
      api(root(space.id) + '/vps'),
    ]);
    if (!f.isConnected || login !== S.session) return;
    const visual = $('[data-policy-pairs]', f),
      raw = f.elements.raw_policy;
    const status = $('[data-policy-status]', f),
      member = !!f.elements.manage;
    // Complex rules are never flattened into a broader all-project grant.
    const representable = (value) => {
      if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
      const projectRules = value.project_rules ?? [],
        vpsRules = value.vps_rules ?? [];
      const validRules = (rules, kind, actions) =>
        Array.isArray(rules) &&
        rules.every((r) => {
          if (!r || typeof r !== 'object' || Array.isArray(r)) return false;
          const keys = [
            kind,
            'all_' + kind,
            ...(kind === 'projects' ? ['actions', 'excluded_projects'] : []),
          ];
          if (Object.keys(r).some((key) => !keys.includes(key))) return false;
          if (r['all_' + kind] !== undefined && typeof r['all_' + kind] !== 'boolean') return false;
          if (
            kind === 'projects' &&
            (!Array.isArray(r.actions) ||
              !r.actions.includes('read') ||
              r.actions.some((action) => !actions.includes(action)) ||
              new Set(r.actions).size !== r.actions.length)
          )
            return false;
          for (const key of [kind, ...(kind === 'projects' ? ['excluded_projects'] : [])]) {
            if (
              r[key] !== undefined &&
              (!Array.isArray(r[key]) ||
                r[key].some((id) => typeof id !== 'string') ||
                new Set(r[key]).size !== r[key].length)
            )
              return false;
          }
          return r['all_' + kind] || !!r[kind]?.length;
        });
      if (
        !validRules(projectRules, 'projects', ['read', 'write', 'execute', 'computer']) ||
        !validRules(vpsRules, 'vps', ['read', 'execute'])
      )
        return false;
      const all = projectRules.filter((r) => r.all_projects);
      if (all.length && (all.length !== 1 || projectRules.length !== 1 || all[0].projects?.length))
        return false;
      if (!all.length && projectRules.some((r) => r.excluded_projects?.length)) return false;
      return (
        !projectRules.some((r) =>
          [...(r.projects || []), ...(r.excluded_projects || [])].some(
            (id) => !projects.projects.some((p) => p.id === id),
          ),
        ) && !vpsRules.some((r) => (r.vps || []).some((id) => !vps.vps.some((v) => v.id === id)))
      );
    };
    const actionsFor = (rules, id, key) =>
      new Set(
        (rules || [])
          .filter(
            (r) =>
              !(r.excluded_projects || []).includes(id) &&
              (r['all_' + key] || (r[key] || []).includes(id)),
          )
          .flatMap((r) => r.actions),
      );
    const actionGroup = (kind, id, title, actions, selected) =>
      `<fieldset class="ws-options"><legend>${esc(title)}</legend>${actions.map((a) => `<label class="check"><input type="checkbox" data-policy-kind="${kind}" data-resource="${esc(id)}" value="${a}" ${selected.has(a) ? 'checked' : ''}>${a}</label>`).join('')}${kind !== 'vps' ? `<button type="button" class="btn small" data-policy-rwe aria-label="${esc(title)}：选择 read + write + execute">read + write + execute</button>` : ''}</fieldset>`;
    const render = (value) => {
      const all = (value.project_rules || []).find((r) => r.all_projects);
      const selectedVPS = new Set((value.vps_rules || []).flatMap((r) => r.vps || []));
      visual.innerHTML =
        '<h3>Project 权限</h3>' +
        check('all_projects', '全部当前及未来 Projects（仅此工作空间）', !!all) +
        '<p class="form-note">权限始终与当前成员权限取交集，不授予管理权或其他资源权限。未来项目需在 MCP 授权时明确选择「跟随 Profile 变化」；固定连接不会自动扩大。</p>' +
        (!manage(space, 'workspace')
          ? '<p class="form-note">全部/未来项目规则仅工作空间管理员可配置。</p>'
          : '') +
        '<div data-policy-all-projects>' +
        actionGroup(
          'all-projects',
          '',
          '全部 Projects 的操作',
          ['read', 'write', 'execute', 'computer'],
          new Set(all?.actions || []),
        ) +
        multi(
          'excluded_projects',
          '排除这些 Projects',
          projects.projects.map((p) => [p.id, p.alias]),
          all?.excluded_projects || [],
        ) +
        '</div><div data-policy-selected-projects>' +
        '<button type="button" class="btn small" data-policy-rwe-listed>所有已列项目：read + write + execute</button>' +
        (projects.projects
          .map((p) =>
            actionGroup(
              'projects',
              p.id,
              p.alias,
              ['read', 'write', 'execute', 'computer'],
              actionsFor(value.project_rules, p.id, 'projects'),
            ),
          )
          .join('') || '<p class="form-note">尚无 Project；管理员仍可配置全部/未来项目规则。</p>') +
        '</div><h3>VPS Shell 权限</h3>' +
        check(
          'all_vps',
          '全部当前及未来 VPS（仅此工作空间）',
          (value.vps_rules || []).some((r) => r.all_vps),
        ) +
        '<p class="form-note">选择 VPS 即允许使用其完整 SSH Shell，不再区分 read / execute。全部选择明确包含之后加入此工作空间的 VPS；成员权限仍是上限。固定连接保留明确选择的全部/未来 VPS 范围。</p>' +
        '<div data-policy-selected-vps>' +
        vps.vps
          .filter((p) => p.enabled || selectedVPS.has(p.id))
          .map(
            (p) =>
              `<label class="check"><input type="checkbox" name="selected_vps" value="${esc(p.id)}" ${selectedVPS.has(p.id) ? 'checked' : ''}>${esc(p.name)} · Shell${p.enabled ? '' : '（已停用，保留原选择；取消勾选可移除）'}</label>`,
          )
          .join('') +
        '</div>';
      const updateScope = () => {
        $('[data-policy-all-projects]', f).hidden = !f.elements.all_projects.checked;
        $('[data-policy-selected-projects]', f).hidden = f.elements.all_projects.checked;
        $('[data-policy-selected-vps]', f).hidden = f.elements.all_vps.checked;
      };
      f.elements.all_projects.disabled = !manage(space, 'workspace');
      f.elements.all_projects.onchange = updateScope;
      f.elements.all_vps.disabled = !manage(space, 'workspace');
      f.elements.all_vps.onchange = updateScope;
      updateScope();
      $$('[data-policy-kind]', f).forEach((n) => {
        n.onchange = () => {
          const group = [...n.closest('fieldset').querySelectorAll('[data-policy-kind]')];
          if (n.checked && n.value !== 'read') group.find((x) => x.value === 'read').checked = true;
          if (!n.checked && n.value === 'read') group.forEach((x) => (x.checked = false));
        };
      });
      const selectRWE = (group) =>
        $$('[data-policy-kind]', group).forEach((n) => {
          if (['read', 'write', 'execute'].includes(n.value)) n.checked = true;
        });
      $$('[data-policy-rwe]', f).forEach(
        (b) => (b.onclick = () => selectRWE(b.closest('fieldset'))),
      );
      $('[data-policy-rwe-listed]', f).onclick = () =>
        selectRWE($('[data-policy-selected-projects]', f));
    };
    const mode = () => {
      visual.disabled = raw.checked;
      visual.hidden = raw.checked;
      $$('[name="manage"]', f).forEach((n) => (n.disabled = raw.checked));
      if (raw.checked) $('[aria-label="高级策略配置"]', f).open = true;
    };
    const complexMessage =
      '此策略含混合、复杂或未列出的资源规则。已保留完整 JSON；请在高级策略中编辑，不会自动扩大或丢失权限。';
    raw.checked = !representable(policy);
    render(policy);
    status.textContent = raw.checked ? complexMessage : '';
    mode();
    let jsonBaseline = f.elements.policy_extra.value;
    raw.onchange = () => {
      try {
        if (raw.checked) {
          // Preserve manually edited JSON. Otherwise transfer the current visual
          // draft, never the stale JSON from when this dialog was opened.
          if (f.elements.policy_extra.value === jsonBaseline) {
            raw.checked = false;
            const current = readPolicy(f, member);
            f.elements.policy_extra.value = JSON.stringify(current, null, 2);
            jsonBaseline = f.elements.policy_extra.value;
            raw.checked = true;
          }
        } else {
          raw.checked = true;
          const current = readPolicy(f, member);
          if (!representable(current)) throw new Error(complexMessage);
          render(current);
          jsonBaseline = f.elements.policy_extra.value;
          $$('[name="manage"]', f).forEach(
            (n) => (n.checked = (current.manage || []).includes(n.value)),
          );
          raw.checked = false;
        }
        status.textContent = '';
      } catch (e) {
        status.textContent = e.message;
      }
      mode();
    };
  }
  function readPolicy(f, member = false) {
    const policy = JSON.parse(f.elements.policy_extra.value || '{}');
    if (!policy || typeof policy !== 'object' || Array.isArray(policy))
      throw new Error('策略必须是 JSON 对象。');
    if (f.elements.raw_policy.checked) {
      if (!member && policy.manage?.length) throw new Error('Profile 不包含管理权限。');
      return policy;
    }
    for (const [kind, key] of [
      ['projects', 'project_rules'],
      ['vps', 'vps_rules'],
    ]) {
      if (kind === 'vps') {
        const selected = values(f, 'selected_vps');
        policy.vps_rules = f.elements.all_vps.checked
          ? [{ all_vps: true }]
          : selected.length
            ? [{ vps: selected }]
            : [];
        continue;
      }
      if (kind === 'projects' && f.elements.all_projects.checked) {
        const actions = $$('[data-policy-kind="all-projects"]:checked', f).map((n) => n.value);
        if (!actions.includes('read'))
          throw new Error('请选择全部 Projects 的操作权限（至少 read）；未选择不表示允许全部。');
        policy.project_rules = [
          {
            projects: [],
            all_projects: true,
            actions,
            excluded_projects: values(f, 'excluded_projects'),
          },
        ];
        continue;
      }
      const groups = new Map();
      $$(`input[data-policy-kind="${kind}"]:checked`, f).forEach((n) => {
        if (!groups.has(n.dataset.resource)) groups.set(n.dataset.resource, []);
        groups.get(n.dataset.resource).push(n.value);
      });
      policy[key] = [...groups].map(([id, actions]) => ({ [kind]: [id], actions }));
    }
    policy.manage = member ? values(f, 'manage') : [];
    return policy;
  }
  async function profileEditor(space, old = null) {
    const d = form(
      old ? '编辑 Profile' : '建立 Profile',
      field('label', 'Profile 名称', old?.label, 'required maxlength="80"') +
        check('enabled', '启用 Profile', old ? !!old.enabled : true) +
        policyEditorHTML(old?.policy || {}),
      (f, key) =>
        save(
          root(space.id) + '/profiles' + (old ? '/' + enc(old.id) : ''),
          {
            label: f.elements.label.value,
            enabled: f.elements.enabled.checked,
            policy: readPolicy(f),
            idempotency_key: key,
            ...(old ? { expected_version: old.version } : {}),
          },
          !!old,
        ),
      null,
      async (value) => {
        const request = new URLSearchParams(location.search).get('authorize');
        if (request && !old) await consent(request, value.id);
        else {
          await renderPage(false);
          toast('Profile 已保存');
        }
      },
    );
    const f = $('form', d),
      submit = $('button[type="submit"]', d);
    submit.disabled = true;
    try {
      await bindPolicy(f, space, old?.policy);
      if (d.isConnected) submit.disabled = false;
    } catch (e) {
      $('[data-ws-status]', d).textContent = e.message;
    }
  }
  async function memberEditor(space, old = null) {
    const d = form(
      '直接成员权限',
      field('user_id', '用户 ID', old?.user_id, old ? 'disabled' : 'required maxlength="100"') +
        check('active', '启用人工成员资格', old ? !!old.active : true) +
        policyEditorHTML(old?.policy || {}, true) +
        notice('没有 Role 分配。外部群组来源独立保留；暂停成员会覆盖全部来源。'),
      (f, key) =>
        save(
          root(space.id) + '/members/' + enc(f.elements.user_id.value),
          change(old, { active: f.elements.active.checked, policy: readPolicy(f, true) }, key),
          true,
        ),
    );
    const submit = $('button[type="submit"]', d);
    submit.disabled = true;
    try {
      await bindPolicy($('form', d), space, old?.policy);
      if (d.isConnected) submit.disabled = false;
    } catch (e) {
      $('[data-ws-status]', d).textContent = e.message;
    }
  }
  async function invitationEditor(space) {
    const d = form(
      '建立工作空间邀请',
      field('days', '有效天数', 7, 'type="number" min="1" max="30" required') +
        policyEditorHTML({}, true) +
        notice('邀请直接授予所选工作空间权限，不分配 Role；默认不增加资源权限。'),
      (f) =>
        post(root(space.id) + '/invites', {
          days: Number(f.elements.days.value),
          policy: readPolicy(f, true),
        }),
      null,
      async (result) => {
        const saved = modal(
          '保存工作空间邀请',
          notice('邀请只显示一次，不写入浏览器存储。接受者仍需使用自己的账号登录。') +
            `<div class="code-box secret">${esc(result.invitation)}</div>`,
          '<button class="btn ghost" data-action="close-modal">完成</button><button class="btn primary" data-copy-invitation>复制邀请</button>',
        );
        $('[data-copy-invitation]', saved).onclick = () => copy(result.invitation);
      },
    );
    const submit = $('button[type="submit"]', d);
    submit.disabled = true;
    try {
      await bindPolicy($('form', d), space, {});
      if (d.isConnected) submit.disabled = false;
    } catch (e) {
      $('[data-ws-status]', d).textContent = e.message;
    }
    return d;
  }

  async function newConnection(spaceId = '') {
    if (!spaceId) return chooseSpace('建立 MCP 连接：选择工作空间', newConnection);
    const out = await api(root(spaceId) + '/profiles');
    const profiles = out.profiles.filter((x) => x.enabled);
    const d = form(
      '建立 MCP 连接',
      field('name', '连接名称', '', 'required maxlength="80"') +
        `<p class="form-note">工作空间：${esc(S.identity?.spaces.find((x) => x.id === spaceId)?.label || spaceId)}</p>` +
        select(
          'profile_id',
          '工作空间内的 Profile',
          [['', '请选择 Profile'], ...options(profiles, 'label')],
          '',
          'required',
        ) +
        `<a class="btn ghost" data-create-profile href="#spaces/${enc(spaceId)}/profiles">建立 Profile</a><div data-profile-summary></div>` +
        select(
          'consent_mode',
          '授权方式',
          [
            ['fixed', '固定本次同意范围'],
            ['live', '明确同意跟随 Profile 变化'],
          ],
          'fixed',
        ) +
        notice(
          '全部/未来 VPS 是明确的持续选择，固定连接也包含后续加入的 VPS；其他固定资源与目标仍受快照约束。',
        ) +
        check('confirm_live_profile', '我同意之后的 Profile 资源与操作权限变更') +
        check('confirm_external_mcp', '我同意使用 Profile 中明确配置的外部 MCP 工具') +
        field('days', '有效天数', 30, 'type="number" min="1" max="365" required'),
      (f, key) => {
        const profile = profiles.find((x) => x.id === f.elements.profile_id.value);
        if (!profile) throw new Error('请选择该工作空间内的 Profile。');
        return post(root(spaceId) + '/connections', {
          name: f.elements.name.value,
          profile_id: profile.id,
          profile_version: profile.version,
          consent_mode: f.elements.consent_mode.value,
          confirm_live_profile: f.elements.confirm_live_profile.checked,
          confirm_external_mcp: f.elements.confirm_external_mcp.checked,
          days: Number(f.elements.days.value),
          idempotency_key: key,
        });
      },
      (f, d) => {
        f.elements.profile_id.onchange = () => {
          $('[data-profile-summary]', d).innerHTML = pretty(
            profiles.find((x) => x.id === f.elements.profile_id.value)?.policy || {},
          );
        };
        $('[data-create-profile]', d).onclick = () => closeModal(d);
      },
      async (result) => {
        if (!result.token) {
          toast('这是原连接的回执；凭据只在首次响应显示。');
          await renderPage(false);
          return;
        }
        const saved = modal(
          '保存连接凭据',
          notice('只显示一次，不写入浏览器存储。关闭前保存到客户端。') +
            `<div class="code-box secret">${esc(result.token)}</div>`,
          '<button class="btn ghost" data-action="close-modal">完成</button><button class="btn primary" data-copy-credential>复制凭据</button>',
        );
        $('[data-copy-credential]', saved).onclick = () => copy(result.token);
      },
    );
    return d;
  }

  async function consent(id, preferredProfile = '') {
    const request = await api('/api/oauth/requests/' + enc(id));
    let version = request.selection_version,
      selected = '',
      profiles = [],
      choiceSerial = 0,
      consentLocked = false;
    const d = modal(
      '确认 MCP 应用授权',
      `<p><strong>${esc(request.client_name)}</strong> 请求连接一个工作空间。</p><dl class="kv"><dt>客户端</dt><dd>${esc(request.client_id)}</dd><dt>回调</dt><dd class="ws-wrap">${esc(request.redirect_uri)}</dd><dt>资源</dt><dd class="ws-wrap">${esc(request.resource)}</dd></dl>` +
        select(
          'consent_space',
          '1. 选择工作空间',
          [['', '请选择工作空间'], ...options(request.spaces, 'label')],
          '',
        ) +
        select(
          'consent_profile',
          '2. 选择这个工作空间的 Profile',
          [['', '先选择工作空间']],
          '',
          'disabled',
        ) +
        '<a class="btn ghost" data-consent-create hidden>建立 Profile</a><div data-consent-policy></div>' +
        select(
          'consent_mode',
          '授权方式',
          [
            ['fixed', '固定本次同意范围'],
            ['live', '跟随 Profile 变化'],
          ],
          'fixed',
        ) +
        notice(
          '选择全部/未来 VPS 时，固定连接也包含之后加入此工作空间的 VPS；其他固定资源权限不会自动扩大。',
        ) +
        check('confirm_live_profile', '我明确同意未来 Profile 的资源与操作权限变更') +
        check('confirm_external_mcp', '我同意使用 Profile 中明确配置的外部 MCP 工具') +
        '<p data-consent-status role="status"></p>',
      '<button class="btn ghost" data-consent-deny>拒绝</button><button class="btn primary" data-consent-allow disabled>确认授权</button>',
      true,
      false,
    );
    const spaces = $('[name="consent_space"]', d),
      choice = $('[name="consent_profile"]', d),
      allow = $('[data-consent-allow]', d),
      status = $('[data-consent-status]', d),
      create = $('[data-consent-create]', d);
    const updatePolicy = () => {
      const p = profiles.find((x) => x.id === choice.value);
      $('[data-consent-policy]', d).innerHTML = p
        ? `<h3>${esc(p.label)} · v${p.version}</h3>${pretty(p.policy)}`
        : '';
      allow.disabled = consentLocked || !p;
    };
    spaces.onchange = async () => {
      const serial = ++choiceSerial,
        target = spaces.value;
      selected = '';
      profiles = [];
      choice.replaceChildren();
      choice.disabled = true;
      allow.disabled = true;
      create.hidden = true;
      $('[data-consent-policy]', d).replaceChildren();
      if (!target) return;
      spaces.disabled = true;
      status.textContent = '正在加载所选工作空间的 Profiles…';
      try {
        const out = await post('/api/oauth/requests/' + enc(id) + '/select-space', {
          space_id: target,
          selection_version: version,
        });
        if (!d.isConnected || serial !== choiceSerial) return;
        version = out.selection_version;
        selected = out.selected_space_id;
        profiles = out.profiles;
        choice.innerHTML =
          '<option value="">请选择 Profile</option>' +
          profiles.map((p) => `<option value="${esc(p.id)}">${esc(p.label)}</option>`).join('');
        choice.disabled = !profiles.length;
        if (profiles.some((p) => p.id === preferredProfile)) choice.value = preferredProfile;
        create.href = '#spaces/' + enc(selected) + '/profiles';
        create.hidden = false;
        status.textContent = profiles.length
          ? '请核对权限，再确认授权。'
          : '没有 Profile。建立后返回这里确认。';
        updatePolicy();
      } catch (error) {
        if (d.isConnected) status.textContent = error.message;
      } finally {
        if (d.isConnected) spaces.disabled = false;
      }
    };
    choice.onchange = updatePolicy;
    create.onclick = () => {
      closeModal(d);
    };
    const decide = async (yes) => {
      const profile = profiles.find((p) => p.id === choice.value);
      if (yes && (!selected || !profile)) throw new Error('先选择工作空间，再选择 Profile。');
      try {
        spaces.disabled = choice.disabled = allow.disabled = true;
        const response = await post('/api/oauth/requests/' + enc(id) + '/decide', {
          allow: yes,
          selection_version: version,
          ...(yes
            ? {
                space_id: selected,
                profile_id: profile.id,
                profile_version: profile.version,
                consent_mode: $('[name="consent_mode"]', d).value,
                confirm_live_profile: $('[name="confirm_live_profile"]', d).checked,
                confirm_external_mcp: $('[name="confirm_external_mcp"]', d).checked,
              }
            : {}),
        });
        location.assign(response.redirect);
      } catch (error) {
        status.textContent = error.message;
        // Stale Profile/selection must be re-read, not silently resubmitted.
        if (
          [
            'VERSION_CHANGED',
            'PROFILE_CHANGED',
            'CONSENT_SELECTION_CHANGED',
            'NETWORK_UNCERTAIN',
          ].includes(error.code)
        ) {
          consentLocked = true;
          status.innerHTML =
            esc(error.message) + ' <button class="btn" data-reload-consent>重新读取并确认</button>';
          $('[data-reload-consent]', d).onclick = () => {
            closeModal(d);
            void consent(id);
          };
        } else {
          spaces.disabled = false;
          choice.disabled = !profiles.length;
          updatePolicy();
        }
      }
    };
    $('[data-consent-deny]', d).onclick = () =>
      busy($('[data-consent-deny]', d), () => decide(false));
    allow.onclick = () =>
      busy(allow, () => decide(true)).finally(() => {
        if (d.isConnected) updatePolicy();
      });
    if (request.selected_space_id) {
      spaces.value = request.selected_space_id;
      await spaces.onchange();
    }
  }

  async function vpsInventoryEditor(old) {
    if (!old) throw new Error('请在 Devices → Runner 设置授权 SSH Alias；VPS 资源会自动建立。');
    return form(
      '编辑 VPS 资源名称 · ' + old.name,
      notice(esc('来源：' + old.runner_name + ' / ' + old.host_alias + ' · ' + old.status)) +
        field('name', '名称', old.name, 'required maxlength="253"') +
        textArea('description', '说明（可选）', old.description || '', 'maxlength="2000"') +
        '<p class="form-note">此处只管理资源名称与说明。SSH Alias、连接配置和测试由 Devices 管理，不重新扫描。</p>',
      (f, key) =>
        save(
          '/api/vps/' + enc(old.id),
          change(
            old,
            {
              name: f.elements.name.value,
              description: f.elements.description.value,
              enabled: !!old.enabled,
            },
            key,
          ),
          true,
        ),
    );
  }

  async function toggleVPSResource(resource) {
    if (
      !confirm(
        (resource.enabled ? '停用' : '启用') +
          ' VPS 资源 ' +
          resource.name +
          '？已执行的远端任务不会自动停止。',
      )
    )
      return;
    await save(
      '/api/vps/' + enc(resource.id),
      change(
        resource,
        {
          name: resource.name,
          description: resource.description,
          enabled: !resource.enabled,
        },
        newKey(),
      ),
      true,
    );
    await renderPage(false);
  }
  async function commandVPS(vps, projectId = '') {
    form(
      'SSH 命令 · ' + vps.name,
      textArea('command', '远端 Shell 命令', '', 'required maxlength="65536"') +
        field('cwd', '远端工作目录', '.', 'required') +
        notice('命令在完整 VPS 上执行，使用远端 SSH 账号权限；不会套用本机 Project 路径。'),
      async (f, key) =>
        settled(
          tool('exec', {
            target: vps.target || 'vps:' + vps.id,
            command: f.elements.command.value,
            cwd: f.elements.cwd.value,
            ...(projectId ? { project: projectId } : {}),
            idempotency_key: key,
          }),
        ),
      null,
      (result) => modal('SSH 结果', pretty(result)),
    );
  }

  async function inventoryHTML(kind) {
    const data = await api(
        kind === 'storage'
          ? '/api/storage-pools'
          : kind === 'folders'
            ? '/api/folders'
            : '/api/vps',
      ),
      rows = data[kind === 'storage' ? 'pools' : kind === 'folders' ? 'folders' : 'vps'];
    snapshot = { inventory: rows, kind };
    return `<div id="workspace-inventory">${panel(
      kind === 'storage'
        ? 'Storage Pool · 共享存储'
        : kind === 'folders'
          ? 'Folder · 设备目录'
          : 'VPS 资源库',
      rows
        .map((x) =>
          row(
            x.name,
            kind === 'storage'
              ? `<code>${esc(x.abstract_base)}</code><br>文件默认：${esc(x.default_fs_device_id)} · Shell 默认：${esc(x.default_shell_device_id)}`
              : kind === 'folders'
                ? `<code>${esc(x.device_path)}</code> · ${esc(x.device_id)}`
                : `${esc(x.host_alias)} · ${esc(x.runner_name)} · ${esc(x.status)}${x.source_error ? ' · ' + esc(x.source_error) : ''}<br>${esc(x.description)}`,
            button('inventory-edit', '编辑', x.id) +
              (kind === 'storage'
                ? button('mappings', '设备路径映射', x.id)
                : kind === 'vps'
                  ? button('inventory-vps-toggle', x.enabled ? '停用' : '启用', x.id) +
                    button('device-detail', '管理 SSH 来源', x.runner_device_id)
                  : '') +
              (kind !== 'vps' || x.source_status === 'withdrawn'
                ? button('inventory-remove', '移除', x.id)
                : ''),
          ),
        )
        .join('') ||
        empty(
          kind === 'vps'
            ? '尚无 VPS。请在 Devices 的 Runner Settings 授权 SSH Alias，资源会自动建立。'
            : '尚未登记资源。',
        ),
      kind === 'vps'
        ? '<a class="btn" href="#resources/devices">在 Devices 授权 SSH Alias</a>'
        : button('inventory-new', '新增资源'),
    )}
      ${notice('VPS 自动来自 Runner 已授权的 SSH Alias；这里可更名、停用并查看上层状态。工作空间只选择上层资源及配置显示位置；SSH 检查在 Devices 处理。')}</div>`;
  }
  async function remove(url, old, message = '移除这个工作空间绑定？不会删除实物文件或远端资源。') {
    if (!confirm(message)) return;
    await api(url + '?expected_version=' + old.version, { method: 'DELETE' });
    await renderPage(false);
  }
  function bind() {
    const captured = snapshot;
    if (!captured) return;
    if (captured.data?.selection)
      CodePierWorkspaceSelections.bind(captured.space, captured.address.tab);
    const mode = $('#workspace-mcp-mode');
    if (mode) {
      const oauth = $('#workspace-mcp-oauth-setup'),
        token = $('#workspace-mcp-token-setup');
      mode.onchange = () => {
        oauth.hidden = mode.value !== 'oauth';
        token.hidden = mode.value !== 'token';
      };
    }
    const space = captured.space,
      rows = captured.data?.[captured.address?.tab] || [];
    const find = (id) =>
      rows.find((x) => x.id === id || (x.user_id === id && x.source === 'manual'));
    $$('[data-ws-action]', $('#page')).forEach(
      (b) =>
        (b.onclick = () =>
          busy(b, async () => {
            const id = b.dataset.id,
              old = find(id);
            switch (b.dataset.wsAction) {
              case 'edit-execution':
                return executionEditor(space, id);
              case 'verify-test':
                return verifyTest(id);
              case 'test-receipt':
                return operationDetail(id);
              case 'new-space':
                return newSpace();
              case 'settings':
                return settings(space);
              case 'device-detail':
                return deviceDetail(id);
              case 'new-sources':
                return sourceEditor(space);
              case 'source':
                return sourceEditor(space, old);
              case 'deactivate-source':
                return deactivateSource(space, old);
              case 'browse':
                return browse(space, old);
              case 'new-projects':
                return projectEditor(null, space.id);
              case 'project':
                return projectEditor(id);
              case 'new-profiles':
                return profileEditor(space);
              case 'profile':
                return profileEditor(space, old);
              case 'invite':
                return invitationEditor(space);
              case 'revoke-invite':
                if (confirm('撤销这个尚未使用的工作空间邀请？')) {
                  await api(root(space.id) + '/invites/' + enc(id), { method: 'DELETE' });
                  await renderPage(false);
                }
                return;
              case 'new-members':
                return memberEditor(space);
              case 'member':
                return memberEditor(space, old);
              case 'suspend-member':
                await save(
                  root(space.id) + '/members/' + enc(id) + '/suspension',
                  { blocked: b.dataset.blocked !== '1' },
                  true,
                );
                return renderPage(false);
              case 'copy-mcp-url':
                return copy(captured.data.mcp_url);
              case 'new-connections':
                return newConnection(space.id);
              case 'plugin-consent':
                return CodePierExternalPlugins.consent(id, space.id);
              case 'revoke':
                if (confirm('撤销这条 MCP 连接？已经执行的外部副作用不会回滚。')) {
                  await post(root(space.id) + '/connections/' + enc(id) + '/revoke');
                  await renderPage(false);
                }
                return;
              case 'return-consent':
                return consent(id);
              case 'vps-command':
                return commandVPS(old);
              case 'remove-source':
                return remove(root(space.id) + '/sources/' + enc(id), old);
              case 'remove-vps':
                return remove(root(space.id) + '/vps/' + enc(id), old);
              case 'inventory-new':
                return captured.kind === 'storage'
                  ? poolEditor()
                  : captured.kind === 'folders'
                    ? folderInventoryEditor()
                    : vpsInventoryEditor();
              case 'inventory-edit':
                return captured.kind === 'storage'
                  ? poolEditor(captured.inventory.find((x) => x.id === id))
                  : captured.kind === 'folders'
                    ? folderInventoryEditor(captured.inventory.find((x) => x.id === id))
                    : vpsInventoryEditor(captured.inventory.find((x) => x.id === id));
              case 'inventory-vps-toggle':
                return toggleVPSResource(captured.inventory.find((x) => x.id === id));
              case 'mappings':
                return mappings(captured.inventory.find((x) => x.id === id));
              case 'inventory-remove':
                return remove(
                  (captured.kind === 'storage'
                    ? '/api/storage-pools/'
                    : captured.kind === 'folders'
                      ? '/api/folders/'
                      : '/api/vps/') + enc(id),
                  captured.inventory.find((x) => x.id === id),
                  '移除资源登记？不会删除实物数据或远端服务器。',
                );
            }
          })),
    );
    $$('[data-project-detail]', $('#page')).forEach(
      (b) => (b.onclick = () => busy(b, () => projectDetail(b.dataset.projectDetail))),
    );
    if (captured.address?.tab === 'mcp') {
      CodePierGateway.bind();
      CodePierExternalPlugins.bind?.();
    }
  }
  return {
    html,
    bind,
    route,
    newSpace,
    projectEditor,
    projectDetail,
    projectCollection,
    executionSpaces,
    newConnection,
    consent,
    inventoryHTML,
    form,
    profileEditor,
  };
})();
