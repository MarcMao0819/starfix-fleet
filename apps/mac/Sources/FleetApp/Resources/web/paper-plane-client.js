'use strict';

// 把纸飞机接到主窗口：哪句话从哪个输入框起飞、落到谁的头像上、拽回来找谁撤。
// 画面在 paper-plane.js；这里只管跟 Starfix 自己的东西对接。浮在桌面上的输入框另接。
// 书记、别的舰长用脚本发给成员的话（看板随对话记录一起捎来）也飞：从发话人的头像起飞，绕着目标那一行。
(function (root) {
  function connect(api) {
    const P = root.PaperPlane;
    const waits = new Map();     // 撤回发给原生了，在等回话
    const backs = new Map();     // 撤回来以后原文放回哪个草稿
    const leaving = new Map();   // 送达了，问原生接不接（飞进屏幕边的成员栏），在等回话
    const seenStage = new Map();
    let holds = 0, release = null;
    let mainCovered = false;
    let lastFocus = 'main';      // 'main' | 'desk'：主窗口与桌面浮窗同在屏幕上时，跟用户眼前那一套
    let deskMode = '';           // '' | 'none' | 'composer' | 'orb' | 'tucked'（原生通过 planeSurface 同步）
    let dockSide = 'top';
    let layout = null;
    const placements = new Map();

    const mainVisible = () => !mainCovered && !root.document?.hidden;
    const deskOn = () => Boolean(root.FleetModules?.composerOnDesktop?.());
    const deskVisible = () => deskOn() && deskMode !== 'tucked' && deskMode !== 'none';
    const deskIsOrb = (popup) => (deskMode ? deskMode === 'orb' : Boolean(popup && popup.innerWidth > 0 && popup.innerWidth <= 220));
    const useDeskForFeed = () => deskVisible() && (!mainVisible() || lastFocus !== 'main');

    // 落地前问原生接不接（飞到这个窗口外面的成员栏、成员条去），等它回话。
    const ask = (plane, more) => {
      if (!api.post({ type: 'planeLand', id: plane.id, key: plane.to, ...more })) return false;
      return new Promise((resolve) => {
        const timer = setTimeout(() => { leaving.delete(plane.id); resolve(false); }, 700);
        leaving.set(plane.id, { resolve, timer });
      });
    };
    const shared = {
      settings: () => ({ planes: api.features().sendPlanes !== false, missiles: api.features().planeDuels !== false }),
      reduced: api.reduced,
      label: api.label,
      // 提示牌上写名字：先看左栏那行的名字，再看名册。
      name: (key) => (api.name ? api.name(key) : '') || (api.member(key) || {}).name || key || '',
      // 点一下飞机：切到收话人的聊天。主窗口还是外置聊天窗由 client.html 那边定。
      openChat: (plane) => { if (plane && plane.to && api.openChat) api.openChat(plane.to, plane); },
      recallable(plane, queue) {
        if (plane.guest) return { ok: false, reason: '这句不是从这里发的，谁发的谁追回' };
        const member = api.member(plane.to) || {};
        const boardRow = root.Fleet?.state?.board?.members?.find?.(m => m?.key === plane.to);
        const vendor = root.Fleet?.shownVendor?.(boardRow) || root.Fleet?.shownVendor?.(member) || member.vendor;
        return P.recallRule({
          status: plane.status, vendor, backend: member.backend,
          newest: queue.length > 0 && queue[queue.length - 1].id === plane.id,
        });
      },
      recall(plane) {
        return new Promise((resolve) => {
          if (!api.post({ type: 'recallQueued', id: plane.id })) { resolve({ status: 'failed' }); return; }
          const timer = setTimeout(() => {
            waits.delete(plane.id);
            resolve({ status: 'failed', reason: '等了半分钟没有回音，这句可能还在排队' });
          }, 30000);
          waits.set(plane.id, { resolve, timer });
        });
      },
      onRecalled(plane, text) {
        const back = backs.get(plane.id);
        backs.delete(plane.id);
        api.recalled(plane.id, text, back);
      },
      onLanded: (plane) => backs.delete(plane.id),
      onFailed: (plane) => backs.delete(plane.id),
    };

    // 看得见 = 还挂在页面上、有框、量出来有面积。display:none 的成员行、折起来压成零尺寸的头像、脱了 DOM 的都不算：
    // 拿它们当落点或圈心，getBoundingClientRect 是 {0,0,0,0}，飞机会钉死在窗口左上角。
    const shown = (el) => {
      if (!el || !el.isConnected || !el.getClientRects || !el.getClientRects().length) return null;
      const rect = el.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0 ? el : null;
    };
    const avatarOf = (key) => shown(api.row(key)?.querySelector?.('.av-wrap'));
    // 自己那一行看不见（在合着的格子里）：沿名册里的 captain 往上找第一个看得见的上级，最多八层，防着名册绕圈。
    const climb = (key, pick) => {
      const tried = new Set([key]);
      let member = api.member(key);
      for (let hops = 0; member?.captain && member.captain !== member.key && hops < 8 && !tried.has(member.captain); hops += 1) {
        tried.add(member.captain);
        const el = pick(member.captain);
        if (el) return el;
        member = api.member(member.captain);
      }
      return null;
    };
    // 它所在格子、再往外一层层格子，领头的那一行：合着的格子只有领头那一行看得见。
    const leadRow = (key) => {
      for (let cell = api.row(key)?.closest?.('.cap-cell'), hops = 0; cell && hops < 8; hops += 1, cell = cell.parentElement?.closest?.('.cap-cell')) {
        const el = shown(cell.querySelector('.mrow'));
        if (el) return el;
      }
      return null;
    };
    // 某个人的头像：自己的 → 上级的 → 格子领头的。某个人那一行（绕着飞用）：自己的 → 上级的 → 格子领头的。
    const avatar = (key) => avatarOf(key) || climb(key, avatarOf) || shown(leadRow(key)?.querySelector?.('.av-wrap')) || leadRow(key);
    const seatRow = (key) => shown(api.row(key)) || climb(key, (k) => shown(api.row(k))) || leadRow(key);

    const planes = P.create({
      ...shared,
      resolveAnchor: (plane) => (plane.guest ? seatRow(plane.to) : null),
      // 只在输入框所在的那一栏里飞，不飞到左栏和窗口外面去。
      bounds: (anchor) => { const column = anchor.closest('.chat-column, .rail'); return column ? column.getBoundingClientRect() : null; },
      // 落点优先级：成员自己的头像 → 合着的格子退回看得见的舰长／副舰长头像 → 可见的主窗口输入框发送钮 → 不飞。
      // 绝不交出藏起来的元素：它量出来是 {0,0,0,0}，飞机会钉到窗口左上角。
      target(key) {
        const row = api.row(key);
        if (row && (!api.rail || shown(api.rail))) {
          const el = avatar(key);
          if (el) {
            return {
              el,
              reveal() {
                const undo = api.reveal(row);
                if (holds === 0) release = undo;
                holds += 1;
              },
              release() {
                holds = Math.max(0, holds - 1);
                if (holds === 0 && release) { release(); release = null; }
              },
            };
          }
        }
        if (!mainVisible()) return null;
        const doc = root.document;
        const fallback = shown(doc?.querySelector?.('#memberComposer .send-btn')) || shown(doc?.querySelector?.('#sayComposer .send-btn'));
        return fallback ? { el: fallback } : null;
      },
      // 送达的那架先问原生：屏幕边的成员栏开着（且输入框未拆到桌面）就由它接走；不接就落在左栏。别处发来的只落左栏。
      handoff: (plane) => (plane.guest || deskOn() ? false : ask(plane)),
    });

    // 浮在桌面上的输入框：飞机画在罩着它的一层透明小窗里（原生摆位置，四边各大出一圈，点击照常穿过去）。
    // 落地优先级：停靠成员栏头像（含折叠组舰长 / +N）→ 输入框（含圆图标）→ 不飞。
    let float = null;
    function syncOrbClass() {
      if (!float || float.popup.closed) return;
      float.popup.document?.documentElement?.classList?.toggle?.('is-orb', deskIsOrb(float.popup));
    }
    // Native rectangles are in points relative to the overlay's top left. Each popup
    // has its own CSS viewport (including at non-default page zoom).
    function overlayScale() { return float.popup.innerWidth / layout.width; }
    function syncBox() {
      if (!float || !layout || !float.popup.innerWidth) return;
      const [x, y, w, h] = layout.composer.map(v => v * overlayScale());
      Object.assign(float.box.style, {
        inset: 'auto', left: `${x}px`, top: `${y}px`, width: `${w}px`, height: `${h}px`,
      });
      Object.assign(float.target.style, { left: `${x + w / 2}px`, top: `${y + h / 2}px` });
    }
    function watchChat() {
      if (!float) return;
      const host = layout?.chat && root.FleetModules.all('.module-pop[data-module="member"] #memberContent')[0];
      if (float.chat === host) return;
      float.unwatchChat?.();
      float.chat = host;
      if (!host) return;
      const win = host.ownerDocument.defaultView;
      const refresh = () => float?.planes.refreshQueueParking();
      const observer = new win.MutationObserver(records => {
        // Elapsed time replaces text inside the activity line every second.
        if (records.some(({target, type}) => type === 'attributes' ||
            !(target.nodeType === 1 ? target : target.parentElement)?.closest('#chatWorking'))) refresh();
      });
      observer.observe(host, { childList: true, subtree: true, characterData: true, attributes: true,
        attributeFilter: ['hidden', 'data-delivery-status', 'data-delivery-id'] });
      host.addEventListener('scroll', refresh, true);
      win.addEventListener('resize', refresh);
      float.unwatchChat = () => {
        observer.disconnect();
        host.removeEventListener('scroll', refresh, true);
        win.removeEventListener('resize', refresh);
      };
    }
    function queueParking(plane, queue) {
      if (!layout?.chat || deskIsOrb(float.popup) || api.recipient() !== plane.to ||
          !root.FleetModules.memberChatExpanded()) return null;
      watchChat();
      const transcript = float.chat?.querySelector('#memberTranscript');
      if (!transcript?.clientHeight) return null;
      const rows = [...transcript.querySelectorAll('.chat-user')];
      let row = rows.find(el => el.dataset.deliveryId === plane.id || el.dataset.messageId === plane.id);
      if (!row && queue.filter(other => other.text === plane.text).length === 1) {
        const matches = rows.filter(el => !el.dataset.deliveryId && el.dataset.text === plane.text && el.querySelector('.chat-queued'));
        if (matches.length === 1) row = matches[0];
      }
      const bubble = row?.querySelector('.chat-bubble')?.getBoundingClientRect();
      if (!bubble) return null;
      const [x, y, width] = layout.chat;
      const scale = width / transcript.ownerDocument.defaultView.innerWidth;
      const panelScale = overlayScale();
      const bounds = transcript.getBoundingClientRect();
      const working = transcript.querySelector('#chatWorking:not([hidden])')?.getBoundingClientRect();
      const clearance = 24 / (scale * panelScale);
      // Follow this row out of view when it scrolls underneath the sticky activity line.
      const first = Math.max(bubble.top, bounds.top + clearance);
      const last = Math.min(bubble.bottom, Math.min(bounds.bottom, working?.top ?? Infinity) - clearance);
      if (first > last) return { x: -64, y: -64 };
      const center = Math.max(first, Math.min(last, bubble.top + bubble.height / 2));
      return { x: (x + bubble.left * scale) * panelScale - 26, y: (y + center * scale) * panelScale };
    }
    function syncGun(input) {
      if (!float || float.popup.closed || deskIsOrb(float.popup)) return;
      const btn = input?.closest?.('.composer')?.querySelector?.('.send-btn');
      if (!btn || btn.ownerDocument === root.document || typeof btn.getBoundingClientRect !== 'function') return;
      const r = btn.getBoundingClientRect();
      if (!(r.width > 0 && r.height > 0)) return;
      const [x, y, w] = layout ? layout.composer.map(v => v * overlayScale()) : [64, 64, 0];
      const scale = w && btn.ownerDocument.defaultView?.innerWidth ? w / btn.ownerDocument.defaultView.innerWidth : 1;
      float.gun.style.left = `${x + (r.left + r.width / 2) * scale}px`;
      float.gun.style.top = `${y + (r.top + r.height / 2) * scale}px`;
      float.gun.style.right = 'auto';
      float.gun.style.bottom = 'auto';
      float.gun.style.transform = 'translate(-50%,-50%)';
    }
    function deskFrom(senderKey, chip = api.chip(senderKey || api.secretary())) {
      if (!float || float.popup.closed) return null;
      if (deskIsOrb(float.popup)) return float.guest;
      const rect = float.box.getBoundingClientRect?.();
      const bx = rect && rect.width > 0 ? rect.left : 64;
      const by = rect && rect.height > 0 ? rect.top : 64;
      const bw = rect && rect.width > 0 ? rect.width : Math.max(120, (float.popup.innerWidth || 608) - 128);
      const bh = rect && rect.height > 0 ? rect.height : Math.max(60, (float.popup.innerHeight || 242) - 128);
      const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
      let x = bx + 20, y = by + 12;
      if (chip && chip.width > 0) {
        const cx = chip.x + chip.width / 2, cy = chip.y + chip.height / 2;
        if (layout?.members && chip.viewportWidth > 0) {
          const [mx, my, mw] = layout.members;
          const scale = mw / chip.viewportWidth;
          x = (mx + cx * scale) * overlayScale();
          y = (my + cy * scale) * overlayScale();
        } else if (!layout && (dockSide === 'top' || dockSide === 'bottom')) {
          x = bx + clamp(cx, 12, bw - 12);
          y = dockSide === 'top' ? by : by + bh;
        }
      }
      float.guest.style.left = `${Math.round(x * 10) / 10}px`;
      float.guest.style.top = `${Math.round(y * 10) / 10}px`;
      float.guest.style.right = 'auto';
      float.guest.style.bottom = 'auto';
      float.guest.style.transform = 'translate(-50%,-50%)';
      return float.guest;
    }
    function releaseFloat() {
      if (!float) return;
      const current = float;
      float = null;
      current.unwatchChat?.();
      current.planes.clear();
      root.FleetModules?.dockMessage?.({ planes: false });
      if (current.onResize) current.popup.removeEventListener?.('resize', current.onResize);
      if (current.onPageHide) current.popup.removeEventListener?.('pagehide', current.onPageHide);
      try { delete current.popup.__planeNear; } catch {}
      try { delete current.popup.__planePointerLeft; } catch {}
      root.FleetModules?.releaseDockPopup?.(current.popup);
      if (!current.popup.closed) current.popup.close();
    }
    function overlay() {
      const modules = root.FleetModules;
      if (!modules || !modules.composerOnDesktop || !modules.composerOnDesktop()) {
        releaseFloat();
        return null;
      }
      if (float && !float.popup.closed) return float;
      if (float) releaseFloat();
      const popup = modules.dockPopup('planes');
      if (!popup) return null;
      // 这层窗比输入框四边各大出 64 点（跟原生 PlaneOverlay.margin 一致）：中间那块就是输入框的位置，飞机绕着它飞；
      // 发送钮由真实输入框位置同步，收成圆图标时切到正中。
      const doc = popup.document;
      const style = doc.createElement('style');
      style.textContent =
        '.is-orb .pp-float-box{border-radius:50% !important}' +
        '.is-orb .pp-float-gun,.is-orb .pp-float-guest,.is-orb .pp-float-target{left:50% !important;top:50% !important;right:auto !important;bottom:auto !important;transform:translate(-50%,-50%) !important}' +
        '@media (max-width:220px){.pp-float-box{border-radius:50% !important}.pp-float-gun,.pp-float-guest,.pp-float-target{left:50% !important;top:50% !important;right:auto !important;bottom:auto !important;transform:translate(-50%,-50%) !important}}';
      doc.head.appendChild(style);
      const box = doc.createElement('div'), gun = doc.createElement('div');
      const guest = doc.createElement('div'), targetEl = doc.createElement('div');
      doc.documentElement.style.background = doc.body.style.background = 'transparent';
      doc.body.style.cssText += ';margin:0;overflow:hidden';
      box.className = 'pp-float-box';
      gun.className = 'pp-float-gun';
      guest.className = 'pp-float-guest';
      targetEl.className = 'pp-float-target';
      box.style.cssText = 'position:fixed;inset:64px;border-radius:18px;pointer-events:none';
      gun.style.cssText = 'position:fixed;right:86px;bottom:84px;width:2px;height:2px;pointer-events:none';
      guest.style.cssText = 'position:fixed;left:84px;top:76px;width:2px;height:2px;pointer-events:none';
      targetEl.style.cssText = 'position:fixed;left:50%;top:50%;width:32px;height:32px;transform:translate(-50%,-50%);border-radius:50%;pointer-events:none';
      doc.body.replaceChildren(box, gun, guest, targetEl);
      function placedChip(id, key) {
        const measure = () => api.stableChip(key, () => layout?.members);
        if (!layout) return measure();
        // The acknowledgement follows the preceding show/layout messages on this bridge.
        return new Promise(resolve => {
          const finish = ready => {
            clearTimeout(timer);
            placements.delete(id);
            resolve(ready && float?.popup === popup ? measure() : null);
          };
          const timer = setTimeout(() => finish(false), 900);
          placements.set(id, finish);
          modules.dockMessage({ planeMeasure: id });
        });
      }
      const deskPlanes = P.create({
        ...shared,
        document: doc,
        queueParking,
        bounds() {
          if (!layout?.flightBounds) return null;
          const [left, top, width, height] = layout.flightBounds.map(v => v * overlayScale());
          return { left, top, right: left + width, bottom: top + height };
        },
        // 那层小窗平时不接鼠标。有飞机时原生盯着鼠标，凑到能点的飞机边上（问下面这个函数）才接，拽完再放开。
        onActive: (on) => modules.dockMessage({ planes: on }),
        // Creating the first plane wakes the previously hidden native overlay. Measure
        // after it has been placed so WebKit can actually draw the departure leg.
        prepareTakeoff(plane, from) {
          if (from !== guest || deskIsOrb(popup)) return null;
          const sender = plane.sender || api.secretary();
          const visibleFrame = new Promise(resolve => {
            const timeout = setTimeout(resolve, 900);
            popup.requestAnimationFrame(() => { clearTimeout(timeout); resolve(); });
          });
          return Promise.all([placedChip(plane.id, sender), visibleFrame]).then(([chip]) => {
            if (float?.popup !== popup) return null;
            const r = deskFrom(sender, chip).getBoundingClientRect();
            return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
          });
        },
        target: () => (deskVisible() ? { el: targetEl } : null),
        handoff(plane) {
          if (!deskVisible()) return false;
          if (deskIsOrb(popup)) return ask(plane, { view: 'composer' });
          if (!api.dockLand(plane.to)) return false;
          const land = chip => chip && float?.popup === popup && deskVisible()
            ? ask(plane, { view: 'composer', chip }) : false;
          return placedChip(plane.id, plane.to).then(land);
        },
      });
      const onResize = () => {
        if (!float || float.popup !== popup || popup.closed) return;
        syncBox();
        syncOrbClass();
        deskPlanes.refresh();
      };
      const onPageHide = () => {
        if (float?.popup === popup) releaseFloat();
      };
      popup.addEventListener?.('resize', onResize);
      popup.addEventListener?.('pagehide', onPageHide);
      float = { popup, box, gun, guest, target: targetEl, planes: deskPlanes, onResize, onPageHide };
      syncBox();
      syncOrbClass();
      deskPlanes.setCovered(deskMode === 'tucked' || deskMode === 'none');
      popup.__planeNear = (x, y) => Boolean(float && float.popup === popup && float.planes.near({ x, y }));
      popup.__planePointerLeft = () => { if (float && float.popup === popup) float.planes.pointerLeft(); };
      return float;
    }
    const fleets = () => (float ? [planes, float.planes] : [planes]);

    const sender = (key) => avatar(key) || avatar(api.secretary());
    let cursor = '';
    const pulled = new Set();   // 按上键拖回输入框之后又发出去：飞机已经被打下来，送达时再飞一架落下去
    // 左栏滚动、格子开合、名册重排：行挪了位置，绕着它飞的跟过去。
    let moved = 0;
    const follow = () => {
      if (moved || !planes.stats().planes) return;
      moved = root.requestAnimationFrame(() => { moved = 0; planes.refresh(); });
    };
    if (api.rail) {
      api.rail.addEventListener('scroll', follow, { passive: true });
      api.rail.addEventListener('transitionend', follow);
      new root.MutationObserver(follow).observe(api.rail, { childList: true, subtree: true, attributes: true, attributeFilter: ['class'] });
    }

    function launchFeedEvent(sent, guest) {
      if (useDeskForFeed()) {
        const desk = overlay();
        if (desk && desk.planes.launch(sent.id, {
          anchor: desk.box, from: deskFrom(sent.from), home: desk.box, to: sent.to, text: sent.text || '',
          cursor: api.cursor(sent.to), guest, sender: sent.from || '',
        })) desk.planes.status(sent.id, sent.status);
        return;
      }
      if (!mainVisible()) return;
      // 人在合着的格子里：绕着他舰长那一行飞（套在合着的副格子里就再往上找看得见的那一行），落的时候再拉开。
      const seat = seatRow(sent.to);
      if (seat && planes.launch(sent.id, {
        anchor: seat, from: sender(sent.from), to: sent.to, text: sent.text || '',
        cursor: api.cursor(sent.to), guest, sender: sent.from || '',
      })) planes.status(sent.id, sent.status);
    }

    return {
      // 看板每次回对话记录时捎上脚本发话的记录；游标是它上次给的。
      withFeed: (url) => (url && api.features().sendPlanes !== false ? url + '&sends_after=' + cursor : url),
      feed(batch) {
        if (!batch) return;
        cursor = /^\d{1,20}$/.test(batch.after) ? batch.after : cursor;
        const stageFields = (event) => (
          event && ['queued', 'written', 'delivered', 'unconfirmed'].includes(event.stage)
            ? { stage: event.stage, evidence: event.evidence || '', queue: event.queue || '' }
            : null
        );
        const applyStage = (id, fields) => {
          if (!fields) return;
          for (const fleet of fleets()) fleet.noteStage?.(id, fields);
        };
        for (const event of batch.events || []) {
          const sent = event.local && event.status === 'queued' ? { ...event, status: 'queued-local' } : event;
          const delivered = sent.status === 'delivered' || sent.status === 'desktop-delivered';
          const fields = stageFields(sent);
          const stage = fields?.stage;
          const previous = seenStage.get(sent.id);
          if (stage) seenStage.set(sent.id, stage);
          else seenStage.delete(sent.id);
          const quietUpgrade =
            (previous === 'written' && ['written', 'unconfirmed', 'delivered'].includes(stage)) ||
            (stage === 'delivered' && ['unconfirmed', 'delivered'].includes(previous));
          if (quietUpgrade) {
            applyStage(sent.id, fields);
            continue;
          }
          if (sent.status === 'failed') {
            for (const fleet of fleets()) fleet.settleDelivery(sent.id, sent.to, 'queue-failed');
            applyStage(sent.id, fields);
            continue;
          }
          if (sent.status === 'recalled') {        // 发话的人把它追回去了：从他那边打一枚防空导弹
            // The local return flight already owns the trip back to the draft.
            if (waits.has(sent.id) || fleets().some(fleet => fleet.recalling(sent.id))) continue;
            pulled.add(sent.id);
            if (pulled.size > 200) pulled.delete(pulled.values().next().value);
            backs.delete(sent.id);
            for (const fleet of fleets()) {
              fleet.shootDown(sent.id, { from: fleet === planes ? sender(sent.from) : () => deskFrom(sent.from) });
            }
            applyStage(sent.id, fields);
          } else if (fleets().some((fleet) => fleet.has(sent.id))) {
            if (delivered) pulled.delete(sent.id);
            for (const fleet of fleets()) fleet.status(sent.id, sent.status);
            applyStage(sent.id, fields);
          } else if (pulled.has(sent.id) && delivered) {
            pulled.delete(sent.id);
            launchFeedEvent(sent, sent.source !== 'client');
            applyStage(sent.id, fields);
          } else if (sent.source !== 'client' && (sent.status === 'queued' || sent.status === 'queued-local' || sent.status === 'delivered')) {
            launchFeedEvent(sent, true);
            applyStage(sent.id, fields);
          } else {
            applyStage(sent.id, fields);
          }
        }
      },
      // 发出。back(原文) 把撤回来的话放回它原来的草稿。
      sent(id, key, text, input, back) {
        if (!input) return;
        const here = input.ownerDocument === root.document;
        if (!here || (!mainVisible() && deskVisible())) {
          lastFocus = 'desk';
          if (!deskVisible()) return;
          const desk = overlay();
          if (!desk) return;
          const deskInput = !here
            ? input
            : root.FleetModules?.all?.('.module-pop[data-module="composer"] textarea')?.[0];
          syncGun(deskInput || input);
          if (desk.planes.launch(id, { anchor: desk.box, from: desk.gun, home: desk.box, to: key, text, cursor: api.cursor(key), sender: '' })) {
            backs.set(id, back);
            if (backs.size > 100) backs.delete(backs.keys().next().value);
          }
          return;
        }
        if (!mainVisible()) return;
        lastFocus = 'main';
        // 输入框这会儿看不见就不飞：拿 {0,0,0,0} 当圈心，飞机会钉在窗口左上角。发送钮藏起来就从输入框本身起飞。
        const box = shown(input.closest('.composer'));
        if (box && planes.launch(id, { anchor: box, from: shown(box.querySelector('.send-btn')), home: input, to: key, text, cursor: api.cursor(key), sender: '' })) {
          backs.set(id, back);
          if (backs.size > 100) backs.delete(backs.keys().next().value);
        }
      },
      settle(id, key, status) {
        const value = status === 'pending-local' ? 'queued-local' : status;
        for (const fleet of fleets()) fleet.settleDelivery(id, key, value);
      },
      result(id, status) {
        for (const fleet of fleets()) fleet.status(id, status);
        if (!root.MemberChat.accepted(status)) backs.delete(id);
      },
      queuedFor: (key) => fleets().some((fleet) => fleet.queuedFor(key)),
      observe(...page) { for (const fleet of fleets()) fleet.observe(...page); },
      recallResult(reply) {
        const wait = reply && waits.get(reply.id);
        if (!wait) return;
        clearTimeout(wait.timer);
        waits.delete(reply.id);
        wait.resolve(reply);
      },
      // 原生的回话。接：把那架当场交出去，返回它的位置（连同网页多宽，那边换算用）；不接：照旧落在这里。
      leave(id) {
        const wait = leaving.get(id);
        if (!wait) return null;
        clearTimeout(wait.timer);
        leaving.delete(id);
        const desk = float && float.planes.has(id);
        const pose = (desk ? float.planes : planes).leave(id);
        wait.resolve(Boolean(pose));
        return pose && { ...pose, width: (desk ? float.popup : root).innerWidth, view: desk ? 'composer' : 'client' };
      },
      stay(id) {
        const wait = leaving.get(id);
        if (!wait) return;
        clearTimeout(wait.timer);
        leaving.delete(id);
        wait.resolve(false);
      },
      dockDetached(detached) {
        lastFocus = detached ? 'desk' : 'main';
        if (!detached) {
          layout = null;
          deskMode = 'none';
          releaseFloat();
        } else if (deskMode === 'none') {
          deskMode = '';
        }
      },
      setDeskMode(mode) {
        deskMode = typeof mode === 'string' ? mode : '';
        if (deskMode === 'composer' || deskMode === 'orb') lastFocus = 'desk';
        syncOrbClass();
        if (float && !float.popup.closed) {
          float.planes.setCovered(deskMode === 'tucked' || deskMode === 'none');
          if (deskVisible()) float.planes.refresh();
        }
      },
      placementReady(id) { placements.get(id)?.(true); },
      setPlaneLayout(next) {
        layout = next;
        watchChat();
        syncBox();
        if (float) float.planes.refresh();
      },
      setDockSide(side) { if (typeof side === 'string' && side) dockSide = side; },
      focusDesk() { if (deskOn()) lastFocus = 'desk'; },
      refresh() { overlay(); for (const fleet of fleets()) fleet.refresh(); },
      setCovered(flag, focused) {
        mainCovered = Boolean(flag);
        if (focused === true && !mainCovered) lastFocus = 'main';
        else if (focused === false && deskVisible()) lastFocus = 'desk';
        planes.setCovered(mainCovered);
      },
      stats: planes.stats,
      deskStats: () => (float ? float.planes.stats() : null),
    };
  }

  root.PlaneClient = { connect };
})(window);
