/* 微信助手 · 配置页（模型与 API）与侧边栏全局启停 */
(function () {
  'use strict';
  const A = window.A;
  const esc = A.esc;

  /* ---------------- 侧边栏全局启停 ---------------- */
  const side = {
    busy: false,
    render() {
      const t = document.getElementById('side-toggle');
      const r = document.getElementById('side-restart');
      if (!t || !r) return;
      const alive = !!(A.state.bot && A.state.bot.alive);
      t.classList.toggle('danger', alive);
      t.title = alive ? '停止机器人' : '启动机器人';
      const lb = document.getElementById('side-toggle-label');
      if (lb) lb.textContent = alive ? '停止' : '启动';
      r.title = '重启机器人';
      r.disabled = !alive;
      r.style.opacity = alive ? '' : '.4';
      [t, r].forEach(function (b) { b.classList.toggle('busy', side.busy); });
    },
    async act(action) {
      if (side.busy) return;
      const alive = !!(A.state.bot && A.state.bot.alive);
      if (action === 'stop' && !alive) return A.toast('机器人没有在运行');
      if (action !== 'start' && !alive) return A.toast('机器人没有在运行，先启动它');
      const label = action === 'start' ? '启动' : (action === 'stop' ? '停止' : '重启');
      const done = action === 'start' ? '已提交启动，机器人十几秒内上线' : label + '成功';
      async function run() {
        side.busy = true;
        side.render();
        try {
          const d = await A.api('/assistant/api/bot/' + action, { method: 'POST' });
          A.state.bot = d.bot || A.state.bot;
          A.toast(done);
        } catch (e) {
          A.toast(e.message || String(e), true);
        }
        side.busy = false;
        side.render();
        A.refreshOverview();
      }
      if (action === 'start') return run();
      A.confirm(label + '机器人',
        action === 'stop'
          ? '停止后不再自动回复，也不会登记新消息，直到你重新启动。'
          : '重启会中断自动回复十几秒，待办和已排队的提醒不受影响。正在改的 config.py 配置会在重启后生效。',
        label, run);
    },
    init() {
      const t = document.getElementById('side-toggle');
      const r = document.getElementById('side-restart');
      if (!t || !r) return;
      t.addEventListener('click', function () {
        side.act(A.state.bot && A.state.bot.alive ? 'stop' : 'start');
      });
      r.addEventListener('click', function () { side.act('restart'); });
      const refresh = A.refreshOverview;
      A.refreshOverview = function () {
        return Promise.resolve(refresh()).then(function () { side.render(); });
      };
      side.render();
    }
  };
  side.init();

  /* ---------------- 模型与 API ---------------- */
  const VENDOR_LOOK = {
    'DeepSeek 官方': { mark: 'DS', cls: 'a-blue' },
    '硅基流动': { mark: '硅', cls: 'a-purple' },
    'WeAPIs': { mark: 'W', cls: 'a-orange' },
    '月之暗面': { mark: '月', cls: 'a-gray' },
    'OpenCode': { mark: 'OC', cls: 'a-green' }
  };

  A.pages.models = {
    slots: [], providers: [], original: {}, values: {}, lists: {}, open: {},
    dirtyKeys() {
      return Object.keys(this.values).filter((k) => String(this.values[k]) !== String(this.original[k]));
    },
    async load() {
      const d = await A.api('/assistant/api/models');
      this.slots = d.slots || [];
      this.providers = d.providers || [];
      this.original = {};
      this.values = {};
      this.lists = {};
      this.open = {};
      const self = this;
      this.slots.forEach(function (s) {
        s.fields.forEach(function (f) {
          self.original[f.key] = f.value;
          self.values[f.key] = f.value;
        });
      });
      this.render();
      this.renderNote();
    },
    norm(url) {
      return String(url || '').trim().replace(/\/+$/, '').toLowerCase();
    },
    splitFields(s) {
      const lead = [];
      const rest = [];
      let param = false;
      s.fields.forEach(function (f) {
        if (!param && f.type === 'bool') { lead.push(f); return; }
        if (f.type === 'model' || f.type === 'url' || f.type === 'secret') param = true;
        rest.push(f);
      });
      return { lead: lead, rest: rest };
    },
    fieldHtml(slot, f) {
      const v = this.values[f.key];
      const label = '<label>' + esc(f.label) + '</label>';
      if (f.type === 'bool') {
        return '<div class="mfield row"><div class="form-item" style="flex:1;min-width:0">' + label +
          '<div class="small muted">' + (v ? '已开启' : '已关闭') + '</div></div>' +
          '<div class="switch' + (v ? ' on' : '') + '" data-toggle="' + esc(f.key) + '"></div></div>';
      }
      if (f.type === 'secret') {
        return '<div class="mfield wide form-item">' + label +
          '<input class="input" type="password" autocomplete="off" data-key="' + esc(f.key) +
          '" value="' + esc(v == null ? '' : v) + '" placeholder="留空则保持不变"></div>';
      }
      if (f.type === 'model') {
        const url = slot.fields.find(function (x) { return x.type === 'url'; });
        return '<div class="mfield wide form-item">' + label +
          '<div class="mprobe-row"><input class="input" data-key="' + esc(f.key) + '" value="' + esc(v == null ? '' : v) +
          '" placeholder="如 deepseek-chat">' +
          (url ? '<button class="btn" data-probe="' + esc(url.key) + '">获取可用模型 / 测试连通</button>' : '') +
          '</div><div class="mlist" data-mlist="' + esc(f.key) + '"></div></div>';
      }
      if (f.type === 'url') {
        return '<div class="mfield wide form-item">' + label +
          '<input class="input" data-key="' + esc(f.key) + '" value="' + esc(v == null ? '' : v) +
          '" placeholder="https://..."></div>';
      }
      if (f.type === 'text') {
        return '<div class="mfield wide form-item">' + label +
          '<textarea class="input" rows="3" data-key="' + esc(f.key) + '">' + esc(v == null ? '' : v) +
          '</textarea></div>';
      }
      return '<div class="mfield form-item">' + label +
        '<input class="input" type="number" step="' + (f.type === 'float' ? '0.1' : '1') +
        '" data-key="' + esc(f.key) + '" value="' + esc(v == null ? '' : v) + '"></div>';
    },
    vendorHtml(urlKey, off) {
      const self = this;
      const cur = this.norm(this.values[urlKey]);
      const known = this.providers.some(function (p) { return self.norm(p.url) === cur; });
      const items = this.providers.map(function (p) {
        const look = VENDOR_LOOK[p.name] || { mark: String(p.name).slice(0, 1), cls: 'a-gray' };
        const on = self.norm(p.url) === cur;
        return '<button class="mvendor' + (on ? ' on' : '') + '" data-vendor="' + esc(p.url) + '" title="' + esc(p.url) + '">' +
          '<span class="mvendor-logo ' + look.cls + '">' + esc(look.mark) + '</span>' +
          '<span class="mvendor-name">' + esc(p.name) + '</span></button>';
      }).join('');
      return '<div class="mvendors' + (off || '') + '"><span class="mvendors-label">选择厂商</span>' + items +
        '<button class="mvendor' + (known ? '' : ' on') + '" data-vendor="" title="自己填 API 地址">' +
        '<span class="mvendor-logo a-gray">自</span><span class="mvendor-name">自定义</span></button></div>';
    },
    render() {
      const self = this;
      document.getElementById('model-slots').innerHTML = this.slots.map(function (s) {
        const sw = s.primary ? self.values[s.primary] : true;
        const model = s.fields.find(function (f) { return f.type === 'model'; });
        const url = s.fields.find(function (f) { return f.type === 'url'; });
        const state = !sw
          ? '未启用'
          : (!model && !url)
            ? 'Bing 直连 · 不需要 Key'
            : '<b>' + esc(model && self.values[model.key] ? self.values[model.key] : '未填模型') + '</b>' +
              (url ? '<br>' + esc(String(self.values[url.key] || '').replace(/^https?:\/\//, '')) : '');
        const parts = self.splitFields(s);
        const open = self.open[s.id] !== false;
        const off = sw ? '' : ' is-off';
        const grid = function (list) {
          return list.length
            ? '<div class="mslot-grid">' + list.map(function (f) { return self.fieldHtml(s, f); }).join('') + '</div>'
            : '';
        };
        const search = s.id === 'online'
          ? '<div class="mcontrols"><input class="input" data-search-q placeholder="试搜一个问题，看机器人实际能抓到的资料">' +
            '<button class="btn" data-search-go' + (sw ? '' : ' disabled') + '>试搜</button></div><div data-search-out></div>'
          : '';
        return '<div class="card mslot" data-slot="' + esc(s.id) + '">' +
          '<div class="mslot-head"><div class="mslot-title">' + esc(s.title) + '</div>' +
          '<span class="hint">' + esc(s.hint) + '</span>' +
          '<div class="mslot-state">' + state + '</div></div>' +
          grid(parts.lead) +
          (url ? self.vendorHtml(url.key, off) : '') +
          '<div class="mpanel' + off + '"' + (open ? '' : ' style="display:none"') + '>' +
          grid(parts.rest) + search + '</div>' +
          '</div>';
      }).join('');
      Object.keys(this.lists).forEach(function (k) { self.onModelList(k, self.lists[k]); });
    },
    renderNote() {
      const dirty = this.dirtyKeys();
      const box = document.getElementById('models-note');
      if (!dirty.length) {
        box.innerHTML = '';
        document.getElementById('models-save').disabled = true;
        document.getElementById('models-save').style.opacity = '.5';
        return;
      }
      document.getElementById('models-save').disabled = false;
      document.getElementById('models-save').style.opacity = '';
      box.innerHTML = '<div class="hint-block orange" style="margin-bottom:16px">' +
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 8v5"/><path d="M12 16.5v.5"/><circle cx="12" cy="12" r="9"/></svg>' +
        '<div>有 ' + dirty.length + ' 项改动未保存。这些配置写在 config.py 里，' +
        '<b>保存后必须重启机器人</b>才会用上，光保存不重启仍然是旧模型在跑。</div></div>';
    },
    onModelList(key, list) {
      const box = document.querySelector('[data-mlist="' + key + '"]');
      if (!box) return;
      const cur = this.values[key];
      box.innerHTML = list.map((m) => '<span class="chip' + (m === cur ? ' on' : '') + '" data-pick="' + esc(key) +
        '" data-model="' + esc(m) + '">' + esc(m) + '</span>').join('');
    },
    bind() {
      const self = this;
      const box = document.getElementById('model-slots');

      box.addEventListener('input', function (e) {
        const el = e.target.closest('[data-key]');
        if (!el) return;
        self.values[el.dataset.key] = el.value;
        self.renderNote();
      });

      box.addEventListener('click', function (e) {
        const sw = e.target.closest('[data-toggle]');
        if (sw) {
          const k = sw.dataset.toggle;
          self.values[k] = !self.values[k];
          sw.classList.toggle('on', !!self.values[k]);
          const row = sw.closest('.mfield').querySelector('.small');
          if (row) row.textContent = self.values[k] ? '已开启' : '已关闭';
          if (self.slots.some(function (s) { return s.primary === k; })) self.render();
          self.renderNote();
          return;
        }

        const vendor = e.target.closest('[data-vendor]');
        if (vendor) {
          const card = vendor.closest('.mslot');
          const slot = self.slots.find(function (s) { return s.id === card.dataset.slot; });
          const url = slot && slot.fields.find(function (f) { return f.type === 'url'; });
          if (!url) return;
          const active = vendor.classList.contains('on');
          if (vendor.dataset.vendor) self.values[url.key] = vendor.dataset.vendor;
          self.open[slot.id] = active ? self.open[slot.id] === false : true;
          self.render();
          self.renderNote();
          return;
        }

        const chip = e.target.closest('[data-pick]');
        if (chip) {
          self.values[chip.dataset.pick] = chip.dataset.model;
          self.render();
          self.renderNote();
          return;
        }

        const btn = e.target.closest('[data-probe]');
        if (btn) {
          if (btn.classList.contains('busy')) return;
          const urlKey = btn.dataset.probe;
          const slot = self.slots.find(function (s) {
            return s.fields.some(function (f) { return f.key === urlKey; });
          });
          const secret = slot && slot.fields.find(function (f) { return f.type === 'secret'; });
          const modelField = slot && slot.fields.find(function (f) { return f.type === 'model'; });
          btn.classList.add('busy');
          const old = btn.textContent;
          btn.textContent = '正在连接…';
          A.api('/assistant/api/models/probe', {
            method: 'POST',
            body: { url: self.values[urlKey], key: secret ? self.values[secret.key] : '', key_from: secret ? secret.key : '' }
          }).then(function (d) {
            A.toast('拿到 ' + d.models.length + ' 个可用模型，点一个填进去');
            self.lists[modelField.key] = d.models;
            self.onModelList(modelField.key, d.models);
          }).catch(function (err) {
            A.toast(err.message, true);
          }).finally(function () {
            btn.classList.remove('busy');
            btn.textContent = old;
          });
          return;
        }

        const go = e.target.closest('[data-search-go]');
        if (go) {
          if (go.classList.contains('busy')) return;
          const card = go.closest('.mslot');
          const q = (card.querySelector('[data-search-q]').value || '').trim();
          if (!q) return A.toast('先输入一个要搜的问题', true);
          const old = go.textContent;
          go.classList.add('busy');
          go.textContent = '正在抓取…';
          card.querySelector('[data-search-out]').innerHTML = '';
          A.api('/assistant/api/models/search_test', { method: 'POST', body: { query: q } }).then(function (d) {
            card.querySelector('[data-search-out]').innerHTML =
              '<div class="small muted" style="margin:8px 0 4px">抓到 ' + d.length + ' 字参考资料</div>' +
              '<pre class="search-out">' + esc(d.material) + '</pre>';
          }).catch(function (err) {
            card.querySelector('[data-search-out]').innerHTML =
              '<div class="small" style="color:var(--red);margin-top:8px">' + esc(err.message) + '</div>';
          }).finally(function () {
            go.classList.remove('busy');
            go.textContent = old;
          });
        }
      });

      document.getElementById('models-reload').addEventListener('click', function () {
        self.load().catch(function (e) { A.toast(e.message, true); });
      });
      document.getElementById('models-save').addEventListener('click', async function () {
        const dirty = {};
        self.dirtyKeys().forEach(function (k) { dirty[k] = self.values[k]; });
        if (!Object.keys(dirty).length) return A.toast('没有改动');
        try {
          const d = await A.api('/assistant/api/models', { method: 'POST', body: { values: dirty } });
          d.updated.forEach(function (k) { self.original[k] = self.values[k]; });
          self.renderNote();
          A.toast('已写入 config.py（' + d.updated.length + ' 项），重启机器人生效');
        } catch (e) {
          A.toast(e.message, true);
        }
      });
      document.getElementById('models-restart').addEventListener('click', function () {
        side.act(A.state.bot && A.state.bot.alive ? 'restart' : 'start');
      });
    },
    init() {
      this.bind();
    }
  };
})();
