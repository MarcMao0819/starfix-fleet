// 读源码钉接线用的小工具。原来写在 usage-detail.test.mjs 里，桌面成员视图的回归（desktop-member-view.test.mjs）也要用，
// 挪到这里两边共用。
import { readFileSync } from 'node:fs';

export const webSource = name => readFileSync(new URL(`../Sources/FleetApp/Resources/web/${name}`, import.meta.url), 'utf8');

// 从 start（一个 `{`）起按花括号配对截到函数体末尾。
export function braces(source, start) {
  let depth = 0;
  for (let index = start; index < source.length; index += 1) {
    if (source[index] === '{') depth += 1;
    else if (source[index] === '}' && (depth -= 1) === 0) return source.slice(start, index + 1);
  }
  return source.slice(start);
}

// addEventListener('<事件>', <处理函数>)：把处理函数的正文取出来。三种写法：函数体、具名函数、不带花括号的箭头。
export function handlerBody(source, at) {
  let index = at;
  while (/\s/.test(source[index]) && index < source.length) index += 1;
  if (source[index] === '{') return braces(source, index);
  const name = /^[A-Za-z_$][\w$]*/.exec(source.slice(index))?.[0];
  if (!name) return source.slice(index, source.indexOf(');', index) + 1);
  const definition = new RegExp(`(?:function\\s+${name}\\s*\\(|(?:const|let|var)\\s+${name}\\s*=\\s*)`).exec(source);
  if (!definition) return name;
  let rest = definition.index + definition[0].length;
  if (definition[0].startsWith('function')) {
    while (source[rest] !== ')') rest += 1;
    rest += 1;
  }
  while (/\s/.test(source[rest])) rest += 1;
  if (source[rest] === '{') return braces(source, rest);
  if (source[rest] === '=' && source[rest + 1] === '>') {
    rest += 2;
    while (/\s/.test(source[rest])) rest += 1;
    if (source[rest] === '{') return braces(source, rest);
    return source.slice(rest, source.indexOf(';', rest) + 1);
  }
  return source.slice(definition.index, definition.index + 200);
}
