/* 让 Edge/Chrome 正常退出，避免下次启动弹「还原页面」。 */
const port = process.argv[2] || '9224';
try {
  const version = await (await fetch(`http://127.0.0.1:${port}/json/version`)).json();
  const ws = new WebSocket(version.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('timeout')), 5000);
    ws.onopen = () => {
      ws.send(JSON.stringify({ id: 1, method: 'Browser.close' }));
      setTimeout(() => { clearTimeout(timer); resolve(); }, 400);
    };
    ws.onerror = () => { clearTimeout(timer); reject(new Error('ws error')); };
  });
} catch (error) {
  console.error(String(error && error.message || error));
  process.exit(1);
}
process.exit(0);
