import React, { useState } from 'react';
import { Zap, Lock, Mail, User, ArrowRight, ShieldCheck, Eye, EyeOff, KeyRound } from 'lucide-react';
import { apiRequest, getRememberedEmail, setRememberedEmail, setStoredToken } from '../api/client';
import { UserProfile } from '../types/trading';
import { ThemeToggle } from './ThemeToggle';

interface AuthScreenProps {
  onAuthenticated: (user: UserProfile) => void;
}

export const AuthScreen: React.FC<AuthScreenProps> = ({ onAuthenticated }) => {
  const [mode, setMode] = useState<'login' | 'register' | 'reset'>('login');
  const [email, setEmail] = useState(() => getRememberedEmail());
  const [fullName, setFullName] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [quickLoading, setQuickLoading] = useState(false);

  const completeAuth = (res: { user: UserProfile; token: string }) => {
    setStoredToken(res.token);
    if (res.user?.email) {
      setRememberedEmail(res.user.email);
    }
    onAuthenticated(res.user);
  };

  const handleQuickEnter = async () => {
    setError('');
    setQuickLoading(true);
    try {
      const res = await apiRequest<{ user: UserProfile; token: string }>('/api/auth/quick-access', {
        method: 'POST',
        body: JSON.stringify({ email: email.trim() }),
      });
      completeAuth(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to resume trading desk');
    } finally {
      setQuickLoading(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');

    if (!email.trim() || !email.includes('@')) {
      setError('Enter a valid email address.');
      return;
    }
    if (mode === 'register' && fullName.trim().length < 2) {
      setError('Full name must be at least 2 characters.');
      return;
    }
    if (password.length < 6) {
      setError('Password must be at least 6 characters.');
      return;
    }

    setLoading(true);
    try {
      const endpoint =
        mode === 'login'
          ? '/api/auth/login'
          : mode === 'register'
          ? '/api/auth/register'
          : '/api/auth/reset-password';
      const payload =
        mode === 'register'
          ? { email: email.trim(), full_name: fullName.trim(), password }
          : { email: email.trim(), password };
      const res = await apiRequest<{ user: UserProfile; token: string }>(endpoint, {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      completeAuth(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Authentication failed');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="smartalgo-canvas relative flex min-h-screen items-center justify-center px-4 py-12 text-[#18132B] dark:text-white">
      <div className="fixed right-5 top-5 z-20">
        <ThemeToggle />
      </div>

      <div className="glass-panel w-full max-w-md rounded-2xl p-8">
        <div className="mb-6 flex items-center gap-3.5">
          <div className="mint-gloss-btn flex h-10 w-10 items-center justify-center rounded-xl">
            <Zap className="h-5 w-5 fill-current" />
          </div>
          <div>
            <h1 className="text-xl font-bold tracking-tight text-slate-900 dark:text-white">AlgoDesk</h1>
            <p className="text-xs text-slate-600 dark:text-slate-300">NIFTY · SENSEX Live &amp; Paper Trading Terminal</p>
          </div>
        </div>

        {/* 1-Click Quick Enter Desk */}
        <button
          type="button"
          onClick={handleQuickEnter}
          disabled={quickLoading || loading}
          className="mb-5 flex w-full items-center justify-center gap-2 rounded-xl border border-violet-500/40 dark:border-violet-400/40 bg-gradient-to-r from-violet-500/15 via-fuchsia-500/12 to-pink-500/12 dark:from-violet-500/20 dark:via-fuchsia-500/14 dark:to-pink-500/14 px-4 py-2.5 text-xs font-semibold text-violet-700 dark:text-violet-200 shadow-[inset_0_1px_0_rgba(255,255,255,0.65)] dark:shadow-[inset_0_1px_0_rgba(255,255,255,0.12)] transition-all hover:from-violet-500/24 hover:to-pink-500/20 disabled:opacity-50"
        >
          <Zap className="h-3.5 w-3.5 text-violet-600 dark:text-violet-300" />
          <span>{quickLoading ? 'Opening Desk…' : '1-Click Open Trading Desk'}</span>
        </button>

        <div className="mb-5 flex items-center gap-3 text-[11px] text-slate-500 dark:text-slate-400">
          <div className="h-px flex-1 bg-slate-300 dark:bg-violet-300/15" />
          <span>or sign in with email</span>
          <div className="h-px flex-1 bg-slate-300 dark:bg-violet-300/15" />
        </div>

        <div className="mb-5 grid grid-cols-2 gap-1 rounded-xl border border-violet-500/15 dark:border-violet-300/15 bg-slate-100/90 dark:bg-[#100D1B]/80 p-1">
          <button
            type="button"
            onClick={() => {
              setMode('login');
              setError('');
            }}
            className={`rounded-lg py-2 text-xs font-semibold transition-colors ${
              mode === 'login' || mode === 'reset'
                ? 'bg-white text-violet-700 shadow-sm dark:bg-[#231C38] dark:text-violet-200 dark:shadow-[inset_0_1px_0_rgba(255,255,255,0.1)]'
                : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-200'
            }`}
          >
            Sign In
          </button>
          <button
            type="button"
            onClick={() => {
              setMode('register');
              setError('');
            }}
            className={`rounded-lg py-2 text-xs font-semibold transition-colors ${
              mode === 'register'
                ? 'bg-white text-violet-700 shadow-sm dark:bg-[#231C38] dark:text-violet-200 dark:shadow-[inset_0_1px_0_rgba(255,255,255,0.1)]'
                : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-200'
            }`}
          >
            Create Account
          </button>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4" noValidate>
          {mode === 'register' && (
            <div>
              <label htmlFor="auth-fullname" className="mb-1.5 block text-xs font-medium text-slate-700 dark:text-slate-200">
                Trader Full Name
              </label>
              <div className="relative">
                <User className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
                <input
                  id="auth-fullname"
                  type="text"
                  value={fullName}
                  onChange={(e) => setFullName(e.target.value)}
                  placeholder="Arjun Mehta"
                  className="glass-input w-full rounded-xl py-2.5 pl-9 pr-3 text-sm text-slate-900 dark:text-white placeholder:text-slate-400 dark:placeholder:text-slate-500"
                />
              </div>
            </div>
          )}

          <div>
            <label htmlFor="auth-email" className="mb-1.5 block text-xs font-medium text-slate-700 dark:text-slate-200">
              Email Address
            </label>
            <div className="relative">
              <Mail className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
              <input
                id="auth-email"
                type="email"
                autoComplete="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="trader@algodesk.in"
                className="glass-input w-full rounded-xl py-2.5 pl-9 pr-3 text-sm text-slate-900 dark:text-white placeholder:text-slate-400 dark:placeholder:text-slate-500"
              />
            </div>
          </div>

          <div>
            <div className="mb-1.5 flex items-center justify-between">
              <label htmlFor="auth-password" className="block text-xs font-medium text-slate-700 dark:text-slate-200">
                {mode === 'reset' ? 'New Password' : 'Password'}
              </label>
              {mode === 'login' && (
                <button
                  type="button"
                  onClick={() => {
                    setMode('reset');
                    setError('');
                  }}
                  className="text-[11px] font-medium text-violet-600 dark:text-violet-300 hover:text-violet-700 dark:hover:text-violet-200"
                >
                  Forgot password?
                </button>
              )}
              {mode === 'reset' && (
                <button
                  type="button"
                  onClick={() => {
                    setMode('login');
                    setError('');
                  }}
                  className="text-[11px] font-medium text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white"
                >
                  Back to Sign In
                </button>
              )}
            </div>
            <div className="relative">
              <Lock className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
              <input
                id="auth-password"
                type={showPassword ? 'text' : 'password'}
                autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Minimum 6 characters"
                className="glass-input w-full rounded-xl py-2.5 pl-9 pr-10 text-sm text-slate-900 dark:text-white placeholder:text-slate-400 dark:placeholder:text-slate-500"
              />
              <button
                type="button"
                onClick={() => setShowPassword((v) => !v)}
                aria-label={showPassword ? 'Hide password' : 'Show password'}
                className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-400 hover:text-violet-600 dark:hover:text-violet-200"
              >
                {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
              </button>
            </div>
          </div>

          {error && (
            <div role="alert" className="rounded-xl border border-rose-500/35 dark:border-rose-400/30 bg-rose-500/10 dark:bg-rose-500/12 px-3 py-2 text-xs text-rose-700 dark:text-rose-200">
              <p>{error}</p>
              {mode === 'login' && (
                <p className="mt-1 text-[11px] text-slate-700 dark:text-slate-200">
                  Tip: Use <span className="font-semibold text-violet-700 dark:text-violet-300">1-Click Open Trading Desk</span> above or click{' '}
                  <button
                    type="button"
                    onClick={() => {
                      setMode('reset');
                      setError('');
                    }}
                    className="underline text-violet-700 dark:text-violet-300"
                  >
                    Forgot password?
                  </button>{' '}
                  instead of creating a new account.
                </p>
              )}
            </div>
          )}

          <button
            type="submit"
            disabled={loading || quickLoading}
            className="mint-gloss-btn flex w-full items-center justify-center gap-2 rounded-xl px-4 py-2.5 text-sm font-semibold disabled:opacity-50"
          >
            {mode === 'reset' && <KeyRound className="h-4 w-4" />}
            <span>
              {loading
                ? 'Authenticating…'
                : mode === 'login'
                ? 'Sign In to Desk'
                : mode === 'reset'
                ? 'Reset Password & Sign In'
                : 'Create Trader Profile'}
            </span>
            <ArrowRight className="h-4 w-4" />
          </button>
        </form>

        <div className="mt-6 flex items-start gap-2.5 border-t border-violet-500/15 dark:border-violet-300/15 pt-4 text-xs text-slate-600 dark:text-slate-300">
          <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-violet-600 dark:text-violet-300" />
          <p>
            Sessions stay active for 30 days via secure cookies &amp; local storage. Use <span className="text-slate-900 dark:text-white font-medium">1-Click Open Trading Desk</span> anytime to resume your existing workspace without creating a new account.
          </p>
        </div>
      </div>
    </div>
  );
};
