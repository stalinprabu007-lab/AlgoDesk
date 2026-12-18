let memoryToken = '';

export function getStoredToken(): string {
  return memoryToken;
}

export function setStoredToken(token: string): void {
  memoryToken = token ? String(token) : '';
}

type UnauthorizedListener = () => void;
const unauthorizedListeners = new Set<UnauthorizedListener>();

export function onUnauthorized(listener: UnauthorizedListener): () => void {
  unauthorizedListeners.add(listener);
  return () => {
    unauthorizedListeners.delete(listener);
  };
}

export async function apiRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  const token = getStoredToken();
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    'X-Requested-With': 'AlgoDeskSPA',
    ...((options.headers as Record<string, string>) || {}),
  };
  if (token) {
    headers['Authorization'] = `Bearer ${token}`;
  }

  const res = await fetch(path, {
    credentials: 'include',
    ...options,
    headers,
  });

  const text = await res.text();
  let data: unknown = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { error: text };
  }

  if (!res.ok) {
    if (res.status === 401 && !path.startsWith('/api/auth/')) {
      setStoredToken('');
      unauthorizedListeners.forEach((cb) => cb());
    }
    const errMsg =
      typeof data === 'object' && data !== null && 'error' in data
        ? String((data as { error: unknown }).error)
        : `Request failed with HTTP ${res.status}`;
    throw new Error(errMsg);
  }

  return data as T;
}

export async function apiDownload(path: string, fallbackFilename: string): Promise<string> {
  const token = getStoredToken();
  const headers: Record<string, string> = {
    'X-Requested-With': 'AlgoDeskSPA',
  };
  if (token) {
    headers['Authorization'] = `Bearer ${token}`;
  }

  const res = await fetch(path, {
    credentials: 'include',
    headers,
  });

  if (!res.ok) {
    if (res.status === 401 && !path.startsWith('/api/auth/')) {
      setStoredToken('');
      unauthorizedListeners.forEach((cb) => cb());
    }
    const text = await res.text().catch(() => '');
    let errMsg = `Download failed with HTTP ${res.status}`;
    try {
      const parsed = text ? JSON.parse(text) : {};
      if (typeof parsed === 'object' && parsed !== null && 'error' in parsed) {
        errMsg = String((parsed as { error: unknown }).error);
      }
    } catch {
      if (text) errMsg = text;
    }
    throw new Error(errMsg);
  }

  const blob = await res.blob();
  const disp = res.headers.get('content-disposition') || '';
  const match = disp.match(/filename="?([^"]+)"?/i);
  const filename = match?.[1] || fallbackFilename;

  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  return filename;
}
