'use strict';

(function () {
  const copy = {
    invalid_field:['请检查成员名和所选项。','Check the member name and selected options.'],
    name_empty:['请填写成员名。','Enter a member name.'],
    name_too_long:['成员名最多 40 个字。','Member name must be 40 characters or fewer.'],
    name_too_long_minimax:['MiniMax 成员会自动在名字后加「（MiniMax）」，名字最多 31 个字。','MiniMax members automatically get the suffix “（MiniMax）”. Use at most 31 characters.'],
    name_no_alnum:['成员名至少包含一个字母、数字或汉字。','Member name must include at least one letter, digit, or CJK character.'],
    name_unprintable:['成员名不能包含换行或不可打印字符。','Member name cannot contain line breaks or non-printable characters.'],
    duplicate_name:['名单里已有同名成员，请换一个成员名。','A member with this name already exists. Choose another name.'],
    invalid_parent:['请选择符合角色要求的上级。','Choose an eligible parent for this role.'],
    allowance_unavailable:['本档额度不足或账本不可用，请核对本期额度。','Check the allowance and current ledger for this profile.'],
    invalid_model:['这个厂商不支持所选模型。','Choose a model supported by this vendor.'],
    invalid_effort:['这个模型不支持所选推理档。','Choose an effort supported by this model.'],
    invalid_cwd:['请重新选择一个现有文件夹。','Choose an existing folder again.'],
    read_only:['此看板只读，请在本机管理看板操作。','Open the local management board to make changes.'],
    not_board_owner:['请在起看板的那个窗口操作。','Use the window that started the board.'],
    no_member:['名单里已没有这位成员，请刷新。','This member is no longer on the roster. Refresh the list.'],
    no_operation:['无法核实结果。请查看名单和原终端，再决定下一步。','Check the roster and original terminal before taking further action.'],
    confirmation_required:['需要重新预览并确认。','Review the member and confirm again.'],
    stale_preview:['登记或终端已变化，请重新预览。','The registration or terminal changed. Review it again.'],
    has_children:['还有直属下级，请逐个关闭，再重新预览。','Close each direct report, then review this member again.'],
    binding_unknown:['无法核实终端归属，已保留登记。','Terminal ownership is unclear. The registration was kept.'],
    ambiguous_terminal:['终端由多个会话共用，无法单独安全关闭。','The terminal is shared and cannot be closed independently.'],
    unsupported_backend:['暂不支持，先迁入 tmux','Not supported yet. Move into tmux first.'],
    closed_roster_pending:['终端已关闭，可重新预览并安全重试撤名。','The terminal is closed. Review again to safely retry roster removal.'],
    request_id_conflict:['请求编号已被占用，请核实名单和终端。','The request ID is already in use. Check the roster and terminal.'],
    terminal_still_open:['终端仍在运行，已保留登记。','The terminal is still open. The registration was kept.'],
    register_failed:['登记成员信息这一步失败了，成员未加入名单。请检查成员名和目录后重新提交。','Registration failed before the member was added. Check the member name and folder, then try again.'],
    launch_failed:['启动终端这一步失败了，已撤销登记。请确认该厂商命令行和凭据可用后再试。','Starting the terminal failed and registration was rolled back. Check that the vendor CLI and credentials are ready, then try again.'],
    ready_failed:['等待终端就绪超时，已撤销登记。请确认该厂商能正常进入输入界面后再试。','Timed out waiting for the terminal to become ready, and registration was rolled back. Make sure the vendor reaches its prompt, then try again.'],
    terminal_exited:['等待终端就绪时终端进程已退出，已撤销登记。请检查该厂商配置或额度后再试。','The terminal exited while waiting to become ready, and registration was rolled back. Check the vendor setup or quota, then try again.'],
    trust_required:['终端停在工作区信任提示，且提示路径与成员工位不一致，未自动确认并已撤销登记。请先核对目录信任设置后再试。','The terminal paused on a workspace trust prompt for a different path, so it was not auto-accepted and registration was rolled back. Review the folder trust setting, then try again.'],
    welcome_failed:['发送首句欢迎语这一步失败了，已撤销登记。请稍后再试，或缩短任务说明后重新创建。','Sending the welcome message failed and registration was rolled back. Try again later, or shorten the brief and retry.'],
    finish_failed:['最后一步完成登记失败了。请先刷新成员名单核对，再决定是否重新创建。','The final registration step failed. Refresh the roster to verify the member before trying again.'],
    operation_failed:['操作未完成，请核实名单和终端。','The operation failed. Check the roster and terminal.'],
    load_failed:['读取失败，请重新打开再试。','Could not load this information. Reopen to retry.'],
  };
  const steps = {
    register:['正在登记','Registering'],launch:['正在启动终端','Starting the terminal'],ready:['正在等待终端就绪','Waiting for the terminal'],
    welcome:['正在发送欢迎语','Sending the welcome message'],finish:['正在完成登记','Finishing registration'],
    verify_terminal:['正在核实终端','Verifying the terminal'],stop:['正在关闭终端','Closing the terminal'],remove:['正在撤名','Removing the registration'],
  };
  const stepLabels = {
    register:['登记信息','Register'],launch:['启动终端','Launch'],ready:['等待就绪','Ready'],
    welcome:['发送欢迎语','Welcome'],finish:['完成登记','Finish'],
    verify_terminal:['核实终端','Verify'],stop:['关闭终端','Stop'],remove:['移除名单','Remove'],
  };
  const createSteps = ['register','launch','ready','welcome','finish'];
  const closeSteps = ['verify_terminal','stop','remove'];
  function stepProgress(action,step) {
    const list = action === 'create' ? createSteps : closeSteps;
    const index = list.indexOf(step);
    const pct = index >= 0 ? Math.round(((index + 1) / list.length) * 100) : 12;
    return { list, index, pct };
  }
  const motion = {
    dialogIn: 200,
    dialogOut: 170,
    row: 190,
    error: 180,
    step: 200,
  };
  function motionDuration(kind,reduced) {
    if (reduced) return 0;
    return Object.hasOwn(motion,kind) ? motion[kind] : motion.dialogIn;
  }
  const fieldCopy = {
    name:['请检查成员名。','Check the member name.'],
    role:['请选择有效的角色。','Choose a valid role.'],
    captain:['请选择符合角色要求的上级。','Choose an eligible parent for this role.'],
    vendor:['请选择可用的厂商。','Choose an available vendor.'],
    model:['这个厂商不支持所选模型。','Choose a model supported by this vendor.'],
    effort:['这个模型不支持所选推理档。','Choose an effort supported by this model.'],
    profile:['请选择可用的 OpenCode 档。','Choose an available OpenCode profile.'],
    seat:['请选择该厂商支持的座位。','Choose a seat supported by this vendor.'],
    cwd:['请重新选择一个现有文件夹。','Choose an existing folder again.'],
  };
  const formFields = ['name','role','captain','vendor','model','effort','profile','seat','cwd'];
  const message = (reason,lang,field) => {
    const idx = lang === 'en' ? 1 : 0;
    if (reason === 'invalid_field' && field && Object.hasOwn(fieldCopy,field)) return fieldCopy[field][idx];
    return (Object.hasOwn(copy,reason) ? copy[reason] : copy.operation_failed)[idx];
  };
  const roles = ['captain','deputy','crew'];
  const maxNameLength = 40;
  const vendorNames = {
    claude:'Claude',
    codex:'Codex',
    glm:'GLM',
    minimax:'MiniMax',
    'cursor-agent':'Cursor',
    agy:'agy',
    opencode:'OpenCode',
  };
  const vendorName = id => (Object.hasOwn(vendorNames,id) ? vendorNames[id] : String(id || ''));
  function splitPath(path) {
    const raw = String(path || '');
    if (!raw) return ['', ''];
    const trimmed = raw.length > 1 && raw.endsWith('/') ? raw.slice(0, -1) : raw;
    const cut = trimmed.lastIndexOf('/');
    if (cut <= 0) return [raw, ''];
    const tail = raw.slice(cut);
    if (tail.length > 22 && raw.length > 26) return [raw.slice(0, -16), raw.slice(-16)];
    return [raw.slice(0, cut), tail];
  }
  const seatLabels = { main:['主号','Main'], pro:['2 号','Seat 2'] };
  const seatName = (seat,lang) => (Object.hasOwn(seatLabels,seat) ? seatLabels[seat][lang === 'en' ? 1 : 0] : String(seat || ''));
  const vendorSeats = adapter => (Array.isArray(adapter?.seats) ? adapter.seats.filter(Boolean) : []);
  function defaultSeat(adapter) {
    const list = vendorSeats(adapter);
    if (!list.length) return '';
    return list.includes(adapter.default_seat) ? adapter.default_seat : list[0];
  }
  function problem(code,field,detail) {
    const err = Error(code);
    if (field) err.field = field;
    if (detail) err.detail = detail;
    return err;
  }
  function validateName(raw, vendor) {
    if (typeof raw !== 'string') return 'name_empty';
    const trimmed = raw.trim();
    if (!trimmed) return 'name_empty';
    if (/[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}]/u.test(trimmed)) return 'name_unprintable';
    const length = Array.from(trimmed).length;
    if (vendor === 'minimax' && !trimmed.toLowerCase().includes('minimax') && length > maxNameLength - '（MiniMax）'.length) {
      return 'name_too_long_minimax';
    }
    if (length > maxNameLength) return 'name_too_long';
    if (!/[\p{L}\p{N}]/u.test(trimmed)) return 'name_no_alnum';
    return null;
  }
  function parents(options,role) {
    const eligible = role === 'deputy' ? ['captain'] : role === 'crew' ? ['captain','deputy','secretary'] : [];
    return options.parents.filter(p => eligible.includes(p.role));
  }
  function defaultParent(options,role,key) {
    return parents(options,role).some(p=>p.key===key) ? key : '';
  }
  function validateCreate(options,form) {
    const {role, vendor, captain, model, effort, seat, cwd} = form;
    const name = typeof form.name === 'string' ? form.name.trim() : '';
    const errors = [];
    const nameDetail = validateName(form.name, vendor);
    if (nameDetail) errors.push({field:'name', code:'invalid_field', detail:nameDetail});
    const validRole = roles.includes(role) && options.roles.includes(role);
    if (!validRole) errors.push({field:'role', code:'invalid_field'});
    if (validRole && role !== 'captain') {
      if (!captain || !defaultParent(options,role,captain)) errors.push({field:'captain', code:'invalid_parent'});
    }
    const adapter = options.vendors.find(v=>v.id===vendor);
    if (!adapter) {
      errors.push({field:'vendor', code:'invalid_field'});
    } else {
      const profile=adapter.profiles?.find(p=>p.id===form.profile);
      if (form.profile && !profile) errors.push({field:'profile',code:'invalid_field'});
      const models=profile ? [{id:profile.model,efforts:[]}] : adapter.models;
      const selected = models.find(m=>m.id===(model || 'default'));
      if (model && !selected) errors.push({field:'model', code:'invalid_model'});
      if (effort && !selected?.efforts.includes(effort)) errors.push({field:'effort', code:'invalid_effort'});
      const allowedSeats = vendorSeats(adapter);
      if (seat && !allowedSeats.includes(seat)) errors.push({field:'seat', code:'invalid_field'});
    }
    if (errors.length) return {body:null, errors};
    const body = {name,role,vendor};
    if (role !== 'captain') body.captain = captain;
    if (model && model !== 'default') body.model = model;
    if (effort) body.effort = effort;
    const allowedSeats = vendorSeats(adapter);
    if (form.profile) body.profile=form.profile;
    if (seat) body.seat = seat;
    else if (allowedSeats.length) body.seat = defaultSeat(adapter);
    if (cwd) body.cwd = cwd;
    if (form.brief?.trim()) body.brief = form.brief.trim();
    return {body, errors:[]};
  }
  function createBody(options,form) {
    const {body, errors} = validateCreate(options,form);
    if (errors.length) {
      const first = errors[0];
      throw problem(first.code, first.field, first.detail);
    }
    return body;
  }
  function isFormError(op) {
    if (!op?.submitRejected || op.action !== 'create') return false;
    if (['read_only','request_id_conflict'].includes(op.reason)) return false;
    return Boolean(op.field || ['invalid_field','invalid_parent','invalid_model','invalid_effort','invalid_cwd','duplicate_name'].includes(op.reason));
  }
  const warn = p => ['busy','draft','unknown'].includes(p.live);
  const level = p => p.role === 'crew' && p.confirmation === 'single' && !warn(p) ? 'single' : 'double';
  // The terminal could not be proven, so a retry cannot help; moving it into tmux can.
  const migrate = reason => ['unsupported_backend','binding_unknown','ambiguous_terminal'].includes(reason);
  function controller({request,endpoint,refresh,change,id=()=>crypto.randomUUID(),delay,maxReads=120,maxFailures=5}) {
    let current, io;
    function switchBoard(board) {
      if (!current || current.board===board) return;
      current.busy=false;
      current=null;
      io?.abort();
    }
    async function start(board,action,fields,notify=change) {
      switchBoard(board);
      if (current?.busy || !['create','close'].includes(action)) return;
      const op=current={board,action,request_id:id(),busy:true,state:'pending'};
      notify(op);
      let failures=0;
      try {
        for (let attempt=0; attempt<=maxReads && op===current; attempt++) {
          const submit=attempt===0;
          const abort=io=new AbortController();
          const timer=setTimeout(()=>abort.abort(),12000);
          let response,data;
          try {
            const options={signal:abort.signal,cache:'no-store'};
            if (submit) Object.assign(options,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...fields,request_id:op.request_id})});
            const path=submit?'member-'+action:'member-operation?request_id='+encodeURIComponent(op.request_id);
            response=await request(endpoint(board,path),options);
            data=await response.json();
          } catch {
            // A missing submit reply may already have created an operation.
          } finally { clearTimeout(timer); }
          if (current!==op) return;
          if (response && response.status>=400 && response.status<500) {
            op.reason=(!submit && response.status===404) ? 'no_operation' : data?.error || (response.status===403?'read_only':'operation_failed');
            op.field=submit && typeof data?.field==='string' && formFields.includes(data.field) ? data.field : null;
            op.submitRejected=submit;
            break;
          }
          if (submit) op.accepted=true;
          if (!submit) {
            const valid=response?.ok && data?.request_id===op.request_id && data.action===action &&
              (action!=='close' || data.member===fields.member) && ['pending','running','done'].includes(data.state);
            if (valid) {
              failures=0;
              op.state=data.state;
              op.step=data.step;
              if (data.state==='done') {
                op.code=data.code;
                op.reason=data.code==='OK'?null:data.reason || 'operation_failed';
                break;
              }
            } else failures++;
          }
          if (failures>=maxFailures || attempt===maxReads) { op.reason='no_operation'; break; }
          const waiting=io=new AbortController();
          notify(op);
          if (op===current) await delay(submit?0:1250,waiting.signal);
        }
      } finally {
        op.busy=false;
        if (op===current) { io=null;refresh(board);notify(op); }
      }
    }
    return {start,switchBoard,get current(){return current;}};
  }
  const api={parents,defaultParent,validateName,validateCreate,createBody,isFormError,formFields,maxNameLength,vendorName,splitPath,stepLabels,stepProgress,motion,motionDuration,warn,level,migrate,message,steps,controller,roles,seatName,vendorSeats,defaultSeat};
  if (typeof module!=='undefined') module.exports=api;
  if (typeof window!=='undefined') window.MemberOps=api;
})();
