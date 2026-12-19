const origins = ['http://localhost:9001', 'http://127.0.0.1:9001'];
const penpotOrigin = document.referrer ? new URL(document.referrer).origin : origins[0];
const button = document.getElementById('apply');
const status = document.getElementById('status');
const token = document.querySelector('meta[name="bench-token"]').content;
let timer;
function report(text) {
  clearTimeout(timer);
  status.textContent = text;
  button.disabled = false;
}
button.addEventListener('click', () => {
  if (!origins.includes(penpotOrigin)) return report('请在本机 Penpot 内打开插件。');
  button.disabled = true;
  status.textContent = '正在读取选定画板的连接图层…';
  timer = setTimeout(() => report('Penpot 未返回图层；可用导出包和 Demo 的 F4。'), 6000);
  window.parent.postMessage({type:'bench-apply'}, penpotOrigin);
});
window.addEventListener('message', async (event) => {
  if (event.source !== window.parent || !origins.includes(event.origin) || !button.disabled) return;
  const data = event.data;
  if (data?.type === 'bench-error') return report(data.message);
  if (data?.type !== 'bench-layers') return;
  try {
    const response = await fetch('http://127.0.0.1:9148/apply', {
      method:'POST', headers:{'Content-Type':'application/json','X-Bench-Demo-Token':token},
      body:JSON.stringify(data.layers)
    });
    const result = await response.json();
    report(result.message);
  } catch {
    report('未连上运行中的 Demo；请启动此版本并保持窗口打开。');
  }
});
