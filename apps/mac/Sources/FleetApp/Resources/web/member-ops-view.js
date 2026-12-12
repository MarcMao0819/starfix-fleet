'use strict';

window.MemberOpsView = {
  connect(F, rail, addButton, selectedKey) {
    const M=window.MemberOps;
    const t=(zh,en)=>F.state.lang==='en'?en:zh;
    const roleName=role=>({crew:t('舰员','Crew'),captain:t('舰长','Captain'),deputy:t('副舰长','Deputy'),secretary:t('书记','Secretary')})[role];
    const memberLabel=(name,key)=>name+' · '+key;
    const liveName=live=>({idle:t('空闲','Idle'),closed:t('已退出','Exited'),exited:t('已退出','Exited'),busy:t('正在干活','Working'),
      draft:t('有未发草稿','Unsent draft'),off:t('离线','Offline')})[live] || t('状态未知','Unknown');
    let box, board, read, trail=[], lastCreateDraft=null, progressView=null;
    const slotTimers=new WeakMap();
    const active=()=>box?.open && board===F.state.boardUrl;
    const reducedMotion=()=>Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches);
    function restartClass(el,cls,kind) {
      el.classList.remove(cls);
      if (M.motionDuration(kind,reducedMotion())>0) void el.offsetWidth;
      el.classList.add(cls);
    }
    function setSplitSlot(row,slot,control,hidden,instant) {
      const prev=slotTimers.get(slot);
      if (prev) { clearTimeout(prev); slotTimers.delete(slot); }
      const ms=instant ? 0 : M.motionDuration('row',reducedMotion());
      if (hidden) {
        row.classList.add('is-single');
        slot.classList.add('is-collapsed');
        control.tabIndex=-1;
        if (ms<=0) {
          slot.hidden=true;
        } else {
          const tid=setTimeout(()=>{
            slotTimers.delete(slot);
            if (slot.classList.contains('is-collapsed')) slot.hidden=true;
          },ms);
          slotTimers.set(slot,tid);
        }
        return;
      }
      control.tabIndex=0;
      const wasHidden=slot.hidden;
      slot.hidden=false;
      if (ms<=0 || !wasHidden) {
        row.classList.remove('is-single');
        slot.classList.remove('is-collapsed');
        return;
      }
      row.classList.add('is-single');
      slot.classList.add('is-collapsed');
      void row.offsetWidth;
      row.classList.remove('is-single');
      slot.classList.remove('is-collapsed');
    }
    function node(parent,tag,text) {
      const el=parent.ownerDocument.createElement(tag);
      if (text) el.textContent=text;
      parent.append(el);
      return el;
    }
    function button(parent,text,click,primary=false) {
      const el=node(parent,'button',text);
      el.className=primary?'btn primary':'btn';el.type='button';el.onclick=click;
      return el;
    }
    function actions() { const el=node(box,'footer');return el; }
    function dismiss() { if (!operation.current?.busy) close(); }
    function release(dialog) {
      window.FleetModules?.closeDialog?.(dialog);
      dialog.remove();
      if (box!==dialog) return;
      read?.abort();read=null;trail=[];lastCreateDraft=null;progressView=null;box=null;
    }
    function close() {
      if (!box) return;
      const dialog=box;
      read?.abort();read=null;trail=[];lastCreateDraft=null;progressView=null;box=null;
      const outMs=M.motionDuration('dialogOut',reducedMotion());
      if (outMs>0 && dialog.isConnected && dialog.ownerDocument===document) {
        let done=false;
        const finish=()=>{ if (done) return; done=true; release(dialog); };
        dialog.classList.add('is-closing');
        dialog.close();
        dialog.addEventListener('animationend',finish,{once:true});
        setTimeout(finish,outMs+40);
        return;
      }
      dialog.close();
      release(dialog);
    }
    function screen(title) {
      progressView=null;
      box.replaceChildren();
      node(box,'h3',title);
      box.setAttribute('aria-label',title);
    }
    function notice(reason,again) {
      node(box,'p',M.message(reason,F.state.lang)).setAttribute('role','status');
      const foot=actions();
      button(foot,t('返回','Back'),dismiss);
      if (M.migrate(reason)) {
        button(foot,F.tr('迁入 tmux',F.state.lang),()=>F.postNative({type:'importFleet'}));
      }
      if (again) button(foot,t('重新预览','Review again'),again,true);
    }
    function submitOperation(action,fields) {
      const dialog=box;
      operation.start(board,action,fields,op=>progress(dialog,op));
    }
    function renderProgress(dialog,op) {
      const create=op.action==='create';
      const info=M.stepProgress(op.action,op.step);
      if (!progressView || progressView.dialog!==dialog || progressView.action!==op.action) {
        screen(create?t('新增成员','Add member'):t('关闭成员','Close member'));
        const panel=node(box,'div');panel.className='member-progress';
        const bar=node(panel,'div');bar.className='member-progress-bar';
        const fill=node(bar,'div');fill.className='member-progress-fill';
        const stepsList=node(panel,'ol');stepsList.className='member-steps';
        const items=info.list.map(key=>{
          const li=node(stepsList,'li');
          li.dataset.step=key;
          const dot=node(li,'span');dot.className='member-step-dot';dot.setAttribute('aria-hidden','true');
          const lbl=Object.hasOwn(M.stepLabels,key)?M.stepLabels[key][F.state.lang==='en'?1:0]:key;
          node(li,'span',lbl).className='member-step-label';
          return li;
        });
        const status=node(panel,'p');status.className='member-progress-status';status.setAttribute('role','status');
        button(actions(),t('处理中…','In progress…'),()=>{}).disabled=true;
        progressView={dialog,action:op.action,fill,items,status,lastStep:null};
      }
      progressView.fill.style.width=info.pct+'%';
      progressView.items.forEach((li,i)=>{
        li.classList.toggle('is-done',info.index>=0 && i<info.index);
        li.classList.toggle('is-active',i===info.index);
        li.classList.toggle('is-pending',info.index<0 || i>info.index);
      });
      const stepText=Object.hasOwn(M.steps,op.step)?M.steps[op.step][F.state.lang==='en'?1:0]:t('正在核实操作进度…','Checking progress…');
      if (progressView.lastStep!==op.step) {
        progressView.status.textContent=stepText;
        if (progressView.lastStep!==null) restartClass(progressView.status,'is-step-changed','step');
        progressView.lastStep=op.step;
      }
    }
    function progress(dialog,op) {
      if (box!==dialog || !active() || op.board!==board) return;
      const create=op.action==='create';
      if (create && !op.busy && M.isFormError(op) && lastCreateDraft) {
        const saved=lastCreateDraft;
        form(saved.options,saved.preferred,saved.values,{reason:op.reason,field:op.field});
        return;
      }
      if (create && !op.busy && !op.reason) lastCreateDraft=null;
      if (op.busy) { renderProgress(dialog,op); return; }
      screen(create?t('新增成员','Add member'):t('关闭成员','Close member'));
      if (op.reason) {
        const retryPreview=trail.length && ['stale_preview','confirmation_required','has_children','closed_roster_pending'].includes(op.reason);
        notice(op.reason,retryPreview?()=>preview(trail.at(-1)):null);
      } else {
        node(box,'p',create?t('成员已新增。','Member added.'):t('终端已关闭，成员已从名单移除。','The terminal is closed and the member has been removed.'));
        const foot=actions();
        if (trail.length>1) button(foot,t('返回上级，重新预览','Review parent again'),()=>{trail.pop();preview(trail.at(-1));},true);
        button(foot,t('完成','Done'),dismiss);
      }
    }
    const operation=M.controller({request:window.BoardRequest.fetch,endpoint:window.MemberRules.endpoint,
      delay:window.ClaudeSeats.waitForPoll,refresh:url=>{
        if (url===F.state.boardUrl) {F.refreshBoard();F.postNative({type:'memberRosterChanged'});}
      }});
    const oldBoardChange=F.state.onBoardChange;
    F.state.onBoardChange=()=>{
      operation.switchBoard(F.state.boardUrl);
      if (box && board!==F.state.boardUrl) close();
      oldBoardChange?.();
    };
    async function load(path,display) {
      read?.abort();
      const ticket=read=new AbortController();
      const timer=setTimeout(()=>ticket.abort(),12000);
      try {
        const url=window.MemberRules.endpoint(board,path);
        if (!url) throw Error('read_only');
        const res=await window.BoardRequest.fetch(url,{signal:ticket.signal,cache:'no-store'});
        const data=await res.json();
        if (!res.ok) throw Error(data?.error || (res.status===403?'read_only':'load_failed'));
        if (read===ticket && active()) display(data);
      } catch (e) {
        if (read===ticket && active()) {
          screen(t('成员管理','Member management'));
          notice(e.name==='Error'?e.message:'load_failed');
        }
      } finally {clearTimeout(timer);}
    }
    function labelled(parent,label,tag) {
      const field=node(parent,'label');
      node(field,'span',label);
      return node(field,tag);
    }
    function fieldBadge(parent,required) {
      const tag=node(parent,'em',required?t('必填','Required'):t('选填','Optional'));
      tag.className='member-badge '+(required?'is-required':'is-optional');
      return tag;
    }
    function sectionCard(parent,key,title) {
      const sec=node(parent,'section');
      sec.className='member-section';
      sec.dataset.section=key;
      const heading=node(sec,'h4',title);
      heading.className='member-section-title';
      heading.id='memberOpsSec-'+key;
      sec.setAttribute('aria-labelledby',heading.id);
      return sec;
    }
    function formField(parent,key,label,tag,registry,required=false) {
      const wrap=node(parent,'div');
      wrap.className='member-field';
      wrap.dataset.field=key;
      const lbl=node(wrap,'label');
      lbl.className='member-label-row';
      const id='memberOpsField-'+key;
      lbl.htmlFor=id;
      node(lbl,'span',label).className='member-label-text';
      fieldBadge(lbl,required);
      const control=node(wrap,tag);
      control.id=id;
      const err=node(wrap,'p');
      err.className='member-field-error';
      err.id='memberOpsErr-'+key;
      err.setAttribute('role','alert');
      err.hidden=true;
      registry.set(key,{wrap,control,err,focusTarget:control});
      return control;
    }
    function renderPath(el,path,autoText) {
      el.replaceChildren();
      if (!path) {
        el.textContent=autoText;
        el.classList.remove('is-chosen');
        el.removeAttribute('title');
        return;
      }
      el.classList.add('is-chosen');
      el.title=path;
      const [head,tail]=M.splitPath(path);
      if (tail) {
        node(el,'bdi',head).className='member-path-head';
        node(el,'bdi',tail).className='member-path-tail';
      } else {
        node(el,'bdi',head).className='member-path-head';
      }
    }
    function syncDescribedBy(control,errId,show) {
      const ids=[];
      if (control.dataset.hintId) ids.push(control.dataset.hintId);
      if (show && errId) ids.push(errId);
      if (ids.length) control.setAttribute('aria-describedby',ids.join(' '));
      else control.removeAttribute('aria-describedby');
    }
    function choices(el,rows) {
      el.replaceChildren();
      for (const [value,label] of rows) node(el,'option',label).value=value;
    }
    function form(options,preferred,draft,serverError) {
      screen(t('新增成员','Add member'));
      const body=node(box,'form');
      body.noValidate=true;
      const formError=node(body,'p');
      formError.className='member-form-error';
      formError.setAttribute('role','status');
      const registry=new Map();
      function setTopError(text) {
        formError.textContent=text || '';
        if (text) restartClass(formError,'is-visible','error');
        else formError.classList.remove('is-visible');
      }
      function clearFieldError(key) {
        const meta=registry.get(key);
        if (!meta) return;
        meta.err.textContent='';
        meta.err.hidden=true;
        meta.err.classList.remove('is-visible');
        meta.wrap.classList.remove('is-invalid');
        meta.control.removeAttribute('aria-invalid');
        syncDescribedBy(meta.control,meta.err.id,false);
      }
      function clearAllErrors() {
        setTopError('');
        for (const key of registry.keys()) clearFieldError(key);
      }
      function setFieldError(key,text) {
        const meta=registry.get(key);
        if (!meta || meta.wrap.hidden || meta.wrap.classList.contains('is-collapsed')) { setTopError(text); return null; }
        meta.err.textContent=text;
        meta.err.hidden=false;
        restartClass(meta.err,'is-visible','error');
        meta.wrap.classList.add('is-invalid');
        meta.control.setAttribute('aria-invalid','true');
        syncDescribedBy(meta.control,meta.err.id,true);
        return meta.focusTarget || meta.control;
      }
      function showError(reason,fieldKey,detail) {
        clearAllErrors();
        const text=M.message(detail || reason,F.state.lang,fieldKey);
        if (fieldKey) {
          const target=setFieldError(fieldKey,text);
          target?.focus?.();
        } else {
          setTopError(text);
        }
      }
      const basicSec=sectionCard(body,'basic',t('基本','Basic'));
      const name=formField(basicSec,'name',t('成员名','Member name'),'input',registry,true);
      name.maxLength=M.maxNameLength;
      name.autocomplete='off';
      name.placeholder=t('例如：前端测试员','e.g. QA engineer');
      name.setAttribute('aria-required','true');
      if (draft?.name) name.value=draft.name;
      name.oninput=()=>{clearFieldError('name');setTopError('');};
      const roleRow=node(basicSec,'div');roleRow.className='member-row-split';
      const role=formField(roleRow,'role',t('角色','Role'),'select',registry,true);
      role.setAttribute('aria-required','true');
      choices(role,options.roles.filter(r=>M.roles.includes(r)).map(r=>[r,roleName(r)]));
      if (draft?.role && options.roles.includes(draft.role)) role.value=draft.role;
      else if (options.roles.includes('crew')) role.value='crew';
      const parent=formField(roleRow,'captain',t('上级','Parent'),'select',registry,true);
      const parentWrap=registry.get('captain').wrap;
      function updateParent(selectedParent,instant=false) {
        const hidden=role.value==='captain';
        setSplitSlot(roleRow,parentWrap,parent,hidden,instant);
        if (hidden) { parent.removeAttribute('aria-required'); clearFieldError('captain'); }
        else parent.setAttribute('aria-required','true');
        choices(parent,[['',!hidden?t('请选择上级','Choose a parent'):t('无','None')],
          ...M.parents(options,role.value).map(p=>[p.key,memberLabel(p.name,p.key)])]);
        parent.value=M.defaultParent(options,role.value,selectedParent ?? preferred);
      }
      role.onchange=()=>{clearFieldError('role');setTopError('');updateParent(undefined,false);};
      parent.onchange=()=>{clearFieldError('captain');setTopError('');};
      updateParent(draft?.captain,true);

      const termSec=sectionCard(body,'terminal',t('终端','Terminal'));
      const vendorRow=node(termSec,'div');vendorRow.className='member-row-split';
      const vendor=formField(vendorRow,'vendor',t('厂商','Vendor'),'select',registry,true);
      vendor.setAttribute('aria-required','true');
      choices(vendor,options.vendors.map(v=>[v.id,M.vendorName(v.id)]));
      if (draft?.vendor && options.vendors.some(v=>v.id===draft.vendor)) vendor.value=draft.vendor;
      const model=formField(vendorRow,'model',t('模型','Model'),'select',registry,false);
      const profile=formField(termSec,'profile',t('OpenCode 档','OpenCode profile'),'select',registry,false);
      function updateProfiles(selected) {
        const list=currentVendor()?.profiles || [];
        registry.get('profile').wrap.hidden=!list.length;
        profile.disabled=!list.length;
        choices(profile,[['',t('原有 OpenCode','Existing OpenCode')],...list.map(p=>[p.id,p.id])]);
        profile.value=list.some(p=>p.id===selected) ? selected : '';
      }
      const effortRow=node(termSec,'div');effortRow.className='member-row-split';
      const effort=formField(effortRow,'effort',t('推理档','Reasoning effort'),'select',registry,false);
      const seat=formField(effortRow,'seat',t('座位','Seat'),'select',registry,true);
      const seatWrap=registry.get('seat').wrap;
      const defaults=['',t('默认','Default')];
      const currentVendor=()=>options.vendors.find(v=>v.id===vendor.value);
      const models=()=>{
        const chosen=currentVendor()?.profiles?.find(p=>p.id===profile.value);
        return chosen ? [{id:chosen.model,efforts:[]}] : currentVendor()?.models || [];
      };
      function updateSeat(selectedSeat,instant=false) {
        const adapter=currentVendor();
        const list=M.vendorSeats(adapter);
        const hidden=!list.length;
        setSplitSlot(effortRow,seatWrap,seat,hidden,instant);
        seat.disabled=hidden;
        clearFieldError('seat');
        if (list.length) {
          seat.setAttribute('aria-required','true');
          choices(seat,list.map(s=>[s,M.seatName(s,F.state.lang)]));
          seat.value=(selectedSeat && list.includes(selectedSeat)) ? selectedSeat : M.defaultSeat(adapter);
        } else {
          seat.removeAttribute('aria-required');
          choices(seat,[]);
          seat.value='';
        }
      }
      function updateEffort(selectedEffort) {
        const levels=models().find(m=>m.id===(model.value||'default'))?.efforts || [];
        choices(effort,[defaults,...levels.map(e=>[e,e])]);effort.disabled=!levels.length;
        if (selectedEffort && levels.includes(selectedEffort)) effort.value=selectedEffort;
        clearFieldError('effort');
      }
      function updateModels(selectedModel,selectedEffort,selectedSeat,instant=false) {
        const shortModel=(currentVendor()?.profiles?.find(p=>p.id===profile.value)?.model || currentVendor()?.default_model)?.replace(/^[^/]+\//,'');
        const defaultModel=shortModel ? ['',t(`默认（${shortModel}）`,`Default (${shortModel})`)] : defaults;
        choices(model,[defaultModel,...models().filter(m=>m.id!=='default').map(m=>[m.id,m.id])]);
        model.disabled=model.options.length===1;
        if (selectedModel && [...model.options].some(o=>o.value===selectedModel)) model.value=selectedModel;
        clearFieldError('model');
        updateEffort(selectedEffort);updateSeat(selectedSeat,instant);
      }
      vendor.onchange=()=>{
        clearFieldError('vendor');setTopError('');
        if (name.value || name.hasAttribute('aria-invalid')) {
          const detail=M.validateName(name.value,vendor.value);
          if (detail) setFieldError('name',M.message(detail,F.state.lang,'name'));
          else clearFieldError('name');
        }
        updateProfiles();updateModels();
      };
      profile.onchange=()=>{clearFieldError('profile');updateModels();};
      model.onchange=()=>{clearFieldError('model');setTopError('');updateEffort();};
      effort.onchange=()=>{clearFieldError('effort');setTopError('');};
      seat.onchange=()=>{clearFieldError('seat');setTopError('');};
      updateProfiles(draft?.profile);
      updateModels(draft?.model,draft?.effort,draft?.seat,true);

      const workSec=sectionCard(body,'work',t('工作','Work'));
      const cwdWrap=node(workSec,'div');
      cwdWrap.className='member-field member-cwd-field';
      cwdWrap.dataset.field='cwd';
      const cwdHead=node(cwdWrap,'div');
      cwdHead.className='member-label-row';
      node(cwdHead,'span',t('工作目录','Working directory')).className='member-label-text';
      fieldBadge(cwdHead,false);
      const directory=node(cwdWrap,'div');directory.className='member-directory';
      let cwd=draft?.cwd || '';
      const auto=t('自动分配独立工位','Assign a private workspace automatically');
      const label=node(directory,'span');
      label.className='member-path';
      renderPath(label,cwd,auto);
      const picker=window.webkit?.messageHandlers?.memberWorkspace;
      const choose=button(directory,t('选择文件夹…','Choose folder…'),async()=>{
        choose.disabled=true;
        try {
          const path=await picker.postMessage({});
          if (active() && choose.isConnected && path) {
            cwd=path;renderPath(label,cwd,auto);reset.hidden=false;clearFieldError('cwd');setTopError('');
          }
        } catch { if (choose.isConnected) setFieldError('cwd',M.message('invalid_cwd',F.state.lang,'cwd')); }
        finally {choose.disabled=false;}
      });
      choose.disabled=!picker;
      const reset=button(directory,t('恢复自动分配','Use automatic workspace'),()=>{cwd='';renderPath(label,'',auto);reset.hidden=true;clearFieldError('cwd');});reset.hidden=!cwd;
      const cwdHint=node(cwdWrap,'p',t('没有的文件夹请在选择面板里新建','To use a new folder, create it in the folder picker.'));
      cwdHint.className='member-hint';
      cwdHint.id='memberOpsHint-cwd';
      choose.dataset.hintId=cwdHint.id;
      syncDescribedBy(choose,null,false);
      const cwdErr=node(cwdWrap,'p');
      cwdErr.className='member-field-error';
      cwdErr.id='memberOpsErr-cwd';
      cwdErr.setAttribute('role','alert');
      cwdErr.hidden=true;
      registry.set('cwd',{wrap:cwdWrap,control:choose,err:cwdErr,focusTarget:choose});
      const brief=formField(workSec,'brief',t('任务说明','Brief'),'input',registry,false);
      brief.placeholder=t('可选，一句话说明职责或分工','Optional short note about the role');
      if (draft?.brief) brief.value=draft.brief;
      const foot=node(body,'footer');
      button(foot,t('取消','Cancel'),dismiss);
      const submit=node(foot,'button',t('新增成员','Add member'));submit.type='submit';submit.className='btn primary';
      submit.disabled=!options.vendors.length;
      if (submit.disabled) setTopError(t('没有可用的终端厂商。','No supported terminal vendor is available.'));
      body.onsubmit=event=>{
        event.preventDefault();
        if (!active() || !body.isConnected || operation.current?.busy) return;
        clearAllErrors();
        const values={name:name.value,role:role.value,captain:parent.value,vendor:vendor.value,profile:profile.value,model:model.value,effort:effort.value,seat:seat.disabled?'':seat.value,brief:brief.value,cwd};
        const checked=M.validateCreate(options,values);
        if (checked.errors.length) {
          let firstTarget=null;
          for (const item of checked.errors) {
            const target=setFieldError(item.field,M.message(item.detail || item.code,F.state.lang,item.field));
            if (!firstTarget && target) firstTarget=target;
          }
          firstTarget?.focus?.();
          return;
        }
        lastCreateDraft={options,preferred,values};
        submitOperation('create',checked.body);
      };
      if (serverError) showError(serverError.reason,serverError.field);
      else name.focus();
    }
    function preview(key) {
      screen(t('读取关闭预览…','Loading closure preview…'));
      button(actions(),t('取消','Cancel'),dismiss);
      load('member-close-preview?member='+encodeURIComponent(key),p=>{
        if (p.member!==key || !p.name) throw Error('load_failed');
        confirmation(p,false);
      });
    }
    function confirmation(p,second) {
      screen(t('关闭成员','Close member')+' · '+memberLabel(p.name,p.member));
      node(box,'p',roleName(p.role)+' · '+liveName(p.live));
      if (p.reason==='has_children') {
        node(box,'p',M.message('has_children',F.state.lang));
        const list=node(box,'ul');
        for(const child of p.children || []) {
          const item=node(list,'li');
          node(item,'span',memberLabel(child.name,child.key)+' · '+roleName(child.role)+' · '+liveName(child.live));
          button(item,t('关闭','Close'),()=>{trail.push(child.key);preview(child.key);});
        }
        const foot=actions();button(foot,t('取消','Cancel'),dismiss);
        button(foot,t('重新预览','Review again'),()=>preview(p.member));return;
      }
      if (!p.allowed || !p.preview_id || !['single','double'].includes(p.confirmation)) {notice(p.reason||'stale_preview');return;}
      node(box,'p',t('关闭此终端并从名单移除。工位和对话记录保留。','Close this terminal and remove the member from the roster. The workspace and conversation history are kept.'));
      const level=M.level(p);
      let input;
      if (second) {
        if (M.warn(p)) {
          const warning = {
            busy:t('它正在干活。','This member is working. '),
            draft:t('框里有没发的字。','There is an unsent draft. '),
            unknown:t('当前状态读不准。','The terminal status is unknown. '),
          };
          node(box,'p',warning[p.live]+t('关闭会中断当前这一轮。对话记录保留，以后能续接。','Closing interrupts the current turn. The conversation is kept and can be resumed.'));
        }
        input=labelled(box,t('请输入成员名确认','Type the member name to confirm')+' · '+p.name,'input');
        input.autocomplete='off';
      }
      const foot=actions();button(foot,t('取消','Cancel'),dismiss);
      if (level==='double' && !second) button(foot,t('下一步','Continue'),()=>confirmation(p,true),true);
      else {
        const go=button(foot,t('确认关闭','Confirm closure'),()=>{
          if (!active() || !go.isConnected || (input && input.value!==p.name)) return;
          submitOperation('close',{member:p.member,preview_id:p.preview_id,confirmation:level});
        },true);
        if (input) {go.disabled=true;input.oninput=()=>{go.disabled=input.value!==p.name;};input.focus();}
      }
    }
    function open({action,key,anchor}) {
      if (operation.current?.busy || box?.open || !['create','close'].includes(action)) return;
      for (const stale of document.querySelectorAll('dialog.member-ops-dialog.is-closing')) release(stale);
      if (box) release(box);
      board=F.state.boardUrl;
      trail=action==='close'?[key]:[];
      const dialog=box=node(document.body,'dialog');
      dialog.className='member-ops-dialog';
      dialog.addEventListener('close',()=>{ if (!dialog.classList.contains('is-closing')) release(dialog); },{once:true});
      box.oncancel=event=>{event.preventDefault();dismiss();};
      const source=anchor?.isConnected ? anchor : null;
      if (!source || source.ownerDocument===document || !window.FleetModules?.openDialog?.(source,dialog)) {
        box.showModal();
      }
      if (action==='close') preview(key);
      else {
        const preferred=key || selectedKey();
        screen(t('读取成员选项…','Loading member options…'));button(actions(),t('取消','Cancel'),dismiss);
        load('member-options',data=>form(data,preferred));
      }
    }
    function paint() {
      const addLabel=t('新增成员','Add member');
      const addText=addButton.querySelector('span');
      if (addText) addText.textContent=addLabel;
      else addButton.textContent=addLabel;
      addButton.title=addLabel;
      addButton.setAttribute('aria-label',addLabel);
      const roles=new Map();
      const boardMembers=Array.isArray(F.state.board?.members)?F.state.board.members:[];
      for (const member of [...(F.state.members || []), ...boardMembers]) {
        if (member?.role) roles.set(member.key,member.role);
      }
      for(const row of rail.querySelectorAll('.mrow[data-key]:not(.is-owner)')) {
        if (!row.dataset.key) continue;
        let close=row.querySelector('.member-close');
        if (!M.roles.includes(row.dataset.role || roles.get(row.dataset.key))) {
          close?.remove();
          continue;
        }
        if (!close) {
          close=button(row,'×',event=>{event.stopPropagation();open({action:'close',key:row.dataset.key,anchor:close});});
          close.className='member-close';close.onkeydown=event=>event.stopPropagation();
        }
        close.title=t('关闭成员','Close member')+' · '+row.dataset.name;
        close.setAttribute('aria-label',close.title);
      }
    }
    addButton.onclick=()=>open({action:'create',anchor:addButton});
    return {paint,open};
  }
};
