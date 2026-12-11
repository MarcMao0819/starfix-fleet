// One transient surface above the desktop composer. The original MemberDrawer owns its window.
(function (root) {
  function cleanUserText(text) {
    const fn = root?.MemberChat?.stripPastedContent
      || (typeof require === 'function' ? require('./member-chat.js').stripPastedContent : null);
    return fn ? fn(text) : (typeof text === 'string' ? text : '');
  }

  function createReplies(now = Date.now) {
    const turns = new Map(), visible = new Map();
    function sent(key, text, cursor) {
      visible.delete(key);
      turns.set(key, { text, cursor, since: now(), sawUser: false, latest: null });
    }
    function observe(key, messages, idle, suppress = false) {
      const turn = turns.get(key);
      if (!turn) return;
      if (now()-turn.since>24*60*60*1000) { turns.delete(key);return; }
      // Never borrow a reply from the previous turn or a tool result.
      const page = messages || [];
      const cursor = turn.cursor ? page.findIndex(m => m.id === turn.cursor) : -1;
      for (const m of page.slice(cursor + 1)) {
        if (m.role === 'user' && m.type === 'text') {
          turn.sawUser = cleanUserText(m.text).trim() === turn.text.trim(); turn.latest = null;
        } else if (turn.sawUser && m.role === 'assistant' && m.type === 'text' && m.text?.trim()) {
          turn.latest = m;
        }
      }
      if (!idle || !turn.latest) return;
      turns.delete(key);
      visible.delete(key);
      if (suppress) return;
      visible.set(key, { key, text: turn.latest.text, time:turn.latest.timestamp || turn.latest.tsSec || turn.latest.time || turn.latest.ts || now(), until: now() + 5000 });
    }
    function items() {
      for (const [key, v] of visible) if (v.until <= now()) visible.delete(key);
      const stamp = value => Number.isFinite(+value) ? (+value<1e11?+value*1000:+value) : (Date.parse(value)||0);
      return [...visible.values()].reverse().sort((a,b)=>stamp(b.time)-stamp(a.time)).slice(0,3);
    }
    function hover(on) { for (const v of items()) v.until = on ? Infinity : now() + 5000; }
    return {
      sent, observe, items, hover,
      awaiting: key => turns.has(key),
      clearVisible() { visible.clear(); },
      clear() { turns.clear(); visible.clear(); },
    };
  }

  const sharedQuotaFit = root?.FleetUsage?.quotaFit
    || (typeof require === 'function' ? require('./usage.js').quotaFit : null);

  function quotaFit(providers, width, hidden = [], pinned = [], selected = '', options = {}) {
    if (sharedQuotaFit) return sharedQuotaFit(providers, width, hidden, pinned, selected, options);
    return { shown: [], overflow: (providers || []).length };
  }

  function connect(api) {
    const replies = createReplies(), pending = new Map();
    let preferences = {};
    let side = 'top', membersVisible = false, mounted = false;
    let active = '', feedback = null, popup, wake, feedbackTimer, stamp, rosterStamp, expanded = '';
    let externalExpanded = false, restoreSelection = null, pinConvBottom = false;
    const floating = () => Boolean(root?.FleetModules?.composerOnDesktop());
    const bubblesSuppressed = () => preferences.bubbles === false || Boolean(root?.FleetModules?.memberChatExpanded?.());
    const post = fields => root.FleetModules?.dockMessage(fields);
    function roster() {
      const data = api.roster(), next = JSON.stringify(data);
      if (next !== rosterStamp) { rosterStamp = next; post({sidebarRows:data}); }
      if (floating()) api.paintRoster?.(data,side,feedback);
    }
    function clearFeedback() {
      clearTimeout(feedbackTimer); feedbackTimer = null;
      if (!feedback) return;
      feedback = null;
      paint();
    }
    function close() {
      const prev = active;
      clearTimeout(feedbackTimer); feedback = null; active = ''; expanded = '';
      externalExpanded = false; restoreSelection = null; pinConvBottom = false;
      if (popup && !popup.closed) { popup.document.body.dataset.mode = ''; popup.document.body.dataset.key = ''; }
      if (prev === 'questions') api.onQuestionsClosed?.();
      paint();
    }
    function restoreBeforeBubble(back) {
      if (!back) return;
      const now = api.current?.();
      if (now && now.mode === back.mode && (now.key || '') === (back.key || '')) return;
      api.restore?.(back);
    }
    function toggleBubble(item) {
      clearTimeout(feedbackTimer); feedback = null;
      const chatDetached = Boolean(api.hasDetachedChat?.() ?? root?.FleetModules?.memberOnDesktop?.());
      if (externalExpanded) {
        const current = api.current?.();
        if (current && (current.mode !== 'member' || current.key !== expanded)) {
          expanded = ''; externalExpanded = false; restoreSelection = null;
        }
      }
      if (active === 'conversation' && expanded === item.key) {
        const back = restoreSelection;
        close();
        restoreBeforeBubble(back);
        return;
      }
      if (externalExpanded && expanded === item.key) {
        const back = restoreSelection;
        expanded = ''; externalExpanded = false; restoreSelection = null;
        restoreBeforeBubble(back);
        paint();
        return;
      }
      const prevActive = active;
      const prev = !expanded ? (api.current?.() || null) : restoreSelection;
      restoreSelection = prev;
      api.select(item.key);
      expanded = item.key;
      replies.hover(false);
      if (chatDetached) {
        active = '';
        externalExpanded = true;
        pinConvBottom = false;
        if (prevActive === 'questions') api.onQuestionsClosed?.();
        root?.FleetModules?.revealModule?.('member');
      } else {
        externalExpanded = false;
        active = 'conversation';
        if (prevActive === 'questions') api.onQuestionsClosed?.();
      }
      paint();
    }
    let detailObserver;
    let popupCleanups = [];
    let bubblePopup, bubbleObserver;
    let bubbleCleanups = [];
    function runCleanups(list) {
      while (list.length) {
        try { list.pop()(); } catch {}
      }
    }
    function clearBubblePopup() {
      bubbleObserver?.disconnect(); bubbleObserver = null;
      runCleanups(bubbleCleanups);
      if (bubblePopup) {
        const closed = bubblePopup;
        bubblePopup = null;
        root.FleetModules?.releaseDockPopup?.(closed);
        closed.close();
        post({bubbleSize:{width:0,height:0}});
      }
    }
    function paintBubbles(items) {
      if (!items.length && !bubblePopup) return;
      if (!bubblePopup || bubblePopup.closed) {
        if (bubblePopup) {
          runCleanups(bubbleCleanups);
          root.FleetModules?.releaseDockPopup?.(bubblePopup);
          bubblePopup = null;
        }
        bubblePopup=root.FleetModules.dockPopup('bubbles');
        if (!bubblePopup) return;
        bubbleObserver?.disconnect();
        bubbleObserver=new ResizeObserver(()=>{if(floating() && bubblePopup && !bubblePopup.closed) paintBubbles(bubblesSuppressed()?[]:replies.items())});
        bubbleObserver.observe(bubblePopup.document.body);
        const body = bubblePopup.document.body;
        const onEnter = () => { replies.hover(true); paint(); };
        const onLeave = () => { replies.hover(false); paint(); };
        body.addEventListener('mouseenter', onEnter);
        body.addEventListener('mouseleave', onLeave);
        bubbleCleanups.push(
          () => body.removeEventListener('mouseenter', onEnter),
          () => body.removeEventListener('mouseleave', onLeave),
        );
      }
      const doc=bubblePopup.document, body=doc.body, maxWidth=Math.floor(root.FleetModules.composerWidth()*.70);
      body.style.maxWidth=maxWidth+'px';
      for (const node of [...body.children]) {
        if (items.some(item=>item.key===node.dataset.key) || node.dataset.leaving) continue;
        const {offsetLeft,offsetTop}=node;
        node.dataset.leaving='true';
        Object.assign(node.style,{position:'absolute',left:offsetLeft+'px',top:offsetTop+'px',pointerEvents:'none'});
        const fade=node.animate([{opacity:1},{opacity:0}],{duration:180,fill:'forwards'});
        fade.onfinish=()=>{node.remove();if(floating() && items.length) paint()};
      }
      for (const item of [...items].reverse()) {
        let node=[...body.children].find(n=>n.dataset.key===item.key);
        if (node && !node.dataset.leaving && node.dataset.reply===item.text) continue;
        node?.remove();
        node=api.replyGroup(item);
        node.classList.add('dock-bubble');node.dataset.key=item.key;node.dataset.reply=item.text;
        node.tabIndex=0;node.setAttribute('role','button');
        node.onclick=()=>toggleBubble(item);
        node.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();node.click()}};
        body.append(node);
      }
      // Batches may reach the view in a different order than their transcript timestamps.
      const ordered=[...items].reverse();
      for (const [i,item] of ordered.entries()) {
        const rows=[...body.children].filter(el=>!el.dataset.leaving);
        const node=rows.find(el=>el.dataset.key===item.key);
        if (node && rows[i]!==node) body.insertBefore(node,rows[i] || null);
      }
      // The WK popup starts at its opener's nominal size. Size the transparent
      // window to the live bubbles even while the body still fills that old viewport.
      const rows=[...body.children].filter(el=>!el.dataset.leaving);
      const gap=parseFloat(bubblePopup.getComputedStyle(body).rowGap)||0;
      const width=Math.max(0,...rows.map(row=>row.offsetWidth));
      const height=rows.reduce((sum,row)=>sum+row.offsetHeight,0)+Math.max(0,rows.length-1)*gap;
      post({bubbleSize:{width:Math.ceil(width),height:Math.ceil(height)}});
    }
    function paint() {
      clearTimeout(wake);
      if (!floating()) return;
      roster();
      const suppressed = bubblesSuppressed();
      if (suppressed) {
        replies.clearVisible();
        clearBubblePopup();
      }
      const items = suppressed ? [] : replies.items();
      const soon = Math.min(...items.map(m => m.until));
      if (Number.isFinite(soon)) wake = setTimeout(paint, Math.max(1, soon - Date.now()));
      paintBubbles(items);
      const mode = active || (membersVisible ? 'members' : 'hidden');
      if (mode !== 'questions' && detailObserver) { detailObserver.disconnect(); detailObserver = null; }
      if (mode === 'members' || mode === 'hidden') {
        stamp = '';
        post({ mode, membersVisible, ...feedback });
        return;
      }
      if (!popup || popup.closed) {
        if (popup) {
          runCleanups(popupCleanups);
          root.FleetModules?.releaseDockPopup?.(popup);
          popup = null;
        }
        popup = root.FleetModules.dockPopup();
        if (!popup) return;
        const target = popup;
        const body = target.document.body;
        const onKeyDown = (e) => { if (e.key === 'Escape') close(); };
        const onResize = () => {
          if (active === 'questions') paint();
          else if (active === 'conversation' && pinConvBottom) {
            const box = target.document.body.querySelector('.dock-messages');
            if (box) box.scrollTop = box.scrollHeight;
          }
        };
        const onEnter = () => { if (!active) { replies.hover(true); paint(); } };
        const onLeave = () => { replies.hover(false); paint(); };
        target.addEventListener('keydown', onKeyDown);
        target.addEventListener('resize', onResize);
        body.addEventListener('mouseenter', onEnter);
        body.addEventListener('mouseleave', onLeave);
        popupCleanups.push(
          () => target.removeEventListener('keydown', onKeyDown),
          () => target.removeEventListener('resize', onResize),
          () => body.removeEventListener('mouseenter', onEnter),
          () => body.removeEventListener('mouseleave', onLeave),
        );
      }
      const doc = popup.document, page = api.page(expanded), questions = api.questions();
      const lang = root?.Fleet?.state?.lang || '';
      const hash = JSON.stringify([mode, expanded, lang, mode === 'conversation' ? page?.messages : mode === 'questions' ? questions : mode === 'quota' ? api.quotas() : items.map(m => [m.key,m.text])]);
      if (hash !== stamp) {
        const prevMessages = doc.body.querySelector('.dock-messages');
        const scroller = prevMessages || doc.scrollingElement || doc.body || doc.documentElement;
        const previous = scroller ? scroller.scrollTop : 0;
        const sameConversation = doc.body.dataset.mode === 'conversation' && doc.body.dataset.key === expanded;
        stamp = hash;
        doc.body.dataset.mode = mode; doc.body.dataset.key = expanded;
        doc.body.replaceChildren();
        if (mode === 'quota') {
          const grid=doc.createElement('div'); grid.className='quota-grid';
          const rows=api.quotas(); grid.style.gridTemplateColumns='repeat('+Math.max(2,Math.ceil(Math.sqrt(rows.length)))+',minmax(0,1fr))';
          for (const row of rows) {
            const item=doc.createElement('div'), name=doc.createElement('span'), value=doc.createElement('strong');
            name.textContent=row.name; value.textContent=Number.isFinite(row.week)?row.week+'%':'—';
            item.append(name,value); grid.append(item);
          }
          doc.body.append(grid);
        } else if (mode === 'questions') {
          const list = doc.createElement('div'); list.className = 'dock-question-list'; doc.body.append(list);
          api.renderQuestions(list, questions);
          detailObserver?.disconnect();
          detailObserver = new ResizeObserver(() => { if (active === 'questions') paint(); });
          detailObserver.observe(list);
        } else if (mode === 'conversation') {
          const button = doc.createElement('button');
          button.className = 'dock-heading'; button.textContent = api.name(expanded) + '  ▴'; button.onclick = close;
          const box = doc.createElement('div'); box.className = 'dock-messages';
          box.addEventListener('wheel', () => { pinConvBottom = false; }, { passive: true });
          box.addEventListener('pointerdown', () => { pinConvBottom = false; });
          for (const msg of page?.messages || []) {
            if (msg.type !== 'text' || !msg.text) continue;
            const line = doc.createElement('p'); line.className = 'dock-message ' + (msg.role === 'user' ? 'own' : '');
            line.textContent = msg.role === 'user' ? cleanUserText(msg.text) : msg.text; box.append(line);
          }
          doc.body.append(button, box);
          pinConvBottom = !sameConversation;
          box.scrollTop = sameConversation ? previous : box.scrollHeight;
        }
      }
      const list = mode === 'questions' && doc.body.querySelector('.dock-question-list');
      const convBox = mode === 'conversation' && doc.body.querySelector('.dock-messages');
      const convHead = mode === 'conversation' && doc.body.querySelector('.dock-heading');
      const measureHeight = () => {
        if (list) return Math.ceil(list.scrollHeight || list.getBoundingClientRect().height);
        if (convBox) {
          const natural = (convHead?.offsetHeight || 0) + (convBox.scrollHeight || convBox.offsetHeight || 0) + 4;
          return Math.min(410, Math.max(80, Math.ceil(natural || doc.body.offsetHeight)));
        }
        return Math.min(410, Math.max(46, doc.body.offsetHeight));
      };
      const height = measureHeight();
      post({ mode, membersVisible, ...feedback, height });
      if (list || convBox) popup.requestAnimationFrame?.(() => {
        if ((list && active !== 'questions') || (convBox && active !== 'conversation') || !popup || popup.closed) return;
        const settled = measureHeight();
        if (Math.abs(settled - height) > 1) post({ mode, membersVisible, ...feedback, height: settled });
        if (convBox && pinConvBottom) convBox.scrollTop = convBox.scrollHeight;
      });
    }
    return {
      toggleQuestions() { if (active === 'questions') { close(); return true; } return this.show('questions'); },
      toggleQuota() { if (active === 'quota') { close(); return true; } return this.show('quota'); },
      mount() { mounted = true; membersVisible = preferences.members !== false; rosterStamp = ''; paint(); },
      unmount() {
        clearTimeout(wake); clearTimeout(feedbackTimer); replies.clear(); pending.clear();
        detailObserver?.disconnect(); detailObserver = null;
        bubbleObserver?.disconnect(); bubbleObserver = null;
        runCleanups(bubbleCleanups);
        runCleanups(popupCleanups);
        api.closeRoster?.();
        if (bubblePopup) { root.FleetModules?.releaseDockPopup?.(bubblePopup); bubblePopup.close(); bubblePopup = null; }
        mounted = false; membersVisible = false;
        if (popup) { root.FleetModules?.releaseDockPopup?.(popup); popup.close(); popup = null; }
        active = expanded = ''; externalExpanded = false; restoreSelection = null; feedback = null; stamp = rosterStamp = '';
      },
      roster, paint, close, awaiting:key=>floating() && replies.awaiting(key),
      options(values) { preferences=values || {};
        if (preferences.bubbles === false) {
          replies.clear();
          for (const sent of pending.values()) sent.trackReply = false;
          clearBubblePopup();
        }
        if (preferences.members === false) membersVisible = false;
        else if (mounted) membersVisible = true;
        if (active && preferences[active]===false) close(); else paint(); },
      side(value) { side = value; if (active === 'members') active = ''; paint(); },
      show(mode) {
        if (!floating() || preferences[mode] === false) return false;
        if (active === 'conversation' && mode === 'members' && api.typingReply()) return true;
        if (mode === 'questions') api.refreshQuestions?.();
        clearTimeout(feedbackTimer); feedback = null;
        if (mode === 'members') {
          membersVisible = true;
        } else {
          active = mode;
        }
        paint(); return true;
      },
      sent(id, key, text, picked = false) {
        if (!floating() || !key) return;
        const messages = preferences.bubbles === false ? [] : (api.page(key)?.messages || []);
        pending.set(id, { key, text, picked, trackReply: preferences.bubbles !== false, cursor: messages.at(-1)?.id });
        if (preferences.members !== false) membersVisible = true;
        active = ''; expanded = ''; externalExpanded = false; restoreSelection = null; paint();
      },
      result(id, status) {
        const sent = pending.get(id);
        pending.delete(id);
        if (!sent || !floating() || !root.MemberChat.accepted(status)) return;
        if (sent.trackReply && preferences.bubbles !== false) replies.sent(sent.key, sent.text, sent.cursor);
        if (membersVisible || (sent.picked && preferences.members!==false)) {
          if (preferences.members !== false) membersVisible = true;
          feedback = { key: sent.key, feedback: api.label(status.endsWith('queued') ? '已排队' : '已送到') };
          clearTimeout(feedbackTimer); feedbackTimer = setTimeout(clearFeedback, 1250);
        }
        paint();
      },
      // 纸飞机要落到这位成员头上：把成员条亮出来，落完只清回执字样不藏成员栏。题目/对话/额度走独立面板，不挡停靠成员栏。
      land(key) {
        if (!floating() || preferences.members === false) return false;
        membersVisible = true;
        if (feedback?.key !== key) feedback = { key, feedback: api.label('已送到') };
        clearTimeout(feedbackTimer); feedbackTimer = setTimeout(clearFeedback, 2000);
        paint();
        return true;
      },
      observe(key, idle) {
        if (!floating() || preferences.bubbles === false || !replies.awaiting(key)) return;
        replies.observe(key, api.page(key)?.messages, idle, bubblesSuppressed());
      },
      get mode() { return active; },
    };
  }
  if (typeof module !== 'undefined') module.exports = { createReplies, connect, quotaFit };
  if (root) root.DockRail = { connect, quotaFit };
})(typeof window === 'undefined' ? null : window);
