// The sidebar has already resolved ownership, rank, manual order and collapse state.
(function (root) {
  function snapshot(container) {
    return [...container.querySelectorAll('.mrow[data-key]')].filter(row => row.dataset.key || row.dataset.id === '@unassigned').map(row => {
      const group = row.closest('.cap-cell'), lead = row.classList.contains('lead');
      const parent = group?.parentElement?.closest('.cap-cell');
      const visible = (!parent || parent.classList.contains('open')) && (lead || !group || group.classList.contains('open'));
      return {key:row.dataset.key || row.dataset.id, groupOnly:!row.dataset.key, group:group?.dataset.cap || '', parent:parent?.dataset.cap, lead, visible,
        ...(row.dataset.depth === undefined ? {} : {
          depth:Number(row.dataset.depth), expandable:lead && row.hasAttribute('aria-expanded'),
        }),
        open:group?.classList.contains('open') || false, name:row.dataset.key ? row.dataset.name : row.querySelector('.mn')?.textContent, state:row.classList[1],
        selected:row.classList.contains('selected'), draft:!!row.querySelector('.draft-dot'),
        seatLabel:row.querySelector('.rail-seat:not(.legacy-seat)')?.textContent,
        label:row.textContent, title:row.title || '', vendor:row.dataset.displayVendor, need:group?.querySelector('.cap-need')?.className || '',
        avatar:row.querySelector('svg')?.getAttribute('aria-label') || ''};
    });
  }

  function mirror(actions) {
    let popup, add, peerGroup, stamp, observer, receipt, overflow = [], lastRows = [];
    function fit() {
      if (!popup || popup.closed) return;
      const doc = popup.document, body = doc.body;
      const list = body.querySelector('.dock-groups'), more = body.querySelector('.dock-more');
      if (!list || !more) return;
      const vertical = body.classList.contains('vertical');
      const rows = [...list.querySelectorAll('.mrow')];
      for (const row of rows) row.hidden = false;
      more.hidden = true; overflow = [];
      const limit = vertical ? list.clientHeight : list.clientWidth;
      if (limit <= 0) return;
      if ((vertical ? list.scrollHeight : list.scrollWidth) <= limit + 1) return;
      more.hidden = false;
      const bounds = list.getBoundingClientRect();
      for (const row of rows) {
        const rect = row.getBoundingClientRect();
        if ((vertical ? rect.bottom > bounds.bottom + 1 : rect.right > bounds.right + 1) || overflow.length) overflow.push(row.dataset.key || row.dataset.id);
      }
      const hidden = new Set(overflow);
      for (const row of rows) row.hidden = hidden.has(row.dataset.key || row.dataset.id);
      more.textContent = '+' + overflow.length;
      const notice = receipt && hidden.has(receipt.key) ? receipt.feedback : '';
      more.title = notice;
      if (notice) more.textContent = notice;
      const en = (doc.documentElement.lang || '').toLowerCase().startsWith('en');
      more.setAttribute('aria-label', [en ? `${overflow.length} more members` : '其余 ' + overflow.length + ' 位成员', notice].filter(Boolean).join(' · '));
    }
    function paint(source, rows, side, feedback) {
      if (!popup || popup.closed) {
        popup = actions.popup();
        if (!popup) return;
        const doc = popup.document;
        const header = doc.createElement('div'), list = doc.createElement('div'), more = doc.createElement('button');
        header.className = 'dock-header';
        list.className = 'dock-groups'; more.className = 'dock-more'; more.type = 'button';
        more.onclick = () => actions.menu({memberOverflow:overflow});
        add = doc.createElement('button'); add.className = 'dock-member-add'; add.type = 'button'; add.textContent = '+';
        add.onclick = () => actions.menu({memberOperation:'create'});
        peerGroup = doc.createElement('section');
        peerGroup.className = 'peer-chat-group';
        peerGroup.hidden = true;
        doc.body.replaceChildren(header, list, more, peerGroup, add);
        list.onclick = event => {
          const row = event.target.closest('.mrow');
          if (!row) return;
          if (row.dataset.key && event.target.closest('.member-close')) {
            actions.menu({memberOperation:'close',key:row.dataset.key}); return;
          }
          if (!row.dataset.key || event.target.closest('.cap-chev')) actions.toggle(row.dataset.key || row.dataset.id);
          else actions.pick(row.dataset.key);
        };
        list.onkeydown = event => {
          if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); event.target.click(); }
        };
        list.oncontextmenu = event => {
          event.preventDefault(); actions.menu({memberMenu:event.target.closest('.mrow')?.dataset.key || ''});
        };
        observer = new ResizeObserver(fit); observer.observe(doc.body);
        popup.addEventListener('resize', fit);
        stamp = '';
      }
      const lang = source.ownerDocument.documentElement.lang || '';
      lastRows = Array.isArray(rows) ? rows : [];
      const key = JSON.stringify([rows,side,feedback,lang,actions.peerStamp?.()]);
      if (key === stamp) return;
      stamp = key; receipt = feedback;
      const doc = popup.document;
      add.title = lang.toLowerCase().startsWith('en') ? 'Add member' : '新增成员';
      add.setAttribute('aria-label',add.title);
      add.textContent = side === 'left' || side === 'right' ? add.title : '+';
      const header = doc.body.querySelector('.dock-header');
      const list = doc.body.querySelector('.dock-groups');
      const vertical = side === 'left' || side === 'right';
      doc.body.dataset.side = side;
      doc.body.classList.toggle('vertical', vertical);
      if (header) {
        const pulseCount = Number(source.ownerDocument?.querySelector('#pulse button[data-jump="working"] b')?.textContent);
        const working = Number.isFinite(pulseCount) && pulseCount >= 0
          ? pulseCount
          : rows.filter(row => row.state === 'working').length;
        const english = lang.toLowerCase().startsWith('en');
        header.hidden = !vertical || !rows.length;
        header.classList.toggle('is-working', working > 0);
        header.replaceChildren();
        if (!header.hidden) {
          const dot = doc.createElement('i'); dot.className = 'dot'; dot.setAttribute('aria-hidden', 'true');
          const text = doc.createElement('span');
          const count = rows.filter(row => !row.groupOnly).length;
          text.textContent = working > 0
            ? (english ? `${working} working` : `${working} 位在干活`)
            : (english ? `${count} members` : `${count} 位成员`);
          header.append(dot, text);
        }
      }
      const groupsWithCrew = new Set(rows.filter(row => row.group && !row.lead).map(row => row.group));
      const originals = new Map([...source.querySelectorAll('.mrow')].map(row => [row.dataset.key || row.dataset.id,row]));
      let group, groupID;
      list.replaceChildren();
      for (const item of rows.filter(row => row.visible)) {
        if (!group || item.group !== groupID) {
          group = doc.createElement('div'); group.className = 'dock-group';
          groupID = group.dataset.group = item.group; list.append(group);
        }
        const row = doc.importNode(originals.get(item.key), true);
        row.draggable = false; row.tabIndex = 0; row.setAttribute('role','button');
        row.toggleAttribute('data-subordinate',!!item.group && !item.lead);
        if (item.title) row.title = item.title;
        const subtitle = row.querySelector('.ms');
        if (subtitle) {
          if (feedback?.key === item.key) {
            subtitle.textContent = feedback.feedback;
            delete subtitle.dataset.state;
            subtitle.classList.add('is-feedback');
          } else {
            const statusText = (subtitle.querySelector('.ms-st')?.textContent
              || (subtitle.firstChild?.nodeType === 3 ? subtitle.firstChild.textContent : '')).trim();
            subtitle.replaceChildren();
            if (statusText) {
              const st = doc.createElement('span');
              st.className = 'ms-st';
              st.textContent = statusText;
              subtitle.append(st);
            }
            if (item.vendor) {
              const vendor = doc.createElement('span');
              vendor.className = 'mx';
              vendor.textContent = (statusText ? ' · ' : '') + item.vendor;
              subtitle.append(vendor);
            }
            subtitle.title = item.title || [statusText, item.vendor].filter(Boolean).join(' · ');
          }
        }
        const chevron = row.querySelector('.cap-chev');
        if (chevron) {
          if (!groupsWithCrew.has(item.group) && !rows.some(row => row.parent === item.group)) {
            chevron.style.visibility = 'hidden';
            chevron.style.pointerEvents = 'none';
            chevron.setAttribute('aria-hidden', 'true');
          } else {
            chevron.style.visibility = '';
            chevron.style.pointerEvents = '';
            chevron.tabIndex = 0; chevron.setAttribute('role','button'); chevron.removeAttribute('aria-hidden');
            const en = (doc.documentElement.lang || '').toLowerCase().startsWith('en');
            chevron.setAttribute('aria-label', item.open ? (en ? 'Collapse group' : '收起成员组') : (en ? 'Expand group' : '展开成员组'));
          }
        }
        group.append(row);
      }
      actions.peerGroup?.(peerGroup);
      fit();
      popup.requestAnimationFrame?.(fit);
    }
    // 纸飞机的落点：优先成员本人头像；人在合着的格子里回落他舰长头像；被挤进「+N」回落「+N」钮。
    function spot(key) {
      if (!popup || popup.closed || !key) return null;
      const rows = [...popup.document.querySelectorAll('.mrow')];
      const findRow = (k) => rows.find(node => node.dataset.key === k && !node.hidden);
      const pack = (el) => {
        const rect = el?.getBoundingClientRect();
        if (!rect || rect.width <= 0 || rect.height <= 0) return null;
        return { x: rect.left, y: rect.top, width: rect.width, height: rect.height, viewportWidth: popup.innerWidth || 0 };
      };
      const item = lastRows.find(r => r.key === key);
      // Use the first visible representative. A visible row that overflows the
      // viewport is represented by +N even when its parent still fits.
      for (const id of [key, item && !item.lead && item.group, item?.parent].filter(Boolean)) {
        const row = findRow(id);
        if (row) return pack(row.querySelector('.av-wrap') || row);
        if (overflow.includes(id)) {
          const more = popup.document.querySelector('.dock-more');
          return more && !more.hidden ? pack(more) : null;
        }
      }
      return null;
    }
    // Measure in the member popup: the main client can be covered and its rAF suspended.
    function stableSpot(key, geometry) {
      const bar = popup;
      return new Promise(resolve => {
        if (!bar || bar.closed) return resolve(null);
        let previous, done = false;
        const finish = value => { done = true; clearTimeout(timer); resolve(value); };
        const timer = setTimeout(() => finish(null), 900);
        function sample() {
          if (done) return;
          if (bar !== popup || bar.closed) return finish(null);
          fit();
          const chip = spot(key), w = bar.innerWidth, h = bar.innerHeight;
          const rect = geometry?.();
          const matches = !rect || Math.abs(h * rect[2] / w - rect[3]) <= 2;
          const signature = JSON.stringify([chip, w, h, rect]);
          if (matches && previous === signature) return finish(chip);
          previous = signature;
          bar.requestAnimationFrame(sample);
        }
        bar.requestAnimationFrame(sample);
      });
    }
    return {
      paint, spot, stableSpot, toggle: actions.toggle,
      close() {
        observer?.disconnect(); observer = null;
        if (popup) {
          popup.removeEventListener?.('resize', fit);
          const body = popup.document?.body;
          const list = body?.querySelector?.('.dock-groups');
          const more = body?.querySelector?.('.dock-more');
          if (list) list.onclick = list.onkeydown = list.oncontextmenu = null;
          if (more) more.onclick = null;
          root.FleetModules?.releaseDockPopup?.(popup);
          popup.close();
          popup = add = peerGroup = null;
        }
        stamp = ''; receipt = null; overflow = []; lastRows = [];
      },
    };
  }
  root.SidebarMembers = {snapshot,mirror};
})(window);
