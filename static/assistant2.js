/* 微信助手 · 后 8 个页面（人设 / 知识 / 学习 / 回复 / 账号 / 授权 / 日志 / 设置） */
(function () {
  'use strict';
  const A = window.A;
  const esc = A.esc;

  /* ---------------- 人设管理 ---------------- */
  A.pages.personas = {
    files: [], listen: [], current: '', tab: 'prompt',
    async load(arg) {
      const d = await A.api('/assistant/api/personas');
      this.files = d.files || [];
      this.listen = d.listen || [];
      if (arg && arg.name) this.current = arg.name;
      if (arg && arg.tab) this.tab = arg.tab;
      if (!this.current && this.files.length) this.current = this.files[0].name;
      this.showTab(this.tab);
      this.renderList();
      this.renderListen();
      if (this.current) await this.loadFile(this.current);
    },
    showTab(name) {
      this.tab = name === 'listen' ? 'listen' : 'prompt';
      const self = this;
      document.querySelectorAll('#persona-tabs .tab').forEach(function (t) {
        t.classList.toggle('active', t.dataset.ptab === self.tab);
      });
      document.getElementById('persona-pane-prompt').style.display = self.tab === 'prompt' ? '' : 'none';
      document.getElementById('persona-pane-listen').style.display = self.tab === 'listen' ? '' : 'none';
      document.getElementById('persona-actions').style.display = self.tab === 'prompt' ? '' : 'none';
    },
    renderList() {
      const box = document.getElementById('persona-list');
      if (!this.files.length) { box.innerHTML = A.empty('还没有人设文件', '点右上角「新建人设」创建第一个'); return; }
      box.innerHTML = this.files.map((f) => {
        const active = f.name === this.current;
        return '<div class="chat-item' + (active ? ' active' : '') + '" data-name="' + esc(f.name) + '">' +
          A.avatar(f.name) +
          '<div style="flex:1;min-width:0"><div class="nm">' + esc(f.name) + '</div>' +
          '<div class="pv">' + f.chars + ' 字 · ' + (f.users.length ? f.users.length + ' 个监听对象' : '未被使用') + '</div></div></div>';
      }).join('');
    },
    renderListen() {
      const tb = document.getElementById('listen-tbody');
      if (!this.listen.length) { tb.innerHTML = '<tr><td colspan="3">' + A.empty('监听列表为空') + '</td></tr>'; return; }
      tb.innerHTML = this.listen.map(function (l) {
        return '<tr><td class="cell-main">' + esc(l.chat_name) + '</td>' +
          '<td><span class="tag tag-green">' + esc(l.prompt) + '</span></td>' +
          '<td><div class="ops"><button data-act="change" data-chat="' + esc(l.chat_name) + '">换人设</button>' +
          '<button data-act="remove" data-chat="' + esc(l.chat_name) + '">移除</button></div></td></tr>';
      }).join('');
    },
    async loadFile(name) {
      this.current = name;
      this.renderList();
      const d = await A.api('/assistant/api/personas/file?name=' + encodeURIComponent(name));
      document.getElementById('persona-title').textContent = name + '.md';
      document.getElementById('persona-meta').textContent =
        d.content.length + ' 字 · 更新于 ' + A.fmtSmart(d.mtime);
      document.getElementById('persona-editor').value = d.content;
      const fl = document.getElementById('persona-forum');
      if (fl) {
        fl.href = '/forum/' + encodeURIComponent(name);
        const used = this.listen.some(function (l) { return l.prompt === name; });
        fl.classList.toggle('is-off', !used);
        fl.title = used ? '打开这个人设的 AI 角色论坛'
          : '还没有监听对象用这个人设，论坛会提示「角色不存在」';
      }
    },
    async save() {
      if (!this.current) { A.toast('请先选择人设', true); return; }
      const content = document.getElementById('persona-editor').value;
      await A.api('/assistant/api/personas/file', { method: 'POST', body: { name: this.current, content: content } });
      A.toast('已保存 ' + this.current + '.md');
      await this.load();
    },
    genModal() {
      const self = this;
      A.modal({
        title: 'AI 生成人设', wide: true,
        body: '<div class="form-item"><label>人设名称<span class="req">*</span></label>' +
          '<input class="input" id="pg-name" value="' + esc(self.current || '') +
          '" placeholder="例如：插画师小周"><div class="tip">同名文件会被覆盖</div></div>' +
          '<div class="form-item" style="margin-top:14px"><label>用一句话描述这个角色<span class="req">*</span></label>' +
          '<textarea class="input" id="pg-idea" rows="3" placeholder="25 岁自由插画师，慢热嘴硬，养了只橘猫，经常赶稿到深夜"></textarea>' +
          '<div class="tip">用 config.py 里的 MODEL 生成，只写入你保存的这一个文件</div></div>',
        buttons: [
          { text: '取消', onClick: A.closeModal },
          {
            text: '生成', cls: 'btn-primary', onClick: async function () {
              const name = document.getElementById('pg-name').value.trim();
              const idea = document.getElementById('pg-idea').value.trim();
              if (!name) return A.toast('先给人设起个名字', true);
              if (idea.length < 4) return A.toast('再具体描述一句这个角色', true);
              const go = [].filter.call(document.querySelectorAll('#modal button'),
                function (x) { return x.textContent.trim() === '生成'; })[0];
              go.disabled = true;
              go.textContent = '正在生成…';
              try {
                const d = await A.api('/assistant/api/personas/generate', { method: 'POST', body: { idea: idea } });
                self.genDraft(name, d.text, idea);
              } catch (err) {
                A.toast(err.message, true);
                go.disabled = false;
                go.textContent = '生成';
              }
            }
          }
        ]
      });
    },
    genDraft(name, text, idea) {
      const self = this;
      A.modal({
        title: 'AI 生成人设 · ' + name, wide: true,
        body: '<div class="small muted" style="margin-bottom:8px">下面是生成的草稿，可以直接改；「换一版」按同一句描述重新生成。</div>' +
          '<textarea class="input" id="pg-draft" rows="16">' + esc(text) + '</textarea>',
        buttons: [
          {
            text: '换一版', onClick: async function () {
              const again = [].filter.call(document.querySelectorAll('#modal button'),
                function (x) { return x.textContent.trim() === '换一版'; })[0];
              if (!again || again.disabled) return;
              again.disabled = true;
              again.textContent = '正在生成…';
              try {
                const d = await A.api('/assistant/api/personas/generate', { method: 'POST', body: { idea: idea } });
                document.getElementById('pg-draft').value = d.text;
              } catch (err) {
                A.toast(err.message, true);
              }
              again.disabled = false;
              again.textContent = '换一版';
            }
          },
          { text: '取消', onClick: A.closeModal },
          {
            text: '保存为人设', cls: 'btn-primary', onClick: async function () {
              const content = document.getElementById('pg-draft').value.trim();
              if (!content) return A.toast('内容不能为空', true);
              try {
                await A.api('/assistant/api/personas/file', { method: 'POST', body: { name: name, content: content } });
                A.closeModal();
                A.toast('已保存 ' + name + '.md');
                await self.load({ name: name });
              } catch (err) { A.toast(err.message, true); }
            }
          }
        ]
      });
    },
    init() {
      const self = this;
      document.getElementById('persona-tabs').addEventListener('click', function (e) {
        const tab = e.target.closest('.tab');
        if (tab) self.showTab(tab.dataset.ptab);
      });
      document.getElementById('persona-gen').addEventListener('click', function () { self.genModal(); });
      document.getElementById('persona-del').addEventListener('click', function () {
        const name = self.current;
        if (!name) return A.toast('请先选择人设', true);
        const used = (self.listen || []).filter(function (l) { return l.prompt === name; });
        A.confirm('删除人设', '将删除 prompts/' + esc(name) + '.md。' +
          (used.length ? '<br><br>还有 ' + used.length + ' 个监听对象在用这个人设：' +
            used.map(function (l) { return esc(l.chat_name); }).join('、') +
            '<br>删掉之后他们的回复风格会回落到默认设定。' : '') +
          '<br><br>文件无法恢复。', '删除', async function () {
            try {
              await A.api('/assistant/api/personas/file/delete', { method: 'POST', body: { name: name } });
              A.toast('已删除 ' + name + '.md');
              self.current = '';
              await self.load();
            } catch (err) { A.toast(err.message, true); }
          });
      });
      document.getElementById('persona-list').addEventListener('click', function (e) {
        const item = e.target.closest('.chat-item');
        if (item) self.loadFile(item.dataset.name).catch(function (err) { A.toast(err.message, true); });
      });
      document.getElementById('persona-save').addEventListener('click', function () {
        self.save().catch(function (err) { A.toast(err.message, true); });
      });
      document.getElementById('persona-new').addEventListener('click', function () {
        A.modal({
          title: '新建人设', narrow: true,
          body: '<div class="form-item"><label>人设名称<span class="req">*</span></label>' +
            '<input class="input" id="np-name" placeholder="例如：客服小助手"><div class="tip">会在 prompts 目录下创建同名 .md 文件</div></div>' +
            '<div class="form-item" style="margin-top:14px"><label>初始内容<span class="req">*</span></label>' +
            '<textarea class="input" id="np-body" rows="6" placeholder="描述这个角色的身份、语气、边界…"></textarea></div>',
          buttons: [
            { text: '取消', onClick: A.closeModal },
            {
              text: '创建', cls: 'btn-primary', onClick: async function () {
                const name = document.getElementById('np-name').value.trim();
                const content = document.getElementById('np-body').value.trim();
                if (!name) { A.toast('请输入名称', true); return; }
                if (!content) { A.toast('请填写初始内容', true); return; }
                try {
                  await A.api('/assistant/api/personas/file', { method: 'POST', body: { name: name, content: content } });
                  A.closeModal();
                  A.toast('已创建');
                  await self.load({ name: name });
                } catch (err) { A.toast(err.message, true); }
              }
            }
          ]
        });
      });
      document.getElementById('listen-add').addEventListener('click', function () { self.openListen(''); });
      document.getElementById('listen-tbody').addEventListener('click', function (e) {
        const btn = e.target.closest('[data-act]');
        if (!btn) return;
        const chat = btn.dataset.chat;
        if (btn.dataset.act === 'change') { self.openListen(chat); return; }
        A.confirm('移除监听', '移除后机器人不再回复「' + esc(chat) + '」，确定吗？', '移除', async function () {
          try {
            await A.api('/assistant/api/personas/listen/delete', { method: 'POST', body: { chat_name: chat } });
            A.toast('已移除');
            await self.load();
          } catch (err) { A.toast(err.message, true); }
        });
      });
    },
    openListen(chat) {
      const self = this;
      const opts = this.files.map(function (f) {
        return '<option value="' + esc(f.name) + '">' + esc(f.name) + '</option>';
      }).join('');
      A.modal({
        title: chat ? '更换人设' : '添加监听',
        body: '<div class="form-grid">' +
          '<div class="form-item"><label>联系人 / 群聊<span class="req">*</span></label>' +
          '<input class="input" id="ls-chat" value="' + esc(chat) + '"' + (chat ? ' disabled' : '') + ' placeholder="微信里显示的名字"></div>' +
          '<div class="form-item"><label>使用人设<span class="req">*</span></label><select class="input" id="ls-prompt">' + opts + '</select></div>' +
          '<div class="form-item full"><div class="tip">保存后写入 config.py 的 LISTEN_LIST，机器人会在 1 分钟内自动开始监听；从监听列表里移除仍需重启机器人才生效。</div></div></div>',
        buttons: [
          { text: '取消', onClick: A.closeModal },
          {
            text: '保存', cls: 'btn-primary', onClick: async function () {
              const c = document.getElementById('ls-chat').value.trim();
              const p = document.getElementById('ls-prompt').value;
              if (!c) { A.toast('请填写联系人', true); return; }
              try {
                await A.api('/assistant/api/personas/listen', { method: 'POST', body: { chat_name: c, prompt: p } });
                A.closeModal();
                A.toast(chat ? '人设已更新，机器人会在 1 分钟内切换' : '已保存，机器人会自动开始监听');
                await self.load();
              } catch (err) { A.toast(err.message, true); }
            }
          }
        ]
      });
    }
  };

  /* ---------------- 知识管理 ---------------- */
  A.pages.knowledge = {
    items: [], categories: [], keyword: '', category: '',
    async load() {
      const q = new URLSearchParams();
      if (this.keyword) q.set('keyword', this.keyword);
      if (this.category) q.set('category', this.category);
      const d = await A.api('/assistant/api/knowledge?' + q.toString());
      this.items = d.items || [];
      this.categories = d.categories || [];
      document.getElementById('knowledge-enabled').classList.toggle('on', !!d.enabled);
      this.renderCats();
      this.render();
    },
    renderCats() {
      const box = document.getElementById('knowledge-cats');
      const all = ['<span class="chip' + (this.category ? '' : ' on') + '" data-cat="">全部</span>'];
      this.categories.forEach((c) => {
        all.push('<span class="chip' + (this.category === c ? ' on' : '') + '" data-cat="' + esc(c) + '">' + esc(c) + '</span>');
      });
      box.innerHTML = all.join('');
    },
    render() {
      const tb = document.getElementById('knowledge-tbody');
      if (!this.items.length) {
        tb.innerHTML = '<tr><td colspan="7">' + A.empty('知识库还是空的',
          '新增条目后，机器人回复时命中关键词就会自动参考这些内容') + '</td></tr>';
        return;
      }
      tb.innerHTML = this.items.map(function (k) {
        const kws = (k.keywords || []).map(function (x) { return '<span class="tag">' + esc(x) + '</span>'; }).join(' ');
        return '<tr><td class="cell-main">' + esc(k.title) + '</td>' +
          '<td>' + (k.category ? '<span class="tag tag-blue">' + esc(k.category) + '</span>' : '<span class="muted">—</span>') + '</td>' +
          '<td>' + (kws || '<span class="muted">—</span>') + '</td>' +
          '<td><span class="truncate" title="' + esc(k.content) + '">' + esc(k.content) + '</span></td>' +
          '<td class="td-num">' + A.num(k.refs || 0) + '</td>' +
          '<td>' + A.fmtSmart(k.updated_ts) + '</td>' +
          '<td><div class="ops"><button data-act="edit" data-id="' + k.id + '">编辑</button>' +
          '<button data-act="delete" data-id="' + k.id + '">删除</button></div></td></tr>';
      }).join('');
    },
    openEditor(item) {
      const self = this;
      const k = item || { title: '', category: '', keywords: [], content: '' };
      A.modal({
        title: item ? '编辑知识条目' : '新增知识条目', wide: true,
        body: '<div class="form-grid">' +
          '<div class="form-item"><label>标题<span class="req">*</span></label><input class="input" id="k-title" value="' + esc(k.title) + '"></div>' +
          '<div class="form-item"><label>分类</label><input class="input" id="k-cat" value="' + esc(k.category || '') + '" placeholder="例如：报价 / 售后"></div>' +
          '<div class="form-item full"><label>触发关键词（逗号分隔）</label><input class="input" id="k-kws" value="' + esc((k.keywords || []).join('，')) + '" placeholder="例如：报价，价格，多少钱">' +
          '<div class="tip">机器人收到或准备回复的内容里出现任意一个关键词，就会把这条资料注入系统提示词。</div></div>' +
          '<div class="form-item full"><label>内容<span class="req">*</span></label><textarea class="input" id="k-body" rows="9">' + esc(k.content) + '</textarea></div></div>',
        buttons: [
          { text: '取消', onClick: A.closeModal },
          {
            text: '保存', cls: 'btn-primary', onClick: async function () {
              const title = document.getElementById('k-title').value.trim();
              const content = document.getElementById('k-body').value.trim();
              if (!title || !content) { A.toast('标题和内容不能为空', true); return; }
              try {
                await A.api('/assistant/api/knowledge', {
                  method: 'POST',
                  body: {
                    id: item ? item.id : null,
                    title: title,
                    category: document.getElementById('k-cat').value.trim(),
                    keywords: document.getElementById('k-kws').value,
                    content: content
                  }
                });
                A.closeModal();
                A.toast('已保存');
                await self.load();
              } catch (err) { A.toast(err.message, true); }
            }
          }
        ]
      });
    },
    init() {
      const self = this;
      let timer = null;
      document.getElementById('knowledge-search').addEventListener('input', function (e) {
        clearTimeout(timer);
        timer = setTimeout(function () {
          self.keyword = e.target.value.trim();
          self.load().catch(function (err) { A.toast(err.message, true); });
        }, 260);
      });
      document.getElementById('knowledge-cats').addEventListener('click', function (e) {
        const chip = e.target.closest('.chip');
        if (!chip) return;
        self.category = chip.dataset.cat;
        self.load().catch(function (err) { A.toast(err.message, true); });
      });
      document.getElementById('knowledge-enabled').addEventListener('click', async function (e) {
        const on = !e.currentTarget.classList.contains('on');
        try {
          await A.api('/assistant/api/auth/settings', { method: 'POST', body: { knowledge_enabled: on } });
          A.toast(on ? '知识库已启用' : '知识库已停用');
          await self.load();
        } catch (err) { A.toast(err.message, true); }
      });
      document.getElementById('knowledge-new').addEventListener('click', function () { self.openEditor(null); });
      document.getElementById('knowledge-tbody').addEventListener('click', function (e) {
        const btn = e.target.closest('[data-act]');
        if (!btn) return;
        const id = Number(btn.dataset.id);
        const item = self.items.find(function (x) { return Number(x.id) === id; });
        if (btn.dataset.act === 'edit') { self.openEditor(item); return; }
        A.confirm('删除条目', '确定删除「' + esc(item.title) + '」吗？', '删除', async function () {
          try {
            await A.api('/assistant/api/knowledge/delete', { method: 'POST', body: { id: id } });
            A.toast('已删除');
            await self.load();
          } catch (err) { A.toast(err.message, true); }
        });
      });
    }
  };

  /* ---------------- 历史学习 ---------------- */
  A.pages.learning = {
    data: null,
    async load() {
      const d = await A.api('/assistant/api/learning');
      this.data = d;
      const tb = document.getElementById('learning-tbody');
      const rows = d.profiles || [];
      if (!rows.length) {
        tb.innerHTML = '<tr><td colspan="5">' + A.empty('还没有风格档案',
          '点右上角「生成风格档案」，机器人会读取聊天记录并总结你的说话风格') + '</td></tr>';
      } else {
        tb.innerHTML = rows.map(function (p) {
          return '<tr><td class="cell-main">' + esc(p.chat_name) + '</td>' +
            '<td class="td-num">' + A.num(p.chars) + '</td>' +
            '<td>' + A.fmtSmart(p.ts) + '</td>' +
            '<td><div class="switch' + (p.enabled ? ' on' : '') + '" data-toggle="' + esc(p.chat_name) + '"></div></td>' +
            '<td><div class="ops"><button data-act="view" data-chat="' + esc(p.chat_name) + '">查看</button>' +
            '<button data-act="regen" data-chat="' + esc(p.chat_name) + '">重新生成</button></div></td></tr>';
        }).join('');
      }
      const core = d.core || [];
      const shortStamp = function (s) {
        const parts = String(s || '').trim().split(/\s+/);
        return parts.length >= 3 ? parts[0] + ' ' + parts[parts.length - 1] : String(s || '');
      };
      document.getElementById('core-list').innerHTML = core.length
        ? core.map(function (c) {
          return '<div class="kv-row"><span class="k" title="' + esc(c.chat_name) + '">' + esc(c.chat_name) + '</span>' +
            '<span class="v nowrap">' + A.num(c.count) + ' 条' +
            (c.latest ? ' · 最近 ' + esc(shortStamp(c.latest)) : '') + '</span></div>';
        }).join('')
        : A.empty('还没有核心记忆');
      const tasks = d.tasks || [];
      document.getElementById('learning-tasks').innerHTML = tasks.length
        ? tasks.map(function (t) {
          const st = { pending: ['排队中', ''], running: ['执行中', 'tag-blue'], done: ['已完成', 'tag-green'], failed: ['失败', 'tag-red'] }[t.status] || [t.status, ''];
          return '<div class="kv-row"><span class="k">' + esc(t.chat_name || '—') + ' · ' + A.fmtSmart(t.ts) + '</span>' +
            '<span class="v"><span class="tag ' + st[1] + '">' + st[0] + '</span>' +
            (t.result ? ' <span class="small muted">' + esc(t.result) + '</span>' : '') + '</span></div>';
        }).join('')
        : A.empty('最近没有学习任务');
      document.getElementById('learning-note').textContent =
        '生成时会读取该会话最近 ' + (d.read_limit || 60) + ' 条聊天记录；勾选「启用」后，该联系人的回复改用风格档案，不再使用人设文件。';
    },
    init() {
      const self = this;
      document.getElementById('learning-tbody').addEventListener('click', async function (e) {
        const sw = e.target.closest('[data-toggle]');
        if (sw) {
          const chat = sw.dataset.toggle;
          const on = !sw.classList.contains('on');
          try {
            await A.api('/assistant/api/learning/toggle', { method: 'POST', body: { chat_name: chat, enabled: on } });
            A.toast(on ? '已启用，重启机器人生效' : '已停用');
            await self.load();
          } catch (err) { A.toast(err.message, true); }
          return;
        }
        const btn = e.target.closest('[data-act]');
        if (!btn) return;
        const chat = btn.dataset.chat;
        if (btn.dataset.act === 'regen') { await self.start(chat); return; }
        try {
          const d = await A.api('/assistant/api/learning/profile?chat=' + encodeURIComponent(chat));
          A.modal({
            title: chat + ' · 风格档案', wide: true,
            body: '<div class="pre-text">' + esc(d.content) + '</div>',
            buttons: [{ text: '关闭', onClick: A.closeModal }]
          });
        } catch (err) { A.toast(err.message, true); }
      });
      document.getElementById('learning-start').addEventListener('click', async function () {
        try {
          const d = await A.api('/assistant/api/contacts');
          const opts = (d.contacts || []).map(function (c) {
            return '<option value="' + esc(c.chat_name) + '">' + esc(c.chat_name) + '</option>';
          }).join('');
          if (!opts) { A.toast('还没有会话可选', true); return; }
          A.modal({
            title: '生成风格档案', narrow: true,
            body: '<div class="form-item"><label>选择联系人</label><select class="input" id="ln-chat">' + opts + '</select>' +
              '<div class="tip">机器人会读取该会话的聊天记录，交给模型总结你的说话风格，通常需要十几秒。</div></div>',
            buttons: [
              { text: '取消', onClick: A.closeModal },
              {
                text: '开始生成', cls: 'btn-primary', onClick: function () {
                  const chat = document.getElementById('ln-chat').value;
                  A.closeModal();
                  self.start(chat);
                }
              }
            ]
          });
        } catch (err) { A.toast(err.message, true); }
      });
    },
    async start(chat) {
      try {
        await A.api('/assistant/api/learning/start', { method: 'POST', body: { chat_name: chat } });
        A.toast('已加入队列，机器人空闲时执行');
        setTimeout(function () { A.pages.learning.load().catch(function () {}); }, 4000);
      } catch (err) { A.toast(err.message, true); }
    }
  };

  /* ---------------- 回复记录 ---------------- */
  A.pages.replies = {
    source: '', rows: [],
    async load() {
      const q = this.source ? '?source=' + this.source : '';
      const d = await A.api('/assistant/api/replies' + q);
      this.rows = d.replies || [];
      const bd = d.breakdown || {};
      const manual = (bd.confirmed || 0) + (bd.edited || 0) + (bd.manual || 0);
      const cards = [
        { k: '近7天回复', v: A.num(d.week_reply), u: '条', t: '全部来源' },
        { k: '自动回复', v: A.num(bd.auto || 0), u: '条', t: '无需人工确认' },
        { k: '人工确认后回复', v: A.num(manual), u: '条', t: '含手动发送' },
        { k: '平均响应', v: d.avg_latency_ms ? (d.avg_latency_ms / 1000).toFixed(1) : '—', u: '秒', t: '从收到到发出' }
      ];
      document.getElementById('replies-cards').innerHTML = cards.map(function (c) {
        return '<div class="stat-card"><div class="k">' + c.k + '</div><div class="v">' + c.v + '<small>' + c.u + '</small></div><div class="t">' + c.t + '</div></div>';
      }).join('');
      const tb = document.getElementById('replies-tbody');
      if (!this.rows.length) { tb.innerHTML = '<tr><td colspan="6">' + A.empty('还没有回复记录') + '</td></tr>'; return; }
      const label = { auto: ['自动回复', 'tag-green'], confirmed: ['确认后发送', 'tag-blue'], edited: ['改写后发送', 'tag-orange'], manual: ['手动发送', ''] };
      tb.innerHTML = this.rows.map(function (r) {
        const lb = label[r.source] || [r.source || '—', ''];
        return '<tr><td class="nowrap">' + A.fmtSmart(r.ts) + '</td>' +
          '<td class="cell-main">' + esc(r.chat_name) + '</td>' +
          '<td><span class="tag ' + lb[1] + '">' + lb[0] + '</span></td>' +
          '<td><span class="truncate" style="max-width:340px" title="' + esc(r.content) + '">' + esc(r.content) + '</span></td>' +
          '<td class="muted">' + esc(r.model || '—') + '</td>' +
          '<td class="td-num">' + (r.latency_ms ? (r.latency_ms / 1000).toFixed(1) + ' 秒' : '—') + '</td></tr>';
      }).join('');
    },
    init() {
      const self = this;
      document.getElementById('replies-tabs').addEventListener('click', function (e) {
        const tab = e.target.closest('.tab');
        if (!tab) return;
        document.querySelectorAll('#replies-tabs .tab').forEach(function (t) { t.classList.remove('active'); });
        tab.classList.add('active');
        self.source = tab.dataset.source;
        self.load().catch(function (err) { A.toast(err.message, true); });
      });
      document.getElementById('replies-refresh').addEventListener('click', function () {
        self.load().then(function () { A.toast('已刷新'); }).catch(function (err) { A.toast(err.message, true); });
      });
    }
  };

  /* ---------------- 微信账号 ---------------- */
  A.pages.account = {
    async load() {
      const d = await A.api('/assistant/api/account');
      A.state.account = d.account || {};
      A.state.bot = d.bot || {};
      const b = d.bot || {};
      const name = (d.account && d.account.name) || '未命名账号';
      const alive = !!b.alive;
      const kv = [
        ['微信号', (d.account && d.account.wxid) || '未识别'],
        ['微信客户端版本', b.wechat_version || '未检测到'],
        ['机器人进程', b.pid ? 'PID ' + b.pid : '未运行'],
        ['启动时间', b.started_ts ? A.fmtSmart(b.started_ts) : '—'],
        ['最近心跳', b.last_ts ? A.fmtSmart(b.last_ts) : '—'],
        ['主模型', d.model || '—'],
        ['今日在线托管', d.online_today + ' 小时']
      ];
      document.getElementById('account-card').innerHTML =
        '<div style="display:flex;align-items:center;gap:18px">' + A.avatar(name, 'lg') +
        '<div style="flex:1"><div style="font-size:20px;font-weight:700">' + esc(name) + '</div>' +
        '<div style="margin-top:8px;display:flex;align-items:center;gap:8px;font-size:13px;color:' + (alive ? 'var(--green-ink)' : 'var(--ink-3)') + '">' +
        '<span class="dot ' + (alive ? 'dot-green' : 'dot-gray') + '"></span>' + (alive ? '机器人在线 · 托管正常' : '机器人未运行') + '</div></div>' +
        '<button class="btn btn-sm" id="account-rename">修改显示名</button></div>' +
        '<div class="kv" style="margin-top:20px">' + kv.map(function (r) {
          return '<div class="kv-row"><span class="k">' + r[0] + '</span><span class="v">' + esc(r[1]) + '</span></div>';
        }).join('') + '</div>';
      const listen = d.listen || [];
      document.getElementById('account-listen').innerHTML = listen.length
        ? '<div class="chips">' + listen.map(function (n) { return '<span class="tag tag-green">' + esc(n) + '</span>'; }).join('') + '</div>'
        : A.empty('还没有监听对象', '在「人设管理 · 监听列表人设」里添加');
      const items = d.outbox || [];
      document.getElementById('account-outbox').innerHTML = items.length
        ? items.map(function (o) {
          const st = { pending: ['排队中', ''], running: ['执行中', 'tag-blue'], done: ['完成', 'tag-green'], failed: ['失败', 'tag-red'] }[o.status] || [o.status, ''];
          const title = esc(o.kind) + (o.chat_name ? ' · ' + esc(o.chat_name) : '');
          return '<div class="oq-row"><div class="oq-head"><span class="oq-kind" title="' + title + '">' + title + '</span>' +
            '<span class="tag ' + st[1] + '">' + st[0] + '</span></div>' +
            (o.result ? '<div class="oq-res">' + esc(o.result) + '</div>' : '') + '</div>';
        }).join('')
        : A.empty('队列空闲');
    },
    init() {
      const self = this;
      async function act(action, label) {
        try {
          await A.api('/assistant/api/bot/' + action, { method: 'POST' });
          A.toast(label + '成功');
          setTimeout(function () { self.load().catch(function () {}); A.refreshOverview(); }, 1200);
        } catch (err) { A.toast(err.message, true); }
      }
      document.getElementById('bot-start').addEventListener('click', function () { act('start', '启动'); });
      document.getElementById('bot-stop').addEventListener('click', function () {
        A.confirm('停止机器人', '停止后机器人不再自动回复，直到你重新启动。', '停止', function () { act('stop', '停止'); });
      });
      document.getElementById('account-card').addEventListener('click', function (e) {
        if (e.target.id !== 'account-rename') return;
        A.modal({
          title: '修改显示名', narrow: true,
          body: '<div class="form-item"><label>显示名</label><input class="input" id="an-name" value="' +
            esc(A.state.account.name || '') + '"><div class="tip">留空则使用机器人自动识别到的微信昵称。</div></div>',
          buttons: [
            { text: '取消', onClick: A.closeModal },
            {
              text: '保存', cls: 'btn-primary', onClick: async function () {
                try {
                  await A.api('/assistant/api/account/name', { method: 'POST', body: { name: document.getElementById('an-name').value.trim() } });
                  A.closeModal();
                  A.toast('已保存');
                  await self.load();
                  A.refreshOverview();
                } catch (err) { A.toast(err.message, true); }
              }
            }
          ]
        });
      });
    }
  };

  /* ---------------- 自动授权 ---------------- */
  A.pages.auth = {
    data: null, keyword: '',
    async load() {
      const d = await A.api('/assistant/api/auth');
      this.data = d;
      const s = d.settings || {};
      const modes = [
        ['off', '直接发送', '所有回复立即发出'],
        ['risk', '敏感词需确认', '命中敏感词才进待办'],
        ['all', '全部需确认', '每条回复都进待办']
      ];
      document.getElementById('auth-settings').innerHTML =
        '<div class="card-head"><div class="card-title">全局规则</div></div>' +
        '<div class="setting-row"><div class="info"><div class="nm">自动回复总开关</div><div class="ds">关闭后机器人只记录消息，不生成也不发送任何回复</div></div>' +
        '<div class="switch' + (s.auto_reply_master ? ' on' : '') + '" id="a-master"></div></div>' +
        '<div class="setting-row"><div class="info"><div class="nm">确认模式</div><div class="ds">决定哪些回复需要你先确认</div></div>' +
        '<div class="chips" id="a-modes">' + modes.map(function (m) {
          return '<span class="chip' + (s.confirm_mode === m[0] ? ' on' : '') + '" data-mode="' + m[0] + '" title="' + m[2] + '">' + m[1] + '</span>';
        }).join('') + '</div></div>' +
        '<div class="setting-row"><div class="info"><div class="nm">敏感词</div><div class="ds">「敏感词需确认」模式下，消息或回复里出现这些词就进待办</div></div>' +
        '<input class="input" id="a-kws" style="max-width:420px" value="' + esc((s.risk_keywords || []).join('，')) + '"></div>' +
        '<div class="setting-row"><div class="info"><div class="nm">免打扰时段挂起</div><div class="ds">开启后，免打扰时段内的回复全部进待办，顺延到之后处理</div></div>' +
        '<div style="display:flex;align-items:center;gap:10px">' +
        '<input class="input" id="a-qs" style="width:96px" value="' + esc(s.quiet_start || '22:00') + '">' +
        '<span class="muted">至</span>' +
        '<input class="input" id="a-qe" style="width:96px" value="' + esc(s.quiet_end || '08:00') + '">' +
        '<div class="switch' + (s.quiet_hold ? ' on' : '') + '" id="a-quiet"></div></div></div>' +
        '<div class="setting-row"><div class="info"><div class="nm">每分钟回复上限</div><div class="ds">超过上限的回复进待办，0 表示不限制</div></div>' +
        '<input class="input" id="a-rate" type="number" min="0" style="width:120px" value="' + Number(s.max_per_minute || 0) + '"></div>' +
        '<div class="setting-row"><div class="info"><div class="nm">回复时启用知识库</div><div class="ds">命中知识库关键词时，把参考资料注入系统提示词</div></div>' +
        '<div class="switch' + (s.knowledge_enabled ? ' on' : '') + '" id="a-know"></div></div>';
      this.renderRules();
      this.renderContacts();
    },
    renderRules() {
      const tb = document.getElementById('rules-tbody');
      const rules = (this.data && this.data.rules) || [];
      if (!rules.length) { tb.innerHTML = '<tr><td colspan="4">' + A.empty('还没有关键词规则') + '</td></tr>'; return; }
      tb.innerHTML = rules.map(function (r) {
        return '<tr><td class="cell-main">' + esc(r.keyword) + '</td><td>' + esc(r.action) + '</td>' +
          '<td><div class="switch' + (r.enabled ? ' on' : '') + '" data-rule="' + r.id + '"></div></td>' +
          '<td><div class="ops"><button data-act="rule-del" data-id="' + r.id + '">删除</button></div></td></tr>';
      }).join('');
    },
    renderContacts() {
      const tb = document.getElementById('auth-tbody');
      const kw = this.keyword.toLowerCase();
      const rows = ((this.data && this.data.contacts) || []).filter(function (c) {
        return !kw || String(c.chat_name).toLowerCase().includes(kw) || String(c.remark || '').toLowerCase().includes(kw);
      });
      if (!rows.length) { tb.innerHTML = '<tr><td colspan="4">' + A.empty('没有联系人') + '</td></tr>'; return; }
      tb.innerHTML = rows.map(function (c) {
        const lv = Number(c.auto_reply == null ? 1 : c.auto_reply);
        return '<tr><td><div style="display:flex;align-items:center;gap:10px">' + A.avatar(c.chat_name, 'sm') +
          '<div><div class="cell-main">' + esc(c.chat_name) + '</div>' +
          (c.remark ? '<div class="cell-sub">备注：' + esc(c.remark) + '</div>' : '') + '</div></div></td>' +
          '<td><span class="tag ' + (c.chat_type === 'group' ? '' : 'tag-green') + '">' + (c.chat_type === 'group' ? '群聊' : '私聊') + '</span></td>' +
          '<td><select class="mini-select" data-auth="' + esc(c.chat_name) + '">' +
          '<option value="1"' + (lv === 1 ? ' selected' : '') + '>自动回复</option>' +
          '<option value="2"' + (lv === 2 ? ' selected' : '') + '>每条都需确认</option>' +
          '<option value="0"' + (lv === 0 ? ' selected' : '') + '>不自动回复</option></select></td>' +
          '<td>' + A.fmtSmart(c.last_ts) + '</td></tr>';
      }).join('');
    },
    async save() {
      const body = {
        auto_reply_master: document.getElementById('a-master').classList.contains('on'),
        quiet_hold: document.getElementById('a-quiet').classList.contains('on'),
        knowledge_enabled: document.getElementById('a-know').classList.contains('on'),
        confirm_mode: (document.querySelector('#a-modes .chip.on') || {}).dataset.mode || 'risk',
        risk_keywords: document.getElementById('a-kws').value,
        quiet_start: document.getElementById('a-qs').value.trim(),
        quiet_end: document.getElementById('a-qe').value.trim(),
        max_per_minute: Number(document.getElementById('a-rate').value || 0)
      };
      await A.api('/assistant/api/auth/settings', { method: 'POST', body: body });
      A.toast('授权设置已保存');
      await this.load();
    },
    init() {
      const self = this;
      document.getElementById('auth-settings').addEventListener('click', function (e) {
        const sw = e.target.closest('.switch');
        if (sw) { sw.classList.toggle('on'); return; }
        const chip = e.target.closest('.chip');
        if (chip) {
          document.querySelectorAll('#a-modes .chip').forEach(function (c) { c.classList.remove('on'); });
          chip.classList.add('on');
        }
      });
      document.getElementById('auth-save').addEventListener('click', function () {
        self.save().catch(function (err) { A.toast(err.message, true); });
      });
      document.getElementById('auth-search').addEventListener('input', function (e) {
        self.keyword = e.target.value.trim();
        self.renderContacts();
      });
      document.getElementById('auth-tbody').addEventListener('change', async function (e) {
        const sel = e.target.closest('[data-auth]');
        if (!sel) return;
        try {
          const r = await A.api('/assistant/api/auth/contact', {
            method: 'POST', body: { chat_name: sel.dataset.auth, auto_reply: Number(sel.value) }
          });
          A.toast('已更新' + (window.A.listened ? A.listened(r) : ''));
        } catch (err) { A.toast(err.message, true); await self.load(); }
      });
      document.getElementById('rules-tbody').addEventListener('click', async function (e) {
        const sw = e.target.closest('[data-rule]');
        if (sw) {
          const id = Number(sw.dataset.rule);
          const rule = (self.data.rules || []).find(function (r) { return Number(r.id) === id; });
          const on = !sw.classList.contains('on');
          try {
            await A.api('/assistant/api/auth/rules', {
              method: 'POST', body: { id: id, keyword: rule.keyword, action: rule.action, enabled: on }
            });
            A.toast(on ? '规则已启用' : '规则已停用');
            await self.load();
          } catch (err) { A.toast(err.message, true); }
          return;
        }
        const btn = e.target.closest('[data-act="rule-del"]');
        if (!btn) return;
        const rule = (self.data.rules || []).find(function (r) { return Number(r.id) === Number(btn.dataset.id); });
        A.confirm('删除规则', '确定删除关键词「' + A.esc((rule && rule.keyword) || '') + '」的规则吗？', '删除', async function () {
          try {
            await A.api('/assistant/api/auth/rules/delete', { method: 'POST', body: { id: Number(btn.dataset.id) } });
            A.toast('已删除');
            await self.load();
          } catch (err) { A.toast(err.message, true); }
        });
      });
      document.getElementById('rule-new').addEventListener('click', function () {
        A.modal({
          title: '新增关键词规则', narrow: true,
          body: '<div class="form-item"><label>关键词<span class="req">*</span></label><input class="input" id="r-kw" placeholder="例如：合同"></div>' +
            '<div class="form-item" style="margin-top:14px"><label>动作<span class="req">*</span></label>' +
            '<select class="input" id="r-act"><option value="需要确认">需要确认（进待办）</option><option value="直接发送">直接发送</option></select>' +
            '<div class="tip">「需要确认」会让命中该词的回复进入待办。</div></div>',
          buttons: [
            { text: '取消', onClick: A.closeModal },
            {
              text: '保存', cls: 'btn-primary', onClick: async function () {
                const kw = document.getElementById('r-kw').value.trim();
                if (!kw) { A.toast('请填写关键词', true); return; }
                try {
                  await A.api('/assistant/api/auth/rules', {
                    method: 'POST', body: { keyword: kw, action: document.getElementById('r-act').value, enabled: true }
                  });
                  A.closeModal();
                  A.toast('已添加');
                  await self.load();
                } catch (err) { A.toast(err.message, true); }
              }
            }
          ]
        });
      });
    }
  };

  /* ---------------- 运行记录 ---------------- */
  A.pages.logs = {
    file: '', level: '', keyword: '', limit: 300, data: null,
    async load() {
      const q = new URLSearchParams({ limit: this.limit });
      if (this.file) q.set('file', this.file);
      if (this.level) q.set('level', this.level);
      if (this.keyword) q.set('keyword', this.keyword);
      const d = await A.api('/assistant/api/logs?' + q.toString());
      this.data = d;
      this.file = d.file;
      const sel = document.getElementById('logs-file');
      sel.innerHTML = (d.files || []).map(function (f) {
        return '<option value="' + esc(f) + '"' + (f === d.file ? ' selected' : '') + '>' + esc(f) + '</option>';
      }).join('');
      document.getElementById('logs-sub').textContent =
        d.file + ' · ' + (d.size / 1024).toFixed(0) + ' KB · 更新于 ' + A.fmtSmart(d.mtime);
      const box = document.getElementById('log-box');
      const lines = d.lines || [];
      if (!lines.length) { box.innerHTML = A.empty('没有匹配的日志'); document.getElementById('logs-pager').innerHTML = ''; return; }
      box.innerHTML = lines.map(function (l) {
        return '<div class="log-line"><span class="ts">' + esc(l.ts) + '</span>' +
          '<span class="lv ' + esc(l.level) + '">' + esc(l.level) + '</span>' +
          '<span class="tx">' + esc(l.text) + '</span></div>';
      }).join('');
      document.getElementById('logs-pager').innerHTML =
        '<span>显示最近 ' + lines.length + ' 条</span>' +
        '<button id="logs-more"' + (lines.length < this.limit ? ' disabled' : '') + '>加载更多</button>';
      document.getElementById('logs-more').onclick = () => {
        this.limit += 300;
        this.load().catch(function (err) { A.toast(err.message, true); });
      };
    },
    init() {
      const self = this;
      document.getElementById('logs-file').addEventListener('change', function (e) {
        self.file = e.target.value;
        self.limit = 300;
        self.load().catch(function (err) { A.toast(err.message, true); });
      });
      document.getElementById('logs-level').addEventListener('change', function (e) {
        self.level = e.target.value;
        self.load().catch(function (err) { A.toast(err.message, true); });
      });
      let timer = null;
      document.getElementById('logs-search').addEventListener('input', function (e) {
        clearTimeout(timer);
        timer = setTimeout(function () {
          self.keyword = e.target.value.trim();
          self.load().catch(function (err) { A.toast(err.message, true); });
        }, 320);
      });
      document.getElementById('logs-refresh').addEventListener('click', function () {
        self.load().then(function () { A.toast('日志已刷新'); }).catch(function (err) { A.toast(err.message, true); });
      });
    }
  };

  /* ---------------- 记忆页数据面板（临时上下文 + 长期记忆） ---------------- */
  const memPanel = {
    users: [], files: [], stamp: '', fileName: '',
    async load() {
      const r = await Promise.all([
        A.api('/assistant/api/memory/contexts'),
        A.api('/assistant/api/memory/core'),
      ]);
      this.users = r[0].users || [];
      this.files = r[1].files || [];
      this.stamp = r[1].stamp || '';
      this.render();
    },
    render() {
      const box = document.getElementById('memory-data');
      if (!box) return;
      const ctx = this.users.length
        ? this.users.map(function (u) {
          return '<div class="mem-row"><div class="info"><div class="nm">' + esc(u.name) + '</div>' +
            '<div class="ds">' + u.count + ' 条 · 文件更新于 ' + A.fmtTime(u.updated) + '</div></div>' +
            '<button class="btn btn-sm" data-ctx="' + esc(u.name) + '">编辑</button>' +
            '<button class="btn btn-sm btn-danger" data-ctxclr="' + esc(u.name) + '">清空</button></div>';
        }).join('')
        : A.empty('还没有临时上下文', '机器人开始对话后会自动写入');
      const core = this.files.length
        ? this.files.map(function (f) {
          return '<div class="mem-row"><div class="info"><div class="nm">' + esc(f.user) +
            (f.persona ? ' <span class="tag">' + esc(f.persona) + '</span>' : '') + '</div>' +
            '<div class="ds">' + f.count + ' 条记忆 · 更新于 ' + A.fmtTime(f.updated) + '</div></div>' +
            '<button class="btn btn-sm" data-core="' + esc(f.filename) + '">编辑</button>' +
            '<button class="btn btn-sm btn-danger" data-coreclr="' + esc(f.filename) + '">删除</button></div>';
        }).join('')
        : A.empty('还没有长期记忆', '聊到重要内容时机器人会自动沉淀');
      box.innerHTML =
        '<div class="card"><div class="card-head"><div class="card-title">临时上下文</div>' +
        '<div class="card-sub">chat_contexts.json · 机器人每条消息前重读，改完下一条就生效</div>' +
        '<button class="btn btn-sm" data-ctxnew>新建</button></div>' + ctx + '</div>' +
        '<div class="card mt-18"><div class="card-head"><div class="card-title">长期记忆</div>' +
        '<div class="card-sub">CoreMemory/*.json · 每人设一份，重要度 1-10</div>' +
        '<button class="btn btn-sm" data-corenew>新建</button></div>' + core + '</div>';
    },
    rows(items, kind) {
      return items.map(function (m) {
        if (kind === 'ctx') {
          return '<div class="mem-edit"><select class="input" data-role>' +
            ['user', 'assistant', 'system'].map(function (r) {
              return '<option' + (m.role === r ? ' selected' : '') + '>' + r + '</option>';
            }).join('') + '</select>' +
            '<textarea class="input" rows="2" data-content>' + esc(m.content || '') + '</textarea>' +
            '<button class="btn btn-sm" data-del>删</button></div>';
        }
        return '<div class="mem-edit three"><input class="input" data-ts value="' + esc(m.timestamp || '') + '">' +
          '<input class="input cfg-num" data-imp type="number" min="1" max="10" value="' +
          esc(m.importance == null ? 5 : m.importance) + '">' +
          '<textarea class="input" rows="2" data-summary>' + esc(m.summary || '') + '</textarea>' +
          '<button class="btn btn-sm" data-del>删</button></div>';
      }).join('');
    },
    collect(kind, root) {
      const out = [];
      root.querySelectorAll('.mem-edit').forEach(function (row) {
        if (kind === 'ctx') {
          const content = row.querySelector('[data-content]').value.trim();
          if (!content) return;
          out.push({ role: row.querySelector('[data-role]').value, content: content });
        } else {
          const summary = row.querySelector('[data-summary]').value.trim();
          const ts = row.querySelector('[data-ts]').value.trim();
          if (!summary || !ts) return;
          out.push({ timestamp: ts, summary: summary, importance: Number(row.querySelector('[data-imp]').value) || 5 });
        }
      });
      return out;
    },
    bindDel() {
      document.getElementById('modal-body').addEventListener('click', function (e) {
        const del = e.target.closest('[data-del]');
        if (del) del.closest('.mem-edit').remove();
      });
    },
    openCtx(name) {
      const self = this;
      function start(messages) {
        A.modal({
          title: '临时上下文 · ' + name, wide: true,
          body: '<div class="mem-list">' + (messages.length ? self.rows(messages, 'ctx')
            : '<div class="small muted">还没有内容，点下面的「加一条」。</div>') + '</div>',
          buttons: [
            { text: '加一条', onClick: function () {
                messages.push({ role: messages.length % 2 ? 'assistant' : 'user', content: '' });
                start(messages);
              } },
            { text: '取消', onClick: A.closeModal },
            { text: '保存', cls: 'btn-primary', onClick: async function () {
                try {
                  const rows = self.collect('ctx', document.getElementById('modal-body'));
                  const d = await A.api('/assistant/api/memory/contexts/' + encodeURIComponent(name),
                    { method: 'POST', body: { messages: rows } });
                  A.toast('已写入 ' + d.count + ' 条上下文');
                  A.closeModal();
                  await self.load();
                } catch (err) { A.toast(err.message, true); }
              } },
          ],
        });
        self.bindDel();
      }
      if (name) {
        A.api('/assistant/api/memory/contexts/' + encodeURIComponent(name))
          .then(function (d) { start(d.messages || []); })
          .catch(function (err) { A.toast(err.message, true); });
      } else {
        A.api('/assistant/api/personas').then(function (d) {
          self.pickOne('新建临时上下文', '选一个监听对象',
            (d.listen || []).map(function (x) { return x.chat_name; }), function (n) {
              name = n;
              start([]);
            });
        }).catch(function (err) { A.toast(err.message, true); });
      }
    },
    openCore(filename) {
      const self = this;
      function start(rows, label) {
        A.modal({
          title: '长期记忆 · ' + label, wide: true,
          body: '<div class="mem-list">' + (rows.length ? self.rows(rows, 'core')
            : '<div class="small muted">还没有记忆，点下面的「加一条」。</div>') + '</div>',
          buttons: [
            { text: '加一条', onClick: function () {
                rows.push({ timestamp: self.stamp, summary: '', importance: 5 });
                start(rows, label);
              } },
            { text: '取消', onClick: A.closeModal },
            { text: '保存', cls: 'btn-primary', onClick: async function () {
                try {
                  const kept = self.collect('core', document.getElementById('modal-body'));
                  const d = await A.api('/assistant/api/memory/core/' + encodeURIComponent(self.fileName),
                    { method: 'POST', body: { memories: kept } });
                  A.toast('已写入 ' + d.count + ' 条记忆');
                  A.closeModal();
                  await self.load();
                } catch (err) { A.toast(err.message, true); }
              } },
          ],
        });
        self.bindDel();
      }
      if (filename) {
        this.fileName = filename;
        const f = this.files.find(function (x) { return x.filename === filename; });
        A.api('/assistant/api/memory/core/' + encodeURIComponent(filename))
          .then(function (d) { start(d.memories || [], f ? f.user + ' · ' + f.persona : filename); })
          .catch(function (err) { A.toast(err.message, true); });
      } else {
        A.api('/assistant/api/personas').then((d) => {
          this.pickOne('新建长期记忆', '选一个监听对象',
            (d.listen || []).map(function (x) { return x.chat_name; }), (user) => {
              this.pickOne('新建长期记忆', '这份记忆属于哪个人设',
                (d.files || []).map(function (x) { return x.name; }), (persona) => {
                  this.fileName = user + '_' + persona + '_core_memory.json';
                  start([], user + ' · ' + persona);
                });
            });
        }).catch(function (err) { A.toast(err.message, true); });
      }
    },
    pickOne(title, label, options, cb) {
      A.modal({
        title: title, narrow: true,
        body: '<div class="form-item"><label>' + esc(label) + '</label>' +
          (options.length ? '<div class="chips">' + options.map(function (n, i) {
            return '<span class="chip" data-pick="' + i + '">' + esc(n) + '</span>';
          }).join('') + '</div>' : '') +
          '<input class="input" id="pick-input" placeholder="也可以直接手填" style="margin-top:10px"></div>',
        buttons: [
          { text: '取消', onClick: A.closeModal },
          { text: '确定', cls: 'btn-primary', onClick: function () {
              const picked = window.__pickedVal || document.getElementById('pick-input').value.trim();
              if (!picked) { A.toast('先填一个名字', true); return; }
              window.__pickedVal = '';
              A.closeModal();
              cb(picked);
            } },
        ],
      });
      document.getElementById('modal-body').addEventListener('click', function (e) {
        const chip = e.target.closest('[data-pick]');
        if (!chip) return;
        window.__pickedVal = options[Number(chip.dataset.pick)];
        document.querySelectorAll('#modal-body .chip').forEach(function (c) { c.classList.remove('on'); });
        chip.classList.add('on');
      });
    },
    init(page) {
      const self = this;
      document.getElementById('memory-data').addEventListener('click', async function (e) {
        try {
          if (e.target.closest('[data-ctxnew]')) { self.openCtx(''); return; }
          if (e.target.closest('[data-corenew]')) { self.openCore(''); return; }
          const ctx = e.target.closest('[data-ctx]');
          if (ctx) { self.openCtx(ctx.dataset.ctx); return; }
          const clr = e.target.closest('[data-ctxclr]');
          if (clr) {
            const who = clr.dataset.ctxclr;
            A.confirm('清空上下文', '删除「' + esc(who) + '」的全部临时上下文？机器人会重新开始记。', '清空', async function () {
              try {
                await A.api('/assistant/api/memory/contexts/' + encodeURIComponent(who) + '/clear', { method: 'POST' });
                A.toast('已清空');
                await self.load();
              } catch (err) { A.toast(err.message, true); }
            });
            return;
          }
          const core = e.target.closest('[data-core]');
          if (core) { self.openCore(core.dataset.core); return; }
          const cd = e.target.closest('[data-coreclr]');
          if (cd) {
            const fn = cd.dataset.coreclr;
            A.confirm('删除记忆文件', '整个文件会被删掉，之后机器人重新沉淀，无法恢复。', '删除', async function () {
              try {
                await A.api('/assistant/api/memory/core/' + encodeURIComponent(fn) + '/delete', { method: 'POST' });
                A.toast('已删除');
                await self.load();
              } catch (err) { A.toast(err.message, true); }
            });
          }
        } catch (err) { A.toast(err.message, true); }
      });
    },
  };

  /* ---------------- 撤回记录（只读镜像库） ---------------- */
  const recallPanel = {
    stamp(ts) {
      if (!ts) return '—';
      const d = new Date(ts * 1000);
      const p = function (n) { return (n < 10 ? '0' : '') + n; };
      return p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
    },
    async load() {
      const box = document.getElementById('recall-box');
      if (!box) return;
      let d;
      try {
        d = await A.api('/assistant/api/recall?limit=50');
      } catch (e) {
        box.innerHTML = '';
        return;
      }
      const rows = d.events || [];
      box.innerHTML = '<div class="card mt-18">' +
        '<div class="card-head"><div class="card-title">撤回记录</div>' +
        '<span class="card-sub">直接读防撤回镜像，机器人拦下来的原文；不在这里改配置</span>' +
        '<span class="tag ' + (d.enabled ? 'tag-green' : 'tag-orange') + '">' +
        (d.enabled ? '防撤回已开启' : '防撤回未开启') + '</span>' +
        '<button class="btn btn-sm" data-rcrefresh>刷新</button></div>' +
        (rows.length
          ? '<div class="rc-list">' + rows.map(function (r) {
            return '<div class="rc-row"><span class="rc-time">' + recallPanel.stamp(r.time) + '</span>' +
              '<span class="rc-who">' + esc(r.chat) + '</span>' +
              '<span class="rc-text">' + esc((r.revoker ? r.revoker + ' 撤回了：' : '有人撤回了：') +
                (r.content || '（原文没救回来）')) + '</span></div>';
          }).join('') + '</div>'
          : '<div class="small muted" style="padding:4px 0">' +
          (d.enabled ? '这段时间没有人撤回消息。' : '开启防撤回并重启机器人后，这里才会出现记录。') +
          '</div>') +
        '</div>';
    },
    init() {
      const box = document.getElementById('recall-box');
      box.addEventListener('click', function (e) {
        if (e.target.closest('[data-rcrefresh]')) recallPanel.load();
      });
    },
  };

  /* ---------------- 配置页（写入 config.py） ---------------- */
  A.pages.reply = A.configPage('reply', 'reply');

  A.pages.memory = A.configPage('memory', 'memory', {
    init(page) { memPanel.init(page); },
    afterLoad() { memPanel.load(); },
  });

  A.pages.settings = A.configPage('system', 'settings', {
    init(page) {
      recallPanel.init();
      const fileEl = document.getElementById('cfg-import-file');
      const importBtn = document.getElementById('cfg-import-btn');
      let picked = null;
      function resetPick() {
        picked = null;
        fileEl.value = '';
        importBtn.disabled = true;
        importBtn.textContent = '导入所选文件';
      }
      fileEl.addEventListener('change', function () {
        picked = (fileEl.files && fileEl.files[0]) || null;
        importBtn.disabled = !picked;
        importBtn.textContent = picked ? '导入 ' + picked.name : '导入所选文件';
      });
      importBtn.addEventListener('click', async function () {
        if (!picked) return;
        let text;
        try {
          text = await picked.text();
        } catch (err) {
          return A.toast('读不到这个文件', true);
        }
        A.confirm('导入配置',
          '会用「' + esc(picked.name) + '」里当前程序认识的参数覆盖 config.py，改动的内容自动备份到「数据备份」目录。' +
          '<br><br>导入后必须重启机器人才生效。', '导入', async function () {
            importBtn.disabled = true;
            try {
              const d = await A.api('/assistant/api/config/import', { method: 'POST', body: { text: text } });
              A.toast('已导入 ' + d.applied + ' 项，重启机器人生效');
              resetPick();
              await page.load();
            } catch (err) {
              A.toast(err.message, true);
              importBtn.disabled = false;
            }
          });
      });
      document.getElementById('clear-btn').addEventListener('click', async function () {
        const val = document.getElementById('clear-confirm').value.trim();
        if (val !== '清空') { A.toast('请先输入「清空」确认', true); return; }
        A.confirm('确认清空', '将删除全部消息、回复、待办与在线时长记录，且无法恢复。', '确认清空', async function () {
          try {
            await A.api('/assistant/api/settings/clear', { method: 'POST', body: { confirm: '清空' } });
            document.getElementById('clear-confirm').value = '';
            A.toast('已清空');
            A.refreshOverview();
          } catch (err) { A.toast(err.message, true); }
        });
      });
    },
    afterLoad() { recallPanel.load(); },
  });

})();
