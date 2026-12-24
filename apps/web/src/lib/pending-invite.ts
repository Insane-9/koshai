/**
 * An invitation token held across sign-in or sign-up. The emailed link carries it in the query
 * string; the accept page moves it here (this tab only) and removes it from the address bar, so
 * it does not linger in history or travel on to the login and sign-up pages.
 */
const KEY = "koshai.invite";
const TOKEN = /^[A-Za-z0-9_-]{20,200}$/;

export function storeInvite(token: string): void {
  try { window.sessionStorage.setItem(KEY, token); } catch { /* storage disabled: the URL still works */ }
}

export function pendingInvite(): string | null {
  try {
    const value = window.sessionStorage.getItem(KEY);
    return value && TOKEN.test(value) ? value : null;
  } catch {
    return null;
  }
}

export function clearInvite(): void {
  try { window.sessionStorage.removeItem(KEY); } catch { /* nothing to clear */ }
}

/** Read the token from `?token=` once and keep it. The page scrubs the address bar afterwards. */
let captured: string | null | undefined;
export function captureInvite(): string | null {
  if (captured === undefined) {
    const fromUrl = new URLSearchParams(window.location.search).get("token")?.trim() ?? null;
    if (fromUrl && TOKEN.test(fromUrl)) {
      storeInvite(fromUrl);
      captured = fromUrl;
    } else {
      captured = pendingInvite();
    }
  }
  return captured;
}

export function forgetCapturedInvite(): void {
  captured = null;
  clearInvite();
}
