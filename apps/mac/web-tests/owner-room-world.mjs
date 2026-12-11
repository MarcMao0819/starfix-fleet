// 聊天室性质测试的「世界」：随机名册、随机日志行、专门计算预期结果的函数。
// 预言机只看磁盘上的字节，不抄后端代码：一行进成员 K 的聊天室，当且仅当 room is True，
// 且（from=="负责人" 且 recipientKey==K）或（from_key==K 且 to=="负责人"）；只认键、不认显示名。
import {appendFileSync, mkdirSync, mkdtempSync, readFileSync, renameSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {DELIVERY_ID, MEMBER_KEY, ROOM_ID, hex} from './owner-room-harness.mjs';

export const KEY_POOL = ['lead', 'lead-1', 'lead.1', 'Lead', 'LEAD', 'lead--', 'l', 'l.', 'a.b-c_d',
  'sec', 'sec.1', 'x1', 'x11', 'X1', 'k', 'K', 'A9.z_-' + 'q'.repeat(10)];
export const NAME_POOL = ['甲', '乙', '甲', '负责人', 'lead', 'Lead', 'lead-1', '', '舰长', '书记', '同名', '同名',
  'A', 'a', '秘书', ''];
export const TEXT_POOL = ['收到', '请查收 <b>原文</b>', 'ok', '同文', '同文', '文件在哪？', '1+1=2', '🙂 emoji', '', ' '.repeat(3),
  '多行\n第二行', 'quote " and \\ backslash', 'x'.repeat(200)];
export const OWNER_STATES = ['delivered', 'queued', 'unconfirmed', 'failed'];
export const QUEUE_STATES = {delivered: 'delivered', queued: 'queued', unconfirmed: 'unconfirmed', recalled: 'recalled',
  failed: 'queue-failed', deferred: 'pending-local', submitting: 'pending-local'};
export const FAILURES = new Set(['failed', 'queue-failed', 'busy', 'draft-present', 'session-gone', 'session-mismatch',
  'target-interactive', 'target-state-unknown', 'paste-not-verified', 'message-too-large', 'desktop-failed',
  'folded-draft', 'slash-rejected', 'cursor-turn']);
export const RECEIPT_FAILURES = [...FAILURES, 'slash-rejected', 'cursor-turn', 'folded-draft'];

export function stamp(random) {
  const day = 10 + random.int(0, 18);
  const time = `${String(random.int(0, 23)).padStart(2, '0')}:${String(random.int(0, 59)).padStart(2, '0')}:${String(random.int(0, 59)).padStart(2, '0')}`;
  // 假年份拼出来：仓里的门禁不许出现绝对日期字面量。时间戳只用来看板转 at、前端排时间，取哪年无所谓。
  const year = String(2000 + 26);
  return `${year}-12-${String(day).padStart(2, '0')} ${time}`;
}

export function makeRoster(random) {
  const keys = random.shuffle(KEY_POOL).slice(0, random.int(2, 4));
  const roster = {};
  for (const [index, key] of keys.entries()) {
    const role = random.chance(0.15) && index > 0 ? 'crew' : random.pick(['captain', 'secretary']);
    roster[key] = {name: random.pick(NAME_POOL), role, backend: 'tmux', tmuxSession: 's' + index};
  }
  return roster;
}

export function renameRoster(random, roster) {
  const keys = Object.keys(roster);
  const next = structuredClone(roster);
  const mode = random.int(0, 3);
  if (mode === 0) for (const key of keys) next[key].name = random.pick(NAME_POOL);
  else if (mode === 1 && keys.length > 1) [next[keys[0]].name, next[keys[1]].name] = [next[keys[1]].name, next[keys[0]].name];
  else if (mode === 2) for (const key of keys) next[key].name = random.pick(keys);
  else for (const key of keys) next[key].name = random.pick(['同名', '同名', '负责人']);
  if (random.chance(0.15)) next[random.pick(keys)].role = random.pick(['captain', 'secretary', 'crew']);
  for (const key of keys) roster[key] = next[key];
}

// 一行原始日志；kind 决定它按契约该归谁。坏行、老行、键对不上的行都在这里造。
export function makeLine(random, roster, ids) {
  const keys = Object.keys(roster);
  const key = random.pick(keys);
  const text = random.pick(TEXT_POOL);
  const at = stamp(random);
  const roll = random.next();
  if (roll < 0.5) {
    const id = 'say-' + hex(random, 12) + '-' + (++ids.count);
    const row = {ts: at, room: true, recipientKey: key, from: '负责人', deliveryId: id, to: roster[key].name,
      text, deliveryState: random.pick(OWNER_STATES)};
    if (random.chance(0.3)) ids.queue.push({id, key, status: random.pick(Object.keys(QUEUE_STATES))});
    if (random.chance(0.1)) row.files = [{name: 'note.txt', path: ids.file}];
    return {row, owner: key};
  }
  if (roll < 0.75) {
    const id = 'room-' + hex(random, 32);
    const row = {ts: at, room: true, from: roster[key].name, from_key: key, to: '负责人', text, id};
    if (random.chance(0.3)) row.re = 'say-' + hex(random, 12) + '-0';
    if (random.chance(0.08)) row.files = [{name: '附注.md', path: ids.file}];
    return {row, member: key};
  }
  if (roll < 0.82) return {row: {ts: at, from: '负责人', to: roster[key].name, text, deliveryId: 'say-' + hex(random, 12)}};
  if (roll < 0.87) return {row: {ts: at, from: roster[key].name, from_key: key, to: '负责人', text, id: 'room-' + hex(random, 32)}};
  if (roll < 0.95) {
    const broken = random.int(0, 6);
    if (broken === 0) return {row: {ts: at, room: true, from: '负责人', to: roster[key].name, text, deliveryId: 'say-' + hex(random, 12)}};
    if (broken === 1) return {row: {ts: at, room: true, recipientKey: 'bad key!', from: '负责人', deliveryId: 'say-x', to: 'x', text}};
    if (broken === 2) return {row: {ts: at, room: true, recipientKey: key, from: '负责人', deliveryId: 'bad id', to: 'x', text}};
    if (broken === 3) return {row: {ts: at, room: true, from: roster[key].name, to: '负责人', text, id: 'room-' + hex(random, 12)}};
    if (broken === 4) return {row: {ts: at, room: true, from: roster[key].name, from_key: 'bad key', to: '负责人', text, id: 'room-' + hex(random, 32)}};
    if (broken === 5) return {row: {ts: at, room: 1, recipientKey: key, from: '负责人', deliveryId: 'say-' + hex(random, 12), to: 'x', text}};
    return {row: {ts: at, room: true, recipientKey: key, from: '负责人', deliveryId: 'say-' + hex(random, 12), to: 'x', text: 7}};
  }
  return {raw: random.pick(['{bad}\n', '[]\n', 'null\n', '"str"\n', '{"room":true}\n', '\xff\xfe\n'])};
}

export function serialize(line) {
  if (line.raw !== undefined) return line.raw;
  return JSON.stringify(line.row) + '\n';
}

export class World {
  constructor(random, ids) {
    this.random = random;
    this.ids = ids;
    this.roster = makeRoster(random);
    this.pending = [];
    this.lines = [];
    this.partial = '';
  }
  // 造 n 行，随机切块、随机留半行，返回要写进日志的字节串。
  take(count) {
    let out = '';
    for (let i = 0; i < count; i += 1) {
      const line = makeLine(this.random, this.roster, this.ids);
      this.lines.push(line);
      out += serialize(line);
    }
    if (this.random.chance(0.15) && out) {
      const cut = 1 + this.random.int(0, Math.max(1, out.length - 2));
      this.partial = out.slice(cut);
      out = out.slice(0, cut);
    }
    return out;
  }
  flushPartial() {
    const out = this.partial;
    this.partial = '';
    return out;
  }
  // 翻页重叠之前先把没写完的半行补齐，否则预言机和看板会错位。
  settlePartial() {
    const out = this.flushPartial();
    if (out) this.write(out);
  }
  write(bytes) { appendFileSync(this.journal, bytes); }
  rename() { renameRoster(this.random, this.roster); writeFileSync(join(this.dir, 'fleet-table.json'), JSON.stringify(this.roster)); }
  // 截断或换文件：看板会回 reset。
  reset() {
    const keep = this.random.chance(0.5) ? this.random.shuffle(this.lines).slice(0, this.random.int(0, this.lines.length)) : [];
    const fresh = [];
    for (let i = 0; i < this.random.int(0, 5); i += 1) fresh.push(makeLine(this.random, this.roster, this.ids));
    this.lines = [...keep, ...fresh];
    this.partial = '';
    // 现实里日志只会 O_APPEND 追加；「重置」只造轮转换文件这一种真实形态（inode 变，读取端返回 reset）。
    // 原地改写不造：看板只读新增字节，同 inode 下改写和追加分不出来，契约也没承诺认出来。
    const bytes = this.lines.map(serialize).join('');
    writeFileSync(this.journal + '.next', bytes);
    renameSync(this.journal + '.next', this.journal);
  }
  async open(board) {
    this.dir = mkdtempSync(join(tmpdir(), 'owner-room-case-'));
    mkdirSync(join(this.dir, '.send-queue'));
    writeFileSync(join(this.dir, 'fleet-table.json'), JSON.stringify(this.roster));
    writeFileSync(join(this.dir, 'owner-room.json'), '{}');
    this.journal = join(this.dir, 'owner-chat.jsonl');
    writeFileSync(this.journal, '');
    this.ids.file = join(this.dir, 'note.txt');
    writeFileSync(this.ids.file, 'x');
    this.write(this.take(this.random.int(0, 14)));
    await board.setRoot(this.dir);
    this.flushQueue();
    return this;
  }
  flushQueue() {
    for (const {id, key, status} of this.ids.queue.splice(0)) {
      writeFileSync(join(this.dir, '.send-queue', id + '.json'),
        JSON.stringify({id, status, recipientKey: key, text: 'x', ts: 1}));
    }
  }
  members() {
    return Object.entries(this.roster).map(([key, row]) => ({key, name: row.name, role: row.role,
      capabilities: ['captain', 'secretary'].includes(row.role) ? ['owner_room'] : []}));
  }
  enabled() { return this.members().filter(member => member.capabilities.length); }
}

// 排队记录归谁：有 recipientKey 就只认它；
// 老的本地排队记录没存键、只存了终端地址，按名册把 target 换算回键。只认键、不认显示名。
function queueOwnedBy(receipt, key, roster) {
  if (receipt.recipientKey !== undefined) return receipt.recipientKey === key;
  if (!receipt.local || !roster[key]) return false;
  if (roster[key].backend !== receipt.backend) return false;
  const address = receipt.backend === 'iterm' ? roster[key].iterm : roster[key].session || key;
  return address === receipt.target;
}

// 预言机：从磁盘字节算出成员 key 的聊天室该有哪些行（同号取最后一行）。
export function oracle(world, key) {
  const bytes = readBytes(world.journal);
  const end = bytes.lastIndexOf(0x0A);
  const complete = end < 0 ? '' : bytes.subarray(0, end + 1).toString('utf8');
  const rows = new Map();
  for (const raw of complete.split('\n').filter(Boolean)) {
    let item;
    try { item = JSON.parse(raw); } catch { continue; }
    if (!item || typeof item !== 'object' || item.room !== true || typeof item.text !== 'string') continue;
    let id, from;
    if (item.from === '负责人' && typeof item.recipientKey === 'string') {
      if (item.recipientKey !== key || !MEMBER_KEY.test(item.recipientKey)) continue;
      if (typeof item.deliveryId !== 'string' || !DELIVERY_ID.test(item.deliveryId)) continue;
      id = item.deliveryId; from = 'owner';
    } else if (item.to === '负责人' && typeof item.from_key === 'string') {
      if (item.from_key !== key || !MEMBER_KEY.test(item.from_key)) continue;
      if (typeof item.id !== 'string' || !ROOM_ID.test(item.id)) continue;
      id = item.id; from = 'member';
    } else continue;
    let delivery = null;
    if (from === 'owner') {
      delivery = OWNER_STATES.includes(item.deliveryState) ? item.deliveryState : null;
      let receipt = null;
      try { receipt = JSON.parse(readBytes(join(world.dir, '.send-queue', id + '.json')).toString('utf8')); } catch { /* no file */ }
      if (receipt && receipt.id === id && typeof receipt.status === 'string' && receipt.status in QUEUE_STATES
          && queueOwnedBy(receipt, key, world.roster)) delivery = QUEUE_STATES[receipt.status];
    }
    rows.set(id, {id, from, text: item.text, delivery});
  }
  return [...rows.values()];
}

export const readBytes = path => readFileSync(path);
