// 從網頁程式抽出所有中文介面文字。${…} 換成 {}，標籤切開，所以每一筆就是畫面上的一段文字。
const {readFileSync} = require('node:fs');
const path = require('node:path');
const HAN = /[\u4e00-\u9fff]/;

// 收集字串和樣板；跳過註解與正規表示式。回傳樣板結束的位置，巢狀的 ${…} 會遞迴處理。
function scan(code, found, i = 0, until = '') {
  let depth = 0, last = '';
  while (i < code.length) {
    const c = code[i], two = code.slice(i, i + 2);
    if (two === '//') { i = code.indexOf('\n', i); if (i < 0) return code.length; continue; }
    if (two === '/*') { i = code.indexOf('*/', i) + 2; continue; }
    if (c === "'" || c === '"') {
      let text = '', j = i + 1;
      while (code[j] !== c) {
        if (j >= code.length || code[j] === '\n') throw new Error('字串沒有結尾：' + code.slice(i, i + 80));
        if (code[j] === '\\') { text += code[j + 1] === 'n' ? '\n' : code[j + 1]; j += 2; } else text += code[j++]; }
      found.push(text); i = j + 1; last = c; continue;
    }
    if (c === '`') {
      let text = '', j = i + 1;
      while (code[j] !== '`') {
        if (code[j] === '\\') { text += code[j + 1] === 'n' ? '\n' : code[j + 1]; j += 2; }
        else if (code.startsWith('${', j)) { text += '{}'; j = scan(code, found, j + 2, '}') + 1; }
        else text += code[j++];
      }
      found.push(text); i = j + 1; last = c; continue;
    }
    if (c === '/' && (/[=(,:;!&|?{}[>\n]/.test(last) || !last || /\b(return|typeof)\s*$/.test(code.slice(Math.max(0, i - 8), i)))) {
      let j = i + 1, set = false;
      while (set || code[j] !== '/') { if (code[j] === '\\') j++; else if (code[j] === '[') set = true; else if (code[j] === ']') set = false; j++; }
      i = j + 1; last = '/'; continue;
    }
    if (c === '{') depth++;
    if (c === '}') { if (until && !depth) return i; depth--; }
    if (/\S/.test(c)) last = c;
    i++;
  }
  return i;
}

function pieces(markup) {
  const out = [];
  for (const m of markup.matchAll(/\b(?:title|aria-label|placeholder|alt)=(?:"([^"]*)"|'([^']*)')/g)) out.push(m[1] ?? m[2]);
  out.push(...markup.replace(/<!--[\s\S]*?-->/g, '').replace(/<\/?[a-z{][^<>]*>/gi, '\u0000').split(/\u0000|<\/?[a-z][^<>]*$|^[^<>]*">/i));
  return out;
}
const tidy = s => s.replace(/&nbsp;/g, ' ').replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/\s+/g, ' ').trim();

// Jinja：{{ }} 和 ${} 一樣換成 {}，{% %} 把文字切開；寫在裡面的中文字串另外收。
function jinja(text, found) {
  text = text.replace(/\{\{([\s\S]*?)\}\}|\{%([\s\S]*?)%\}/g, (_, value, statement) => {
    for (const m of (value ?? statement).matchAll(/'([^']*)'|"([^"]*)"/g)) found.push(m[1] ?? m[2]);
    return value === undefined ? '\u0001' : '{}';
  });
  return text.replace(/<[^<>]*>/g, tag => tag.replace(/\u0001/g, '')).replace(/\u0001/g, '\u0000');
}
function strings(file) {
  const found = [];
  let text = readFileSync(path.join(__dirname, '../app', file), 'utf8').replace(/\r\n/g, '\n');
  if (file.endsWith('.html')) text = jinja(text, found);
  if (file.endsWith('.js')) scan(text, found);
  else {
    for (const m of text.matchAll(/<script>([\s\S]*?)<\/script>/g)) scan(m[1], found);
    found.push(text.replace(/<(script|style)\b[\s\S]*?<\/\1>/g, '\u0000'));
  }
  return [...new Set(found.filter(s => HAN.test(s)).flatMap(pieces).map(tidy).filter(s => HAN.test(s)))];
}
const FILES = ['base', 'ask', 'catalog', 'history', 'index', 'terms', 'components/catalog_editor', 'components/catalog_shop', 'components/header',
  'components/pagination'].map(f => `templates/${f}.html`).concat(['app', 'ask', 'catalog', 'catalog-map', 'price-review', 'street-map', 'weekly'].map(f => `static/${f}.js`));
module.exports = {strings, FILES, HAN};
if (require.main === module) for (const f of process.argv.slice(2)) { console.log('## ' + f); for (const s of strings(f)) console.log(s); }
