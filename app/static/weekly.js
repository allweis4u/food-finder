const weeklyMessage = document.querySelector('#weeklyMessage');
// 訊息寫在按鈕自己那一區：待確認和每週更新分開收合，寫到收起來的那邊會看不到。
const messageFor = button => button.closest('.settings').querySelector('[role=status]');
async function weeklySend(button, url, options, done) {
  button.disabled = true;
  try {
    const response = await fetch(url, options);
    if (!response.ok) throw new Error((await response.json()).detail || '操作失敗，請稍後再試。');
    done();
  } catch (error) {
    messageFor(button).textContent = error.message;
    button.disabled = false;
  }
}
document.querySelector('#weeklyUpdate').onclick = event => weeklySend(event.target, '/api/weekly-update', {method: 'POST'},
  () => { weeklyMessage.textContent = '已開始，約需幾分鐘，完成後重新整理即可看到結果。'; });
for (const button of document.querySelectorAll('[data-shop]')) {
  button.onclick = () => weeklySend(button, `/api/catalog/${button.dataset.shop}`, {
    method: 'PATCH', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({business_status: button.dataset.status}),
  }, () => location.reload());
}
