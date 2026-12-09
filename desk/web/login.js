document.getElementById('f').addEventListener('submit', async (e) => {
  e.preventDefault();
  const m = document.getElementById('m'); m.textContent = '';
  const res = await fetch('/login', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Desk': '1' }, body: JSON.stringify({ password: document.getElementById('p').value }) });
  if (res.ok) { location.href = '/'; return; }
  m.textContent = res.status === 429 ? 'Too many wrong tries. Wait 15 minutes.' : 'Wrong password.';
});
