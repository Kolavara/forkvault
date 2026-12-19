// Bearer token handling (ARCHITECTURE §16). The launch URL carries the token in the fragment
// (`/#token=…`), which browsers never send to the server. We read it once, strip it from the
// address bar, and keep it in sessionStorage (tab-scoped, gone when the tab closes).
const KEY = "forkvault.token";

export function readTokenFromLocation(loc: Location = window.location): string | null {
  const params = new URLSearchParams(loc.hash.replace(/^#/, ""));
  const token = params.get("token");
  return token && token.trim() ? token.trim() : null;
}

/** Take the token from the URL fragment (stripping it), else from this tab's session. */
export function bootstrapToken(): string | null {
  const fromUrl = readTokenFromLocation();
  if (fromUrl) {
    const { pathname, search } = window.location;
    window.history.replaceState(window.history.state, "", pathname + search);
    storeToken(fromUrl);
    return fromUrl;
  }
  return sessionStorage.getItem(KEY);
}

export function storeToken(token: string): void {
  sessionStorage.setItem(KEY, token);
}

export function clearToken(): void {
  sessionStorage.removeItem(KEY);
}
