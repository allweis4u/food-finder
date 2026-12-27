// The boundary editor uses the same ordered [latitude, longitude] pairs as the API.
class StreetMap {
  constructor(container, center, onClick) {
    this.map = L.map(container,{scrollWheelZoom:true}).setView(center, 15);
    const tiles = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
    }).addTo(this.map);
    tiles.once('tileerror', () => toast('部分街道圖磚載入失敗，請確認網路連線。'));
    this.layers = L.layerGroup().addTo(this.map);
    this.map.on('click', ({latlng}) => onClick(latlng.lat, latlng.lng));
  }

  setCenter(center) {
    this.map.panTo(center);
  }

  fit(vertices, center) {
    if (vertices?.length) this.map.fitBounds(vertices, {padding:[40, 40], maxZoom:18});
    else this.map.setView(center, 15);
  }

  render() {
    this.layers.clearLayers();
    const vertices = state.drawing ? state.vertices : area()?.polygon || [];
    const shape = L.polygon(vertices, {
      color:'#315e47', fillOpacity:0.16, weight:3, interactive:false
    }).addTo(this.layers);
    if(config.office)L.circleMarker([config.lat,config.lng],{radius:8,color:'#fff',fillColor:'#2864bd',fillOpacity:1,interactive:false}).addTo(this.layers).bindTooltip('中心點',{permanent:true,direction:'top'}).openTooltip();
    if (state.drawing) {
      vertices.forEach((point, index) => {
        this.handle(point, index, false, shape);
        if (vertices.length < 3 && index === vertices.length - 1) return;
        const next = vertices[(index + 1) % vertices.length];
        const middle = [(point[0]+next[0])/2, (point[1]+next[1])/2];
        if (vertices.length < 100) this.handle(middle, index+1, true, shape);
      });
      return;
    }
    if (vertices.length) {
      const label = document.createElement('span');
      label.textContent = area().name;
      shape.bindTooltip(label, {permanent:true, direction:'center'}).openTooltip();
    }
    L.circleMarker(state.center, {radius:6, color:'#fff', fillColor:'#355c9b', fillOpacity:1, interactive:false}).addTo(this.layers);
  }

  handle(point, index, midpoint, shape) {
    const size = midpoint ? 10 : 15;
    const handle = L.marker(point, {
      draggable:true, autoPanOnFocus:false, title:midpoint ? '拖曳插入頂點' : '拖曳頂點，右鍵刪除',
      icon:L.divIcon({className:midpoint ? 'area-midpoint' : 'area-vertex', iconSize:[size,size]})
    }).addTo(this.layers);
    if (midpoint) handle.on('dragstart', () => state.vertices.splice(index, 0, point));
    handle.on('drag', () => {
      const {lat, lng} = handle.getLatLng();
      state.vertices[index] = [lat, lng];
      shape.setLatLngs(state.vertices);
    });
    const redraw = () => {
      $('draw').textContent = `儲存範圍 (${state.vertices.length} 點)`;
      this.render();
    };
    handle.on('dragend', redraw);
    if (midpoint) handle.on('click', () => {
      if (state.inserting) insertNode(point[0], point[1], index - 1);
    });
    if (!midpoint) handle.on('click', () => {
      if (state.removing) {
        state.vertices.splice(index, 1);
        redraw();
      }
    });
    if (!midpoint) handle.on('contextmenu', () => {
      state.vertices.splice(index, 1);
      redraw();
    });
  }
}
