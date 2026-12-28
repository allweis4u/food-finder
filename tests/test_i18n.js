// node --test tests/test_i18n.js
const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {strings, FILES, HAN} = require('./i18n_strings.js');
const read = name => readFileSync(path.join(__dirname, '..', name), 'utf8').replace(/\r\n/g, '\n');
const EN = vm.runInNewContext(read('app/static/i18n.en.js') + ';I18N_EN');

function load(languages, saved) {
  const document = {documentElement:{nodeType:1, closest:() => null, getAttribute:() => null, childNodes:[]}, addEventListener() {}, querySelectorAll:() => []};
  return vm.runInNewContext(read('app/static/i18n.en.js') + read('app/static/i18n.js') + ';I18n', {document, localStorage:{lang:saved}, navigator:{language:languages},
    window:{alert() {}, confirm() {}}, MutationObserver:class { observe() {} }});
}

test('每一句介面文字都有英文，英文裡沒有殘留中文', () => {
  const i18n = load('en-US');
  const missing = FILES.flatMap(file => strings(file).filter(s => s !== '巷').filter(s => HAN.test(i18n.t(s))).map(s => `${file}: ${s}`));
  assert.deepEqual(missing, []);
  for (const [zh, en] of Object.entries(EN)) assert.ok(!HAN.test(en), zh);
});

test('譯文用詞和術語表一致', () => {
  const rows = [...read('docs/glossary.md').matchAll(/^\| ([\u4e00-\u9fff]+) \| ([^|]+) \|/gm)].filter(m => m[1] !== '中文');
  assert.ok(rows.length > 15);
  const wrong = [];
  for (const [, zh, forms] of rows) for (const [key, en] of Object.entries(EN)) {
    if (key.includes(zh) && en && !forms.split('/').some(form => en.toLowerCase().includes(form.trim().toLowerCase()))) wrong.push(`${zh}: ${key} → ${en}`);
  }
  assert.deepEqual(wrong, []);
});

test('接在一起的句子分段翻，資料裡的中文不動', () => {
  const {t} = load('en-GB');
  assert.equal(t('圈選範圍內共 1 家 · 有正餐價 1 家 · 價格待確認 0 家 · 顯示第 1–1 家'), '1 shop in your area · 1 with meal prices · 0 with unconfirmed prices · showing 1–1');
  assert.equal(t('距中心點直線約 320 公尺'), 'About 320 m from your location in a straight line');
  assert.equal(t('找店：全部店家 → 12 家'), 'Searched: all shops → 12 shops');
  assert.equal(t('餐廳・小吃 · 平價'), 'Restaurants · Inexpensive');
  assert.equal(t('木禾便當'), '木禾便當');
});

test('語言先看使用者選的，再看瀏覽器', () => {
  assert.equal(load('zh-TW').lang, 'zh');
  assert.equal(load('ja').lang, 'en');
  assert.equal(load('zh-TW', 'en').lang, 'en');
  assert.equal(load('en-US', 'zh').t('地圖'), '地圖');
});
