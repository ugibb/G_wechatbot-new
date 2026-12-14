/* 微信助手 · 插件管理与记忆库（原独立页面，已并入 SPA） */
(function () {
  'use strict';
  const A = window.A;
  const esc = A.esc;

  /* ---------------- 插件管理 ---------------- */
  A.pages.plugins = {
    tab: 'installed', list: [], sources: [], marketLoaded: false,

    async load() {
      const d = await A.api('/api/plugins');
      this.list = d.plugins || [];
      this.renderInstalled();
      if (this.tab === 'market') await this.loadMarket();
    },

    showTab(name) {
      this.tab = name === 'market' ? 'market' : 'installed';
      const self = this;
      document.querySelectorAll('#plg-tabs .tab').forEach(function (t) {
        t.classList.toggle('active', t.dataset.ptab === self.tab);
      });
      document.getElementById('plg-pane-installed').style.display = self.tab === 'installed' ? '' : 'none';
      document.getElementById('plg-pane-market').style.display = self.tab === 'market' ? '' : 'none';
      if (self.tab === 'market') self.loadMarket().catch(function () {});
    },

    stateTag(p) {
      if (p.failed) return '<span class="tag tag-red plg-state">已自动停用</span>';
      return p.enabled ? '<span class="tag tag-green plg-state">启用中</span>' : '<span class="tag plg-state">已停用</span>';
    },

    renderInstalled() {
      const box = document.getElementById('plg-installed');
      if (!this.list.length) {
        box.innerHTML = '<div class="card">' +
          A.empty('还没有插件', '点右上角「安装插件」，或把插件文件夹放进 plugins/ 后点「重新扫描」') + '</div>';
        return;
      }
      box.innerHTML = this.list.map(function (p) {
        const tags = (p.hooks || []).map(function (h) { return '<span class="tag tag-blue">' + esc(h) + '</span>'; })
          .concat((p.commands || []).map(function (c) { return '<span class="tag tag-orange">/ ' + esc(String(c).replace(/^\//, '')) + '</span>'; }))
          .concat((p.permissions || []).map(function (x) { return '<span class="tag">' + esc(x) + '</span>'; }))
          .join('');
        const err = p.failed && p.last_error ? '<div class="plg-err">' + esc(p.last_error) + '</div>' : '';
        const meta = [p.installed_at || '未记录安装时间', p.size_kb + ' KB', p.has_routes ? '含自带页面' : '']
          .filter(Boolean).join(' · ');
        const sw = p.enabled && !p.failed
          ? '<button data-act="disable" data-pid="' + esc(p.id) + '">停用</button>'
          : '<button data-act="enable" data-pid="' + esc(p.id) + '">启用</button>';
        return '<div class="card plg-card' + (p.enabled && !p.failed ? '' : ' is-off') + '">' +
          '<div class="plg-top"><div class="plg-name">' + esc(p.name) +
          ' <span class="plg-ver">v' + esc(p.version || '-') + '</span></div>' +
          '<div class="plg-ops">' +
          '<span class="plg-acts">' + sw +
          '<button class="danger" data-act="uninstall" data-pid="' + esc(p.id) + '">卸载</button>' +
          '</span>' + A.pages.plugins.stateTag(p) +
          '</div></div>' +
          '<div class="plg-id">' + esc(p.id) + (p.author ? ' · ' + esc(p.author) : '') + '</div>' +
          '<div class="plg-desc" title="' + esc(p.description || '') + '">' + esc(p.description || '') + '</div>' + err +
          (tags ? '<div class="chips">' + tags + '</div>' : '') +
          '<div class="plg-foot"><span class="small muted">' + esc(meta) + '</span>' +
          '<div class="ops">' +
          '<button data-act="settings" data-pid="' + esc(p.id) + '">设置</button>' +
          '<button data-act="log" data-pid="' + esc(p.id) + '">日志</button>' +
          '</div></div></div>';
      }).join('');
    },

    async toggle(pid, on) {
      try {
        await A.api('/api/plugins/' + pid + (on ? '/enable' : '/disable'), { method: 'POST' });
        const p = this.list.find(function (x) { return x.id === pid; });
        A.toast(on ? '已启用（消息管线即时生效）' : '已停用（数据保留，可随时恢复）');
        if (on && p && p.has_routes) A.toast('插件自带页面需要重启 WebUI 后才出现');
        await this.load();
      } catch (e) {
        A.toast(e.message, true);
      }
    },

    async scan() {
      try {
        const d = await A.api('/api/plugins/scan', { method: 'POST' });
        this.list = d.plugins || [];
        this.renderInstalled();
        A.toast('扫描完成');
      } catch (e) {
        A.toast(e.message, true);
      }
    },

    async openSettings(pid) {
      let d;
      try {
        d = await A.api('/api/plugins/' + pid + '/settings');
      } catch (e) { return A.toast(e.message, true); }
      const P = A.pages.plugins;
      const info = (P.list || []).find(function (x) { return x.id === pid; }) || {};
      const ctx = { ui: info.settings_ui || {}, chats: null };
      const hasChats = Object.keys(ctx.ui).some(function (k) { return ctx.ui[k].type === 'chats'; });
      if (hasChats) {
        try {
          const cd = await A.api('/assistant/api/contacts');
          ctx.chats = cd.contacts || [];
        } catch (e) { ctx.chats = []; }
      }
      let settings;
      try { settings = JSON.parse(JSON.stringify(d.settings || {})); }
      catch (e) { settings = {}; }
      const jsonText = function () { return JSON.stringify(settings, null, 2); };

      A.modal({
        title: '插件设置 · ' + (info.name || pid), wide: true,
        body:
          '<div class="plg-set-bar">' +
          '<div class="plg-set-seg"><button id="plg-mode-form" class="on">表单编辑</button>' +
          '<button id="plg-mode-json">JSON 编辑</button></div></div>' +
          '<div class="plg-set" id="plg-set-form"></div>' +
          '<div id="plg-set-jsonwrap" style="display:none"><textarea class="input mono" id="plg-set-json" ' +
          'rows="18" spellcheck="false"></textarea></div>',
        buttons: [
          { text: '取消', onClick: A.closeModal },
          {
            text: '保存', cls: 'btn-primary', onClick: function () {
              const jsonEl = document.getElementById('plg-set-json');
              const isJson = document.getElementById('plg-set-jsonwrap').style.display !== 'none';
              let data;
              if (isJson) {
                try { data = JSON.parse(jsonEl.value || '{}'); }
                catch (e) { return A.toast('JSON 格式有误，检查一下', true); }
              } else {
                try { data = P.collectForm(document.getElementById('plg-set-form'), settings); }
                catch (e) { return A.toast(e.message || '请填写正确的值', true); }
              }
              A.api('/api/plugins/' + pid + '/settings', { method: 'POST', body: data })
                .then(function () { settings = data; A.closeModal(); A.toast('设置已保存'); })
                .catch(function (err) { A.toast(err.message, true); });
            }
          }
        ]
      });

      const foot = document.getElementById('modal-foot');
      if (foot) {
        foot.classList.add('plg-foot-sep');
        foot.insertAdjacentHTML('afterbegin',
          '<span class="plg-foot-note">保存后写入该插件的 data/settings.json，即时生效</span>');
      }
      const formBox = document.getElementById('plg-set-form');
      const jsonWrap = document.getElementById('plg-set-jsonwrap');
      const jsonEl = document.getElementById('plg-set-json');
      const btnForm = document.getElementById('plg-mode-form');
      const btnJson = document.getElementById('plg-mode-json');
      const paint = function (mode) {
        if (mode === 'json') {
          try { settings = P.collectForm(formBox, settings); }
          catch (e) { A.toast('表单里有格式错误：' + e.message, true); }
          jsonEl.value = jsonText();
          formBox.style.display = 'none'; jsonWrap.style.display = '';
          btnJson.classList.add('on'); btnForm.classList.remove('on');
        } else {
          if (jsonWrap.style.display !== 'none') {
            try { settings = JSON.parse(jsonEl.value || '{}'); }
            catch (e) { A.toast('JSON 格式有误，保留表单当前值', true); }
          }
          formBox.innerHTML = P.buildForm(settings, ctx) ||
            '<div class="plg-set-hint">这个插件还没有配置项；切到「JSON 编辑」可手动添加，保存后表单会自动出现对应字段。</div>';
          formBox.style.display = ''; jsonWrap.style.display = 'none';
          btnForm.classList.add('on'); btnJson.classList.remove('on');
        }
      };
      btnJson.onclick = function () { paint('json'); };
      btnForm.onclick = function () { paint('form'); };
      formBox.addEventListener('change', function (e) {
        const cb = e.target;
        if (!cb || cb.type !== 'checkbox') return;
        const chip = cb.closest('.plg-chip');
        if (chip) {
          chip.classList.toggle('on', cb.checked);
          P.refreshChatRows(cb.closest('.plg-chatbox'));
          return;
        }
        if (cb.getAttribute('data-p')) {
          const sw = cb.closest('.plg-switch');
          const sp = sw ? sw.querySelector('span') : cb.nextElementSibling;
          if (sp) sp.textContent = cb.checked ? '开启' : '关闭';
          if (/\.enabled$/.test(cb.getAttribute('data-p'))) {
            const dep = cb.closest('.plg-sec').querySelector('.plg-sec-dep');
            if (dep) dep.classList.toggle('off', !cb.checked);
          }
        }
      });
      formBox.addEventListener('click', function (e) {
        const pwd = e.target.closest('.plg-pwd-btn');
        if (pwd) {
          const inp = pwd.parentElement.querySelector('input');
          const show = inp.type === 'password';
          inp.type = show ? 'text' : 'password';
          pwd.textContent = show ? '隐藏' : '显示';
          return;
        }
        const tool = e.target.closest('.plg-chat-tools button');
        if (tool) {
          const box = tool.closest('.plg-chatbox');
          const all = tool.getAttribute('data-all') === '1';
          box.querySelectorAll('.plg-chip').forEach(function (c) {
            const on = all && c.style.display !== 'none';
            c.querySelector('input').checked = on;
            c.classList.toggle('on', on);
          });
          P.refreshChatRows(box);
          return;
        }
        const tg = e.target.closest('.plg-chat-add-toggle');
        if (tg) {
          const box = tg.closest('.plg-chatbox');
          const row = box.querySelector('.plg-chat-add');
          const open = row.style.display === 'none';
          row.style.display = open ? '' : 'none';
          if (open) box.querySelector('.plg-chat-add-in').focus();
          return;
        }
        const btn = e.target.closest('.plg-chat-add-btn');
        if (!btn) return;
        const box = btn.closest('.plg-chatbox');
        const inp = box.querySelector('.plg-chat-add-in');
        const name = (inp.value || '').trim();
        if (!name) return;
        const dup = box.querySelector('.plg-chip input[data-n="' + name.replace(/"/g, '') + '"]');
        if (dup) { inp.value = ''; return; }
        let chips = box.querySelector('.plg-chat-row-custom .plg-chips');
        if (!chips) {
          const row = document.createElement('div');
          row.className = 'plg-chat-row plg-chat-row-custom';
          row.innerHTML = '<div class="plg-chat-row-t">自定义<em>已选 0/0</em></div><div class="plg-chips"></div>';
          box.querySelector('.plg-chat-add').before(row);
          chips = row.querySelector('.plg-chips');
        }
        const lab = document.createElement('label');
        lab.className = 'plg-chip on';
        lab.innerHTML = '<input type="checkbox" data-n="' + esc(name) + '" checked>' +
          '<span class="nm">' + esc(name) + '</span>';
        chips.appendChild(lab);
        P.refreshChatRows(box);
        inp.value = '';
      });
      formBox.addEventListener('input', function (e) {
        const f = e.target.closest('.plg-chat-filter');
        if (!f) return;
        const kw = (f.value || '').trim().toLowerCase();
        f.closest('.plg-chatbox').querySelectorAll('.plg-chip').forEach(function (c) {
          c.style.display = !kw || c.textContent.toLowerCase().indexOf(kw) >= 0 ? '' : 'none';
        });
      });
      paint('form');
    },

    orderKeys(obj, path, ctx) {
      const ui = (ctx && ctx.ui) || {};
      const at = function (k) {
        const u = ui[path + '.' + k] || ui[k];
        return u && typeof u.order === 'number' ? u.order : 1e6;
      };
      return Object.keys(obj).sort(function (a, b) { return at(a) - at(b); });
    },

    buildForm(obj, ctx) {
      const me = A.pages.plugins;
      const com = {}, adv = {};
      me.orderKeys(obj, '', ctx).forEach(function (k) {
        const u = ctx.ui['.' + k] || ctx.ui[k] || {};
        (u.advanced ? adv : com)[k] = obj[k];
      });
      let html = me.buildFields(com, '', ctx);
      const ak = Object.keys(adv);
      if (ak.length) {
        html += '<details class="plg-sec plg-adv" open><summary class="plg-sec-h">高级设置（不常用）</summary>' +
          me.buildFields(adv, '', ctx) + '</details>';
      }
      return html;
    },

    buildFields(obj, path, ctx) {
      const me = A.pages.plugins;
      ctx = ctx || { ui: {}, chats: null };
      const esc2 = function (s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;'); };
      const rows = [];
      me.orderKeys(obj, path, ctx).forEach(function (k) {
        const v = obj[k], p = path + '.' + k;
        const u = ctx.ui[p] || ctx.ui[p.slice(1)] || {};
        const label = '<div class="plg-row-label" title="' + esc2(k) + '">' + esc2(u.label || k) + '</div>';
        const hint = u.hint ? '<div class="plg-set-hint">' + esc2(u.hint) + '</div>' : '';
        let input;
        if (u.type === 'chats') {
          rows.push(me.buildChatPicker(v, p, ctx, esc2, label, hint));
          return;
        } else if (typeof v === 'boolean') {
          input = '<label class="plg-switch"><input type="checkbox" data-p="' + esc2(p) + '"' +
            (v ? ' checked' : '') + '><i></i><span>' + (v ? '开启' : '关闭') + '</span></label>';
        } else if (typeof v === 'number') {
          input = '<input class="input" type="number" step="any" data-p="' + esc2(p) + '" value="' + esc2(v) + '">';
        } else if (typeof v === 'string') {
          const secret = u.type === 'password' || /token|secret|password|api_?key/i.test(k);
          if (v.length > 48 || v.indexOf('\n') >= 0) {
            input = '<textarea class="input" rows="3" data-p="' + esc2(p) + '">' + esc2(v) + '</textarea>';
          } else if (u.type === 'time') {
            input = '<input class="input" type="time" data-p="' + esc2(p) + '" value="' + esc2(v) + '">';
          } else if (secret) {
            input = '<div class="plg-pwd"><input class="input" type="password" autocomplete="off" data-p="' +
              esc2(p) + '" value="' + esc2(v) + '">' +
              '<button type="button" class="plg-pwd-btn">显示</button></div>';
          } else {
            input = '<input class="input" type="text" data-p="' + esc2(p) + '" value="' + esc2(v) + '">';
          }
        } else if (Array.isArray(v)) {
          const allStr = v.every(function (x) { return typeof x === 'string'; });
          const allNum = v.length > 0 && v.every(function (x) { return typeof x === 'number'; });
          if (allStr || allNum || v.length === 0) {
            const hint2 = allNum ? '每行一个数字' : '每行一项';
            input = '<textarea class="input" rows="' + Math.min(Math.max(v.length, 1) + 1, 8) +
              '" data-p="' + esc2(p) + '" data-kind="' + (allNum ? 'numarr' : 'strarr') + '">' +
              esc2(v.join('\n')) + '</textarea>' +
              '<div class="plg-set-hint">' + hint2 + '，空行自动忽略</div>';
          } else {
            input = '<textarea class="input" rows="4" data-p="' + esc2(p) + '" data-kind="json">' +
              esc2(JSON.stringify(v, null, 2)) + '</textarea><div class="plg-set-hint">复杂数组，按 JSON 编辑</div>';
          }
        } else if (v && typeof v === 'object') {
          const keys = Object.keys(v);
          let inner = me.buildFields(v, p, ctx);
          if (keys.length > 1 && typeof v.enabled === 'boolean') {
            const rest = {};
            keys.forEach(function (kk) { if (kk !== 'enabled') rest[kk] = v[kk]; });
            inner = me.buildFields({ enabled: v.enabled }, p, ctx) +
              '<div class="plg-sec-dep' + (v.enabled ? '' : ' off') + '">' +
              me.buildFields(rest, p, ctx) + '</div>';
          }
          rows.push('<div class="plg-sec"><div class="plg-sec-h" title="' + esc2(k) + '">' +
            esc2(u.label || k) + '</div>' + hint + inner + '</div>');
          return;
        } else {
          input = '<input class="input" type="text" data-p="' + esc2(p) + '" data-kind="nullish" value="">';
        }
        rows.push('<div class="plg-row">' + label + '<div class="plg-row-main">' + input + hint + '</div></div>');
      });
      return rows.join('');
    },

    buildChatPicker(v, p, ctx, esc2, label, hint) {
      const selected = {};
      (Array.isArray(v) ? v : []).forEach(function (x) { selected[String(x)] = true; });
      const chats = ctx.chats || [];
      const typeOf = {};
      chats.forEach(function (c) {
        const n = c.chat_name || c.name;
        if (!n) return;
        if (typeOf[n] !== 'group') typeOf[n] = c.chat_type || 'private';
      });
      Object.keys(selected).forEach(function (n) { if (!typeOf[n]) typeOf[n] = 'custom'; });
      const order = { group: 0, private: 1, custom: 2 };
      const names = Object.keys(typeOf).sort(function (a, b) {
        return (order[typeOf[a]] - order[typeOf[b]]) || a.localeCompare(b, 'zh');
      });
      const chipHtml = function (n) {
        return '<label class="plg-chip' + (selected[n] ? ' on' : '') + '">' +
          '<input type="checkbox" data-n="' + esc2(n) + '"' + (selected[n] ? ' checked' : '') + '>' +
          '<span class="nm">' + esc2(n) + '</span></label>';
      };
      const rowsOf = { group: [], private: [], custom: [] };
      names.forEach(function (n) { rowsOf[typeOf[n]].push(n); });
      const rowTitle = { group: '群聊', private: '私聊', custom: '自定义' };
      const rowHtml = function (kind) {
        const list = rowsOf[kind];
        if (!list.length) return '';
        const on = list.filter(function (n) { return selected[n]; }).length;
        return '<div class="plg-chat-row' + (kind === 'custom' ? ' plg-chat-row-custom' : '') + '">' +
          '<div class="plg-chat-row-t">' + rowTitle[kind] + '<em>已选 ' + on + '/' + list.length + '</em></div>' +
          '<div class="plg-chips">' + list.map(chipHtml).join('') + '</div></div>';
      };
      const rows = ['group', 'private', 'custom'].map(rowHtml).join('');
      const bar = (names.length ? '<input class="input plg-chat-filter" placeholder="搜索群 / 好友…">' +
        '<div class="plg-chat-tools"><button type="button" data-all="1">全选</button>' +
        '<button type="button" data-all="0">清空</button></div>' : '') +
        '<button type="button" class="plg-chat-add-toggle">找不到？手动添加</button>';
      const addOpen = rowsOf.custom.length || !names.length;
      return '<div class="plg-chatbox" data-p="' + esc2(p) + '" data-kind="chats">' +
        '<div class="plg-row">' + label + '<div class="plg-row-main">' +
        '<div class="plg-chat-bar">' + bar + '</div>' + hint +
        '<div class="plg-chat-rows">' +
        (rows || '<div class="plg-set-hint">通讯录暂时是空的，可在下方手动添加</div>') +
        '<div class="plg-chat-add"' + (addOpen ? '' : ' style="display:none"') + '>' +
        '<input class="input plg-chat-add-in" placeholder="输入确切的微信昵称 / 群名">' +
        '<button type="button" class="btn plg-chat-add-btn">添加</button></div>' +
        '</div></div></div></div>';
    },

    refreshChatRows(box) {
      if (!box) return;
      box.querySelectorAll('.plg-chat-row').forEach(function (r) {
        const em = r.querySelector('.plg-chat-row-t em');
        if (em) em.textContent = '已选 ' + r.querySelectorAll('.plg-chip.on').length +
          '/' + r.querySelectorAll('.plg-chip').length;
      });
    },

    collectForm(root, original, path) {
      const P = A.pages.plugins;
      const out = {};
      Object.keys(original).forEach(function (k) {
        const v = original[k], p = (path || '') + '.' + k;
        if (v && typeof v === 'object' && !Array.isArray(v)) {
          const child = root.querySelector('[data-p^="' + p + '."]');
          const grp = child ? (child.closest('.plg-sec') || root) : null;
          out[k] = grp ? P.collectForm(grp, v, p) : v;
          return;
        }
        const el = root.querySelector('[data-p="' + p + '"]');
        if (!el) { out[k] = v; return; }
        const kind = el.getAttribute('data-kind');
        if (typeof v === 'boolean') { out[k] = el.checked; }
        else if (kind === 'chats') {
          out[k] = [...el.querySelectorAll('input:checked')].map(function (i) {
            return i.getAttribute('data-n');
          });
        }
        else if (typeof v === 'number') {
          const n = Number(el.value);
          if (el.value.trim() === '' || isNaN(n)) throw new Error(k + ' 需要填数字');
          out[k] = n;
        }
        else if (kind === 'strarr') {
          out[k] = el.value.split('\n').map(function (s) { return s.trim(); })
            .filter(function (s) { return s !== ''; });
        }
        else if (kind === 'numarr') {
          out[k] = el.value.split('\n').map(function (s) { return s.trim(); })
            .filter(function (s) { return s !== ''; })
            .map(function (s) {
              const n = Number(s);
              if (isNaN(n)) throw new Error(k + ' 里有不是数字的行：' + s);
              return n;
            });
        }
        else if (kind === 'json') {
          try { out[k] = JSON.parse(el.value || 'null'); }
          catch (e) { throw new Error(k + ' 的 JSON 格式有误'); }
        }
        else if (kind === 'nullish') { out[k] = el.value; }
        else { out[k] = el.value; }
      });
      return out;
    },

    async openLog(pid) {
      const body = function (text) {
        return '<div class="log-box" style="max-height:420px">' +
          (text ? esc(text).split(String.fromCharCode(10)).map(function (l) {
            return '<div class="log-line"><span class="tx">' + l + '</span></div>';
          }).join('') : '<div class="muted">（暂无日志）</div>') + '</div>';
      };
      const fetchLog = async function () {
        try {
          const d = await A.api('/api/plugins/' + pid + '/log?tail=400');
          const el = document.getElementById('plg-log-body');
          if (el) el.innerHTML = body(d.log || '');
        } catch (e) {
          const el = document.getElementById('plg-log-body');
          if (el) el.innerHTML = '<div class="small" style="color:var(--red)">读取失败：' + esc(e.message) + '</div>';
        }
      };
      A.modal({
        title: '插件日志 · ' + pid, wide: true,
        body: '<div id="plg-log-body">' + A.loading('读取日志…') + '</div>',
        buttons: [
          { text: '刷新', onClick: fetchLog },
          { text: '关闭', cls: 'btn-primary', onClick: A.closeModal }
        ]
      });
      await fetchLog();
    },

    askUninstall(pid) {
      const p = this.list.find(function (x) { return x.id === pid; });
      const name = p ? p.name : pid;
      A.modal({
        title: '卸载 · ' + name, narrow: true,
        body: '<div class="modal-body">卸载会删除 plugins/' + esc(pid) +
          '/ 整个目录（含数据与日志），无法恢复。</div>' +
          '<label class="chk-line" style="margin-top:14px"><input type="checkbox" id="plg-backup" checked>' +
          '<span>卸载前导出备份包（zip 下载）</span></label>',
        buttons: [
          { text: '取消', onClick: A.closeModal },
          { text: '确认卸载', cls: 'btn-danger', onClick: function () { A.pages.plugins.uninstall(pid); } }
        ]
      });
    },

    async uninstall(pid) {
      const backup = !!(document.getElementById('plg-backup') || {}).checked;
      A.closeModal();
      try {
        const r = await fetch('/api/plugins/' + pid + '/uninstall', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ backup: backup })
        });
        if (!r.ok) {
          let e = {};
          try { e = await r.json(); } catch (x) { e = {}; }
          throw new Error(e.error || '卸载失败');
        }
        const ct = r.headers.get('Content-Type') || '';
        if (backup && ct.indexOf('zip') >= 0) {
          const blob = await r.blob();
          const a = document.createElement('a');
          a.href = URL.createObjectURL(blob);
          const m = (r.headers.get('Content-Disposition') || '').match(/filename="?([^";]+)/);
          a.download = m ? m[1] : pid + '.zip';
          a.click();
          URL.revokeObjectURL(a.href);
        }
        A.toast('已卸载 ' + pid + (backup ? '（备份包已下载）' : ''));
        await this.load();
      } catch (e) {
        A.toast(e.message, true);
      }
    },

    openInstall() {
      const self = this;
      A.modal({
        title: '安装插件', wide: true,
        body: '<div class="seg" id="plg-itype">' +
          '<button class="on" data-itype="url">链接 / GitHub</button>' +
          '<button data-itype="zip">上传 ZIP</button>' +
          '<button data-itype="dir">本地目录</button></div>' +
          '<div class="form-item" id="plg-ir-url" style="margin-top:16px">' +
          '<label>插件包直链（zip）或 GitHub 仓库地址</label>' +
          '<input class="input" id="plg-iurl" placeholder="https://github.com/作者/仓库 或 https://…/plugin.zip"></div>' +
          '<div class="form-item" id="plg-ir-zip" style="margin-top:16px;display:none">' +
          '<label>选择插件 ZIP 包（需含 plugin.json）</label>' +
          '<input class="input" type="file" id="plg-izip" accept=".zip" style="height:auto;padding:8px 12px"></div>' +
          '<div class="form-item" id="plg-ir-dir" style="margin-top:16px;display:none">' +
          '<label>plugins/ 下已拷入的目录名</label>' +
          '<input class="input" id="plg-idir" placeholder="例如 my-tool">' +
          '<div class="tip">先把插件文件夹整个放进项目的 plugins/ 目录，再填目录名安装（校验 + 装依赖 + 启用）。</div></div>' +
          '<div class="small muted" id="plg-job" style="margin-top:14px;min-height:18px"></div>',
        buttons: [
          { text: '关闭', onClick: A.closeModal },
          { text: '安装', cls: 'btn-primary', onClick: function () { self.doInstall(); } }
        ]
      });
      document.getElementById('plg-itype').addEventListener('click', function (e) {
        const b = e.target.closest('[data-itype]');
        if (!b) return;
        document.querySelectorAll('#plg-itype button').forEach(function (x) {
          x.classList.toggle('on', x === b);
        });
        ['url', 'zip', 'dir'].forEach(function (k) {
          document.getElementById('plg-ir-' + k).style.display = k === b.dataset.itype ? '' : 'none';
        });
      });
    },

    currentInstallType() {
      const on = document.querySelector('#plg-itype button.on');
      return on ? on.dataset.itype : 'url';
    },

    jobLine(text) {
      const el = document.getElementById('plg-job');
      if (el) el.textContent = text;
    },

    pollJob(jid) {
      const self = this;
      const timer = setInterval(async function () {
        try {
          const d = await A.api('/api/plugins/jobs/' + jid);
          const s = d.job || {};
          if (s.status === 'running') { self.jobLine('进行中：' + (s.step || '') + '…'); return; }
          clearInterval(timer);
          if (s.status === 'done') {
            A.toast('安装成功：' + (s.plugin || '') + ' v' + (s.version || ''));
            self.jobLine('');
            A.closeModal();
            await self.load();
          } else {
            self.jobLine('安装失败：' + (s.error || '未知错误'));
            A.toast('安装失败：' + (s.error || '未知错误'), true);
          }
        } catch (e) {
          clearInterval(timer);
          self.jobLine('任务查询失败：' + e.message);
        }
      }, 1500);
      setTimeout(function () { clearInterval(timer); }, 20 * 60 * 1000);
    },

    async doInstall() {
      const type = this.currentInstallType();
      try {
        let d;
        if (type === 'dir') {
          const ref = document.getElementById('plg-idir').value.trim();
          if (!ref) return A.toast('请填写目录名', true);
          d = await A.api('/api/plugins/install', { method: 'POST', body: { type: 'dir', ref: ref } });
        } else if (type === 'url') {
          const ref = document.getElementById('plg-iurl').value.trim();
          if (!ref) return A.toast('请填写链接', true);
          d = await A.api('/api/plugins/install', {
            method: 'POST',
            body: { type: ref.indexOf('github.com') >= 0 ? 'github' : 'url', ref: ref }
          });
        } else {
          const f = document.getElementById('plg-izip').files[0];
          if (!f) return A.toast('请选择 ZIP 文件', true);
          const fd = new FormData();
          fd.append('file', f);
          const r = await fetch('/api/plugins/install_upload', { method: 'POST', body: fd });
          d = await r.json();
          if (d.ok === false) throw new Error(d.error || '上传失败');
        }
        this.jobLine('提交中…');
        this.pollJob(d.job);
      } catch (e) {
        A.toast(e.message, true);
      }
    },

    async loadSources() {
      try {
        const d = await A.api('/api/plugins/sources');
        this.sources = d.sources || [];
        const sel = document.getElementById('plg-src');
        const cur = sel.value;
        sel.innerHTML = '<option value="">全部插件源</option>' +
          this.sources.map(function (s) { return '<option value="' + esc(s.name) + '">' + esc(s.name) + '</option>'; }).join('');
        sel.value = cur;
      } catch (e) { /* 源列表失败不打断 */ }
    },

    async loadMarket() {
      await this.loadSources();
      const box = document.getElementById('plg-market');
      if (!this.sources.length) {
        box.innerHTML = '<div class="card">' +
          A.empty('还没有添加插件源', '点右上角「管理插件源」添加 index.json 地址后即可浏览可安装的插件') + '</div>';
        return;
      }
      box.innerHTML = '<div class="card">' + A.loading('正在拉取插件源…') + '</div>';
      const q = encodeURIComponent(document.getElementById('plg-q').value.trim());
      const src = encodeURIComponent(document.getElementById('plg-src').value);
      let d;
      try { d = await A.api('/api/plugins/market?q=' + q + '&source=' + src); }
      catch (e) {
        box.innerHTML = '<div class="card">' + A.empty('搜索失败', e.message) + '</div>';
        return;
      }
      const items = d.items || [];
      if (!items.length) {
        box.innerHTML = '<div class="card">' + A.empty('没有匹配的插件') + '</div>';
        return;
      }
      box.innerHTML = items.map(function (p) {
        const has = p.installed_version;
        const same = has && has === p.version;
        const badge = has
          ? (same ? '<span class="tag tag-green">已安装</span>' : '<span class="tag tag-orange">可更新 → v' + esc(p.version || '') + '</span>')
          : '<span class="tag">未安装</span>';
        const label = has && !same ? '更新' : (has ? '重装' : '安装');
        return '<div class="card plg-card"><div class="plg-top"><div class="plg-name">' + esc(p.name) +
          ' <span class="plg-ver">v' + esc(p.version || '-') + '</span></div>' + badge + '</div>' +
          '<div class="plg-id">' + esc(p.id) + (p._source ? ' · ' + esc(p._source) : '') +
          (p.author ? ' · ' + esc(p.author) : '') + '</div>' +
          '<div class="plg-desc">' + esc(p.description || '') + '</div>' +
          ((p.tags || []).length ? '<div class="chips">' + (p.tags || []).map(function (t) {
            return '<span class="tag">' + esc(t) + '</span>';
          }).join('') + '</div>' : '') +
          '<div class="plg-foot"><span class="small muted">' + (p.zip ? 'zip 包安装' : '缺少 zip 地址') + '</span>' +
          '<div class="ops"><button data-act="market-install" data-zip="' + esc(p.zip || '') + '"' +
          (p.zip ? '' : ' disabled') + '>' + label + '</button></div></div></div>';
      }).join('');
    },

    async marketInstall(zip) {
      if (!/^https?:\/\//.test(zip)) return A.toast('该条目缺少有效 zip 地址', true);
      try {
        const d = await A.api('/api/plugins/install', { method: 'POST', body: { type: 'url', ref: zip } });
        this.openInstall();
        this.jobLine('提交中…');
        this.pollJob(d.job);
      } catch (e) {
        A.toast(e.message, true);
      }
    },

    openSources() {
      const self = this;
      const list = function () {
        return self.sources.length
          ? self.sources.map(function (s) {
            return '<div class="kv-row"><span class="k">' + esc(s.name) + '</span>' +
              '<span class="v"><span class="small muted">' + esc(s.url) + '</span> ' +
              '<button class="link danger" data-src-del="' + esc(s.name) + '">删除</button></span></div>';
          }).join('')
          : '<div class="small muted">还没有插件源。</div>';
      };
      A.modal({
        title: '插件源管理', wide: true,
        body: '<div class="form-grid"><div class="form-item"><label>源名称</label>' +
          '<input class="input" id="plg-src-name" placeholder="例如 社区精选"></div>' +
          '<div class="form-item"><label>index.json 地址</label>' +
          '<input class="input" id="plg-src-url" placeholder="https://…/index.json"></div></div>' +
          '<div class="small muted" style="margin-top:10px">index.json 格式：{"plugins":[{"id","name","version","description","zip"}]}，添加时会即时拉取校验。</div>' +
          '<div class="kv" id="plg-src-list" style="margin-top:14px">' + list() + '</div>',
        buttons: [
          { text: '完成', onClick: A.closeModal },
          {
            text: '添加源', cls: 'btn-primary', onClick: async function () {
              const name = document.getElementById('plg-src-name').value.trim();
              const url = document.getElementById('plg-src-url').value.trim();
              if (!name || !url) return A.toast('先填名称和地址', true);
              try {
                const d = await A.api('/api/plugins/sources', { method: 'POST', body: { name: name, url: url } });
                self.sources = d.sources || [];
                document.getElementById('plg-src-list').innerHTML = list();
                document.getElementById('plg-src-name').value = '';
                document.getElementById('plg-src-url').value = '';
                A.toast('插件源已添加');
                await self.loadSources();
              } catch (e) { A.toast(e.message, true); }
            }
          }
        ]
      });
      document.getElementById('plg-src-list').addEventListener('click', async function (e) {
        const del = e.target.closest('[data-src-del]');
        if (!del) return;
        try {
          const d = await A.api('/api/plugins/sources', { method: 'DELETE', body: { name: del.dataset.srcDel } });
          self.sources = d.sources || [];
          document.getElementById('plg-src-list').innerHTML = list();
          A.toast('已删除源 ' + del.dataset.srcDel);
          await self.loadSources();
        } catch (err) { A.toast(err.message, true); }
      });
    },

    init() {
      const self = this;
      document.getElementById('plg-tabs').addEventListener('click', function (e) {
        const tab = e.target.closest('.tab');
        if (tab) self.showTab(tab.dataset.ptab);
      });
      document.getElementById('plg-scan').addEventListener('click', function () { self.scan(); });
      document.getElementById('plg-install').addEventListener('click', function () { self.openInstall(); });
      document.getElementById('plg-market-go').addEventListener('click', function () { self.loadMarket(); });
      document.getElementById('plg-q').addEventListener('keydown', function (e) {
        if (e.key === 'Enter') self.loadMarket();
      });
      document.getElementById('plg-src').addEventListener('change', function () { self.loadMarket(); });
      document.getElementById('plg-sources').addEventListener('click', function () { self.openSources(); });

      document.getElementById('plg-installed').addEventListener('click', function (e) {
        const btn = e.target.closest('[data-act]');
        if (!btn) return;
        const pid = btn.dataset.pid;
        const act = btn.dataset.act;
        if (act === 'enable') self.toggle(pid, true);
        else if (act === 'disable') self.toggle(pid, false);
        else if (act === 'settings') self.openSettings(pid);
        else if (act === 'log') self.openLog(pid);
        else if (act === 'uninstall') self.askUninstall(pid);
      });
      document.getElementById('plg-market').addEventListener('click', function (e) {
        const btn = e.target.closest('[data-act="market-install"]');
        if (btn) self.marketInstall(btn.dataset.zip);
      });
    }
  };

  /* ---------------- 记忆库 ---------------- */
  A.pages.vault = {
    users: [], db: '', user: '', settings: {},

    async load() {
      const d = await A.api('/vl_memory/api/list');
      this.users = d.users || [];
      this.settings = d.settings || {};
      if (!this.db || !this.users.some((u) => u.db === this.db)) {
        this.db = this.users.length ? this.users[0].db : '';
        this.user = this.users.length ? this.users[0].user : '';
      }
      this.renderUsers();
      this.fillSettings();
      document.getElementById('vault-cur').textContent = this.user ? '· ' + this.user : '';
      document.getElementById('vault-results').innerHTML = A.empty(
        this.db ? '输入关键词开始检索' : '还没有记忆库',
        this.db ? '「全部管理」可以列出这个库里的每一条记忆并逐条删除' : '和机器人聊过天就会自动生成');
    },

    renderUsers() {
      const box = document.getElementById('vault-users');
      if (!this.users.length) {
        box.innerHTML = A.empty('还没有记忆库', '和机器人聊过天就有了');
        return;
      }
      const cur = this.db;
      box.innerHTML = this.users.map(function (u) {
        return '<div class="chat-item' + (u.db === cur ? ' active' : '') + '" data-db="' + esc(u.db) + '">' +
          A.avatar(u.user) +
          '<div style="flex:1;min-width:0"><div class="nm">' + esc(u.user) + '</div>' +
          '<div class="pv">' + u.total + ' 条 · 终身 ' + u.key3 + ' · 最近 ' + esc(u.last) + '</div></div></div>';
      }).join('');
    },

    fillSettings() {
      const s = this.settings || {};
      document.getElementById('vault-st-enabled').classList.toggle('on', !!s.enabled);
      document.getElementById('vault-st-inject').classList.toggle('on', !!s.inject);
      document.getElementById('vault-st-topk').value = s.topk || 5;
      document.getElementById('vault-st-dir').value = s.dir || '';
    },

    async saveSettings() {
      const payload = {
        VL_MEMORY_ENABLED: document.getElementById('vault-st-enabled').classList.contains('on'),
        VL_MEMORY_INJECT: document.getElementById('vault-st-inject').classList.contains('on'),
        VL_MEMORY_TOPK: parseInt(document.getElementById('vault-st-topk').value || '5', 10),
        VL_MEMORY_DIR: document.getElementById('vault-st-dir').value.trim()
      };
      try {
        const d = await A.api('/vl_memory/api/settings', { method: 'POST', body: payload });
        this.settings = d.settings || {};
        this.fillSettings();
        A.toast('已保存，最多 5 秒生效');
      } catch (e) {
        A.toast(e.message, true);
      }
    },

    hitHtml(h) {
      const r = Number(h.retention || 0);
      const cls = r >= 0.8 ? 'tag-green' : (r >= 0.5 ? 'tag-orange' : 'tag-red');
      const word = r >= 0.8 ? '清晰' : (r >= 0.5 ? '还行' : '快忘了');
      return '<div class="mem-hit"><div class="mem-hit-meta">' +
        '<span class="tag ' + cls + '">' + word + ' ' + r.toFixed(2) + '</span>' +
        '<span class="tag">' + esc(h.kind || 'chat') + '</span>' +
        '<span class="tag tag-blue">key' + esc(h.key) + '</span>' +
        (h.score !== undefined ? '<span class="tag">相关度 ' + Number(h.score).toFixed(2) + '</span>' : '') +
        '<span class="small muted">重要度 ' + esc(h.importance) + ' · 被检索 ' + esc(h.access) + ' 次</span>' +
        '<span class="spacer"></span>' +
        '<button class="link danger" data-del="' + esc(h.id) + '">删除</button></div>' +
        '<div class="mem-hit-text">' + esc(h.text) + '</div></div>';
    },

    async search() {
      const q = document.getElementById('vault-q').value.trim();
      const box = document.getElementById('vault-results');
      if (!this.db) return A.toast('先选一个记忆库', true);
      if (!q) return A.toast('先输入要检索的内容', true);
      box.innerHTML = A.loading('检索中…');
      try {
        const d = await A.api('/vl_memory/api/search', { method: 'POST', body: { db: this.db, query: q } });
        const hits = d.hits || [];
        box.innerHTML = hits.length
          ? '<div class="small muted" style="margin-bottom:10px">命中 ' + hits.length + ' 条，按 相关度 × 保留度 排序</div>' +
            hits.map((h) => this.hitHtml(h)).join('')
          : A.empty('没有命中', '这段记忆还没发生');
      } catch (e) {
        box.innerHTML = '<div class="small" style="color:var(--red)">' + esc(e.message) + '</div>';
      }
    },

    async all() {
      const box = document.getElementById('vault-results');
      if (!this.db) return A.toast('先选一个记忆库', true);
      box.innerHTML = A.loading('读取中…');
      try {
        const d = await A.api('/vl_memory/api/all?db=' + encodeURIComponent(this.db));
        const items = d.items || [];
        box.innerHTML = items.length
          ? '<div class="small muted" style="margin-bottom:10px">共 ' + items.length + ' 条（最多显示 200 条）</div>' +
            items.map((h) => this.hitHtml(h)).join('')
          : A.empty('这个库还是空的');
      } catch (e) {
        box.innerHTML = '<div class="small" style="color:var(--red)">' + esc(e.message) + '</div>';
      }
    },

    async add() {
      const text = document.getElementById('vault-add-text').value.trim();
      const imp = parseFloat(document.getElementById('vault-add-imp').value || '8');
      if (!this.db) return A.toast('先选一个记忆库', true);
      if (!text) return A.toast('先写内容', true);
      try {
        const d = await A.api('/vl_memory/api/add', { method: 'POST', body: { db: this.db, text: text, importance: imp } });
        document.getElementById('vault-add-text').value = '';
        A.toast(d.note || '已写入');
        await this.load();
        await this.all();
      } catch (e) {
        A.toast(e.message, true);
      }
    },

    del(id) {
      const self = this;
      A.confirm('删除这条记忆', '删掉之后她会真的忘掉这件事，无法恢复。', '删除', async function () {
        try {
          await A.api('/vl_memory/api/delete', { method: 'POST', body: { db: self.db, id: Number(id) } });
          A.toast('已删除');
          await self.load();
          await self.all();
        } catch (e) {
          A.toast(e.message, true);
        }
      });
    },

    init() {
      const self = this;
      document.getElementById('vault-refresh').addEventListener('click', function () {
        self.load().then(function () { A.toast('已刷新'); }).catch(function (e) { A.toast(e.message, true); });
      });
      document.getElementById('vault-users').addEventListener('click', function (e) {
        const item = e.target.closest('.chat-item');
        if (!item) return;
        const u = self.users.find(function (x) { return x.db === item.dataset.db; });
        if (!u) return;
        self.db = u.db;
        self.user = u.user;
        self.renderUsers();
        document.getElementById('vault-cur').textContent = '· ' + u.user;
        document.getElementById('vault-results').innerHTML = A.empty('输入关键词开始检索', '「全部管理」可以列出这个库里的每一条记忆');
      });
      document.getElementById('vault-search').addEventListener('click', function () { self.search(); });
      document.getElementById('vault-q').addEventListener('keydown', function (e) {
        if (e.key === 'Enter') self.search();
      });
      document.getElementById('vault-all').addEventListener('click', function () { self.all(); });
      document.getElementById('vault-add').addEventListener('click', function () { self.add(); });
      document.getElementById('vault-st-save').addEventListener('click', function () { self.saveSettings(); });
      ['vault-st-enabled', 'vault-st-inject'].forEach(function (id) {
        document.getElementById(id).addEventListener('click', function (e) {
          e.currentTarget.classList.toggle('on');
        });
      });
      document.getElementById('vault-results').addEventListener('click', function (e) {
        const del = e.target.closest('[data-del]');
        if (del) self.del(del.dataset.del);
      });
    }
  };
})();
