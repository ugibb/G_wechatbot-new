/* 微信助手 · 核心与前 6 个页面（统计 / 消息 / 待办 / 通讯 / 档案 / 通话） */
(function () {
  'use strict';

  const A = (window.A = { pages: {}, state: { page: 'stats', account: {}, bot: {} } });

  /* ---------------- 基础工具 ---------------- */
  A.esc = function (s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  };
  A.num = function (n) {
    const v = Number(n || 0);
    return v.toLocaleString('zh-CN');
  };
  A.pad = function (n) { return n < 10 ? '0' + n : '' + n; };
  A.fmtTime = function (ts) {
    if (!ts) return '—';
    const d = new Date(ts * 1000);
    return A.pad(d.getMonth() + 1) + '-' + A.pad(d.getDate()) + ' ' + A.pad(d.getHours()) + ':' + A.pad(d.getMinutes());
  };
  A.fmtClock = function (ts) {
    if (!ts) return '';
    const d = new Date(ts * 1000);
    return A.pad(d.getHours()) + ':' + A.pad(d.getMinutes());
  };
  A.fmtDay = function (ts) {
    const d = new Date(ts * 1000);
    return d.getFullYear() + '-' + A.pad(d.getMonth() + 1) + '-' + A.pad(d.getDate());
  };
  A.isToday = function (ts) {
    const d = new Date(ts * 1000), n = new Date();
    return d.getFullYear() === n.getFullYear() && d.getMonth() === n.getMonth() && d.getDate() === n.getDate();
  };
  A.fmtSmart = function (ts) {
    if (!ts) return '—';
    if (A.isToday(ts)) return '今天 ' + A.fmtClock(ts);
    const d = new Date(ts * 1000), n = new Date();
    if (n - d < 172800000) return '昨天 ' + A.fmtClock(ts);
    return A.fmtTime(ts);
  };
  A.wait = function (sec) {
    if (!sec || sec < 60) return Math.max(0, Math.round(sec || 0)) + ' 秒';
    if (sec < 3600) return Math.round(sec / 60) + ' 分钟';
    return (sec / 3600).toFixed(1) + ' 小时';
  };
  A.initial = function (name) {
    const s = String(name || '').trim();
    return s ? s.slice(0, 1) : '微';
  };
  const COLORS = ['a-green', 'a-blue', 'a-orange', 'a-purple', 'a-pink', 'a-gray'];
  A.color = function (name) {
    let h = 0;
    const s = String(name || '');
    for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
    return COLORS[h % COLORS.length];
  };
  A.avatar = function (name, cls) {
    return '<div class="avatar ' + (cls || '') + ' ' + A.color(name) + '">' + A.esc(A.initial(name)) + '</div>';
  };
  /* ---------------- 富媒体气泡 ---------------- */
  const TYPE_LABEL = {
    text: '文字', image: '图片', voice: '语音', video: '视频', emoji: '动画表情',
    location: '位置', file: '文件', link: '链接', card: '卡片', mparticle: '公众号',
    miniprogram: '小程序', quote: '引用', merge: '聊天记录', call: '通话',
    contact: '名片', system: '系统', recall: '撤回'
  };
  A.typeLabel = function (t) { return TYPE_LABEL[t] || String(t || '消息'); };
  A.mediaUrl = function (p) {
    return p ? '/assistant/media/' + String(p).split('/').map(encodeURIComponent).join('/') : '';
  };
  // 只认 http(s)：微信卡片里的 url 字段来自对方消息，不能让它拼出 javascript:
  A.safeUrl = function (u) {
    const s = String(u || '').trim();
    return /^https?:\/\//i.test(s) ? s : '';
  };
  A.fmtBytes = function (n) {
    const v = Number(n || 0);
    if (!v) return '';
    if (v < 1024) return v + ' B';
    if (v < 1048576) return (v / 1024).toFixed(0) + ' KB';
    if (v < 1073741824) return (v / 1048576).toFixed(1) + ' MB';
    return (v / 1073741824).toFixed(2) + ' GB';
  };
  A.fmtDur = function (sec) {
    let v = Number(sec || 0);
    if (v > 1000) v = Math.round(v / 1000);   // 微信这里给的是毫秒
    if (!v) return '';
    return v < 60 ? v + '″' : Math.floor(v / 60) + "'" + A.pad(v % 60) + '"';
  };
  A.linkOut = function (url, inner, cls) {
    const u = A.safeUrl(url);
    if (!u) return '<div class="' + (cls || 'rcard') + '">' + inner + '</div>';
    return '<a class="' + (cls || 'rcard') + '" href="' + A.esc(u) + '" target="_blank" rel="noopener noreferrer">' + inner + '</a>';
  };
  // 本体缺失时的重试入口：机器人收到「重试下载」后会再排一次媒体任务
  A.retryBtn = function (m) {
    return '<button class="ph-retry" data-retry="' + A.esc(m.id) + '">重试下载</button>';
  };
  // 机器人还在自动重试时不显示按钮，失败落库（media_error）后才给人工入口
  A.retryBtnIf = function (m, meta) {
    return meta.media_status === 'retrying' ? '' : A.retryBtn(m);
  };
  A.mediaPh = function (m, meta) {
    if (meta.media_status === 'retrying') {
      return '<div class="ph-tip">本体自动下载中，到位后会自动显示…</div>';
    }
    const tip = meta.media_error || '本体未下载（微信里打开过后可点重试）';
    return '<div class="ph-tip">' + A.esc(tip) + '</div>' + A.retryBtn(m);
  };
  // 微信卡片里的外链图片经常失效，拿不到就整块藏掉，别留个空框
  const IMG_FAIL = 'onerror="this.style.display=\'none\'"';
  A.bubble = function (m) {
    const t = m.msg_type || 'text';
    const meta = m.media_meta || {};
    const src = A.mediaUrl(m.media_path);
    const text = A.esc(m.content || '');
    if (t === 'image' || t === 'emoji') {
      // 本体没下下来时退回 CDN 缩略图（表情包常常本地没有）
      const shown = src || A.safeUrl(meta.pic);
      if (shown) {
        return '<img class="msg-media" src="' + A.esc(shown) + '" loading="lazy" data-full="' + A.esc(shown) + '" ' + IMG_FAIL + ' alt="图片">';
      }
      return '<div class="media-ph"><span class="ic">' + (t === 'emoji' ? '😀' : '🖼') + '</span>' +
        '<div class="ph-tx">' + A.esc(m.content || A.typeLabel(t)) + '</div>' +
        A.mediaPh(m, meta) + '</div>';
    }
    if (t === 'video') {
      if (src) {
        return '<video class="msg-media" src="' + A.esc(src) + '" controls preload="metadata"></video>' +
          (meta.duration ? '<div class="media-cap">时长 ' + A.esc(A.fmtDur(meta.duration)) + '</div>' : '');
      }
      const poster = A.mediaUrl(meta.poster_path);
      return '<div class="media-ph">' +
        (poster
          ? '<div class="poster-wrap"><img class="ph-poster" src="' + A.esc(poster) + '" loading="lazy" alt="视频封面">' +
            '<span class="poster-play">▶</span></div>'
          : '<span class="ic">🎬</span>') +
        '<div class="ph-tx">[视频]' +
        (meta.duration ? ' ' + A.esc(A.fmtDur(meta.duration)) : '') + '</div>' +
        A.mediaPh(m, meta) + '</div>';
    }
    if (t === 'voice') {
      const dur = A.fmtDur(meta.duration);
      return src
        ? '<div class="voice-bubble"><audio src="' + A.esc(src) + '" controls preload="none"></audio>' +
          '<span class="voice-dur">' + A.esc(dur) + '</span></div>'
        : '<div class="voice-bubble"><span class="ic">🎙</span><span>' + text + '</span>' +
          '<span class="voice-dur">' + A.esc(dur) + '</span>' + A.retryBtnIf(m, meta) + '</div>';
    }
    if (t === 'file') {
      const nm = m.title || m.content || '未命名文件';
      const inner = '<span class="fic">' +
        A.esc((String(meta.ext || '').slice(0, 4) || 'FILE').toUpperCase()) + '</span>' +
        '<div class="finfo"><div class="fn">' + A.esc(nm) + '</div>' +
        '<div class="fs">' + A.esc([meta.ext, A.fmtBytes(meta.size || meta.bytes)].filter(Boolean).join(' · ') || A.typeLabel(t)) + '</div></div>';
      return src
        ? '<a class="rfile" href="' + A.esc(src) + '" download target="_blank" rel="noopener">' + inner + '</a>'
        : '<div class="rfile dim">' + inner + A.retryBtnIf(m, meta) + '</div>';
    }
    if (t === 'location') {
      return '<div class="loc-card"><div class="loc-name">' + A.esc(m.title || m.content || '位置') + '</div>' +
        (meta.address ? '<div class="loc-addr">' + A.esc(meta.address) + '</div>' : '') +
        '<div class="loc-map">📍</div></div>';
    }
    if (t === 'miniprogram' || t === 'mparticle' || t === 'link' || t === 'card') {
      const tag = t === 'miniprogram' ? '小程序' : (t === 'mparticle' ? '公众号' : '链接');
      const jump = t === 'miniprogram' ? '' : m.url;
      const head = (meta.icon ? '<div class="rl-head"><img class="rl-ic" src="' + A.esc(meta.icon) + '" loading="lazy" ' + IMG_FAIL + ' alt="">' +
        '<span>' + A.esc(meta.appname || m.title || tag) + '</span></div>' : '') +
        '<div class="rl-title">' + A.esc(m.title || m.content || tag) + '</div>';
      const cover = A.safeUrl(meta.pic);
      return A.linkOut(jump, '<div class="rlink">' + head +
        ((meta.digest || cover) ? '<div class="rl-main"><div class="rl-desc">' + A.esc(meta.digest || '') + '</div>' +
          (cover ? '<img class="rl-pic" src="' + A.esc(cover) + '" loading="lazy" ' + IMG_FAIL + ' alt="">' : '') + '</div>' : '') +
        '<div class="rl-foot"><span class="rl-tag">' + tag + '</span>' +
        (m.url ? '<span class="rl-host">' + A.esc((A.safeUrl(m.url) || m.url).replace(/^https?:\/\//, '').split('/')[0]) + '</span>' : '') +
        '</div></div>');
    }
    if (t === 'quote') {
      const old = meta.quote_content && String(meta.quote_content).indexOf('<?xml') < 0
        ? String(meta.quote_content) : '';
      const thumb = A.mediaUrl(meta.quote_thumb);
      const qkind = meta.quote_kind || (meta.quote_content ? 'text' : '');
      let body;
      if (thumb) {
        body = meta.quote_thumb_kind === 'video'
          ? '<video class="q-ref-media" src="' + A.esc(thumb) + '" muted preload="metadata" controls></video>'
          : meta.quote_thumb_kind === 'voice'
            ? '<div class="q-ref-voice"><span class="ic">🎙</span><audio src="' + A.esc(thumb) + '" controls preload="none"></audio></div>'
            : meta.quote_thumb_kind === 'file'
              ? '<a class="q-ref-file" href="' + A.esc(thumb) + '" download target="_blank" rel="noopener"><span class="fic">' +
                A.esc(String((meta.quote_label || '').split('.').pop() || 'FILE').replace('[文件] ', '').slice(0, 4).toUpperCase()) +
                '</span>' + A.esc((meta.quote_label || '[文件]').replace('[文件] ', '') || '文件') + '</a>'
              : '<img class="q-ref-media" src="' + A.esc(thumb) + '" loading="lazy" ' + IMG_FAIL + ' alt="">';
      } else {
        const plain = (meta.quote_text || old || '').trim();
        const label = meta.quote_label
          || (qkind && qkind !== 'text' ? ('[' + (A.typeLabel(qkind) || qkind) + ']') : '');
        body = A.esc(plain || label || '引用内容');
      }
      const from = meta.quote_from || '';
      return (text ? '<div class="q-text">' + text + '</div>' : '') +
        (from || body ? '<div class="q-ref"><div class="q-from">' + A.esc(from) + '</div>' +
          '<div class="q-body">' + body + '</div></div>' : '');
    }
    if (t === 'merge') {
      const n = (meta.records || []).length;
      return '<div class="merge-card"><div class="mc-title">' + A.esc(m.title || m.content || '聊天记录') + '</div>' +
        '<div class="mc-sub">' + (n ? n + ' 条会话记录 · 点击查看' : '合并转发的聊天记录') + '</div>' +
        (n ? '<div class="mc-list">' + meta.records.slice(0, 3).map(function (r) {
          return '<div class="mc-row"><b>' + A.esc(r.sender || '') + '</b>' + A.esc(r.content || '') + '</div>';
        }).join('') + '</div>' : '') + '</div>';
    }
    if (t === 'call') {
      return '<div class="call-line"><span class="ic">📞</span>' + A.esc(m.title || m.content || '音视频通话') + '</div>';
    }
    if (t === 'contact') {
      const av = meta.avatar ? '<img class="ct-av" src="' + A.esc(meta.avatar) + '" loading="lazy" alt="">' : '<span class="fic">👤</span>';
      return '<div class="rfile">' + av + '<div class="finfo">' +
        '<div class="fn">' + A.esc(m.title || m.content || '联系人名片') + '</div>' +
        '<div class="fs">个人名片</div></div></div>';
    }
    if (!text) return '<span class="muted">[</span>' + A.esc(A.typeLabel(t)) + '<span class="muted">]</span>';
    return '<div class="rich-text">' + text.replace(/\n/g, '<br>') + '</div>';
  };
  A.empty = function (title, desc) {    return '<div class="empty"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16v12H4z"/><path d="M4 7l8 6 8-6"/></svg>' +
      '<div class="t">' + A.esc(title) + '</div>' +
      (desc ? '<div class="d">' + A.esc(desc) + '</div>' : '') + '</div>';
  };
  A.loading = function (text) {
    return '<div class="loading"><span class="spinner"></span>' + A.esc(text || '加载中…') + '</div>';
  };
  // 保存联系人后，若这次把它新加入了监听列表，就在提示里说清楚
  A.listened = function (d) {
    const l = (d && d.listen) || {};
    return l.added ? '，并已加入监听（人设：' + l.persona + '）' : '';
  };

  /* ---------------- 接口 ---------------- */
  A.api = async function (path, opts) {
    opts = opts || {};
    const init = { method: opts.method || 'GET', headers: {} };
    if (opts.body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body);
    }
    const resp = await fetch(path, init);
    let data = {};
    try { data = await resp.json(); } catch (e) { data = {}; }
    if (!resp.ok || data.ok === false) {
      throw new Error(data.error || ('请求失败（' + resp.status + '）'));
    }
    return data;
  };

  /* ---------------- 提示与弹窗 ---------------- */
  let toastTimer = null;
  A.toast = function (text, isError) {
    const el = document.getElementById('toast');
    document.getElementById('toast-text').textContent = text;
    el.style.background = isError ? '#B42318' : '#22282C';
    el.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.classList.remove('show'); }, 2400);
  };
  A.modal = function (opt) {
    const mask = document.getElementById('modal-mask');
    const box = document.getElementById('modal');
    box.className = 'modal' + (opt.wide ? ' wide' : '') + (opt.narrow ? ' narrow' : '');
    document.getElementById('modal-title').textContent = opt.title || '';
    document.getElementById('modal-body').innerHTML = opt.body || '';
    const foot = document.getElementById('modal-foot');
    foot.innerHTML = '';
    (opt.buttons || []).forEach(function (b) {
      const btn = document.createElement('button');
      btn.className = 'btn ' + (b.cls || '');
      btn.textContent = b.text;
      btn.onclick = function () { b.onClick && b.onClick(); };
      foot.appendChild(btn);
    });
    foot.style.display = (opt.buttons && opt.buttons.length) ? 'flex' : 'none';
    mask.classList.add('show');
  };
  A.closeModal = function () {
    document.getElementById('modal-mask').classList.remove('show');
  };
  A.confirm = function (title, text, okText, onOk) {
    A.modal({
      title: title, narrow: true,
      body: '<div class="modal-body">' + text + '</div>',
      buttons: [
        { text: '取消', onClick: A.closeModal },
        { text: okText || '确定', cls: 'btn-primary', onClick: function () { A.closeModal(); onOk(); } }
      ]
    });
  };

  /* ---------------- 侧栏与路由 ---------------- */
  A.refreshOverview = async function () {
    try {
      const d = await A.api('/assistant/api/overview');
      A.state.account = d.account || {};
      A.state.bot = d.bot || {};
      const name = (d.account && d.account.name) || '';
      document.getElementById('side-name').textContent = name || '微信账号';
      document.getElementById('side-avatar').textContent = A.initial(name || '微');
      const st = document.getElementById('side-status');
      st.innerHTML = d.bot && d.bot.alive
        ? '<span class="dot dot-green"></span><span class="tx">在线 · 托管正常</span>'
        : '<span class="dot dot-gray"></span><span class="tx">机器人未运行</span>';
      const tb = document.getElementById('nav-todo-badge');
      tb.textContent = d.todo_pending || 0;
      tb.style.display = d.todo_pending ? '' : 'none';
      const ub = document.getElementById('nav-unread-badge');
      ub.textContent = d.unread_total || 0;
      ub.style.display = d.unread_total ? '' : 'none';
    } catch (e) { /* 侧栏失败不打断主流程 */ }
  };

  A.go = function (page, arg) {
    if (!A.pages[page]) page = 'stats';
    A.state.page = page;
    document.querySelectorAll('.page').forEach(function (p) { p.classList.remove('active'); });
    const sec = document.getElementById('page-' + page);
    if (sec) sec.classList.add('active');
    document.querySelectorAll('.nav-item').forEach(function (n) {
      n.classList.toggle('active', n.dataset.page === page);
    });
    document.querySelector('.main').scrollTop = 0;
    if (location.hash !== '#' + page) history.replaceState(null, '', '#' + page);
    const pg = A.pages[page];
    Promise.resolve(pg.load(arg)).catch(function (e) { A.toast(e.message || String(e), true); });
  };

  function bindShell() {
    document.getElementById('nav').addEventListener('click', function (e) {
      const item = e.target.closest('.nav-item');
      if (item) A.go(item.dataset.page);
    });
    document.addEventListener('click', function (e) {
      const jump = e.target.closest('[data-page-jump]');
      if (jump) { A.go(jump.dataset.pageJump); return; }
      if (e.target.id === 'modal-mask' || e.target.closest('#modal-close')) A.closeModal();
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') A.closeModal();
    });
    window.addEventListener('hashchange', function () {
      const p = location.hash.replace(/^#/, '');
      if (p && p !== A.state.page) A.go(p);
    });
  }

  /* ---------------- 图表 ---------------- */
  function smoothPath(pts) {
    if (pts.length < 2) return '';
    let d = 'M' + pts[0][0] + ',' + pts[0][1];
    for (let i = 0; i < pts.length - 1; i++) {
      const cx = (pts[i][0] + pts[i + 1][0]) / 2;
      d += ' C' + cx + ',' + pts[i][1] + ' ' + cx + ',' + pts[i + 1][1] + ' ' + pts[i + 1][0] + ',' + pts[i + 1][1];
    }
    return d;
  }
  function niceMax(v) {
    if (v <= 0) return 10;
    const pow = Math.pow(10, Math.floor(Math.log10(v)));
    const n = v / pow;
    return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * pow;
  }
  A.lineChart = function (el, labels, values) {
    const W = 920, H = 300, padL = 52, padR = 16, padT = 18, padB = 34;
    const max = niceMax(Math.max.apply(null, values.concat([1])) * 1.1);
    const stepX = (W - padL - padR) / Math.max(1, values.length - 1);
    const y = function (v) { return padT + (H - padT - padB) * (1 - v / max); };
    const pts = values.map(function (v, i) { return [padL + i * stepX, y(v)]; });
    let grid = '', yl = '';
    for (let i = 0; i <= 4; i++) {
      const v = max / 4 * i, yy = y(v);
      grid += '<line x1="' + padL + '" y1="' + yy + '" x2="' + (W - padR) + '" y2="' + yy + '" stroke="#EEF1F2" stroke-width="1"/>';
      yl += '<text x="' + (padL - 12) + '" y="' + (yy + 4) + '" text-anchor="end" font-size="11" fill="#B4BCC3">' + Math.round(v).toLocaleString() + '</text>';
    }
    const xl = labels.map(function (l, i) {
      return '<text x="' + (padL + i * stepX) + '" y="' + (H - 10) + '" text-anchor="middle" font-size="11" fill="#B4BCC3">' + A.esc(l) + '</text>';
    }).join('');
    const line = smoothPath(pts);
    const area = line + ' L' + pts[pts.length - 1][0] + ',' + (H - padB) + ' L' + pts[0][0] + ',' + (H - padB) + ' Z';
    const dots = pts.map(function (p) {
      return '<circle cx="' + p[0] + '" cy="' + p[1] + '" r="4" fill="#fff" stroke="#07C160" stroke-width="2.5"/>';
    }).join('');
    el.innerHTML = '<svg viewBox="0 0 ' + W + ' ' + H + '" style="width:100%;height:auto;display:block">' +
      '<defs><linearGradient id="ga" x1="0" y1="0" x2="0" y2="1">' +
      '<stop offset="0%" stop-color="#07C160" stop-opacity=".18"/><stop offset="100%" stop-color="#07C160" stop-opacity="0"/></linearGradient></defs>' +
      grid + yl + xl + '<path d="' + area + '" fill="url(#ga)"/>' +
      '<path d="' + line + '" fill="none" stroke="#07C160" stroke-width="3" stroke-linecap="round"/>' + dots + '</svg>';
  };
  A.barChart = function (el, labels, values) {
    const W = 560, H = 240, padL = 40, padB = 30, padT = 14, bw = 38;
    const max = niceMax(Math.max.apply(null, values.concat([1])));
    const step = (W - padL - 16) / labels.length;
    let bars = '', xl = '', grid = '';
    const peak = values.indexOf(Math.max.apply(null, values));
    labels.forEach(function (l, i) {
      const bh = (H - padT - padB) * (values[i] / max);
      const x = padL + i * step + (step - bw) / 2;
      bars += '<rect x="' + x + '" y="' + (H - padB - bh) + '" width="' + bw + '" height="' + bh + '" rx="6" fill="' + (i === peak ? '#07C160' : '#CFE9D9') + '"/>';
      bars += '<text x="' + (x + bw / 2) + '" y="' + (H - padB - bh - 8) + '" text-anchor="middle" font-size="10.5" fill="#8A939C">' + values[i] + '</text>';
      xl += '<text x="' + (x + bw / 2) + '" y="' + (H - 8) + '" text-anchor="middle" font-size="11" fill="#B4BCC3">' + A.esc(l) + '</text>';
    });
    for (let i = 0; i <= 3; i++) {
      const v = max / 3 * i, yy = H - padB - (H - padT - padB) * (v / max);
      grid += '<line x1="' + padL + '" y1="' + yy + '" x2="' + (W - 16) + '" y2="' + yy + '" stroke="#EEF1F2"/>';
      grid += '<text x="' + (padL - 10) + '" y="' + (yy + 4) + '" text-anchor="end" font-size="10.5" fill="#B4BCC3">' + Math.round(v) + '</text>';
    }
    el.innerHTML = '<svg viewBox="0 0 ' + W + ' ' + H + '" style="width:100%;height:auto;display:block">' + grid + bars + xl + '</svg>';
  };

  /* ---------------- 数据统计 ---------------- */
  A.pages.stats = {
    range: 'week',
    async load() {
      const d = await A.api('/assistant/api/stats?range=' + this.range);
      const s = d.stats;
      A.state.account = d.account || {};
      A.state.bot = d.bot || {};
      const name = (d.account && d.account.name) || '微信账号';
      document.getElementById('stats-sub').textContent = name + ' · 本地记录';
      document.getElementById('m-recv').innerHTML = A.num(s.recv) + '<small>条</small>';
      document.getElementById('m-reply').innerHTML = A.num(s.reply) + '<small>条</small>';
      document.getElementById('m-online').innerHTML = s.online_hours + '<small>小时</small>';
      A.lineChart(document.getElementById('trend-chart'), s.trend.labels, s.trend.values);
      A.barChart(document.getElementById('hour-chart'), s.hour_dist.labels, s.hour_dist.values);

      const bd = s.reply_breakdown || {};
      const auto = bd.auto || 0;
      const manual = (bd.confirmed || 0) + (bd.edited || 0) + (bd.manual || 0);
      const total = auto + manual;
      const pct = function (n) { return total ? Math.round(n * 100 / total) + '%' : '—'; };
      const todo = s.todo || {};
      const cards = [
        { k: '自动回复', v: A.num(auto), u: '条', t: '占已回复 ' + pct(auto) },
        { k: '人工确认后回复', v: A.num(manual), u: '条', t: '占已回复 ' + pct(manual) },
        { k: '平均响应时间', v: s.avg_latency_ms ? (s.avg_latency_ms / 1000).toFixed(1) : '—', u: '秒', t: '从收到到发出' },
        { k: '待办采纳率', v: todo.adopt_rate != null ? todo.adopt_rate : '—', u: '%', t: '通过或改写后发送' }
      ];
      document.getElementById('stats-cards').innerHTML = cards.map(function (c) {
        return '<div class="stat-card"><div class="k">' + c.k + '</div><div class="v">' + c.v + '<small>' + c.u + '</small></div><div class="t">' + c.t + '</div></div>';
      }).join('');

      const top = s.top_contacts || [];
      const box = document.getElementById('top-contacts');
      if (!top.length) { box.innerHTML = A.empty('还没有消息记录', '机器人收到第一条消息后，这里会显示最常联系的人'); return; }
      const max = top[0].count || 1;
      box.innerHTML = top.map(function (t, i) {
        return '<div style="display:flex;align-items:center;gap:12px;padding:11px 0;' + (i ? 'border-top:1px solid var(--line-soft)' : '') + '">' +
          A.avatar(t.name, 'sm') +
          '<div style="flex:1;min-width:0"><div style="display:flex;justify-content:space-between"><span style="font-size:13px;font-weight:500">' + A.esc(t.name) + '</span>' +
          '<span style="font-size:12px;color:var(--ink-3)">' + A.num(t.count) + ' 条</span></div>' +
          '<div class="progress" style="margin-top:8px"><i style="width:' + (t.count / max * 100) + '%"></i></div></div></div>';
      }).join('');
    },
    init() {
      document.getElementById('stats-range-tabs').addEventListener('click', (e) => {
        const tab = e.target.closest('.tab');
        if (!tab) return;
        document.querySelectorAll('#stats-range-tabs .tab').forEach(function (t) { t.classList.remove('active'); });
        tab.classList.add('active');
        this.range = tab.dataset.range;
        this.load().catch(function (err) { A.toast(err.message, true); });
      });
      document.getElementById('stats-refresh').addEventListener('click', () => {
        this.load().then(function () { A.toast('统计已刷新'); }).catch(function (err) { A.toast(err.message, true); });
      });
    }
  };

  /* ---------------- 消息中心 ---------------- */
  A.pages.messages = {
    convs: [], chat: '', filter: 'all', keyword: '', sig: '', lastMsgId: 0, lastMedia: 0,
    async load(arg) {
      const d = await A.api('/assistant/api/conversations');
      this.convs = d.conversations || [];
      this.sig = this.convSig(this.convs);
      document.getElementById('messages-sub').textContent =
        this.convs.length + ' 个会话 · 实时同步微信消息';
      if (arg && arg.chat) this.chat = arg.chat;
      if (!this.chat && this.convs.length) this.chat = this.convs[0].chat_name;
      this.renderList();
      if (this.chat) await this.loadThread(this.chat);
      else {
        document.getElementById('chat-head').innerHTML = '';
        document.getElementById('chat-body').innerHTML = A.empty('还没有会话', '机器人收到消息后，会话会出现在这里');
      }
    },
    visible() {
      const kw = this.keyword.toLowerCase();
      return this.convs.filter((c) => {
        if (this.filter === 'unread' && !c.unread) return false;
        if (this.filter === 'private' && c.chat_type !== 'private') return false;
        if (this.filter === 'group' && c.chat_type !== 'group') return false;
        if (kw && !(c.chat_name.toLowerCase().includes(kw) || (c.last_content || '').toLowerCase().includes(kw))) return false;
        return true;
      });
    },
    renderList() {
      const box = document.getElementById('chat-list');
      const list = this.visible();
      if (!list.length) { box.innerHTML = A.empty('没有符合条件的会话'); return; }
      box.innerHTML = list.map((c) => {
        const active = c.chat_name === this.chat;
        const preview = c.last_direction === 'out' ? '我：' + c.last_content : c.last_content;
        return '<div class="chat-item' + (active ? ' active' : '') + '" data-chat="' + A.esc(c.chat_name) + '">' +
          A.avatar(c.chat_name) +
          '<div style="flex:1;min-width:0"><div style="display:flex;justify-content:space-between;align-items:center">' +
          '<span class="nm">' + A.esc(c.chat_name) + '</span><span class="tm">' + A.fmtSmart(c.last_ts) + '</span></div>' +
          '<div class="pv">' + A.esc(preview || '（无内容）') + '</div></div>' +
          (c.unread ? '<span class="nav-badge" style="align-self:center">' + c.unread + '</span>' : '') +
          '</div>';
      }).join('');
    },
    async loadThread(chat) {
      this.chat = chat;
      this.renderList();
      const d = await A.api('/assistant/api/messages?chat=' + encodeURIComponent(chat));
      this.renderHead(d);
      this.renderThread(d.messages || []);
      this.lastMsgId = this.maxMsgId(d.messages || []);
      this.lastMedia = this.mediaSig(d.messages || []);
      A.refreshOverview();
    },
    renderHead(d) {
      const chat = this.chat;
      const c = d.contact || {};
      const level = c.auto_reply == null ? 1 : Number(c.auto_reply);
      const stText = level === 1 ? '自动回复已授权' : (level === 2 ? '需人工确认' : '不自动回复');
      const stDot = level === 1 ? 'dot-green' : (level === 2 ? 'dot-orange' : 'dot-gray');
      document.getElementById('chat-head').innerHTML =
        A.avatar(chat) +
        '<div style="flex:1"><div class="nm">' + A.esc(chat) + (c.remark ? ' <span class="small muted">（' + A.esc(c.remark) + '）</span>' : '') + '</div>' +
        '<div class="st"><span class="dot ' + stDot + '"></span>' + stText +
        (d.bot && d.bot.alive ? ' · 托管正常' : ' · 机器人未运行') + '</div></div>' +
        '<button class="btn btn-sm" data-act="profile">查看档案</button>' +
        '<button class="btn btn-sm" data-act="toggle">' + (level === 1 ? '暂停自动' : '恢复自动') + '</button>';
    },
    maxMsgId(msgs) {
      return msgs.reduce(function (mx, m) { return Math.max(mx, Number(m.id) || 0); }, 0);
    },
    // 媒体是异步回填的（不产生新消息 id），把本体/封面/档位/失败原因都折进重绘信号
    mediaSig(msgs) {
      let n = 0;
      msgs.forEach(function (m) {
        const meta = m.media_meta || {};
        if (m.media_path) n += 2 + (meta.tier === 'original' ? 1 : 0);
        else if (meta.poster_path) n += 1;
        else if (meta.media_error) n--;
      });
      return n;
    },
    /* 静默刷新：只在消息中心可见时轮询，有新内容才重绘 */
    convSig(convs) {
      return (convs || []).map(function (c) {
        return c.chat_name + ':' + c.last_ts + ':' + c.unread + ':' + c.auto_reply;
      }).join('|');
    },
    async tick() {
      const d = await A.api('/assistant/api/conversations');
      const convs = d.conversations || [];
      this.convs = convs;
      const sig = this.convSig(convs);
      if (sig !== this.sig) {
        this.sig = sig;
        document.getElementById('messages-sub').textContent =
          convs.length + ' 个会话 · 实时同步微信消息';
        this.renderList();
      }
      if (!this.chat) return;
      const m = await A.api('/assistant/api/messages?chat=' + encodeURIComponent(this.chat));
      const msgs = m.messages || [];
      this.renderHead(m);
      const maxId = this.maxMsgId(msgs);
      const mediaN = this.mediaSig(msgs);
      if (maxId === this.lastMsgId && mediaN === this.lastMedia) return;
      const grown = maxId > this.lastMsgId;
      this.lastMsgId = maxId;
      this.lastMedia = mediaN;
      const box = document.getElementById('chat-body');
      const nearBottom = !grown || box.scrollHeight - box.scrollTop - box.clientHeight < 90;
      this.renderThread(msgs, nearBottom);
    },
    renderThread(msgs, stick) {
      const box = document.getElementById('chat-body');
      if (!msgs.length) { box.innerHTML = A.empty('这个会话还没有消息'); return; }
      this.msgs = msgs;
      let html = '', lastDay = '';
      msgs.forEach(function (m) {
        const day = A.fmtDay(m.ts);
        if (day !== lastDay) {
          lastDay = day;
          html += '<div class="msg-day"><span>' + A.esc(day) + '</span></div>';
        }
        const out = m.direction === 'out';
        const type = m.msg_type || 'text';
        if (type === 'system' || type === 'recall') {
          html += '<div class="msg-note">' + A.esc(m.content || A.typeLabel(type)) +
            (Number(m.recalled) ? '（对方已撤回）' : '') + '</div>';
          return;
        }
        html += '<div class="msg-row' + (out ? ' out' : '') + '">' +
          A.avatar(out ? '我' : m.sender || m.chat_name, 'sm') +
          '<div style="max-width:62%">' +
          (!out && m.sender ? '<div class="who">' + A.esc(m.sender) + '</div>' : '') +
          '<div class="bubble ' + (out ? 'out' : 'in') +
          (type === 'text' ? '' : ' rich') + (Number(m.recalled) ? ' recalled' : '') + '" data-mid="' + A.esc(m.id) + '">' +
          (Number(m.recalled) && !out ? '<span class="tag tag-red" style="margin-bottom:6px">对方已撤回</span>' : '') +
          A.bubble(m) +
          '</div>' +
          '<div class="time">' + A.fmtClock(m.ts) + '</div></div></div>';
      });
      box.innerHTML = html;
      if (stick !== false) box.scrollTop = box.scrollHeight;
    },
    async send() {
      const input = document.getElementById('msg-input');
      const text = input.value.trim();
      if (!text) { A.toast('请输入回复内容', true); return; }
      if (!this.chat) { A.toast('请先选择会话', true); return; }
      const d = await A.api('/assistant/api/send', { method: 'POST', body: { chat_name: this.chat, content: text } });
      input.value = '';
      A.toast('已加入发送队列');
      const ok = await this.waitOutbox(d.outbox_id);
      A.toast(ok ? '已发送' : '发送失败，请查看运行记录', !ok);
      await this.loadThread(this.chat);
    },
    async waitOutbox(id) {
      for (let i = 0; i < 12; i++) {
        await new Promise(function (r) { setTimeout(r, 700); });
        try {
          const d = await A.api('/assistant/api/outbox?chat=' + encodeURIComponent(A.pages.messages.chat));
          const item = (d.items || []).find(function (x) { return Number(x.id) === Number(id); });
          if (item && (item.status === 'done' || item.status === 'failed')) return item.status === 'done';
        } catch (e) { /* 轮询失败继续等 */ }
      }
      return false;
    },
    async suggest() {
      if (!this.chat) { A.toast('请先选择会话', true); return; }
      const box = document.getElementById('suggest-box');
      document.getElementById('ai-suggest').textContent = '正在生成…';
      box.style.display = 'flex';
      try {
        const d = await A.api('/assistant/api/suggest', { method: 'POST', body: { chat_name: this.chat } });
        document.getElementById('ai-suggest').textContent = d.suggest;
      } catch (e) {
        box.style.display = 'none';
        A.toast(e.message, true);
      }
    },
    init() {
      const self = this;
      document.getElementById('chat-body').addEventListener('click', function (e) {
        const rb = e.target.closest('[data-retry]');
        if (rb) {
          rb.disabled = true;
          rb.textContent = '排队中…';
          A.api('/assistant/api/message/' + encodeURIComponent(rb.dataset.retry) + '/media-retry',
            { method: 'POST' })
            .then(function () { A.toast('已排队重新下载，本体到位后自动显示'); })
            .catch(function (err) {
              rb.disabled = false;
              rb.textContent = '重试下载';
              A.toast(err.message || '重试失败', true);
            });
          return;
        }
        const img = e.target.closest('img.msg-media');
        if (img) {
          A.modal({
            title: '图片', wide: true,
            body: '<div class="lightbox"><img src="' + A.esc(img.getAttribute('data-full') || img.src) + '" alt=""></div>',
            buttons: [{ text: '关闭', onClick: A.closeModal }]
          });
          return;
        }
        const mc = e.target.closest('.merge-card');
        if (!mc) return;
        const bubble = mc.closest('.bubble');
        const m = (self.msgs || []).find(function (x) { return String(x.id) === (bubble ? bubble.dataset.mid : ''); });
        const recs = (m && m.media_meta && m.media_meta.records) || [];
        A.modal({
          title: (m && m.title) || '合并的聊天记录', wide: true,
          body: recs.length
            ? '<div class="merge-list">' + recs.map(function (r) {
              return '<div class="merge-item"><div class="ms">' + A.esc(r.sender || '') + '</div>' +
                '<div class="mc">' + A.esc(r.content || '') + '</div></div>';
            }).join('') + '</div>'
            : '<div class="modal-body">这份聊天记录没有解析出条目，可能本体还没下载。</div>',
          buttons: [{ text: '关闭', onClick: A.closeModal }]
        });
      });
      document.getElementById('chat-list').addEventListener('click', function (e) {
        const item = e.target.closest('.chat-item');
        if (item) self.loadThread(item.dataset.chat).catch(function (err) { A.toast(err.message, true); });
      });
      document.getElementById('chat-head').addEventListener('click', async function (e) {
        const btn = e.target.closest('[data-act]');
        if (!btn) return;
        const chat = self.chat;
        if (btn.dataset.act === 'profile') { A.go('profiles', { chat: chat }); return; }
        const d = await A.api('/assistant/api/contacts');
        const cur = (d.contacts || []).find(function (c) { return c.chat_name === chat; }) || {};
        const next = Number(cur.auto_reply == null ? 1 : cur.auto_reply) === 1 ? 0 : 1;
        const r = await A.api('/assistant/api/contacts', { method: 'POST', body: { chat_name: chat, auto_reply: next } });
        A.toast(next === 1 ? '已恢复自动回复' + A.listened(r) : '已暂停自动回复');
        await self.loadThread(chat);
      });
      document.getElementById('msg-tabs').addEventListener('click', function (e) {
        const tab = e.target.closest('.tab');
        if (!tab) return;
        document.querySelectorAll('#msg-tabs .tab').forEach(function (t) { t.classList.remove('active'); });
        tab.classList.add('active');
        self.filter = tab.dataset.filter;
        self.renderList();
      });
      document.getElementById('msg-search').addEventListener('input', function (e) {
        self.keyword = e.target.value.trim();
        self.renderList();
      });
      document.getElementById('msg-send').addEventListener('click', function () {
        self.send().catch(function (err) { A.toast(err.message, true); });
      });
      document.getElementById('msg-input').addEventListener('keydown', function (e) {
        if (e.ctrlKey && e.key === 'Enter') {
          e.preventDefault();
          self.send().catch(function (err) { A.toast(err.message, true); });
        }
      });
      document.getElementById('suggest-btn').addEventListener('click', function () { self.suggest(); });
      document.getElementById('suggest-again').addEventListener('click', function () { self.suggest(); });
      document.getElementById('suggest-use').addEventListener('click', function () {
        document.getElementById('msg-input').value = document.getElementById('ai-suggest').textContent;
        document.getElementById('suggest-box').style.display = 'none';
      });
      document.getElementById('msg-read-all').addEventListener('click', async function () {
        await A.api('/assistant/api/read-all', { method: 'POST' });
        A.toast('全部会话已标记为已读');
        await self.load();
      });
      document.getElementById('msg-refresh').addEventListener('click', function () {
        self.load().then(function () { A.toast('消息已刷新'); }).catch(function (err) { A.toast(err.message, true); });
      });
    }
  };

  /* ---------------- 待办处理 ---------------- */
  A.pages.todo = {
    status: 'pending', keyword: '', data: null,
    async load() {
      const d = await A.api('/assistant/api/todos?status=' + this.status);
      this.data = d;
      const c = d.counts || {};
      const m = d.metrics || {};
      const by = m.by_status || {};
      const doneToday = (by.passed || 0) + (by.edited || 0) + (by.sent || 0) + (by.ignored || 0);
      const pending = c.pending || 0;
      document.getElementById('todo-sub').textContent = pending
        ? pending + ' 条待确认 · 自动回复需人工核实后才会发送'
        : '暂无待确认 · 自动回复需人工核实后才会发送';
      const cards = [
        { k: '待处理', v: A.num(pending), u: '条', t: pending ? '等待你确认' : '全部处理完毕' },
        { k: '今日已处理', v: A.num(doneToday), u: '条', t: '通过 ' + ((by.passed || 0) + (by.edited || 0) + (by.sent || 0)) + ' · 忽略 ' + (by.ignored || 0) },
        { k: '平均处理时长', v: m.avg_wait_sec ? (m.avg_wait_sec / 60).toFixed(1) : '—', u: '分钟', t: '从收到到处理' },
        { k: '采纳率', v: m.adopt_rate != null ? m.adopt_rate : '—', u: '%', t: '通过或改写后发送' }
      ];
      document.getElementById('todo-cards').innerHTML = cards.map(function (x) {
        return '<div class="stat-card"><div class="k">' + x.k + '</div><div class="v">' + x.v + '<small>' + x.u + '</small></div><div class="t">' + x.t + '</div></div>';
      }).join('');
      const s = d.settings || {};
      const modeText = s.confirm_mode === 'all' ? '全部回复都需要你确认'
        : (s.confirm_mode === 'risk' ? '涉及敏感词的回复需要你确认' : '所有回复直接发送，不需要确认');
      const kws = (s.risk_keywords || []).join('、');
      const quiet = s.quiet_hold ? '；免打扰时段（' + s.quiet_start + ' - ' + s.quiet_end + '）的回复也会进入待办' : '';
      document.getElementById('todo-hint').innerHTML =
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l9.5 17H2.5z"/><path d="M12 10v4M12 17.2v.1"/></svg>' +
        '<div>当前规则：<strong>' + A.esc(modeText) + '</strong>' + (s.confirm_mode === 'risk' && kws ? '（敏感词：' + A.esc(kws) + '）' : '') + A.esc(quiet) + '。可在「自动授权」页调整。</div>';
      this.render();
      A.refreshOverview();
      this.loadReminders();
    },
    async loadReminders() {
      const box = document.getElementById('reminder-list');
      if (!box) return;
      let rows = [];
      let meta = {};
      try {
        const d = await A.api('/assistant/api/reminders');
        rows = d.reminders || [];
        meta = d;
      } catch (e) {
        box.innerHTML = A.empty('读取提醒失败', '请稍后刷新页面重试');
        return;
      }
      this.reminders = rows;
      const voice = document.getElementById('reminder-voice');
      if (voice && meta.voice_call !== undefined) voice.classList.toggle('on', !!meta.voice_call);
      document.getElementById('reminder-sub').textContent = rows.length
        ? '共 ' + rows.length + ' 条 · 到点后由机器人在微信里提醒你'
        : '在微信里让机器人「提醒我…」设置的提醒会出现在这里';
      if (!rows.length) {
        box.innerHTML = A.empty('还没有提醒', '在微信里对机器人说「15 号早上八点四十五提醒我抢火车票」即可登记');
        return;
      }
      box.innerHTML = rows.map(function (r, i) {
        const daily = r.reminder_type === 'recurring';
        const when = daily ? '每天 ' + r.time_str : r.target_datetime_str;
        return '<div style="display:flex;align-items:center;gap:12px;padding:12px 0;border-top:1px solid var(--line)">' +
          A.avatar(r.user_id, 'sm') +
          '<div style="flex:1;min-width:0"><div style="font-weight:600">' + A.esc(r.content) +
          ' <span class="tag ' + (daily ? '' : 'tag-green') + '" style="margin-left:6px">' + (daily ? '每日重复' : '一次性') + '</span></div>' +
          '<div style="font-size:12px;color:var(--ink-3);margin-top:3px">' + A.esc(r.user_id) + ' · ' + A.esc(when) + '</div></div>' +
          '<button class="btn btn-sm" data-reminder-cancel="' + i + '">取消提醒</button></div>';
      }).join('');
    },
    newReminder() {
      const self = this;
      A.api('/assistant/api/personas').then(function (d) {
        const names = (d.listen || []).map(function (x) { return x.chat_name; });
        const now = new Date(Date.now() + 3600000);
        const pad = A.pad;
        const defaultAt = now.getFullYear() + '-' + pad(now.getMonth() + 1) + '-' + pad(now.getDate()) +
          'T' + pad(now.getHours()) + ':' + pad(now.getMinutes());
        A.modal({
          title: '新建提醒', narrow: true,
          body: '<div class="form-item"><label>类型</label>' +
            '<div class="seg" id="rm-type"><button class="on" data-t="one-off">一次性</button>' +
            '<button data-t="recurring">每日重复</button></div></div>' +
            '<div class="form-item" id="rm-at"><label>什么时候</label>' +
            '<input class="input" type="datetime-local" id="rm-dt" value="' + defaultAt + '"></div>' +
            '<div class="form-item" id="rm-every" style="display:none"><label>每天几点</label>' +
            '<input class="input" type="time" id="rm-tm" value="08:00"></div>' +
            '<div class="form-item"><label>提醒谁</label>' +
            '<select class="input" id="rm-user">' + (names.length
              ? names.map(function (n) { return '<option>' + A.esc(n) + '</option>'; }).join('')
              : '<option value="">监听名单是空的</option>') + '</select></div>' +
            '<div class="form-item"><label>提醒内容</label>' +
            '<input class="input" id="rm-text" placeholder="例如：抢火车票"></div>' +
            '<div class="form-item"><div class="tip">到点后由机器人在微信里发提醒；群聊不支持语音通话提醒。</div></div>',
          buttons: [
            { text: '取消', onClick: A.closeModal },
            { text: '创建', cls: 'btn-primary', onClick: async function () {
                const type = document.querySelector('#rm-type .on').dataset.t;
                const body = {
                  reminder_type: type,
                  user_id: document.getElementById('rm-user').value,
                  content: document.getElementById('rm-text').value.trim(),
                };
                if (type === 'recurring') body.time_str = document.getElementById('rm-tm').value;
                else body.target_datetime_str = document.getElementById('rm-dt').value.replace('T', ' ');
                try {
                  await A.api('/assistant/api/reminders', { method: 'POST', body: body });
                  A.toast('已提交，机器人写入后生效');
                  A.closeModal();
                  setTimeout(function () { self.loadReminders(); }, 1500);
                  setTimeout(function () { self.loadReminders(); }, 4000);
                } catch (err) { A.toast(err.message, true); }
              } },
          ],
        });
        document.getElementById('rm-type').addEventListener('click', function (e) {
          const b = e.target.closest('[data-t]');
          if (!b) return;
          this.querySelectorAll('button').forEach(function (x) { x.classList.remove('on'); });
          b.classList.add('on');
          const daily = b.dataset.t === 'recurring';
          document.getElementById('rm-at').style.display = daily ? 'none' : '';
          document.getElementById('rm-every').style.display = daily ? '' : 'none';
        });
      }).catch(function (err) { A.toast(err.message, true); });
    },
    render() {
      const box = document.getElementById('todo-list');
      const kw = this.keyword.toLowerCase();
      const rows = ((this.data && this.data.todos) || []).filter(function (t) {
        if (!kw) return true;
        return String(t.chat_name).toLowerCase().includes(kw) ||
          String(t.recv_content || '').toLowerCase().includes(kw) ||
          String(t.suggest || '').toLowerCase().includes(kw);
      });
      if (!rows.length) {
        box.innerHTML = A.empty(this.status === 'pending' ? '没有待处理的消息' : '没有记录',
          this.status === 'pending' ? '符合规则的回复会自动出现在这里，等你确认后再发出' : '');
        return;
      }
      box.innerHTML = rows.map(function (t) {
        const risks = (t.risk || []).map(function (r) {
          const cls = /敏感词|规则/.test(r) ? 'tag-orange' : 'tag';
          return '<span class="tag ' + cls + '">' + A.esc(r) + '</span>';
        }).join(' ');
        const pending = t.status === 'pending';
        const finalText = t.final_content || t.suggest;
        return '<div class="card" style="margin-bottom:14px">' +
          '<div style="display:flex;align-items:center;gap:12px">' + A.avatar(t.chat_name) +
          '<div style="flex:1"><div style="font-weight:600">' + A.esc(t.chat_name) +
          ' <span class="tag ' + (t.chat_type === 'group' ? '' : 'tag-green') + '" style="margin-left:6px">' + (t.chat_type === 'group' ? '群聊' : '私聊') + '</span> ' + risks + '</div>' +
          '<div style="font-size:11.5px;color:var(--ink-3);margin-top:3px">' + A.fmtSmart(t.ts) +
          (t.sender ? ' · ' + A.esc(t.sender) : '') + ' · 已等待 ' + A.wait(Math.max(0, Math.floor(Date.now() / 1000) - t.ts)) + '</div></div>' +
          '<button class="btn btn-sm" data-todo-chat="' + A.esc(t.chat_name) + '">原聊天记录</button></div>' +
          '<div style="margin-top:14px;padding:13px 16px;background:#F7F9F9;border-radius:var(--r-md);font-size:13px;color:var(--ink-2);white-space:pre-wrap">' +
          '<span style="color:var(--ink-3);font-size:11.5px;margin-right:8px">收到</span>' + A.esc(t.recv_content) + '</div>' +
          '<div style="margin-top:10px;padding:13px 16px;background:var(--green-bg);border-radius:var(--r-md);font-size:13px;color:var(--ink-2);display:flex;gap:12px;align-items:flex-start">' +
          '<span class="tag tag-green" style="flex-shrink:0">' + (pending ? 'AI 建议' : '最终内容') + '</span>' +
          '<div style="flex:1;white-space:pre-wrap">' + A.esc(finalText) + '</div></div>' +
          (pending
            ? '<div style="display:flex;gap:10px;margin-top:16px">' +
              '<button class="btn btn-primary" data-act="pass" data-id="' + t.id + '">通过并发送</button>' +
              '<button class="btn" data-act="edit" data-id="' + t.id + '">编辑后发送</button>' +
              '<div class="spacer"></div>' +
              '<button class="btn btn-ghost" data-act="ignore" data-id="' + t.id + '" style="color:var(--ink-3)">忽略</button></div>'
            : '<div style="margin-top:12px;font-size:11.5px;color:var(--ink-3)">状态：' +
              A.esc({ passed: '已通过', edited: '已改写', sent: '已发送', sending: '发送中', ignored: '已忽略' }[t.status] || t.status) +
              (t.decided_ts ? ' · ' + A.fmtSmart(t.decided_ts) : '') + '</div>') +
          '</div>';
      }).join('');
    },
    async decide(id, action, content) {
      await A.api('/assistant/api/todos/' + id + '/decide', {
        method: 'POST', body: { action: action, content: content }
      });
      A.toast(action === 'ignore' ? '已忽略' : (action === 'edit' ? '已改写，机器人将发送' : '已通过，机器人将发送'));
      await this.load();
    },
    init() {
      const self = this;
      document.getElementById('todo-tabs').addEventListener('click', function (e) {
        const tab = e.target.closest('.tab');
        if (!tab) return;
        document.querySelectorAll('#todo-tabs .tab').forEach(function (t) { t.classList.remove('active'); });
        tab.classList.add('active');
        self.status = tab.dataset.status;
        self.load().catch(function (err) { A.toast(err.message, true); });
      });
      document.getElementById('todo-search').addEventListener('input', function (e) {
        self.keyword = e.target.value.trim();
        self.render();
      });
      document.getElementById('todo-list').addEventListener('click', function (e) {
        const chatBtn = e.target.closest('[data-todo-chat]');
        if (chatBtn) { A.go('messages', { chat: chatBtn.dataset.todoChat }); return; }
        const btn = e.target.closest('[data-act]');
        if (!btn) return;
        const id = Number(btn.dataset.id);
        const act = btn.dataset.act;
        if (act === 'edit') {
          const todo = (self.data.todos || []).find(function (t) { return t.id === id; });
          A.modal({
            title: '编辑后发送', wide: true,
            body: '<div class="form-item full"><label>发给「' + A.esc(todo.chat_name) + '」的内容</label>' +
              '<textarea class="input" id="edit-content" rows="8">' + A.esc(todo.suggest) + '</textarea></div>',
            buttons: [
              { text: '取消', onClick: A.closeModal },
              {
                text: '发送', cls: 'btn-primary', onClick: function () {
                  const val = document.getElementById('edit-content').value.trim();
                  if (!val) { A.toast('内容不能为空', true); return; }
                  A.closeModal();
                  self.decide(id, 'edit', val).catch(function (err) { A.toast(err.message, true); });
                }
              }
            ]
          });
          return;
        }
        self.decide(id, act).catch(function (err) { A.toast(err.message, true); });
      });
      document.getElementById('reminder-list').addEventListener('click', function (e) {
        const btn = e.target.closest('[data-reminder-cancel]');
        if (!btn) return;
        const r = (self.reminders || [])[Number(btn.dataset.reminderCancel)];
        if (!r) return;
        A.confirm('取消提醒', '确定取消「' + A.esc(r.content) + '」吗？取消后机器人不会再提醒你。', '取消提醒', function () {
          A.api('/assistant/api/reminders/cancel', { method: 'POST', body: { match: r } })
            .then(function () {
              A.toast('已提交，机器人执行后生效');
              setTimeout(function () { self.loadReminders(); }, 1200);
              setTimeout(function () { self.loadReminders(); }, 4200);
            })
            .catch(function (err) { A.toast(err.message, true); });
        });
      });
      document.getElementById('reminder-voice').addEventListener('click', function () {
        const sw = this;
        const next = !sw.classList.contains('on');
        sw.classList.toggle('on');
        A.api('/assistant/api/reminders/voice', { method: 'POST', body: { enabled: next } })
          .then(function () {
            A.toast(next ? '到点改用语音通话提醒（重启机器人生效）' : '改用普通消息提醒（重启机器人生效）');
          })
          .catch(function (err) { sw.classList.toggle('on'); A.toast(err.message, true); });
      });
      document.getElementById('reminder-new').addEventListener('click', function () { self.newReminder(); });
      document.getElementById('todo-batch').addEventListener('click', function () {
        const n = (self.data && self.data.counts && self.data.counts.pending) || 0;
        if (!n) { A.toast('没有待处理的条目'); return; }
        A.confirm('批量通过', '将把 <strong>' + n + '</strong> 条待办全部按原样发送，确定吗？', '全部通过', function () {
          A.api('/assistant/api/todos/batch', { method: 'POST', body: { action: 'pass' } })
            .then(function (d) { A.toast('已通过 ' + d.count + ' 条'); return self.load(); })
            .catch(function (err) { A.toast(err.message, true); });
        });
      });
    }
  };

  /* ---------------- 通讯管理 ---------------- */
  A.pages.contacts = {
    type: '', keyword: '', rows: [],
    async load() {
      const q = new URLSearchParams();
      if (this.type) q.set('type', this.type);
      if (this.keyword) q.set('keyword', this.keyword);
      const d = await A.api('/assistant/api/contacts?' + q.toString());
      this.rows = d.contacts || [];
      document.getElementById('contacts-sub').textContent =
        '共 ' + d.total + ' 个会话 · 私聊 ' + d.private + ' · 群聊 ' + d.group + ' · 名单内都在监听，下拉只决定怎么回';
      this.render();
    },
    render() {
      const tb = document.getElementById('contacts-tbody');
      if (!this.rows.length) { tb.innerHTML = '<tr><td colspan="9">' + A.empty('没有联系人', '点右上角「同步微信会话」可以把微信里的会话拉进来') + '</td></tr>'; return; }
      tb.innerHTML = this.rows.map(function (c) {
        const level = Number(c.auto_reply == null ? 1 : c.auto_reply);
        const noAt = Number(c.reply_without_at || 0) === 1;
        const isGroup = c.chat_type === 'group';
        const tags = (c.tags || []).map(function (t) { return '<span class="tag">' + A.esc(t) + '</span>'; }).join(' ');
        return '<tr>' +
          '<td><div style="display:flex;align-items:center;gap:10px">' + A.avatar(c.chat_name, 'sm') +
          '<div><div class="cell-main">' + A.esc(c.chat_name) + '</div>' +
          (c.remark ? '<div class="cell-sub">备注：' + A.esc(c.remark) + '</div>' : '') + '</div></div></td>' +
          '<td style="color:var(--ink-3)">' + A.esc(c.wxid || '—') + '</td>' +
          '<td><span class="tag ' + (c.chat_type === 'group' ? '' : 'tag-green') + '">' + (c.chat_type === 'group' ? '群聊' : '私聊') + '</span></td>' +
          '<td>' + (tags || '<span class="muted">—</span>') + '</td>' +
          '<td>' + A.fmtSmart(c.last_ts) + '</td>' +
          '<td class="td-num">' + A.num(c.msg_count) + '</td>' +
          '<td><select class="mini-select" data-auth="' + A.esc(c.chat_name) + '">' +
          '<option value="1"' + (level === 1 ? ' selected' : '') + '>自动回复</option>' +
          '<option value="2"' + (level === 2 ? ' selected' : '') + '>需确认</option>' +
          '<option value="0"' + (level === 0 ? ' selected' : '') + '>不回复</option></select></td>' +
          '<td>' + (isGroup
            ? '<div class="switch' + (noAt ? ' on' : '') + '" data-noat="' + A.esc(c.chat_name) + '" title="' +
              (noAt ? '不@也回复' : '需要@机器人 或命中关键词才回复') + '"></div>'
            : '<span class="muted">—</span>') + '</td>' +
          '<td><div class="ops"><button data-act="profile" data-chat="' + A.esc(c.chat_name) + '">档案</button>' +
          '<button data-act="messages" data-chat="' + A.esc(c.chat_name) + '">消息</button>' +
          '<button data-act="edit" data-chat="' + A.esc(c.chat_name) + '">编辑</button>' +
          '<button data-act="delete" data-chat="' + A.esc(c.chat_name) + '">删除</button></div></td></tr>';
      }).join('');
    },
    openEditor(c) {
      const self = this;
      const cur = c || { chat_name: '', chat_type: 'private', wxid: '', remark: '', tags: [], auto_reply: 1 };
      const isNew = !c;
      A.modal({
        title: isNew ? '新增联系人' : '编辑联系人',
        body: '<div class="form-grid">' +
          '<div class="form-item"><label>名称<span class="req">*</span></label><input class="input" id="c-name" value="' + A.esc(cur.chat_name) + '"' + (isNew ? '' : ' disabled') + '></div>' +
          '<div class="form-item"><label>类型</label><select class="input" id="c-type">' +
          '<option value="private"' + (cur.chat_type === 'private' ? ' selected' : '') + '>私聊</option>' +
          '<option value="group"' + (cur.chat_type === 'group' ? ' selected' : '') + '>群聊</option></select></div>' +
          '<div class="form-item"><label>微信号</label><input class="input" id="c-wxid" value="' + A.esc(cur.wxid || '') + '"></div>' +
          '<div class="form-item"><label>备注</label><input class="input" id="c-remark" value="' + A.esc(cur.remark || '') + '"></div>' +
          '<div class="form-item full"><label>标签（逗号分隔）</label><input class="input" id="c-tags" value="' + A.esc((cur.tags || []).join('，')) + '"></div>' +
          '<div class="form-item full"><label>自动回复</label><select class="input" id="c-auth">' +
          '<option value="1"' + (Number(cur.auto_reply) === 1 ? ' selected' : '') + '>自动回复</option>' +
          '<option value="2"' + (Number(cur.auto_reply) === 2 ? ' selected' : '') + '>每条都需确认</option>' +
          '<option value="0"' + (Number(cur.auto_reply) === 0 ? ' selected' : '') + '>不自动回复</option></select></div>' +
          '<div class="form-item full" id="c-noat-item"><label>群聊触发方式</label>' +
          '<div style="display:flex;align-items:center;justify-content:space-between;gap:16px">' +
          '<div><div class="small">不 @ 也自动回复</div>' +
          '<div class="small muted">关掉后，这个群里只有 @机器人 或命中关键词才会回复</div></div>' +
          '<div class="switch' + (Number(cur.reply_without_at || 0) === 1 ? ' on' : '') + '" id="c-noat"></div></div></div>' +
          '</div>',
        buttons: [
          { text: '取消', onClick: A.closeModal },
          {
            text: '保存', cls: 'btn-primary', onClick: async function () {
              const name = document.getElementById('c-name').value.trim();
              if (!name) { A.toast('名称不能为空', true); return; }
              try {
                const r = await A.api('/assistant/api/contacts', {
                  method: 'POST',
                  body: {
                    chat_name: name,
                    chat_type: document.getElementById('c-type').value,
                    wxid: document.getElementById('c-wxid').value.trim(),
                    remark: document.getElementById('c-remark').value.trim(),
                    tags: document.getElementById('c-tags').value,
                    auto_reply: Number(document.getElementById('c-auth').value),
                    reply_without_at: document.getElementById('c-noat').classList.contains('on') ? 1 : 0
                  }
                });
                A.closeModal();
                A.toast('已保存' + A.listened(r));
                await self.load();
              } catch (err) { A.toast(err.message, true); }
            }
          }
        ]
      });
      const typeEl = document.getElementById('c-type');
      const noAtItem = document.getElementById('c-noat-item');
      const noAtSw = document.getElementById('c-noat');
      const syncNoAt = function () { noAtItem.style.display = typeEl.value === 'group' ? '' : 'none'; };
      noAtSw.addEventListener('click', function () { noAtSw.classList.toggle('on'); });
      typeEl.addEventListener('change', syncNoAt);
      syncNoAt();
    },
    init() {
      const self = this;
      document.getElementById('contacts-tabs').addEventListener('click', function (e) {
        const tab = e.target.closest('.tab');
        if (!tab) return;
        document.querySelectorAll('#contacts-tabs .tab').forEach(function (t) { t.classList.remove('active'); });
        tab.classList.add('active');
        self.type = tab.dataset.type;
        self.load().catch(function (err) { A.toast(err.message, true); });
      });
      let timer = null;
      document.getElementById('contacts-search').addEventListener('input', function (e) {
        clearTimeout(timer);
        timer = setTimeout(function () {
          self.keyword = e.target.value.trim();
          self.load().catch(function (err) { A.toast(err.message, true); });
        }, 260);
      });
      document.getElementById('contacts-new').addEventListener('click', function () { self.openEditor(null); });
      document.getElementById('contacts-sync').addEventListener('click', async function () {
        try {
          await A.api('/assistant/api/contacts/refresh', { method: 'POST' });
          A.toast('已通知机器人同步，稍后刷新');
          setTimeout(function () { self.load().catch(function () {}); }, 3500);
        } catch (err) { A.toast(err.message, true); }
      });
      document.getElementById('contacts-tbody').addEventListener('change', async function (e) {
        const sel = e.target.closest('[data-auth]');
        if (!sel) return;
        try {
          const r = await A.api('/assistant/api/contacts', {
            method: 'POST', body: { chat_name: sel.dataset.auth, auto_reply: Number(sel.value) }
          });
          A.toast('授权状态已更新' + A.listened(r));
        } catch (err) { A.toast(err.message, true); self.load(); }
      });
      document.getElementById('contacts-tbody').addEventListener('click', async function (e) {
        const sw = e.target.closest('[data-noat]');
        if (!sw) return;
        const next = !sw.classList.contains('on');
        sw.classList.toggle('on', next);
        sw.title = next ? '不@也回复' : '需要@机器人 或命中关键词才回复';
        try {
          await A.api('/assistant/api/contacts', {
            method: 'POST', body: { chat_name: sw.dataset.noat, reply_without_at: next ? 1 : 0 }
          });
          A.toast(next ? '「' + sw.dataset.noat + '」不 @ 也会自动回复' : '「' + sw.dataset.noat + '」改成需要 @ 或关键词才回复');
        } catch (err) {
          A.toast(err.message, true);
          sw.classList.toggle('on', !next);
        }
      });
      document.getElementById('contacts-tbody').addEventListener('click', async function (e) {
        const btn = e.target.closest('[data-act]');
        if (!btn) return;
        const chat = btn.dataset.chat;
        const act = btn.dataset.act;
        if (act === 'profile') { A.go('profiles', { chat: chat }); return; }
        if (act === 'messages') { A.go('messages', { chat: chat }); return; }
        const cur = self.rows.find(function (c) { return c.chat_name === chat; });
        if (act === 'edit') { self.openEditor(cur); return; }
        if (act === 'delete') {
          A.confirm('删除联系人', '确定删除「' + A.esc(chat) + '」的档案吗？聊天记录会保留，同时把它从监听列表移出（重启机器人后彻底停止监听）。', '删除', async function () {
            try {
              const d = await A.api('/assistant/api/contacts/delete', { method: 'POST', body: { chat_name: chat } });
              A.toast(d.unlistened ? '已删除，并移出监听列表' : '已删除');
              await self.load();
            } catch (err) { A.toast(err.message, true); }
          });
        }
      });
    }
  };

  /* ---------------- 客户档案 ---------------- */
  A.pages.profiles = {
    rows: [], chat: '', keyword: '',
    async load(arg) {
      const d = await A.api('/assistant/api/contacts');
      this.rows = d.contacts || [];
      if (arg && arg.chat) this.chat = arg.chat;
      if (!this.chat && this.rows.length) this.chat = this.rows[0].chat_name;
      this.renderList();
      if (this.chat) await this.loadDetail(this.chat);
      else document.getElementById('profile-detail').innerHTML = '<div class="card">' + A.empty('还没有联系人') + '</div>';
    },
    renderList() {
      const kw = this.keyword.toLowerCase();
      const list = this.rows.filter(function (c) {
        return !kw || String(c.chat_name).toLowerCase().includes(kw) || String(c.remark || '').toLowerCase().includes(kw);
      });
      const box = document.getElementById('profile-list');
      if (!list.length) { box.innerHTML = A.empty('没有匹配的联系人'); return; }
      box.innerHTML = list.map((c) => {
        const active = c.chat_name === this.chat;
        return '<div class="chat-item' + (active ? ' active' : '') + '" data-chat="' + A.esc(c.chat_name) + '">' +
          A.avatar(c.chat_name) +
          '<div style="flex:1;min-width:0"><div class="nm">' + A.esc(c.chat_name) + '</div>' +
          '<div class="pv">' + A.esc(c.remark || (c.chat_type === 'group' ? '群聊' : '私聊')) + '</div></div></div>';
      }).join('');
    },
    async loadDetail(chat) {
      this.chat = chat;
      this.renderList();
      const d = await A.api('/assistant/api/profile?chat=' + encodeURIComponent(chat));
      const c = d.contact || {};
      const st = d.stats || {};
      const p = c.profile || {};
      const recent = (d.recent || []).map(function (m) {
        return '<div class="tl-item"><div class="tl-time">' + A.fmtSmart(m.ts) + ' · ' + (m.direction === 'out' ? '我' : A.esc(m.sender || chat)) + '</div>' +
          '<div class="tl-text">' + A.esc(m.content) + '</div></div>';
      }).join('');
      document.getElementById('profile-detail').innerHTML =
        '<div class="card"><div style="display:flex;align-items:center;gap:16px">' + A.avatar(chat, 'lg') +
        '<div style="flex:1"><div style="font-size:19px;font-weight:700">' + A.esc(chat) + '</div>' +
        '<div class="small muted" style="margin-top:6px">' + A.esc(c.wxid || '未记录微信号') + ' · ' + (c.chat_type === 'group' ? '群聊' : '私聊') + '</div>' +
        '<div class="chips" style="margin-top:10px">' + (c.tags || []).map(function (t) { return '<span class="tag">' + A.esc(t) + '</span>'; }).join('') + '</div></div>' +
        '<button class="btn btn-sm" id="profile-open-chat">查看聊天</button></div>' +
        '<div class="stat-grid" style="margin-top:20px">' +
        '<div class="stat-card"><div class="k">累计消息</div><div class="v">' + A.num(st.total) + '<small>条</small></div></div>' +
        '<div class="stat-card"><div class="k">对方发来</div><div class="v">' + A.num(st.in) + '<small>条</small></div></div>' +
        '<div class="stat-card"><div class="k">我方回复</div><div class="v">' + A.num(st.out) + '<small>条</small></div></div>' +
        '<div class="stat-card"><div class="k">待确认</div><div class="v">' + A.num(st.pending_todos) + '<small>条</small></div></div>' +
        '</div></div>' +
        '<div class="card"><div class="card-head"><div class="card-title">档案资料</div>' +
        '<button class="btn btn-sm btn-primary" id="profile-save">保存档案</button></div>' +
        '<div class="form-grid">' +
        '<div class="form-item"><label>备注</label><input class="input" id="p-remark" value="' + A.esc(c.remark || '') + '"></div>' +
        '<div class="form-item"><label>标签（逗号分隔）</label><input class="input" id="p-tags" value="' + A.esc((c.tags || []).join('，')) + '"></div>' +
        '<div class="form-item"><label>身份 / 背景</label><input class="input" id="p-role" value="' + A.esc(p.role || '') + '" placeholder="例如：明华建材 · 采购"></div>' +
        '<div class="form-item"><label>当前意向</label><input class="input" id="p-intent" value="' + A.esc(p.intent || '') + '" placeholder="例如：正在比价"></div>' +
        '<div class="form-item full"><label>跟进记录</label><textarea class="input" id="p-notes" rows="5" placeholder="记录沟通要点、下一步计划…">' + A.esc(p.notes || '') + '</textarea></div>' +
        '</div></div>' +
        '<div class="card"><div class="card-head"><div class="card-title">最近消息</div></div>' +
        (recent ? '<div class="timeline">' + recent + '</div>' : A.empty('还没有消息')) + '</div>';
    },
    init() {
      const self = this;
      document.getElementById('profile-list').addEventListener('click', function (e) {
        const item = e.target.closest('.chat-item');
        if (item) self.loadDetail(item.dataset.chat).catch(function (err) { A.toast(err.message, true); });
      });
      document.getElementById('profile-search').addEventListener('input', function (e) {
        self.keyword = e.target.value.trim();
        self.renderList();
      });
      document.getElementById('profile-refresh').addEventListener('click', function () {
        self.load().then(function () { A.toast('档案已刷新'); }).catch(function (err) { A.toast(err.message, true); });
      });
      document.getElementById('profile-detail').addEventListener('click', async function (e) {
        if (e.target.id === 'profile-open-chat') { A.go('messages', { chat: self.chat }); return; }
        if (e.target.id !== 'profile-save') return;
        try {
          const cur = (await A.api('/assistant/api/profile?chat=' + encodeURIComponent(self.chat))).contact || {};
          await A.api('/assistant/api/contacts', {
            method: 'POST',
            body: {
              chat_name: self.chat,
              remark: document.getElementById('p-remark').value.trim(),
              tags: document.getElementById('p-tags').value,
              profile: Object.assign({}, cur.profile || {}, {
                role: document.getElementById('p-role').value.trim(),
                intent: document.getElementById('p-intent').value.trim(),
                notes: document.getElementById('p-notes').value
              })
            }
          });
          A.toast('档案已保存');
          await self.load();
        } catch (err) { A.toast(err.message, true); }
      });
    }
  };

  /* ---------------- 语音通话 ---------------- */
  A.pages.calls = {
    async load() {
      const d = await A.api('/assistant/api/calls');
      document.getElementById('calls-note').innerHTML =
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 8h.01M11 12h1v4h1"/></svg>' +
        '<div>' + A.esc(d.note) + '</div>';
      const r = d.reminder || {};
      document.getElementById('calls-config').innerHTML =
        '<div class="card-head"><div class="card-title">提醒通话</div></div>' +
        '<div class="setting-row"><div class="info"><div class="nm">提醒功能</div><div class="ds">在「应用设置」里开关</div></div>' +
        '<span class="tag ' + (r.enabled ? 'tag-green' : '') + '">' + (r.enabled ? '已启用' : '已关闭') + '</span></div>' +
        '<div class="setting-row"><div class="info"><div class="nm">提醒改用语音通话</div><div class="ds">到点时直接拨语音，而不是发文字</div></div>' +
        '<span class="tag ' + (r.voice ? 'tag-green' : '') + '">' + (r.voice ? '已启用' : '已关闭') + '</span></div>';
      const calls = d.calls || [];
      document.getElementById('calls-list').innerHTML =
        '<div class="card-head"><div class="card-title">通话记录</div></div>' +
        (calls.length
          ? '<div class="table-wrap"><table><thead><tr><th>时间</th><th>联系人</th><th>方向</th><th>时长</th></tr></thead><tbody>' +
            calls.map(function (c) {
              return '<tr><td>' + A.fmtSmart(c.ts) + '</td><td>' + A.esc(c.chat_name) + '</td><td>' +
                (c.direction === 'out' ? '拨出' : '呼入') + '</td><td>' + A.wait(c.duration) + '</td></tr>';
            }).join('') + '</tbody></table></div>'
          : A.empty('还没有通话记录', '机器人拨出提醒通话后，这里会出现记录'));
    },
    init() {}
  };

  A.botAct = async function (action, label) {
    try {
      await A.api('/assistant/api/bot/' + action, { method: 'POST' });
      A.toast(label + '成功');
      setTimeout(function () { A.refreshOverview(); }, 1200);
    } catch (err) { A.toast(err.message, true); }
  };

  /* ---------------- 通用配置页（写 config.py） ---------------- */
  A.configPage = function (page, mount, hooks) {
    hooks = hooks || {};
    const esc = A.esc;
    return {
      groups: [], fields: [], original: {}, values: {},
      fieldMap() {
        const m = {};
        this.fields.forEach(function (f) { m[f.key] = f; });
        return m;
      },
      dirtyKeys() {
        const self = this;
        return this.fields.filter(function (f) {
          return !self.same(f, self.values[f.key], self.original[f.key]);
        }).map(function (f) { return f.key; });
      },
      same(f, a, b) {
        if (f.type === 'bool') return Boolean(a) === Boolean(b);
        if (f.type === 'list') return normList(a) === normList(b);
        if (f.type === 'int' || f.type === 'float') {
          if (String(a).trim() === '' && b == null) return true;
          return Number(a) === Number(b);
        }
        if (f.type === 'time') return normTime(f, a) === normTime(f, b);
        return String(a == null ? '' : a).trim() === String(b == null ? '' : b).trim();
      },
      async load() {
        const d = await A.api('/assistant/api/config/' + page);
        this.groups = d.groups || [];
        this.fields = [];
        const self = this;
        this.groups.forEach(function (g) { g.fields.forEach(function (f) { self.fields.push(f); }); });
        this.original = {};
        this.values = {};
        this.fields.forEach(function (f) {
          self.original[f.key] = f.value;
          self.values[f.key] = f.type === 'list' ? normList(f.value) : normTime(f, f.value);
        });
        this.render();
        if (hooks.afterLoad) await hooks.afterLoad(d, this);
      },
      controlHtml(f) {
        const v = this.values[f.key];
        const key = ' data-key="' + esc(f.key) + '"';
        if (f.type === 'bool') {
          return '<div class="switch' + (v ? ' on' : '') + '"' + key + '></div>';
        }
        if (f.type === 'textarea') {
          return '<textarea class="input cfg-wide" rows="3"' + key + ' placeholder="' +
            esc(f.placeholder || '') + '">' + esc(v == null ? '' : v) + '</textarea>';
        }
        if (f.type === 'secret') {
          return '<input class="input cfg-wide" type="password" autocomplete="new-password"' + key +
            ' value="' + esc(v == null ? '' : v) + '" placeholder="保持原样则不修改">';
        }
        if (f.type === 'choice') {
          return '<select class="input"' + key + '>' + (f.options || []).map(function (o) {
            return '<option value="' + esc(o) + '"' + (String(o) === String(v) ? ' selected' : '') +
              '>' + esc(o) + '</option>';
          }).join('') + '</select>';
        }
        if (f.type === 'int' || f.type === 'float') {
          return '<input class="input cfg-num" type="number" step="' + (f.type === 'float' ? '0.1' : '1') +
            '"' + (f.min != null ? ' min="' + f.min + '"' : '') + (f.max != null ? ' max="' + f.max + '"' : '') +
            key + ' value="' + esc(v == null ? '' : v) + '">';
        }
        if (f.type === 'time') {
          return '<input class="input cfg-time" type="time"' + key + ' value="' + esc(v == null ? '' : v) + '">';
        }
        return '<input class="input cfg-wide" type="text"' + key + ' value="' +
          esc(v == null ? '' : v) + '" placeholder="' + esc(f.placeholder || '') + '">';
      },
      rowHtml(f) {
        const desc = f.hint ? esc(f.hint) : '<span class="cfg-key">' + esc(f.key) + '</span>';
        return '<div class="setting-row"><div class="info"><div class="nm">' + esc(f.label) + '</div>' +
          '<div class="ds">' + desc + '</div></div>' + this.controlHtml(f) + '</div>';
      },
      render() {
        const self = this;
        document.getElementById(mount + '-groups').innerHTML = this.groups.map(function (g) {
          return '<div class="card"><div class="card-head"><div class="card-title">' + esc(g.title) + '</div>' +
            (g.hint ? '<div class="card-sub">' + esc(g.hint) + '</div>' : '') + '</div>' +
            g.fields.map(function (f) { return self.rowHtml(f); }).join('') + '</div>';
        }).join('');
        this.renderNote();
      },
      renderNote() {
        const dirty = this.dirtyKeys();
        const box = document.getElementById(mount + '-note');
        const save = document.getElementById(mount + '-save');
        save.disabled = !dirty.length;
        save.textContent = dirty.length ? '保存 ' + dirty.length + ' 项' : '保存';
        if (!dirty.length) { box.innerHTML = ''; return; }
        const names = dirty.map(function (k) { return '<b>' + esc(k) + '</b>'; }).join('、');
        box.innerHTML = '<div class="hint-block orange" style="margin-bottom:16px">' +
          '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 8v5"/><path d="M12 16.5v.5"/><circle cx="12" cy="12" r="9"/></svg>' +
          '<div>已改动 ' + names + '，还没保存。写在 config.py 里的配置' +
          '<b>保存后要重启机器人</b>才会生效。</div></div>';
      },
      async save() {
        const self = this;
        const dirty = this.dirtyKeys();
        if (!dirty.length) { A.toast('没有改动需要保存'); return; }
        const changed = {};
        dirty.forEach(function (k) {
          const f = self.fieldMap()[k];
          changed[k] = f.type === 'list' ? normList(self.values[k]) : self.values[k];
          if (f.type === 'time') changed[k] = String(changed[k]).replace(/^0(\d):/, '$1:');
        });
        const d = await A.api('/assistant/api/config/' + page, { method: 'POST', body: { values: changed } });
        A.toast(d.need_webui_restart
          ? '已写入 ' + d.updated.length + ' 项，重启 WebUI 后生效'
          : '已写入 ' + d.updated.length + ' 项，重启机器人才生效');
        await this.load();
        if (hooks.afterLoad) await hooks.afterLoad(await A.api('/assistant/api/config/' + page), this);
      },
      init() {
        const self = this;
        const box = document.getElementById(mount + '-groups');
        box.addEventListener('click', function (e) {
          const sw = e.target.closest('.switch');
          if (!sw) return;
          sw.classList.toggle('on');
          self.values[sw.dataset.key] = sw.classList.contains('on');
          self.renderNote();
        });
        box.addEventListener('input', function (e) {
          const el = e.target.closest('[data-key]');
          if (!el || el.classList.contains('switch')) return;
          const f = self.fieldMap()[el.dataset.key];
          self.values[el.dataset.key] = f && f.type === 'time' ? normTime(f, el.value) : el.value;
          self.renderNote();
        });
        box.addEventListener('change', function (e) {
          const el = e.target.closest('select[data-key]');
          if (!el) return;
          self.values[el.dataset.key] = el.value;
          self.renderNote();
        });
        document.getElementById(mount + '-save').addEventListener('click', function () {
          self.save().catch(function (err) { A.toast(err.message, true); });
        });
        document.getElementById(mount + '-reload').addEventListener('click', function () {
          self.load().then(function () { A.toast('已重新读取 config.py'); })
            .catch(function (err) { A.toast(err.message, true); });
        });
        const rb = document.getElementById(mount + '-restart');
        if (rb) rb.addEventListener('click', function () { A.botAct('restart', '重启'); });
        if (hooks.init) hooks.init(this);
      },
    };
  };
  function normTime(f, v) {
    if (f.type !== 'time') return v;
    const m = String(v == null ? '' : v).trim().match(/^(\d{1,2}):(\d{2})$/);
    return m ? (m[1].length < 2 ? '0' + m[1] : m[1]) + ':' + m[2] : String(v == null ? '' : v).trim();
  }
  function normList(v) {
    const arr = Array.isArray(v) ? v : String(v == null ? '' : v).replace(/，/g, ',').split(/[,，\s]+/);
    return arr.map(function (x) { return String(x).trim(); }).filter(Boolean).join(',');
  }

  /* ---------------- 启动 ---------------- */
  function boot() {
    bindShell();
    Object.keys(A.pages).forEach(function (k) {
      if (A.pages[k].init) A.pages[k].init();
      if (window.A2 && A2.pages && A2.pages[k] && A2.pages[k].init) A2.pages[k].init();
    });
    const hash = (location.hash || '').replace('#', '');
    A.go(A.pages[hash] ? hash : 'stats');
    A.refreshOverview();
    setInterval(A.refreshOverview, 5000);
    const msgPage = A.pages.messages;
    setInterval(function () {
      if (A.state.page !== 'messages' || document.hidden) return;
      Promise.resolve(msgPage.tick()).catch(function () { /* 静默刷新失败，等下一轮 */ });
    }, 4000);
    document.addEventListener('visibilitychange', function () {
      if (document.hidden || A.state.page !== 'messages') return;
      Promise.resolve(msgPage.tick()).catch(function () { /* 切回页面时刷新失败忽略 */ });
    });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
