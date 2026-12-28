'use strict';
const config = JSON.parse(document.getElementById('app-config').textContent);
const $ = id => document.getElementById(id);
const state = {areas:[], areaId:null, places:[], filtered:[], category:'all', source:'area', center:{lat:config.lat,lng:config.lng}, vertices:[], drawing:false, map:null, polygon:null, markers:[], missingIds:[], labels:{}, missing:0, savedTotal:0, selected:null};
const escapeHTML = v => String(v ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const safeUrl = url => {try {const u=new URL(url); return u.protocol==='https:' ? u.href : '';}catch{return '';}};
const category = p => p.types.some(t=>['bakery','dessert_shop','ice_cream_shop','confectionery'].includes(t)) ? 'dessert' : p.types.some(t=>['cafe','coffee_shop','tea_house'].includes(t)) ? 'cafe' : 'food';
const categoryLabel = p => ({dessert:'甜點・烘焙',cafe:'咖啡・茶飲',food:'餐廳・小吃'})[category(p)];
const area = () => state.areas.find(a=>a.id===state.areaId);
let toastTimer, pollBusy=false, resultsBusy=false, editingId=null, centerMarker=null, polygonListeners=[], mapRequested=false;
function toast(text){$('toast').textContent=text;$('toast').hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('toast').hidden=true,6500);}
async function api(path, options={}){
  const response=await fetch(path,{...options,headers:{'Content-Type':'application/json',...options.headers}});
  const body=await response.json();
  if(!response.ok){let message=body.detail;if(Array.isArray(message))message=message.map(e=>e.msg).join('；');throw Error(message||'操作失敗，請稍後再試。');}
  return body;
}
async function action(button,fn){button.disabled=true;try{await fn();}catch(e){toast(e.message);}finally{button.disabled=false;}}
function distance(p){const r=Math.PI/180,a=state.center.lat*r,b=p.lat*r,h=Math.sin((b-a)/2)**2+Math.cos(a)*Math.cos(b)*Math.sin((p.lng-state.center.lng)*r/2)**2;return 12742017.6*Math.asin(Math.min(1,Math.sqrt(h)));}
function score(p){const n=p.reviews||0;return (n*(p.rating||0)+50*4.1)/(n+50);}
function filteredPlaces(){
  const q=$('keyword').value.trim().toLocaleLowerCase(),rating=Number($('minRating').value),reviews=Number($('minReviews').value);
  let found=state.places.filter(p=>(state.category==='all'||category(p)===state.category)&&(!q||([p.name,p.address,state.source==='area' ? state.labels[p.id] : ''].join(' ')).toLocaleLowerCase().includes(q))&&(!rating||(p.rating??0)>=rating)&&(p.reviews||0)>=reviews);
  const sort=$('sort').value;
  return found.sort((a,b)=>sort==='distance'?distance(a)-distance(b):sort==='reviews'?(b.reviews||0)-(a.reviews||0):sort==='rating'?(b.rating||0)-(a.rating||0)||b.reviews-a.reviews:score(b)-score(a));
}
function priceLabel(p) {
  const labels = {PRICE_LEVEL_FREE:'免費', PRICE_LEVEL_INEXPENSIVE:'平價', PRICE_LEVEL_MODERATE:'中等價位', PRICE_LEVEL_EXPENSIVE:'較高價位', PRICE_LEVEL_VERY_EXPENSIVE:'高價位'};
  const format = money => {
    if (!money?.currencyCode) return '';
    const amount = Number(money.units ?? 0) + Number(money.nanos ?? 0) / 1e9;
    return new Intl.NumberFormat(I18n.locale, {style:'currency', currency:money.currencyCode, currencyDisplay:'code', maximumFractionDigits:2}).format(amount);
  };
  const low = format(p.price_range?.startPrice);
  const high = format(p.price_range?.endPrice);
  if (low && high) return low === high ? low : low + ' 至 ' + high;
  if (low) return low + ' 起';
  if (high) return high + ' 以下';
  return labels[p.price_level] || '價位未提供';
}
function labelButton(id) {
  return '<button type="button" class="text-button" data-label-id="' + escapeHTML(id) + '">編輯自訂名稱</button>';
}
function savedCard(id) {
  const label = state.labels[id] || '已存店家 · ' + id.slice(-7);
  const params = new URLSearchParams({api:'1', query:label, query_place_id:id});
  const link = config.demo ? '' : '<a href="https://www.google.com/maps/search/?' + escapeHTML(params.toString()) + '" target="_blank" rel="noopener">Google 地圖 ↗</a>';
  return '<article class="area-row"><strong>' + escapeHTML(label) + '</strong><div class="area-row-actions">' + labelButton(id) + link + '</div></article>';
}
function card(p){
  const website = safeUrl(p.website);
  const menuSearch = 'https://www.google.com/search?' + new URLSearchParams({q:[p.name,p.address,'菜單'].join(' ')});
  const cat=category(p),url=safeUrl(p.maps_url),dist=distance(p),opening=p.open_now===true?['營業中','']:p.open_now===false?['休息中','closed']:['時間未提供','closed'];
  const attrs=(p.attributions||[]).map(a=>{const u=safeUrl(a.providerUri);return u?`<a href="${escapeHTML(u)}" target="_blank" rel="noopener">${escapeHTML(a.provider)}</a>`:escapeHTML(a.provider);}).join(' · ');
  return `<article class="food-card${state.selected===p.id?' focus-card':''}" data-place="${escapeHTML(p.id)}"><div class="card-top"><span class="food-icon ${cat}">${{food:'♨',cafe:'☕',dessert:'◒'}[cat]}</span><span class="open-tag ${opening[1]}">${opening[0]}</span></div><h3>${escapeHTML(state.source==='area' && state.labels[p.id] || p.name)}</h3><p class="card-category">${categoryLabel(p)} · ${escapeHTML(priceLabel(p))}${config.demo?' · 示範店家':''}</p><div class="rating-line"><span class="star">★</span> ${p.rating??'—'} <small>(${Number(p.reviews||0).toLocaleString()} 則評論)</small></div><p class="card-address" title="${escapeHTML(p.address)}">${escapeHTML(p.address||'地址未提供')}</p><div class="card-bottom"><span>⌁ ${dist<1000?Math.round(dist)+' 公尺':(dist/1000).toFixed(1)+' 公里'} · 直線距離</span><span class="place-links">${state.source==='area'?labelButton(p.id):''}${!config.demo?`<a href="${escapeHTML(menuSearch)}" target="_blank" rel="noopener">搜尋菜單 ↗</a>`:''}${website?`<a href="${escapeHTML(website)}" target="_blank" rel="noopener">店家網站 ↗</a>`:''}${url?`<a href="${escapeHTML(url)}" target="_blank" rel="noopener">Google 地圖 ↗</a>` : (config.demo?'虛構資料':'')}</span></div>${attrs?`<p class="attributions">${attrs}</p>`:''}</article>`;
}
let resultPage = 1, resultFilterKey = '';
const resultPageSize = 20;
$('previousPage').onclick = () => { resultPage--; renderResults(); };
$('nextPage').onclick = () => { resultPage++; renderResults(); };
$('resultNumbers').onclick = event => {
  const button = event.target.closest('button[data-page]');
  if (!button) return;
  resultPage = Number(button.dataset.page);
  renderResults();
  $('resultNumbers').querySelector('[aria-current=page]')?.focus();
};
function renderResults(){
  state.filtered=filteredPlaces();
  const query = $('keyword').value.trim().toLocaleLowerCase();
  const canShowSaved = state.source === 'area' && state.category === 'all' &&
    Number($('minRating').value) === 0 && Number($('minReviews').value) === 0;
  const saved = canShowSaved ? state.missingIds.filter(id =>
    [id,state.labels[id]].join(' ').toLocaleLowerCase().includes(query)) : [];
  const count = state.filtered.length + saved.length;
  const key = JSON.stringify([state.areaId,state.source,query,state.category,$('sort').value,$('minRating').value,$('minReviews').value]);
  if (key !== resultFilterKey) resultPage = 1;
  resultFilterKey = key;
  const pageCount = Math.max(1, Math.ceil(count / resultPageSize));
  resultPage = Math.max(1, Math.min(resultPage, pageCount));
  $('resultPages').hidden = pageCount === 1;
  $('previousPage').disabled = resultPage === 1;
  $('nextPage').disabled = resultPage === pageCount;
  const first = pageCount <= 7 ? 2 : Math.max(2, Math.min(resultPage-1,pageCount-3));
  const last = pageCount <= 7 ? pageCount-1 : first+2;
  const numbers = [];
  for (const n of new Set([1,...Array.from({length:last-first+1},(_,i)=>first+i),pageCount])) {
    if (n === first && first > 2 || n === pageCount && last < pageCount-1) numbers.push('<span aria-hidden="true">…</span>');
    numbers.push(`<button class="button" data-page="${n}" aria-label="第 ${n} 頁"${n===resultPage?' aria-current="page"':''}>${n}</button>`);
  }
  $('resultNumbers').innerHTML = numbers.join('');
  $('resultCount').textContent = count + ' 家';
  $('cards').innerHTML = count ? [...state.filtered,...saved].slice((resultPage-1)*resultPageSize,resultPage*resultPageSize)
    .map(item => typeof item === 'string' ? savedCard(item) : card(item)).join('') :
    '<div class="empty"><h3>' + (state.places.length || state.missingIds.length ? '沒有符合條件的店家' : '這個區域還沒有店家') + '</h3></div>';
  $('resultNote').textContent=state.source==='nearby'?'本次附近搜尋最多 20 家；篩選與排序不額外查詢 API。':`依貝氏平均推薦（先驗 4.1 分、50 則評論）・篩選不產生 API 請求${state.missing?`・${state.missing} 家僅保留 Google ID，可自訂名稱或開啟地圖`:''}`;
  if (state.source === 'area' && state.areaId && state.unknown) $('resultNote').textContent += `・${state.unknown} 家缺少座標，未列入結果`;
  $('backToArea').hidden=state.source==='area';
  renderMap();
}
$('cards').addEventListener('click', async event => {
  const button = event.target.closest('[data-label-id]');
  if (!button) return;
  const id = button.dataset.labelId;
  const aid = state.areaId;
  const label = prompt('自訂名稱（永久保存在本機）', state.labels[id] || '');
  if (label === null) return;
  await action(button, async () => {
    const result = await api('/api/areas/' + aid + '/places/' + encodeURIComponent(id) + '/label', {
      method:'PUT', body:JSON.stringify({label})
    });
    if (aid === state.areaId) {
      state.labels[id] = result.label;
      renderResults();
    }
  });
});
function renderAreaPanel(){
  const a=area(),job=a?.job;
  $('editBoundary').hidden = !state.map || !a || state.drawing || job?.running;
  $('cancelBoundary').hidden = !state.drawing;
  $('draw').disabled = !state.map;
  $('editorArea').disabled = state.drawing;
  $('import').disabled = state.drawing;
  $('removeNode').hidden = !state.drawing;
  $('addNode').disabled = !state.map || (!state.drawing && job?.running);
  $('addNode').setAttribute('aria-pressed', String(!!state.inserting));
  $('removeNode').setAttribute('aria-pressed', String(!!state.removing));
  $('areaSelect').disabled = state.drawing;
  $('savedCount').textContent=a?.place_count??0;
  $('pendingCount').textContent=a?.pending??0;
  $('progressFill').style.width=a?`${a.completed/(a.completed+a.pending||1)*100}%`:'0%';
  $('mapTitle').textContent=a?.name||'我的區域';
  $('jobText').textContent=!a?'選擇區域，開始探索。':job?.error?job.error:job?.running?`${job.kind==='refresh'?'更新店家':'掃描中'} · 本次已嘗試 ${job.calls} 次請求`:a.pending?`已查 ${a.completed} 個圓形 · 可從上次進度接續${a.saturated?` · ${a.saturated} 個密集圓仍可能漏店`:''}`:`佇列已完成 · ${a.saturated?`${a.saturated} 個最小圓仍滿 20 家，可能漏店`:'搜尋結果不保證涵蓋所有店家'}`;
  if(job?.menu_running) $('jobText').textContent='正在核對門市並儲存到店菜單…';
  else if(job?.menus) $('jobText').textContent += ` · 菜單已存 ${job.menus.saved} 家，未確認 ${job.menus.missing} 家，來源失敗 ${job.menus.failed} 家`;
  $('scan').disabled=config.offline||!a||job?.running||!a.pending;
  $('scan').innerHTML=job?.running?'工作執行中…':a?.completed?'繼續掃描區域 <span>→</span>':'開始掃描區域 <span>→</span>';
  $('refresh').disabled=config.offline||!a||job?.running;
  $('stop').disabled=!job?.running;
}
function renderAreas(){
  $('areaCount').textContent=state.areas.length;
  const options='<option value="">選擇一個區域</option>'+state.areas.map(a=>`<option value="${a.id}">${escapeHTML(a.name)}</option>`).join('');
  if($('areaSelect').dataset.options!==options){$('areaSelect').innerHTML=options;$('areaSelect').dataset.options=options;}
  $('areaSelect').value=state.areaId??'';
  if ($('editorArea').dataset.options !== options) {
    $('editorArea').innerHTML = options;
    $('editorArea').dataset.options = options;
  }
  $('editorArea').value = state.areaId ?? '';
  $('areaList').innerHTML=state.areas.length?state.areas.map(a=>`<div class="area-row"><div><strong>${escapeHTML(a.name)}</strong><p>${a.place_count} 家已存 ID · ${a.completed} 個已查圓形 · ${a.pending} 個待查${a.job?.running?' · 工作中':''}</p></div><div class="area-row-actions"><button class="button small" data-open="${a.id}">查看結果 ↗</button><button class="button small" data-export="${a.id}">匯出邊界</button><button class="text-button" data-reset="${a.id}">重新掃描</button><button class="text-button danger" data-delete="${a.id}">刪除</button></div></div>`).join(''):'<div class="empty">還沒有探索區域，畫一個或匯入 GeoJSON 開始。</div>';
  renderAreaPanel();
}
async function loadState(){
  const data=await api('/api/state');state.areas=data.areas;
  if(state.areaId&&!area())state.areaId=null;
  $('usage').textContent=`${data.month} Places ${Object.values(data.usage).reduce((a,b)=>a+b,0)} 次`;
  renderAreas();
}
async function loadResults(){
  if(resultsBusy||state.source!=='area')return;
  if(!state.areaId){state.places=[];state.missingIds=[];state.labels={};state.missing=0;renderResults();return;}
  resultsBusy=true;const aid=state.areaId;
  try{const data=await api(`/api/areas/${aid}/places`);if(aid===state.areaId&&state.source==='area'){state.places=data.places;state.missingIds=data.missing_ids;state.labels=data.labels;state.unknown=data.unknown;state.missing=data.missing;state.savedTotal=data.total;renderResults();}}finally{resultsBusy=false;}
}
async function selectArea(id){
  state.areaId=id?Number(id):null;state.source='area';state.selected=null;
  const a=area();if(a && !config.office){state.center={lat:a.polygon.reduce((s,p)=>s+p[0],0)/a.polygon.length,lng:a.polygon.reduce((s,p)=>s+p[1],0)/a.polygon.length};}
  renderAreas();await loadResults();fitMap();
}
function setView(areas, updateHistory = true) {
  if (areas === !$('areasSection').hidden) return true;
  if (!areas && state.drawing) {
    const original = editingId ? area()?.polygon : [];
    if (JSON.stringify(state.vertices) !== JSON.stringify(original) &&
        !confirm('離開會捨棄未儲存的節點變更，確定離開？')) return false;
    cancelDraw();
  }
  $('exploreView').hidden = areas;
  $('areasSection').hidden = !areas;
  if (updateHistory && areas !== (location.hash === '#areas')) {
    history.pushState(null, '', areas ? $('areasNav').href : $('exploreNav').href);
  }
  if (!areas) return true;
  if (!mapRequested) {
    mapRequested = true;
    if (config.mapKey) loadGoogleMap(config.mapKey);
    else loadStreetMap();
  }
  if (state.map instanceof StreetMap) state.map.map.invalidateSize();
  else if (state.map) google.maps.event.trigger(state.map, 'resize');
  renderAreaPanel();
  renderMap();
  fitMap();
  return true;
}
function updateCenter(lat,lng){state.center={lat,lng};$('centerLabel').textContent=`${lat.toFixed(4)}, ${lng.toFixed(4)}`;renderResults();}

function showBoundary(vertices) {
  if (!vertices?.length) return;
  const paths = vertices.map(([lat, lng]) => ({lat, lng}));
  const polygon = new google.maps.Polygon({
    map: state.map, paths, editable: state.drawing, draggable: state.drawing,
    strokeColor: '#e5e5e8', strokeWeight: 3, fillColor: '#bcbcc2',
    fillOpacity: 0.24, clickable: state.drawing
  });
  state.polygon = polygon;
  if (state.drawing) {
    const path = polygon.getPath();
    const sync = () => {
      state.vertices = path.getArray().map(point => [point.lat(), point.lng()]);
      $('draw').textContent = `儲存範圍 (${state.vertices.length} 點)`;
    };
    for (const event of ['set_at', 'insert_at', 'remove_at']) {
      polygonListeners.push(path.addListener(event, sync));
    }
    polygonListeners.push(polygon.addListener('dragend', sync));
    polygonListeners.push(polygon.addListener('click', event => {
      if (state.removing && Number.isInteger(event.vertex)) path.removeAt(event.vertex);
      if (state.inserting && !Number.isInteger(event.vertex) && event.latLng) {
        insertNode(event.latLng.lat(), event.latLng.lng(), event.edge);
      }
    }));
    polygonListeners.push(polygon.addListener('contextmenu', event => {
      if (Number.isInteger(event.vertex)) path.removeAt(event.vertex);
    }));
  } else {
    state.markers.push(new google.maps.Marker({
      map: state.map, position: paths[0], clickable: false,
      icon: {path: google.maps.SymbolPath.CIRCLE, scale: 0},
      label: {text: area().name, className: 'boundary-label', color:'#f6f6f7'}
    }));
  }
}
function renderMap(){
  $('centerLabel').textContent=`${state.center.lat.toFixed(4)}, ${state.center.lng.toFixed(4)}`;
  if(!state.map || $('areasSection').hidden)return;
  if (state.map instanceof StreetMap) {
    state.map.render();
    return;
  }
  for(const m of state.markers)m.setMap(null);state.markers=[];
  for(const listener of polygonListeners)google.maps.event.removeListener(listener);polygonListeners=[];
  if(state.polygon)state.polygon.setMap(null);
  const vertices=state.drawing?state.vertices:area()?.polygon;
  showBoundary(vertices);
  if(centerMarker)centerMarker.setMap(null);
  if(config.office)state.markers.push(new google.maps.Marker({map:state.map,position:{lat:config.lat,lng:config.lng},title:'中心點',label:'中',clickable:false}));
  if(state.drawing)return;
  centerMarker=new google.maps.Marker({map:state.map,position:state.center,title:'搜尋中心',icon:{path:google.maps.SymbolPath.CIRCLE,fillColor:'#355c9b',fillOpacity:1,strokeColor:'#fff',strokeWeight:3,scale:7}});
}
function fitMap() {
  if (!state.map || $('areasSection').hidden) return;
  const vertices = area()?.polygon;
  if (state.map instanceof StreetMap) {
    state.map.fit(vertices, state.center);
  } else if (vertices?.length) {
    const bounds = new google.maps.LatLngBounds();
    vertices.forEach(([lat, lng]) => bounds.extend({lat, lng}));
    state.map.fitBounds(bounds, 60);
  } else {
    state.map.setCenter(state.center);
    state.map.setZoom(15);
  }
}
function insertNode(lat, lng, edge) {
  const points = state.vertices;
  if (points.length >= 100) {
    toast('每個區域最多 100 個節點。');
    return;
  }
  let index = points.length;
  if (Number.isInteger(edge)) {
    index = edge + 1;
  } else if (state.inserting && points.length >= 3) {
    // Measure from the click to each segment, including the closing edge.
    const scale = Math.cos(lat * Math.PI / 180);
    let nearest = Infinity;
    points.forEach(([startLat, startLng], i) => {
      const [endLat, endLng] = points[(i + 1) % points.length];
      const x = (startLng - lng) * scale, y = startLat - lat;
      const dx = (endLng - startLng) * scale, dy = endLat - startLat;
      const lengthSquared = dx * dx + dy * dy;
      const t = lengthSquared ? Math.max(0, Math.min(1, -(x*dx + y*dy) / lengthSquared)) : 0;
      const distance = Math.hypot(x + t*dx, y + t*dy);
      if (distance < nearest) {
        nearest = distance;
        index = i + 1;
      }
    });
  }
  points.splice(index, 0, [lat, lng]);
  $('draw').textContent = `儲存範圍 (${points.length} 點)`;
  renderMap();
}
function mapClick(lat, lng) {
  if (!$('officeForm').hidden && !state.drawing) {
    officeDraft={lat,lng};
    $('officeCoords').textContent='已選位置 '+lat.toFixed(6)+', '+lng.toFixed(6);
    $('saveOffice').disabled=false;
    return;
  }
  if (state.removing) return;
  if (state.drawing) insertNode(lat, lng);
  else updateCenter(lat, lng);
}
function loadStreetMap(message) {
  if (state.map instanceof StreetMap) return;
  const container = document.createElement('div');
  container.id = 'map';
  container.setAttribute('aria-label', '街道地圖與區域編輯器');
  $('map').replaceWith(container);
  container.style.display = 'block';
  state.map = new StreetMap(container, state.center, mapClick);
  $('mapBadge').textContent = 'OpenStreetMap';
  if (message) toast(message);
  renderAreaPanel();
  renderMap();
  fitMap();
}
function loadGoogleMap(key) {
  document.querySelector('.map-wrap').hidden = false;
  $('mapBadge').textContent = 'Google 地圖載入中…';
  const params = new URLSearchParams({key, callback:'initGoogleMap', loading:'async', language:'zh-TW'});
  const script = document.createElement('script');
  script.src = 'https://maps.googleapis.com/maps/api/js?' + params;
  script.onerror = () => loadStreetMap('Google 地圖連線失敗，已切換至 OpenStreetMap。');
  document.head.appendChild(script);
}
window.initGoogleMap = () => {
  $('map').style.display = 'block';
  state.map = new google.maps.Map($('map'), {
    center: state.center, zoom: 15, mapTypeControl: false, streetViewControl: false,
    clickableIcons: false, gestureHandling:'greedy', scrollwheel:true, colorScheme:'DARK'
  });
  $('mapBadge').textContent = 'Google 地圖';
  state.map.addListener('click', event => mapClick(event.latLng.lat(), event.latLng.lng()));
  renderAreaPanel();
  renderMap();
  fitMap();
};
window.gm_authFailure = () => {
  loadStreetMap('Google 地圖授權失敗，已切換至 OpenStreetMap。');
};
function startDraw(existing = null) {
  if (!state.map) return;
  if (state.drawing) {
    if (state.vertices.length < 3 || state.vertices.length > 100) {
      toast('請選取 3 到 100 個頂點。');
      return;
    }
    $('vertexCount').textContent = editingId
      ? '儲存後會用新邊界重篩已取得座標的店家。下次掃描會依新範圍開始。'
      : `已選取 ${state.vertices.length} 個頂點。`;
    $('areaDialog').showModal();
    return;
  }
  editingId = existing?.id ?? null;
  state.drawing = true;
  state.vertices = existing ? existing.polygon.map(point => [...point]) : [];
  $('areaName').value = existing?.name || '';
  $('drawHint').hidden = false;
  $('drawHint').textContent = '點地圖加頂點，拖曳邊線中點插入頂點，右鍵點頂點刪除。';
  $('draw').textContent = `儲存範圍 (${state.vertices.length} 點)`;
  renderAreaPanel();
  renderMap();
  $('mapTitle').scrollIntoView({behavior:'smooth', block:'center'});
}
function cancelDraw() {
  editingId = null;
  state.drawing = false;
  state.inserting = false;
  state.removing = false;
  state.vertices = [];
  $('drawHint').hidden = true;
  $('draw').textContent = '新增區域';
  renderAreaPanel();
  renderMap();
}
async function runJob(kind,button){if(!area()){toast('請先建立或選擇區域。');return;}const limit=Number($('budget').value);if(!Number.isInteger(limit)||limit<1||limit>config.maxRequests){toast(`請求上限需為 1～${config.maxRequests}。`);return;}if(!config.demo&&!confirm(`${kind==='refresh'?'更新店家資料':'掃描區域'}最多會發出 ${limit} 次 Places API 請求，可能產生費用。要開始嗎？`))return;await action(button,async()=>{await api(`/api/areas/${state.areaId}/${kind}`,{method:'POST',body:JSON.stringify({limit})});state.source='area';await loadState();toast(config.demo?'示範工作已啟動，不會呼叫 Google API。':'工作已啟動，可隨時暫停。');});}
function chooseLucky(){const pool=[...state.filtered].sort((a,b)=>score(b)-score(a)).slice(0,Math.ceil(state.filtered.length/2));if(!pool.length){toast('目前沒有符合條件的店家，先搜尋或放寬篩選吧。');return;}const p=pool[Math.floor(Math.random()*pool.length)],url=safeUrl(p.maps_url);$('luckyResult').innerHTML=`<h2>${escapeHTML(p.name)}</h2><p>${categoryLabel(p)} · ★ ${p.rating??'—'} · ${Number(p.reviews||0).toLocaleString()} 則評論</p><p>${escapeHTML(p.address)}</p>${url?`<a class="button" href="${escapeHTML(url)}" target="_blank" rel="noopener">在 Google 地圖開啟 ↗</a>`:''}`;if(!$('luckyDialog').open)$('luckyDialog').showModal();}

for (const nav of [$('exploreNav'), $('areasNav')]) {
  nav.addEventListener('click', event => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
    event.preventDefault();
    setView(nav === $('areasNav'));
  });
}
window.addEventListener('popstate', () => {
  if (!setView(location.hash === '#areas', false)) history.pushState(null, '', $('areasNav').href);
});
$('areaSelect').onchange=()=>action($('areaSelect'),()=>selectArea($('areaSelect').value));
$('draw').onclick = () => startDraw();
$('addNode').onclick = () => {
  if (!state.drawing) startDraw(area());
  state.removing = false;
  state.inserting = true;
  $('drawHint').textContent = '點選邊線或附近的位置新增一個角，可連續加點。完成後按「儲存範圍」。';
  renderAreaPanel();
};
$('editorArea').onchange = () => action($('editorArea'), () => selectArea($('editorArea').value));
$('removeNode').onclick = () => {
  state.inserting = false;
  state.removing = !state.removing;
  $('drawHint').textContent = state.removing ? '點選要刪除的頂點。再按一次「刪除節點」回到新增模式。' : '點地圖新增節點，拖曳節點調整邊界。';
  renderAreaPanel();
};
$('editBoundary').onclick = () => startDraw(area());
$('cancelBoundary').onclick = cancelDraw;
$('closeArea').onclick=()=>{$('areaDialog').close();cancelDraw();};
document.addEventListener('keydown',e=>{if(e.key==='Escape'&&state.drawing)cancelDraw();});
$('areaForm').onsubmit=e=>{e.preventDefault();const button=e.submitter;action(button,async()=>{const a=await api(editingId ? '/api/areas/'+editingId : '/api/areas',{method:editingId ? 'PUT' : 'POST',body:JSON.stringify({name:$('areaName').value,polygon:state.vertices})});$('areaDialog').close();$('areaName').value='';cancelDraw();await loadState();await selectArea(a.id);toast('區域已儲存。');});};
let officeDraft=null;
$('editOffice').onclick=()=>{
  if(state.drawing){toast('請先結束範圍編輯。');return;}
  $('officeForm').hidden=false;officeDraft=null;$('officeCoords').textContent='';$('saveOffice').disabled=true;
  $('officeAddress').focus();
};
$('cancelOffice').onclick=()=>{$('officeForm').hidden=true;officeDraft=null;};
$('officeForm').onsubmit=event=>{
  event.preventDefault();
  if(!officeDraft)return;
  action($('saveOffice'),async()=>{
    const office=await api('/api/office',{method:'PUT',body:JSON.stringify({...officeDraft,address:$('officeAddress').value})});
    config.office=office;config.lat=office.lat;config.lng=office.lng;
    $('officeName').textContent='中心點 · '+office.address;$('officeForm').hidden=true;
    updateCenter(office.lat,office.lng);renderMap();toast('中心點已儲存。');
  });
};
$('homeMap').onclick=()=>{updateCenter(config.lat,config.lng);state.map?.setCenter(state.center);};
$('locate').onclick=()=>{if(!navigator.geolocation){toast('此瀏覽器不支援定位。');return;}navigator.geolocation.getCurrentPosition(p=>{updateCenter(p.coords.latitude,p.coords.longitude);state.map?.setCenter(state.center);toast('已更新搜尋中心；按「查附近」取得店家。');},()=>toast('無法取得定位，請允許瀏覽器定位權限或直接點擊地圖。'),{enableHighAccuracy:false,timeout:10000});};
$('scan').onclick=()=>runJob('scan',$('scan'));$('refresh').onclick=()=>runJob('refresh',$('refresh'));
$('stop').onclick=()=>action($('stop'),async()=>{await api(`/api/areas/${state.areaId}/stop`,{method:'POST'});toast('已要求暫停；正在進行的單次請求完成後會停止。');});
$('nearby').onclick=()=>action($('nearby'),async()=>{const query={...state.center,radius:Number($('radius').value)};if(!config.demo&&!confirm('查附近會發出 1 次 Places API 請求，可能產生費用。要開始嗎？'))return;const data=await api('/api/nearby',{method:'POST',body:JSON.stringify(query)});state.source='nearby';state.places=data.places;state.missing=0;state.selected=null;renderResults();renderAreaPanel();setView(false);await loadState();$('results').scrollIntoView({behavior:'smooth',block:'start'});});
$('backToArea').onclick=()=>action($('backToArea'),async()=>{state.source='area';await loadResults();renderAreaPanel();});
document.querySelectorAll('[data-category]').forEach(b=>b.onclick=()=>{state.category=b.dataset.category;document.querySelectorAll('[data-category]').forEach(x=>x.classList.toggle('active',x===b));renderResults();});
for(const id of ['keyword','minRating','minReviews','sort'])$(id).addEventListener(id==='keyword'?'input':'change',renderResults);
$('lucky').onclick=chooseLucky;$('reroll').onclick=chooseLucky;$('closeLucky').onclick=()=>$('luckyDialog').close();
$('areaList').onclick=e=>{const b=e.target.closest('button');if(!b)return;action(b,async()=>{if(b.dataset.open){if(!setView(false))return;await selectArea(b.dataset.open);$('results').scrollIntoView({behavior:'smooth',block:'start'});}
  if(b.dataset.delete){if(!confirm('刪除此區域與已保存的店家 ID？'))return;await api(`/api/areas/${b.dataset.delete}`,{method:'DELETE'});await loadState();await loadResults();renderMap();}
  if(b.dataset.reset){if(!confirm('清除這個區域的掃描進度與已存店家 ID，重新開始？此操作本身不會呼叫 Google API。'))return;await api(`/api/areas/${b.dataset.reset}/reset`,{method:'POST'});await loadState();await loadResults();}
  if(b.dataset.export){const a=state.areas.find(a=>a.id===Number(b.dataset.export)),ring=a.polygon.map(p=>[p[1],p[0]]);ring.push(ring[0]);const blob=new Blob([JSON.stringify({type:'Feature',properties:{name:a.name},geometry:{type:'Polygon',coordinates:[ring]}},null,2)],{type:'application/geo+json'}),url=URL.createObjectURL(blob),link=document.createElement('a');link.href=url;link.download=`area-${a.id}.geojson`;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}});};
$('import').onclick=()=>$('importFile').click();
function parseBoundary(data) {
  if (Array.isArray(data?.polygon)) {
    return data.polygon.map(point => [point.lat, point.lng]);
  }
  if (data?.type === 'FeatureCollection') {
    if (data.features?.length !== 1) throw Error('請選擇只包含一個地區的檔案。');
    data = data.features[0];
  }
  const geometry = data?.type === 'Feature' ? data.geometry : data;
  if (geometry?.type !== 'Polygon' || geometry.coordinates?.length !== 1) {
    throw Error('請使用單一 GeoJSON Polygon 或 trace_houses 的 search_area.json。');
  }
  return geometry.coordinates[0].map(([lng, lat]) => [lat, lng]);
}
$('importFile').onchange = () => action($('import'), async () => {
  const file = $('importFile').files[0];
  if (!file) return;
  try {
    if (file.size > 100000) throw Error('檔案限 100 KB。');
    const data = JSON.parse(await file.text());
    const name = data.properties?.name || data.features?.[0]?.properties?.name || file.name.replace(/\.(geo)?json$/i, '');
    const polygon = parseBoundary(data);
    if (polygon.length > 1 && JSON.stringify(polygon[0]) === JSON.stringify(polygon.at(-1))) polygon.pop();
    const saved = await api('/api/areas', {method:'POST', body:JSON.stringify({name, polygon})});
    await loadState();
    if (state.drawing) cancelDraw();
    await selectArea(saved.id);
    toast('區域匯入成功。');
  } finally {
    $('importFile').value = '';
  }
});

async function init(){
  $('budget').max=config.maxRequests;$('budget').value=Math.min(20,config.maxRequests);
  $('notice').textContent=config.offline?'目前可查看本機店家與編輯區域。Google 查詢需要設定 Places API 金鑰。':config.demo?'示範模式：店家與評分為虛構資料。圈選範圍後即可探索示範店家。':'查看與篩選不會呼叫 Places。Google 評分與營業資訊僅暫時顯示，過期後仍可查看本機店家。';
  $('nearby').disabled=Boolean(config.offline);
  $('attribution').textContent=config.demo?'虛構示範資料':'Google Maps';
  try{await loadState();if(state.areas.length)await selectArea(state.areas[0].id);else renderResults();}catch(e){toast(e.message);}
  if (location.hash === '#areas') setView(true);
  setInterval(async()=>{if(pollBusy||document.hidden)return;pollBusy=true;try{const wasRunning=state.areas.some(a=>a.job?.running);await loadState();if(wasRunning||state.areas.some(a=>a.job?.running))await loadResults();}catch(e){toast(e.message);}finally{pollBusy=false;}},2500);
}
init();
