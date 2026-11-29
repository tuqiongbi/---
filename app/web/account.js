// Reload account-specific pages across tabs in the same browser profile.
function accountChanged() {
  try { localStorage.setItem('inspection-account-change', crypto.randomUUID()); }
  catch { /* Session validity is enforced by the server even without web storage. */ }
  location.replace('/');
}
window.addEventListener('storage', event => {
  if (event.key === 'inspection-account-change') location.replace('/');
});
window.addEventListener('pageshow', event => {
  if (event.persisted) location.replace('/');
});
