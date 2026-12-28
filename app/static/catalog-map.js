'use strict';
(() => {
  const {key,shops,office,deliveryNote} = JSON.parse(document.getElementById('catalogMapData').textContent);
  const status = document.getElementById('mapProvider');
  const select = document.getElementById('mapShop');
  let canvas = document.getElementById('catalogMap'), fallback = false;
  const actions = new Map();
  function popup(shop) {
    const box = document.createElement('div'), title = document.createElement('strong');
    const address = document.createElement('p'), price = document.createElement('p'), link = document.createElement('a');
    box.className = 'catalog-map-popup'; title.textContent = shop.name; title.dataset.content = address.dataset.content = '';
    address.textContent = shop.address;
    box.append(title);
    if (office) {
      const indicator = document.querySelector('#mapDistance').content.firstElementChild.cloneNode(true);
      indicator.dataset.band = shop.distance_band;
      indicator.setAttribute('aria-label',shop.distance_label);
      box.append(indicator);
    }
    if (shop.sort_price === null) {
      price.textContent = '正餐價格待確認';
    } else {
      const amount = document.createElement('span');
      amount.textContent = shop.price_label+' '+shop.price_display;
      price.append(amount);
      if (shop.use_delivery) {
        amount.className = 'delivery-price';
        const note = document.createElement('small');
        note.className = 'price-note';
        note.textContent = deliveryNote;
        price.append(note);
      }
    }
    const url = new URL(location.href);
    url.searchParams.set('view','list'); url.searchParams.set('page',shop.page); url.hash = 'shop-'+shop.id;
    link.href = url.href; link.textContent = '在列表查看';
    box.append(address,price,link); return box;
  }
  select.addEventListener('change',() => actions.get(Number(select.value))?.());
  function streetMap() {
    if (fallback) return;
    fallback = true; actions.clear();
    const fresh = canvas.cloneNode(false); canvas.replaceWith(fresh); canvas = fresh;
    const map = L.map(canvas,{scrollWheelZoom:true}), points = shops.map(s=>[s.latitude,s.longitude]);
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',{maxZoom:19,
      attribution:'&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'}).addTo(map);
    for (const shop of shops) {
      const marker = L.marker([shop.latitude,shop.longitude],{title:shop.name,autoPanOnFocus:false}).addTo(map).bindPopup(popup(shop),{autoPan:false});
      marker.on('click',()=>{select.value=String(shop.id);});
      actions.set(shop.id,()=>{map.panTo(marker.getLatLng()); marker.openPopup();});
    }
    if (office) {
      const center = [office.lat,office.lng];
      L.circleMarker(center,{radius:9,color:'#fff',fillColor:'#2864bd',fillOpacity:1}).addTo(map).bindTooltip('中心點',{permanent:true,direction:'top'});
      map.setView(center,15);
      document.getElementById('centerOffice').onclick=()=>map.panTo(center);
    } else map.fitBounds(points,{padding:[32,32],maxZoom:17});
    status.textContent = key ? 'Google 底圖無法載入，目前使用 OpenStreetMap。' : 'OpenStreetMap';
  }
  window.initCatalogMap = () => {
    if (fallback) return;
    try {
      const first = shops[0], map = new google.maps.Map(canvas,{
        center:office ? {lat:office.lat,lng:office.lng} : {lat:first.latitude,lng:first.longitude},
        zoom:office ? 15 : 16,mapTypeControl:false,gestureHandling:'greedy',scrollwheel:true,
        streetViewControl:false,clickableIcons:false,mapId:'DEMO_MAP_ID'
      });
      const bounds = new google.maps.LatLngBounds(), info = new google.maps.InfoWindow({disableAutoPan:true});
      for (const shop of shops) {
        const position = {lat:shop.latitude,lng:shop.longitude};
        const marker = new google.maps.marker.AdvancedMarkerElement({map,position,title:shop.name,gmpClickable:true});
        const open = () => {select.value=String(shop.id);info.setContent(popup(shop));info.open({map,anchor:marker,shouldFocus:false});};
        marker.addEventListener('gmp-click',open); actions.set(shop.id,()=>{map.panTo(position);open();}); bounds.extend(position);
      }
      if (office) {
        const center={lat:office.lat,lng:office.lng};
        const label=document.createElement('strong'); label.textContent='中心點'; label.className='office-pin';
        const marker=new google.maps.marker.AdvancedMarkerElement({map,position:center,title:'中心點 · '+office.address});
        marker.append(label);
        document.getElementById('centerOffice').onclick=()=>map.panTo(center);
      } else if (!bounds.getNorthEast().equals(bounds.getSouthWest())) map.fitBounds(bounds,36);
      status.textContent='Google 地圖';
    } catch { streetMap(); }
  };
  window.gm_authFailure = streetMap;
  if (!key) { streetMap(); return; }
  const script = document.createElement('script');
  script.src = 'https://maps.googleapis.com/maps/api/js?'+new URLSearchParams({
    key,loading:'async',libraries:'marker',language:I18n.locale,callback:'initCatalogMap'
  });
  script.onerror = streetMap; document.head.appendChild(script);
})();
