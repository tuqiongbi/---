const form = document.getElementById('login');
form.addEventListener('submit', async event => {
  event.preventDefault();
  const button = form.querySelector('button');
  const message = document.getElementById('message');
  const password = document.getElementById('password');
  const username = document.getElementById('username').value.trim();
  if (button.disabled) return;
  button.disabled = true;
  message.textContent = '';
  try {
    if (!/^[A-Za-z0-9_.@-]{1,80}$/.test(username)) throw Error('请输入有效的用户名。');
    const bytes = new TextEncoder().encode(username + ':' + password.value);
    const basic = btoa(Array.from(bytes, byte => String.fromCharCode(byte)).join(''));
    const response = await fetch('/session/login', {
      method: 'POST',
      headers: {'X-Inspection-Request': '1', Authorization: 'Basic ' + basic}
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw Error(error.error || '登录失败，请稍后重试。');
    }
    password.value = '';
    accountChanged();
  } catch (error) {
    message.textContent = error.message;
    password.focus();
    password.select();
    button.disabled = false;
  }
});
