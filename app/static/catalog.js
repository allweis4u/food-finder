'use strict';
const filterPanel = document.querySelector('.filter-panel');
const narrowScreen = window.matchMedia('(max-width: 640px)');
function fitFilterPanel() {
  filterPanel.open = !narrowScreen.matches || filterPanel.hasAttribute('data-invalid');
}
fitFilterPanel();
narrowScreen.addEventListener('change', fitFilterPanel);
filterPanel.addEventListener('invalid', () => { filterPanel.open = true; }, true);

function setupBudgetSlider() {
  const control = document.querySelector('.budget-control');
  const fields = [...control.querySelectorAll('input[type=number]')];
  const slider = control.querySelector('.budget-slider');
  const handles = [...slider.querySelectorAll('input')];
  function sync(rescale) {
    if (rescale) {
      const ceiling = Math.min(1000000, Math.max(1000,...fields.map(f => Math.ceil(Number(f.value || 0) / 100) * 100)));
      for (const handle of handles) handle.max = ceiling;
    }
    const ceiling = Number(handles[0].max);
    handles.forEach((handle,i) => {
      handle.value = fields[i].value || (i ? ceiling : 0);
      handle.setAttribute('aria-valuetext', fields[i].value ? fields[i].value + ' 元' : I18n.t('不限'));
    });
    const [low,high] = handles.map(h => Number(h.value));
    slider.style.setProperty('--low', low / ceiling * 100 + '%');
    slider.style.setProperty('--high', Math.max(low,high) / ceiling * 100 + '%');
    fields[1].setCustomValidity(fields[0].value && fields[1].value && Number(fields[0].value) > Number(fields[1].value) ? I18n.t('最高價須大於或等於最低價') : '');
  }
  function setBound(i,value) {
    const other = Number(handles[1-i].value);
    fields[i].value = i ? Math.max(value,other) : Math.min(value,other);
    sync(false);
  }
  handles.forEach((handle,i) => handle.addEventListener('input', () => setBound(i,Number(handle.value))));
  for (const field of fields) field.addEventListener('input', () => sync(true));
  slider.addEventListener('pointerdown',event => {
    if (event.target.matches('input')) return;
    const bounds = slider.getBoundingClientRect();
    const value = Math.round(Math.max(0, Math.min(1,(event.clientX-bounds.left)/bounds.width)) * Number(handles[0].max));
    const i = Math.abs(value-handles[0].value) < Math.abs(value-handles[1].value) ? 0 : 1;
    setBound(i,value);
    handles[i].focus();
  });
  sync(true);
  slider.hidden = false;
  document.getElementById('resetBudget').addEventListener('click', () => {
    fields[0].value = '';
    fields[1].value = '300';
    sync(true);
    fields[0].form.requestSubmit();
  });
}
setupBudgetSlider();
const distanceTip = document.getElementById('distanceTip');
let activeDistance = null;
function hideDistance() {
  distanceTip.hidden = true;
  activeDistance = null;
}
function showDistance(button) {
  activeDistance = button;
  distanceTip.textContent = button.getAttribute('aria-label');
  distanceTip.hidden = false;
  const bounds = button.getBoundingClientRect();
  const left = bounds.left + (bounds.width - distanceTip.offsetWidth) / 2;
  distanceTip.style.left = Math.max(4, Math.min(left, document.documentElement.clientWidth - distanceTip.offsetWidth - 4)) + 'px';
  const above = bounds.top - distanceTip.offsetHeight - 5;
  distanceTip.style.top = (above >= 4 ? above : bounds.bottom + 5) + 'px';
}
document.addEventListener('pointerover', event => {
  const button = event.target.closest('.distance-indicator');
  if (button && event.pointerType !== 'touch') showDistance(button);
});
document.addEventListener('pointerout', event => {
  if (event.pointerType !== 'touch' && activeDistance?.contains(event.target) && !activeDistance.contains(event.relatedTarget)) hideDistance();
});
document.addEventListener('focusin', event => {
  if (event.target.matches('.distance-indicator')) showDistance(event.target);
});
document.addEventListener('focusout', event => {
  if (event.target === activeDistance) hideDistance();
});
document.addEventListener('click', event => {
  const button = event.target.closest('.distance-indicator');
  if (button) showDistance(button);
  else hideDistance();
});
document.addEventListener('keydown', event => { if (event.key === 'Escape') hideDistance(); });
document.addEventListener('scroll', () => {
  if (!activeDistance) return;
  const rect = activeDistance.getBoundingClientRect();
  if (rect.bottom > 0 && rect.top < window.innerHeight && activeDistance.matches(':hover,:focus-visible')) showDistance(activeDistance);
  else hideDistance();
}, true);
window.addEventListener('resize', hideDistance);
for (const control of document.querySelectorAll('[form=catalogFilters], .catalog-search select[name=pricing], .unpriced-option input')) {
  control.addEventListener('change', () => control.form.requestSubmit());
}
const entries = JSON.parse(document.getElementById('entries').textContent);
const form = document.getElementById('entry');
const dialog = document.getElementById('editor');
const error = document.getElementById('error');
let editing = null;
const gallery = document.getElementById('menuGallery');
const galleryImage = document.getElementById('menuImage');
const menuFiles = document.getElementById('menuFiles');
const clearMenu = document.getElementById('clearMenu');
const previousPage = document.getElementById('prevMenu'), nextPage = document.getElementById('nextMenu');
const viewport = document.getElementById('imageViewport');
const zoom = document.getElementById('imageZoom');
let galleryPages = [], pageIndex = 0, galleryName = '';
function setZoom(enlarged) {
  zoom.classList.toggle('enlarged', enlarged);
  zoom.title = enlarged ? '縮小圖片' : '放大圖片';
  zoom.setAttribute('aria-label', zoom.title);
}
zoom.onclick = event => {
  const rect = zoom.getBoundingClientRect();
  const x = event.detail ? event.clientX - rect.left : rect.width / 2;
  const y = event.detail ? event.clientY - rect.top : rect.height / 2;
  const enlarge = !zoom.classList.contains('enlarged');
  setZoom(enlarge);
  viewport.scrollTo(enlarge ? x * 2 - viewport.clientWidth / 2 : 0,
                    enlarge ? y * 2 - viewport.clientHeight / 2 : 0);
};
function displayMenuPage(index) {
  pageIndex = index;
  galleryImage.alt = galleryName + (galleryPages.length > 1 ? '，第 '+(index+1)+' 張' : '');
  setZoom(false);
  viewport.hidden = false;
  document.getElementById('menuImageError').hidden = true;
  galleryImage.src = galleryPages[index];
  document.getElementById('menuPosition').textContent = (index+1)+' / '+galleryPages.length;
  previousPage.disabled = index === 0;
  nextPage.disabled = index === galleryPages.length-1;
  viewport.scrollTo(0,0);
}
galleryImage.onerror = () => {
  viewport.hidden = true; document.getElementById('menuImageError').hidden = false;
};
function openGallery(title, pages, creditText = '', creditUrl = '', isMenu = false) {
  galleryName = title;
  galleryPages = pages;
  document.getElementById('menuTitle').textContent = title;
  document.getElementById('menuNotice').hidden = !isMenu;
  const credit = document.getElementById('menuCredit');
  credit.hidden = !(creditText && creditUrl);
  credit.textContent = creditText;
  if (creditUrl) credit.href = creditUrl;
  else credit.removeAttribute('href');
  gallery.querySelector('.menu-pager').hidden = pages.length < 2;
  displayMenuPage(0);
  gallery.showModal();
}
document.addEventListener('click', event => {
  const trigger = event.target.closest('.photo-trigger');
  if (!trigger) return;
  const img = trigger.querySelector('img');
  const credit = trigger.closest('figure')?.querySelector('figcaption a');
  openGallery(img.alt, [img.currentSrc || img.src], credit?.textContent, credit?.href);
});
for (const button of document.querySelectorAll('.view-menu')) {
  button.onclick = () => {
    const shop = entries.find(s => s.id === Number(button.dataset.id));
    openGallery(shop.name+' · 到店菜單', shop.menu_images.split(',').map(digest => '/api/catalog/menu-images/'+digest),
                shop.menu_credit, shop.menu_url, true);
  };
}
document.querySelectorAll('.crawl-menu').forEach(button => {
  button.onclick = async () => {
    button.disabled = true; button.textContent = '正在核對菜單…';
    try {
      const response = await fetch('/api/catalog/'+button.dataset.id+'/crawl-menu',{method:'POST'});
      const result = await response.json();
      if (!response.ok) throw Error(result.detail || '抓取失敗');
      if (result.ai_queued) { button.textContent = 'AI 補查已排程 · 進度見抓取紀錄'; return; }
      if (result.saved) { location.reload(); return; }
      button.textContent = result.failed ? '來源讀取失敗 · 重試' : '未找到可確認的菜單 · 重試';
    } catch(e) { button.textContent = e.message; }
    finally { button.disabled = false; }
  };
});
previousPage.onclick = () => displayMenuPage(pageIndex-1);
nextPage.onclick = () => displayMenuPage(pageIndex+1);
document.getElementById('closeMenu').onclick = () => gallery.close();
menuFiles.onchange = () => { if (menuFiles.files.length) clearMenu.checked = false; };
clearMenu.onchange = () => { if (clearMenu.checked) menuFiles.value = ''; };
const photoInput = document.getElementById('shopPhoto');
const preview = document.getElementById('photoPreview');
const removePhoto = document.getElementById('removePhoto');
let existingPhoto = '';
let previewUrl = '';
const sourcePanel = document.getElementById('sourcePanel');
const fieldLabels = {name:'店名',area_id:'區域',address:'地址',price:'價格',menu:'菜單',rating:'評分',
  meal_review:'單人餐費判讀',solo_items:'單人正餐品項',
  visit_info:'到店資訊',visit_source_url:'到店資訊出處',lunch_service:'午間營業紀錄',business_status:'營業狀態',
  rating_source:'評分來源',source:'資料來源',source_url:'來源網址',checked:'查核日期',
  delivery_price:'外送價格',delivery_menu:'外送菜單',delivery_rating:'外送評分',
  delivery_rating_source:'外送評分來源',delivery_source:'外送來源',delivery_source_url:'外送來源網址',delivery_checked:'外送查核日期'};
const versionSelect = document.getElementById('sourceVersion');
const followFields = new Set();
function sourceThumbnail(src, label) {
  const button = document.createElement('button');
  button.type = 'button'; button.className = 'photo-trigger';
  button.setAttribute('aria-haspopup','dialog');
  button.setAttribute('aria-label','放大'+label);
  const image = document.createElement('img');
  image.alt = label; image.loading = 'lazy'; image.src = src;
  button.append(image);
  return button;
}
let expectedVersion = null;
let sourceRequest = 0;
async function showSource(version) {
  if (!sourcePanel.open || !editing) return;
  const id = editing, fields = document.getElementById('sourceFields');
  const request = ++sourceRequest;
  fields.textContent = '讀取中…';
  try {
    const response = await fetch('/api/catalog/'+id+'/source'+(version ? '?version='+version : ''));
    if (!response.ok) throw Error('無法讀取來源資料。');
    const source = await response.json();
    if (editing !== id || request !== sourceRequest) return;
    const latest = source.versions[0].version;
    const selected = version ? Number(version) : latest;
    versionSelect.replaceChildren(...source.versions.map(v => new Option(
      (v.version === latest ? '最新 · ' : '')+'第 '+v.version+' 版 · '+new Date(v.saved_at).toLocaleString(I18n.locale),
      v.version, false, v.version === selected)));
    fields.replaceChildren();
    for (const [key,label] of Object.entries({...fieldLabels, menu_images:'到店菜單照片',photo:'店家照片'})) {
      const dt = document.createElement('dt'), dd = document.createElement('dd');
      const custom = selected === latest && source.overrides.includes(key);
      dt.textContent = label + (custom ? (source.pending.includes(key) ? '（來源有更新）' : '（已自訂）') : '');
      let value = source.data[key];
      if (['name','address','price','menu','visit_info','meal_review','solo_items','delivery_price','delivery_menu','area_id'].includes(key)) dd.dataset.content = '';
      if (key === 'business_status') value = value === 'closed' ? '已歇業' : '未標記歇業';
      if (key === 'area_id') value = [...form.elements.area_id.options].find(o=>o.value===String(value))?.textContent;
      dd.textContent = key === 'photo' ? (source.has_photo ? '有照片' : '無照片') : (value || value === 0 ? value : '—');
      if (key === 'menu_images') {
        dd.textContent = value ? '' : '無菜單照片';
        for (const digest of (value || '').split(',').filter(Boolean)) {
          dd.append(sourceThumbnail('/api/catalog/menu-images/'+digest, source.data.name+'第 '+selected+' 版來源菜單'));
        }
      }
      if (key === 'photo' && source.has_photo) {
        dd.append(sourceThumbnail('/api/catalog/'+id+'/source/photo?version='+selected, source.data.name+'第 '+selected+' 版來源照片'));
      }
      if (custom) {
        const note = document.createElement('div');
        const input = form.elements.namedItem(key);
        const personal = key === 'area_id' ? input.selectedOptions[0]?.textContent : input?.value;
        note.textContent = '目前顯示：'+(key === 'photo' ? (existingPhoto ? '自訂照片' : '無照片') :
          key === 'menu_images' ? document.getElementById('menuFileHint').textContent : (personal || '—'));
        const choice = document.createElement('label'), checkbox = document.createElement('input');
        checkbox.type = 'checkbox'; checkbox.checked = followFields.has(key);
        checkbox.onchange = () => {
          if (checkbox.checked) {
            if (followFields.size && expectedVersion !== latest) {
              checkbox.checked = false; error.textContent = '來源已更新，請取消先前勾選的欄位後重新選擇。'; return;
            }
            followFields.add(key); expectedVersion = latest;
          } else followFields.delete(key);
          if (input) input.disabled = checkbox.checked;
          if (key === 'photo') photoInput.disabled = removePhoto.disabled = checkbox.checked;
          if (key === 'menu_images') menuFiles.disabled = clearMenu.disabled = checkbox.checked;
        };
        choice.append(checkbox, '儲存時採用來源，以後跟隨更新'); dd.append(note, choice);
      }
      fields.append(dt, dd);
    }
  } catch(e) { if (editing === id && request === sourceRequest) fields.textContent = e.message; }
}
sourcePanel.ontoggle = () => showSource();
versionSelect.onchange = () => showSource(versionSelect.value);
function updatePreview() {
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = photoInput.files[0] ? URL.createObjectURL(photoInput.files[0]) : '';
  const src = previewUrl || (!removePhoto.checked && existingPhoto);
  preview.parentElement.hidden = !src;
  if (src) preview.src = src;
  else preview.removeAttribute('src');
}
photoInput.onchange = () => { removePhoto.checked = false; updatePreview(); };
removePhoto.onchange = () => { photoInput.value = ''; updatePreview(); };
dialog.addEventListener('close', () => {
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = '';
});

async function readPhoto(file, maxSide=900, quality=0.78) {
  if (file.size > 15 * 1024 * 1024) throw Error('請選擇小於 15 MB 的照片。');
  let bitmap;
  try { bitmap = await createImageBitmap(file); }
  catch { throw Error('無法讀取照片，請選擇 JPEG、PNG 或 WebP 圖片。'); }
  try {
    const scale = Math.min(1, maxSide / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const context = canvas.getContext('2d');
    context.fillStyle = '#171719';
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL('image/jpeg', quality).split(',')[1];
  } finally { bitmap.close(); }
}
let editorVersion = 0;
function openEditor(shop) {
  editorVersion++;
  sourceRequest++;
  followFields.clear(); expectedVersion = null;
  for (const input of form.elements) input.disabled = false;
  editing = shop?.id ?? null;
  for (const details of form.querySelectorAll('details')) details.open = false;
  sourcePanel.hidden = !shop;
  form.reset();
  const count = shop?.menu_images ? shop.menu_images.split(',').length : 0;
  document.getElementById('menuFileHint').textContent = count ? '目前 '+count+' 張，選取新檔可取代整組。' : '可選多張，上限 12 張。';
  document.getElementById('clearMenuLabel').hidden = !count;
  existingPhoto = shop?.has_photo ? '/api/catalog/'+shop.id+'/photo' : '';
  document.getElementById('removePhotoLabel').hidden = !existingPhoto;
  updatePreview();
  error.textContent = '';
  document.getElementById('formTitle').textContent = shop ? '編輯店家' : '新增店家';
  const now = new Date();
  const localDate = new Date(now.getTime() - now.getTimezoneOffset()*60000).toISOString().slice(0,10);
  const areaId = document.querySelector('.catalog-search select[name=area_id]').value;
  for (const [key,value] of Object.entries(shop ?? {checked:localDate,area_id:areaId==='0'?'':areaId})) {
    if (form.elements.namedItem(key)) form.elements.namedItem(key).value = value ?? '';
  }
  dialog.showModal();
  form.querySelector('.entry-scroll').scrollTop = 0;
}
document.getElementById('add').onclick = () => openEditor(null);
document.getElementById('cancel').onclick = () => dialog.close();
document.getElementById('closeEditor').onclick = () => dialog.close();
form.addEventListener('invalid', event => {
  const details = event.target.closest('details');
  if (details) details.open = true;
}, true);
document.querySelectorAll('.edit').forEach(b => {
  b.onclick = () => openEditor(entries.find(shop => shop.id === Number(b.dataset.id)));
});
document.querySelectorAll('.compare').forEach(b => {
  b.onclick = () => {
    openEditor(entries.find(shop => shop.id === Number(b.dataset.id)));
    sourcePanel.open = true;
    sourcePanel.scrollIntoView({block:'nearest'});
  };
});
form.onsubmit = async event => {
  event.preventDefault();
  const version = editorVersion;
  const active = () => version === editorVersion && dialog.open;
  const button = form.querySelector('button[type=submit]');
  const data = Object.fromEntries(new FormData(form));
  data.rating = data.rating === '' ? null : Number(data.rating);
  data.area_id = data.area_id ? Number(data.area_id) : null;
  data.source_url ||= null;
  data.visit_source_url ||= null;
  data.delivery_source_url ||= null;
  data.delivery_checked ||= null;
  data.delivery_rating = data.delivery_rating === '' ? null : Number(data.delivery_rating);
  if (!followFields.has('rating') && !followFields.has('rating_source') && data.rating !== null && !data.rating_source.trim()) {
    error.textContent = '請填寫評分來源。'; return;
  }
  button.disabled = true;
  try {
    if (editing) {
      const initial = entries.find(shop => shop.id === editing);
      for (const key of Object.keys(data)) {
        if ((data[key] ?? '') === (initial[key] ?? '')) delete data[key];
      }
    }
    if (photoInput.files[0]) data.photo = await readPhoto(photoInput.files[0]);
    else if (removePhoto.checked) data.photo = '';
    if (!followFields.has('menu_images') && menuFiles.files.length) {
      if (menuFiles.files.length > 12) throw Error('菜單最多 12 張。');
      data.menu_photos = [];
      for (const file of menuFiles.files) data.menu_photos.push(await readPhoto(file,2000,0.86));
    } else if (!followFields.has('menu_images') && clearMenu.checked) data.menu_photos = [];
    if (!active()) return;
    if (followFields.size) {
      for (const key of followFields) delete data[key];
      data.follow_source = [...followFields]; data.expected_version = expectedVersion;
    }
    const response = await fetch(editing ? '/api/catalog/'+editing : '/api/catalog', {
      method:editing ? 'PATCH' : 'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)
    });
    if (!active()) return;
    if (!response.ok) {
      if (response.status === 409) {
        followFields.clear();
        for (const control of form.elements) control.disabled = false;
        await showSource();
      }
      const detail = (await response.json()).detail;
      throw Error(typeof detail === 'string' ? detail : '請確認欄位、網址與評分後再儲存。');
    }
    location.reload();
  } catch(e) { if (active()) error.textContent = e.message; }
  finally { if (active()) button.disabled = false; }
};
