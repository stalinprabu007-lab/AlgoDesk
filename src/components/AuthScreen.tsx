import React, { useState } from 'react';
import { Zap, Lock, Mail, User, ArrowRight, ShieldCheck, Eye, EyeOff, KeyRound } from 'lucide-react';
import { apiRequest, setStoredToken } from '../api/client';
import { UserProfile } from '../types/trading';
import { ThemeToggle } from './ThemeToggle';

interface AuthScreenProps {
  notice?: string;
  onAuthenticated: (user: UserProfile) => void;
}

export const AuthScreen: React.FC<AuthScreenProps> = ({ notice, onAuthenticated }) => {
  const [mode, setMode] = useState<'login' | 'register' | 'reset'>('login');
  const [email, setEmail] = useState('');
  const [fullName, setFullName] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  const completeAuth = (res: { user: UserProfile; token: string }) => {
    setStoredToken(res.token);
    setPassword('');
    onAuthenticated(res.user);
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
        <div className="mb-5 flex items-center gap-3.5">
          <div className="mint-gloss-btn flex h-10 w-10 items-center justify-center rounded-xl">
            <Zap className="h-5 w-5 fill-current" />
          </div>
          <div>
            <h1 className="text-xl font-bold tracking-tight text-slate-900 dark:text-white">AlgoDesk</h1>
            <p className="text-xs text-slate-600 dark:text-slate-300">NIFTY · SENSEX Live &amp; Paper Trading Terminal</p>
          </div>
        </div>

        <div className="mb-5 rounded-xl border border-violet-500/30 bg-violet-500/10 px-3.5 py-2.5 text-xs text-violet-800 dark:border-violet-400/30 dark:bg-violet-400/10 dark:text-violet-200">
          <div className="font-semibold">Step 1 of 2 · Daily Manual Security Sign-In</div>
          <p className="mt-0.5 text-[11px] opacity-90">
            Enter your Email ID &amp; Password manually each trading day (resets daily at 06:00 IST). Broker 2-step verification unlocks scheduled strategy deployment.
          </p>
        </div>

        {notice && (
          <div
            role="status"
            className="mb-4 rounded-xl border border-amber-500/40 bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:border-amber-400/35 dark:bg-amber-400/10 dark:text-amber-200"
          >
            {notice}
          </div>
        )}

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

        <form onSubmit={handleSubmit} className="space-y-4" noValidate autoComplete="off">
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
                  autoComplete="off"
                  value={fullName}
                  onChange={(e) => setFullName(e.target.value)}
                  placeholder="Enter your name"
                  className="glass-input w-full rounded-xl py-2.5 pl-9 pr-3 text-sm text-slate-900 dark:text-white placeholder:text-slate-400 dark:placeholder:text-slate-500"
                />
              </div>
            </div>
          )}

          <div>
            <label htmlFor="auth-email" className="mb-1.5 block text-xs font-medium text-slate-700 dark:text-slate-200">
              Email ID
            </label>
            <div className="relative">
              <Mail className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
              <input
                id="auth-email"
                type="email"
                autoComplete="off"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="Enter your registered email"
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
                autoComplete={mode === 'login' ? 'off' : 'new-password'}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Enter password (min 6 chars)"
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
                  Need to reset? Click{' '}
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
                  to restore access to your existing account.
                </p>
              )}
            </div>
          )}

          <button
            type="submit"
            disabled={loading}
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
            For daily security, sessions expire automatically at <span className="font-medium text-slate-900 dark:text-white">06:00 IST</span>. Complete manual Broker 2-Step Verification after login to enable scheduled strategy deployment.
          </p>
        </div>
      </div>
    </div>
  );
};
