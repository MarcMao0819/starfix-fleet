'use strict';

// 粘贴、拖进输入框的图片和文件。终端里的代理按路径读文件，所以先交给原生存进舰队文件夹，
// 发话时把路径接在正文后面。
(function (root) {
  const WORDS = {
    zh: { image: '[图片]', file: '[文件]', saving: '存着…', failed: '没存上', tooLarge: '太大了（25 MB 以内）', remove: '去掉' },
    en: { image: '[Image]', file: '[File]', saving: 'Saving…', failed: 'Not saved', tooLarge: 'Too large (25 MB max)', remove: 'Remove' },
  };
  const LIMIT = 25 * 1024 * 1024;

  function words(lang) { return WORDS[lang] || WORDS.zh; }

  function filesFrom(transfer) {
    if (!transfer) return [];
    const items = Array.from(transfer.items || []).filter((item) => item.kind === 'file');
    const files = items.map((item) => item.getAsFile()).filter(Boolean);
    return files.length ? files : Array.from(transfer.files || []);
  }

  // 正文在前，一行一个附件路径在后；只附存好了的。
  function compose(text, items, lang) {
    const w = words(lang);
    const lines = (items || []).filter((a) => a && a.path).map((a) => `${a.image ? w.image : w.file} ${a.path}`);
    return [String(text || '').trim(), lines.join('\n')].filter(Boolean).join('\n\n');
  }

  function base64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).replace(/^data:[^,]*,/, ''));
      reader.onerror = () => reject(reader.error);
      reader.readAsDataURL(file);
    });
  }

  let sequence = 0;

  function createTray({ input, well, post, lang = () => 'zh', onChange = () => {} }) {
    let items = [];
    const awaiting = new Map();
    const views = new Set();

    function paint({input, tray}) {
      const doc = input.ownerDocument;
      const w = words(lang());
      tray.hidden = items.length === 0;
      tray.replaceChildren(...items.map((a) => {
        const chip = doc.createElement('span');
        chip.className = `attach-chip${a.error ? ' failed' : ''}${a.path ? '' : ' saving'}`;
        if (a.image && a.preview) {
          const img = doc.createElement('img');
          img.src = a.preview;
          img.alt = '';
          chip.append(img);
        }
        const label = doc.createElement('span');
        label.className = 'attach-name';
        label.textContent = a.error ? `${a.name} · ${w[a.error] || w.failed}` : (a.path ? a.name : `${a.name} · ${w.saving}`);
        const x = doc.createElement('button');
        x.type = 'button';
        x.className = 'attach-x';
        x.textContent = '×';
        x.setAttribute('aria-label', `${w.remove} ${a.name}`);
        x.addEventListener('click', () => { drop(a.id); input.focus(); });
        chip.append(label, x);
        return chip;
      }));
    }

    // 只把用户增删附件算作编辑。重画、切换草稿和存盘回调不能改变草稿通道。
    function render(edited = false) {
      views.forEach(paint);
      onChange(edited);
    }

    function release(list) {
      for (const item of list) {
        awaiting.delete(item.id);
        if (item.preview) root.URL.revokeObjectURL(item.preview);
      }
      list.length = 0;
    }

    function drop(id) {
      const index = items.findIndex((a) => a.id === id);
      if (index >= 0) release(items.splice(index, 1));
      render(index >= 0);
    }

    async function add(files, ownerItems = items) {
      // Bind the whole selection before reading the first file asynchronously.
      const batch = Array.from(files, (file) => {
        const image = /^image\//.test(file.type || '');
        const item = {
          id: `att-${Date.now()}-${++sequence}`,
          name: file.name || (image ? 'image.png' : 'file'),
          image, path: '', error: file.size > LIMIT ? 'tooLarge' : '',
          preview: image && root && root.URL ? root.URL.createObjectURL(file) : '',
        };
        ownerItems.push(item);
        return { file, item };
      });
      render(items === ownerItems && batch.length > 0);
      for (const { file, item } of batch) {
        if (item.error || !ownerItems.includes(item)) continue;
        try {
          const data = await base64(file);
          if (!ownerItems.includes(item)) continue;
          awaiting.set(item.id, item);
          if (post({ type: 'saveAttachment', id: item.id, name: item.name, mime: file.type || '', data })) continue;
        } catch (_) { /* Show the failed save on its original chip. */ }
        awaiting.delete(item.id);
        item.error = 'failed';
        if (items === ownerItems) render();
      }
    }

    function mountView(input, well) {
      const tray = input.ownerDocument.createElement('div');
      tray.className = 'attach-tray';
      well.parentNode.insertBefore(tray, well);
      const view = {input, tray};
      views.add(view);
      paint(view);
      input.addEventListener('paste', (ev) => {
        const files = filesFrom(ev.clipboardData);
        if (!files.length) return;
        ev.preventDefault();
        add(files);
      });
      for (const target of [well, tray]) {
        target.addEventListener('dragover', (ev) => {
          if (!Array.from((ev.dataTransfer && ev.dataTransfer.types) || []).includes('Files')) return;
          ev.preventDefault();
          well.classList.add('dropping');
        });
        target.addEventListener('dragleave', (ev) => {
          const next = ev && ev.relatedTarget;
          if (next && ((typeof well.contains === 'function' && well.contains(next))
              || (typeof tray.contains === 'function' && tray.contains(next)))) return;
          well.classList.remove('dropping');
        });
        target.addEventListener('drop', (ev) => {
          well.classList.remove('dropping');
          const files = filesFrom(ev.dataTransfer);
          if (!files.length) return;
          ev.preventDefault();
          add(files);
        });
      }
      return view;
    }
    const primary = mountView(input, well);

    return {
      reserve(files) {
        for (const {id, name, mime} of files) {
          const item = {id, name, image: mime.startsWith('image/'), path: '', error: '', preview: ''};
          items.push(item);
          awaiting.set(id, item);
        }
        render(files.length > 0);
      },
      // 原生存好了（或没存上）：{ id, path, error? }
      receive(reply) {
        const item = reply && awaiting.get(reply.id);
        if (!item) return false;
        awaiting.delete(reply.id);
        item.path = reply.path || '';
        item.error = item.path ? '' : (reply.error || 'failed');
        render();
        return true;
      },
      saving() { return items.some((a) => !a.path && !a.error); },
      ready() { return items.filter((a) => a.path); },
      add,
      show(list) { items = list; render(); },
      release,
      clear() { release(items); render(); },
      relabel: render,
      element: primary.tray,
      mountView(input, well) {
        const view = mountView(input, well);
        return () => {
          views.delete(view);
          if (view.tray && typeof view.tray.remove === 'function') view.tray.remove();
          else if (view.tray && view.tray.parentNode && Array.isArray(view.tray.parentNode.children)) {
            const idx = view.tray.parentNode.children.indexOf(view.tray);
            if (idx >= 0) view.tray.parentNode.children.splice(idx, 1);
          }
        };
      },
    };
  }

  const api = { compose, filesFrom, createTray, LIMIT };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (root) root.FleetAttach = api;
})(typeof window !== 'undefined' ? window : null);
