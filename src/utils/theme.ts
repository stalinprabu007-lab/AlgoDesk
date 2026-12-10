export type ThemeMode = 'dark' | 'light';

export const THEME_STORAGE_KEY = 'algodesk_theme_v2';

export function normalizeThemeMode(raw?: string | null): ThemeMode {
  return raw === 'light' ? 'light' : 'dark';
}

export function nextThemeMode(current: ThemeMode): ThemeMode {
  return current === 'dark' ? 'light' : 'dark';
}

export function readInitialThemeMode(): ThemeMode {
  if (typeof window === 'undefined') return 'dark';
  try {
    return normalizeThemeMode(window.localStorage.getItem(THEME_STORAGE_KEY));
  } catch {
    return 'dark';
  }
}

export function applyThemeToDocument(mode: ThemeMode): void {
  if (typeof document === 'undefined') return;
  const root = document.documentElement;
  if (mode === 'dark') {
    root.classList.add('dark');
    root.style.colorScheme = 'dark';
  } else {
    root.classList.remove('dark');
    root.style.colorScheme = 'light';
  }
  root.setAttribute('data-theme', mode);
  if (typeof window !== 'undefined') {
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, mode);
    } catch {
      // ignore storage errors in restricted iframes
    }
  }
}
