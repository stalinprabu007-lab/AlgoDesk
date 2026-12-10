import React from 'react';
import { Moon, Sun } from 'lucide-react';
import { useTheme } from '../utils/ThemeContext';

interface ThemeToggleProps {
  compact?: boolean;
}

export const ThemeToggle: React.FC<ThemeToggleProps> = ({ compact = false }) => {
  const { theme, setTheme } = useTheme();
  const isDark = theme === 'dark';

  return (
    <div
      role="group"
      aria-label="Theme mode"
      className="inline-flex items-center rounded-lg border border-violet-500/20 dark:border-violet-400/20 bg-white/85 dark:bg-[#141022]/85 p-0.5 shadow-xs dark:shadow-none backdrop-blur-md shrink-0"
    >
      <button
        type="button"
        onClick={() => setTheme('dark')}
        aria-pressed={isDark}
        aria-label="Dark mode"
        title="SmartAlgo Obsidian Dark Mode"
        className={`inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium transition-all whitespace-nowrap shrink-0 ${
          isDark
            ? 'bg-gradient-to-r from-violet-600 via-purple-600 to-fuchsia-600 text-white shadow-[inset_0_1px_0_rgba(255,255,255,0.45),0_4px_12px_-3px_rgba(168,85,247,0.65)]'
            : 'text-slate-600 hover:text-slate-900'
        }`}
      >
        <Moon className="h-3 w-3" />
        {!compact && <span>Dark</span>}
      </button>
      <button
        type="button"
        onClick={() => setTheme('light')}
        aria-pressed={!isDark}
        aria-label="White mode"
        title="SmartAlgo Pearl White Mode"
        className={`inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium transition-all whitespace-nowrap shrink-0 ${
          !isDark
            ? 'bg-gradient-to-r from-amber-500 via-orange-500 to-rose-500 text-white shadow-[inset_0_1px_0_rgba(255,255,255,0.55),0_4px_12px_-3px_rgba(245,158,11,0.55)]'
            : 'text-slate-300 hover:text-white'
        }`}
      >
        <Sun className="h-3 w-3" />
        {!compact && <span>White</span>}
      </button>
    </div>
  );
};
