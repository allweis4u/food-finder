// 介面語言。原始碼直接寫繁體中文，英文介面在畫面更新時照 i18n.en.js 換掉，
// 所以伺服器回來的錯誤訊息也一起處理。逐字稿、翻譯和字典解釋是內容，不翻。
// The source strings are Traditional Chinese; the English interface swaps them using i18n.en.js.
const I18n = (() => {
  const saved = (() => { try { return localStorage.lang; } catch { return ''; } })();
  const lang = ['zh', 'en'].includes(saved) ? saved : /^zh/i.test(navigator.language || '') ? 'zh' : 'en';
  const locale = lang === 'zh' ? 'zh-TW' : 'en-US';
  const HAN = /[\u4e00-\u9fff]/;
  const ATTRS = ['title', 'aria-label', 'placeholder', 'alt', 'label'];
  const CONTENT = 'script,style,.zh,.vz,.vd,.z.hid,.exz,.teaser,.dt-zh,[data-content]';
  const phrases = typeof I18N_EN === 'undefined' ? {} : I18N_EN;
  const escape = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const literal = key => key.replace(/\{\}|\s/g, '').length;
  // {} 代表會變的部分。原文寫成「{} 分」時，前面要有空白或不是中文，才不會把「大部分」當成分數。
  // 字多的先比，免得短句搶走長句。
  const patterns = Object.keys(phrases).filter(key => key.includes('{}')).sort((a, b) => literal(b) - literal(a))
    .map(key => {
      const pieces = key.split('{}'), gap = '(?:\\s+|(?<![\\u4e00-\\u9fff])|(?![\\u4e00-\\u9fff]))';
      const source = pieces.map((piece, i) => (i && piece.startsWith(' ') ? gap : i ? '\\s*' : '') + escape(piece.trim())
        + (i < pieces.length - 1 ? (piece.endsWith(' ') ? gap : '\\s*') + '(.*?)' : '')).join('');
      return [new RegExp('^' + source + '$', 's'), phrases[key]];
    });
  const parts = Object.keys(phrases).filter(key => !key.includes('{}') && key.length > 1).sort((a, b) => b.length - a.length);
  const inside = parts.length ? new RegExp('(?<![\\u4e00-\\u9fff])(?:' + parts.map(escape).join('|') + ')(?![\\u4e00-\\u9fff])', 'g') : null;
  const cache = new Map();

  // 譯文裡的 {} 依序放回，{1} 指定第幾個，{s} 看前一個數字決定要不要加複數。
  function fill(text, values) {
    let next = 0, last = '';
    return text.replace(/\{(\d*|s)\}/g, (_, n) => {
      if (n === 's') return last === '1' ? '' : 's';
      return last = values[n === '' ? next++ : n - 1] ?? '';
    }).replace(/ {2,}/g, ' ').trim();
  }
  function phrase(text) {
    if (!HAN.test(text)) return text;
    if (Object.hasOwn(phrases, text)) return fill(phrases[text], []);
    for (const [pattern, english] of patterns) {
      const match = text.match(pattern);
      // 抓到「A · B」表示這句其實是好幾段接起來的，留給下面切開再翻
      if (match && !match.slice(1).some(value => /(^|\s)·(\s|$)/.test(value) && HAN.test(value))) return fill(english, match.slice(1).map(phrase));
    }
    const pieces = text.split(text.includes('·') ? /(\s*·\s*)/ : /(\s*・\s*)/);
    if (pieces.length > 1) return pieces.map(piece => piece === '・' ? ' · ' : phrase(piece)).join('');
    return inside ? text.replace(inside, key => fill(phrases[key], [])) : text;
  }
  function t(text) {
    text = String(text);
    if (lang === 'zh' || !HAN.test(text)) return text;
    if (!cache.has(text)) {
      if (cache.size > 5000) cache.clear();
      const [, before, middle, after] = text.match(/^(\s*)([\s\S]*?)(\s*)$/);
      cache.set(text, before + phrase(middle.replace(/\s+/g, ' ')) + after);
    }
    return cache.get(text);
  }

  function attributes(node) {
    for (const name of ATTRS) {
      const value = node.getAttribute(name), english = value && t(value);
      if (english !== value) node.setAttribute(name, english);
    }
  }
  function translate(node) {
    const element = node.nodeType === 3 ? node.parentElement : node;
    if (node.nodeType !== 3 && node.nodeType !== 1 || element?.closest(CONTENT)) return;
    if (node.nodeType === 1) {
      attributes(node);
      if (node.tagName !== 'TEXTAREA') node.childNodes.forEach(translate);
      return;
    }
    if (element?.tagName === 'TEXTAREA') return;
    let english = node.data.trim() === '。' ? node.data.replace('。', '.') : t(node.data);   // 連結後面單獨的句點
    if (english === node.data) return;
    // 中文和旁邊的連結、粗體之間不用空格，英文要
    if (node.nextSibling?.nodeType === 1 && /[\w,:.”)]$/.test(english)) english += ' ';
    if (node.previousSibling?.nodeType === 1 && /^[\w“(]/.test(english)) english = ' ' + english;
    node.data = english;
  }

  document.documentElement.lang = lang === 'zh' ? 'zh-Hant' : 'en';
  if (lang === 'en') {
    new MutationObserver(records => {
      for (const {type, target, addedNodes} of records) {
        if (type === 'childList') addedNodes.forEach(translate);
        else if (type === 'characterData') translate(target);
        else if (!target.closest(CONTENT)) attributes(target);
      }
    }).observe(document, {subtree:true, childList:true, characterData:true, attributes:true, attributeFilter:ATTRS});
    translate(document.documentElement);
    for (const name of ['alert', 'confirm', 'prompt']) {
      const show = window[name]?.bind(window);
      window[name] = (text, ...rest) => show(String(text).split('\n').map(t).join('\n'), ...rest);
    }
  }
  // 切換鈕寫的是「換過去之後」的語言。
  const label = button => { button.textContent = lang === 'zh' ? 'EN' : '中文'; button.title = lang === 'zh' ? 'Switch to English' : '切換成繁體中文'; button.lang = lang === 'zh' ? 'en' : 'zh-Hant'; };
  document.addEventListener('DOMContentLoaded', () => document.querySelectorAll('[data-lang-switch]').forEach(label));
  document.addEventListener('click', event => {
    if (!event.target.closest?.('[data-lang-switch]')) return;
    localStorage.lang = lang === 'zh' ? 'en' : 'zh';
    location.reload();
  });
  return {lang, locale, t};
})();
