'use strict';

(function () {
  const seats = {main:'主号', pro:'2 号'};
  const seatName = seat => known(seats, seat) || '待核实';
  const busyWork = '先停下监听或等后台任务结束，再重试';
  const checkTerminal = '读不准它是否空闲，请先看终端';
  const reasons = {
    binding_required:'需要先核实会话绑定，可迁入 tmux', unsupported:'这个会话不支持切座',
    read_only:'当前看板只允许查看', legacy:'看板未提供切座信息', unavailable:'暂时无法切座',
    background_task:busyWork, interactive:busyWork, draft:'输入框里有没发的草稿，先发送或保存',
    scheduled_task:'原会话挂着定时任务，请先记下并删掉，换完再重建',
    turn_busy:checkTerminal, state_unknown:checkTerminal, operation_in_progress:'另一个切座操作还在进行',
    not_foreground:'请先在终端查看前台会话，再重试', member_missing:'清单里没有这个人，请刷新或补登记',
    unsupported_backend:'暂不支持，先迁入 tmux', not_claude:'只有 Claude 成员可以切座',
    pro_unavailable:'2 号暂不可用', binding_changed:'会话绑定已变，请重新核实',
    startup_failed:'目标座启动失败', verification_failed:'未能核实目标座', recovery_failed:'未能恢复原座',
  };
  const codes = {
    OK:'切座成功', ALREADY:'已在目标座', SKIP_BUSY:'已跳过', NOT_FOUND:'未找到成员',
    UNSUPPORTED:'不支持切座', SKIP_BIG:'上下文超过上限，保留原座', FAILED:'切座失败',
  };
  const recoveries = {restored_original:'已退回原座', unverified:'待核实'};
  const errors = {
    400:'请求无效，请刷新名单后重新选择', 413:'一次选的人太多，请分批提交',
    403:'只允许在本机管理看板切座', 409:'请求编号冲突，请重新选择成员再提交',
    404:'请核实当前座位后再决定是否重试', not_board_owner:'请在起看板的那个窗口操作。',
  };
  const pending = {pending:'排队中', running:'正在切座'};
  function known(dict, key) { return Object.hasOwn(dict, key) ? dict[key] : ''; }
  function member(boardRow, local) {
    const live = boardRow?.vendor_basis === 'live' && typeof boardRow?.vendor_live === 'string'
      ? boardRow.vendor_live.trim() : '';
    const vendor = live || boardRow?.vendor || local?.vendor || '';
    const family = typeof vendor === 'string' ? vendor.trim().toLowerCase().split(/[\s（(-]/)[0] : '';
    if (family !== 'claude') return null;
    const seat = boardRow?.seat;
    const reported = seat === null || Object.hasOwn(seats, seat);
    const complete = reported && typeof boardRow.can_reseat === 'boolean' && Object.hasOwn(boardRow, 'reseat_reason');
    const reason = !complete ? 'legacy' : boardRow.reseat_reason;
    return {key:boardRow?.key || local.key, name:local?.name || boardRow?.name || boardRow?.key || local.key,
      seat:reported ? seat : null, reported, can:complete && boardRow.can_reseat && reason === null,
      reason:reason || (boardRow?.can_reseat ? '' : 'unavailable')};
  }
  function roster(board, locals) {
    const byKey = new Map((locals || []).map(row => [row.key, row]));
    const rows = new Map((board?.members || []).map(row => [row.key, row]));
    return Array.from(new Set([...byKey.keys(), ...rows.keys()]), key => member(rows.get(key), byKey.get(key))).filter(Boolean);
  }
  function resultText(row) {
    if (row.state !== 'done') return [known(pending, row.state) || '状态待核实'];
    return [known(codes, row.code) || '状态待核实', known(reasons, row.reason), known(recoveries, row.recovery)].filter(Boolean);
  }
  function counts(rows) {
    const totals = {ok:0, already:0, skipped:0, failed:0};
    for (const row of rows) {
      if (row.state !== 'done') continue;
      if (row.code === 'OK') totals.ok++;
      else if (row.code === 'ALREADY') totals.already++;
      else if (['SKIP_BUSY','NOT_FOUND','UNSUPPORTED','SKIP_BIG'].includes(row.code)) totals.skipped++;
      else if (row.code === 'FAILED') totals.failed++;
    }
    return totals;
  }
  function confirmLines(members, target, tr) {
    return members.map(row => row.name + ' · ' + tr(seatName(row.seat)) + ' → ' + tr(seatName(target)));
  }

  function waitForPoll(ms, signal) {
    return new Promise(resolve => {
      const timer = setTimeout(finish, ms);
      function finish() {
        clearTimeout(timer);
        signal.removeEventListener('abort', finish);
        resolve();
      }
      signal.addEventListener('abort', finish, {once:true});
    });
  }

  const maxFailedStatusReads = 5;
  function validStatus(data, requestID, keys) {
    if (data?.request_id !== requestID || !['pending','running','done'].includes(data.state) ||
        !Array.isArray(data.results) || data.results.length !== keys.size) return false;
    const reported = new Set();
    for (const row of data.results) {
      if (!row || !keys.has(row.member) || reported.has(row.member) ||
          !['pending','running','done'].includes(row.state)) return false;
      reported.add(row.member);
    }
    return true;
  }

  // Losing the status response never causes a second submission.
  function controller({fetcher, endpoint, refresh, change, id = () => crypto.randomUUID(),
                       delay = waitForPoll}) {
    let current, activeIO;
    function switchBoard(board) {
      if (!current || current.board === board) return;
      current.busy = false;
      current = null;
      activeIO?.abort();
      activeIO = null;
    }
    async function start(board, selection, seat, source) {
      switchBoard(board);
      if (current?.busy || !endpoint(board, 'reseat') || !Object.hasOwn(seats, seat)) return;
      const members = Array.from(new Map(selection.filter(row => row.can).map(row => [row.key, row])).values());
      if (!members.length) return;
      const request_id = id();
      const keys = members.map(row => row.key);
      const requestedKeys = new Set(keys);
      const op = current = {board, members, request_id, seat, source, busy:true, notice:'',
        results:keys.map(member => ({member, state:'pending'}))};
      change();
      const status = endpoint(board,'reseat-status') + '?request_id=' + encodeURIComponent(request_id);
      function markUnverified() {
        op.notice = errors[404];
        op.results = op.results.map(row => row.state === 'done' ? row : {member:row.member, state:'unverified'});
        refresh(board);
      }
      let submit = true, failedReads = 0;
      try {
        while (current === op) {
          const request = activeIO = new AbortController();
          const timeout = setTimeout(() => request.abort(), 12000);
          let response, data;
          try {
            const options = {cache:'no-store', signal:request.signal};
            if (submit) Object.assign(options, {method:'POST', headers:{'Content-Type':'application/json'},
              body:JSON.stringify({request_id, members:keys, seat})});
            response = await fetcher(submit ? endpoint(board, 'reseat') : status, options);
            if (response.ok || response.status === 403) data = await response.json();
          } catch {
            // A lost response can still belong to a running request.
          } finally {
            clearTimeout(timeout);
          }
          if (current !== op) break;
          if (response && !response.ok && response.status < 500) {
            const refusal = response.status === 403 && data?.error === 'not_board_owner' ? data.error : response.status;
            op.notice = known(errors, refusal) || '请核实当前座位后再决定是否重试';
            if (response.status === 404) markUnverified();
            break;
          }
          if (validStatus(data, request_id, requestedKeys)) {
            failedReads = 0;
            const byKey = new Map(data.results.map(row => [row.member, row]));
            const wasDone = new Set(op.results.filter(row => row.state === 'done').map(row => row.member));
            op.results = op.results.map(row => byKey.get(row.member) || row);
            op.notice = '';
            if (data.state === 'done') {
              if (op.results.every(row => row.state === 'done')) refresh(board);
              else markUnverified();
              break;
            }
            if (op.results.some(row => row.state === 'done' && !wasDone.has(row.member) &&
                (row.code === 'OK' || row.code === 'ALREADY' || row.recovery === 'unverified'))) refresh(board);
          } else if (!submit && ++failedReads >= maxFailedStatusReads) {
            markUnverified();
            break;
          } else {
            op.notice = '正在用原请求编号核实进度';
          }
          submit = false;
          const waiting = activeIO = new AbortController();
          change();
          if (current === op) await delay(1500, waiting.signal);
        }
      } finally {
        op.busy = false;
        if (current === op) {
          activeIO = null;
          change();
        }
      }
    }
    return {start, switchBoard, get current() { return current; }};
  }

  const api = {member, roster, seatName, reasons, codes, recoveries, errors, known, resultText, counts, confirmLines, waitForPoll, controller};
  if (typeof module !== 'undefined') module.exports = api;
  if (typeof window !== 'undefined') window.ClaudeSeats = api;
})();
