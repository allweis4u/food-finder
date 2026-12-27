'use strict';
const toggle = document.getElementById('priceReview');
const queue = document.getElementById('queueReview');
const message = document.getElementById('reviewMessage');
async function updateReview(url,options) {
  toggle.disabled=true; queue.disabled=true;
  try {
    const response=await fetch('/api/price-review/'+url,options);
    if (!response.ok) throw Error('無法更新複核設定，請重新整理後重試。');
    location.reload();
  } catch(e) {
    document.getElementById('saveAI').disabled=false;
    message.textContent=e.message; toggle.disabled=false; queue.disabled=!toggle.checked;
  }
}
document.getElementById('saveAI').onclick=event=>{
  const batch=document.getElementById('aiBatch');
  if(!batch.reportValidity() || !batch.value) { message.textContent='請填入 1 到 30 家。'; return; }
  event.target.disabled=true;
  updateReview('settings',{method:'PUT',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({enabled:toggle.checked,search:document.getElementById('aiSearch').checked,batch:Number(batch.value)})});
};
queue.onclick=()=>updateReview('queue-saved',{method:'POST'});
