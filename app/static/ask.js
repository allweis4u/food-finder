const talk = document.querySelector('#talk');
const form = document.querySelector('#askForm');
const input = document.querySelector('#question');
const offline = document.querySelector('#offline');
const restart = document.querySelector('#restart');
let previous = '';
let busy = false;

const make = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
};
const pause = ms => new Promise(done => setTimeout(done, ms));

async function api(url, options) {
  const response = await fetch(url, options);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail && typeof body.detail === 'string' ? body.detail : '操作失敗，請稍後再試。');
  return body;
}

async function checkOnline() {
  try {
    offline.hidden = (await api('/api/ask/status')).online;
  } catch { offline.hidden = false; }
}

function shopCard(shop) {
  const item = make('li');
  const header = make('header');
  const title = make('h2');
  const link = make('a', '', shop.name);
  // max_price 留空才不會套用清單預設的 300 元上限，不然貴一點的店點過去會找不到。
  link.href = '/?' + new URLSearchParams({q: shop.name, area_id: 0, max_price: '', lunch: 'all'});
  title.append(link);
  const cost = make('span', 'cost');
  if (shop.price == null) cost.append(make('small', '', '價格未記錄'));
  else cost.append(make('small', '', shop.price_kind), `NT$${shop.price} 起`);
  header.append(title, cost);
  item.append(header);
  if (shop.reason) item.append(make('p', '', shop.reason));
  const far = shop.distance_m == null ? '' : shop.distance_m < 1000 ? `直線 ${shop.distance_m} 公尺` : `直線 ${(shop.distance_m / 1000).toFixed(1)} 公里`;
  const rating = shop.rating == null ? '' : `${shop.rating} 分（${shop.rating_source}）`;
  item.append(make('p', 'meta', [far, rating, shop.lunch, shop.address].filter(Boolean).join(' · ')));
  if (shop.warning) item.append(make('p', 'warn', shop.warning));
  return item;
}

async function ask(question) {
  if (busy) return;
  busy = true;
  form.querySelector('.green').disabled = true;
  const turn = make('article', 'turn');
  const steps = make('ul', 'steps');
  turn.append(make('p', 'mine', question), steps);
  talk.append(turn);
  const show = (done, waiting) => steps.replaceChildren(...done.map(s => make('li', '', s)), ...(waiting ? [make('li', 'busy', waiting)] : []));
  show([], '送出問題');
  turn.scrollIntoView({block: 'start', behavior: 'smooth'});
  try {
    const {id} = await api('/api/ask', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({question, previous})});
    input.value = '';
    let job;
    do {
      await pause(700);
      job = await api('/api/ask/' + id);
      show(job.steps, job.status === 'waiting' ? '等助理接手' : job.status === 'running' ? (job.steps.length ? '整理答案' : '想要查什麼') : '');
    } while (job.status === 'waiting' || job.status === 'running');
    if (job.status === 'failed') throw new Error(job.error);
    turn.append(make('p', 'reply', job.text));
    const picks = make('ul', 'picks');
    picks.append(...job.shops.map(shopCard));
    if (job.shops.length) turn.append(picks);
    previous = id;
    restart.hidden = false;
    input.placeholder = '可以接著問，例如：第二家的菜單有什麼？';
  } catch (error) {
    show([...steps.querySelectorAll('li:not(.busy)')].map(li => li.textContent), '');
    turn.append(make('p', 'reply failed', error.message));
    if (!input.value) input.value = question;
    checkOnline();
  }
  busy = false;
  form.querySelector('.green').disabled = false;
  input.focus({preventScroll: true});
}

form.addEventListener('submit', event => {
  event.preventDefault();
  if (input.value.trim()) ask(input.value.trim());
});
for (const chip of document.querySelectorAll('.examples .chip')) chip.onclick = () => ask(chip.textContent);
restart.onclick = () => {
  if (busy) return;
  previous = '';
  talk.replaceChildren();
  restart.hidden = true;
  input.placeholder = '例如：走路五分鐘內，200 元以下的飯';
  input.focus();
};
checkOnline();
setInterval(() => { if (!document.hidden) checkOnline(); }, 15000);
