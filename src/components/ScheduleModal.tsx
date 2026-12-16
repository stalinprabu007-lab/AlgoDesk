import React, { useEffect, useState } from 'react';
import { X } from 'lucide-react';
import { ScheduleDeployMode, ScheduleRecord, ScheduleWeekday, StrategyRecord } from '../types/trading';
import { SCHEDULE_WEEKDAYS, WEEKDAY_PRESETS, sortWeekdays, validateScheduleForm } from '../utils/scheduleHelpers';

export interface ScheduleFormPayload {
  name: string;
  time_hhmm: string;
  weekdays: ScheduleWeekday[];
  enabled: boolean;
  auto_daily_login: boolean;
  deploy_mode: ScheduleDeployMode;
  strategy_slugs: string[];
  enable_auto_engine: boolean;
}

interface ScheduleModalProps {
  open: boolean;
  editing: ScheduleRecord | null;
  strategies: StrategyRecord[];
  saving: boolean;
  onClose: () => void;
  onSave: (payload: ScheduleFormPayload) => Promise<void>;
}

const TIME_PRESETS = ['09:05', '09:10', '09:15', '09:30'];

export const ScheduleModal: React.FC<ScheduleModalProps> = ({
  open,
  editing,
  strategies,
  saving,
  onClose,
  onSave,
}) => {
  const [name, setName] = useState('');
  const [timeHhmm, setTimeHhmm] = useState('09:10');
  const [weekdays, setWeekdays] = useState<ScheduleWeekday[]>(['MON', 'TUE', 'WED', 'THU', 'FRI']);
  const [autoDailyLogin, setAutoDailyLogin] = useState(true);
  const [deployMode, setDeployMode] = useState<ScheduleDeployMode>('PAPER');
  const [allStrategies, setAllStrategies] = useState(true);
  const [selectedSlugs, setSelectedSlugs] = useState<string[]>([]);
  const [enableAutoEngine, setEnableAutoEngine] = useState(true);
  const [enabled, setEnabled] = useState(true);
  const [formError, setFormError] = useState('');

  useEffect(() => {
    if (!open) return;
    setFormError('');
    if (editing) {
      setName(editing.name);
      setTimeHhmm(editing.time_hhmm);
      setWeekdays(editing.weekdays.length > 0 ? sortWeekdays(editing.weekdays) : ['MON', 'TUE', 'WED', 'THU', 'FRI']);
      setAutoDailyLogin(editing.auto_daily_login);
      setDeployMode(editing.deploy_mode);
      setAllStrategies(editing.strategy_slugs.length === 0);
      setSelectedSlugs(editing.strategy_slugs);
      setEnableAutoEngine(editing.enable_auto_engine);
      setEnabled(editing.enabled);
    } else {
      setName('Morning Pre-Market Launch');
      setTimeHhmm('09:10');
      setWeekdays(['MON', 'TUE', 'WED', 'THU', 'FRI']);
      setAutoDailyLogin(true);
      setDeployMode('PAPER');
      setAllStrategies(true);
      setSelectedSlugs([]);
      setEnableAutoEngine(true);
      setEnabled(true);
    }
  }, [open, editing]);

  if (!open) return null;

  const toggleDay = (day: ScheduleWeekday) => {
    setWeekdays((prev) => {
      if (prev.includes(day)) {
        return prev.filter((d) => d !== day);
      }
      return sortWeekdays([...prev, day]);
    });
  };

  const toggleStrategySlug = (slug: string) => {
    setSelectedSlugs((prev) =>
      prev.includes(slug) ? prev.filter((s) => s !== slug) : [...prev, slug]
    );
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const slugs = deployMode === 'LOGIN_ONLY' || allStrategies ? [] : selectedSlugs;
    const validationErr = validateScheduleForm({
      name,
      time_hhmm: timeHhmm,
      weekdays,
      deploy_mode: deployMode,
      strategy_slugs: slugs,
    });
    if (validationErr) {
      setFormError(validationErr);
      return;
    }
    if (deployMode !== 'LOGIN_ONLY' && !allStrategies && selectedSlugs.length === 0) {
      setFormError('Select at least one strategy or switch scope to All Strategies.');
      return;
    }

    setFormError('');
    try {
      await onSave({
        name: name.trim(),
        time_hhmm: timeHhmm.trim(),
        weekdays: sortWeekdays(weekdays),
        enabled,
        auto_daily_login: deployMode === 'LOGIN_ONLY' ? true : autoDailyLogin,
        deploy_mode: deployMode,
        strategy_slugs: slugs,
        enable_auto_engine: deployMode === 'LOGIN_ONLY' ? false : enableAutoEngine,
      });
    } catch (err) {
      setFormError(err instanceof Error ? err.message : 'Unable to save schedule');
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/45 dark:bg-[#05040A]/80 p-4 backdrop-blur-sm">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="schedule-modal-title"
        className="glass-panel max-h-[90vh] w-full max-w-xl overflow-y-auto rounded-2xl p-6 text-[#18132B] dark:text-white"
      >
        <div className="flex items-start justify-between gap-4 border-b border-violet-500/15 dark:border-violet-300/15 pb-4">
          <div>
            <h2 id="schedule-modal-title" className="font-display text-lg font-bold text-slate-900 dark:text-white">
              {editing ? 'Edit Schedule' : 'New Schedule'}
            </h2>
            <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
              Deploys chosen strategies automatically at the set IST time once today&apos;s manual 2-Step Broker Verification is complete.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close schedule modal"
            className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-900/5 hover:text-slate-900 dark:text-slate-400 dark:hover:bg-white/5 dark:hover:text-white"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="mt-5 space-y-5">
          {formError && (
            <div className="rounded-lg border border-rose-500/35 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-700 dark:border-rose-400/35 dark:bg-rose-500/10 dark:text-rose-300">
              {formError}
            </div>
          )}

          {/* Name & Time */}
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-[1fr_160px]">
            <div>
              <label htmlFor="schedule-name" className="mb-1.5 block text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                Schedule Name
              </label>
              <input
                id="schedule-name"
                type="text"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Morning Pre-Market Launch"
                className="glass-input w-full rounded-lg px-3 py-2 text-sm text-slate-900 dark:text-white"
              />
            </div>

            <div>
              <label htmlFor="schedule-time" className="mb-1.5 block text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                Run Time (IST)
              </label>
              <input
                id="schedule-time"
                type="time"
                value={timeHhmm}
                onChange={(e) => setTimeHhmm(e.target.value)}
                className="glass-input w-full rounded-lg px-3 py-2 font-mono text-sm text-slate-900 dark:text-white"
              />
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="text-slate-500 dark:text-slate-400">Quick IST presets:</span>
            <div className="flex flex-wrap items-center gap-1.5">
              {TIME_PRESETS.map((preset) => (
                <button
                  key={preset}
                  type="button"
                  onClick={() => setTimeHhmm(preset)}
                  className={`rounded-md border px-2.5 py-1 font-mono text-[11px] font-semibold transition-colors ${
                    timeHhmm === preset
                      ? 'border-violet-500/45 bg-violet-500/15 text-violet-700 dark:border-violet-400/45 dark:bg-violet-400/15 dark:text-violet-200'
                      : 'border-slate-300 bg-white/85 text-slate-700 hover:border-violet-500/40 hover:text-slate-900 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-300 dark:hover:border-violet-400/35 dark:hover:text-white'
                  }`}
                >
                  {preset} IST
                </button>
              ))}
            </div>
          </div>

          {/* Weekdays */}
          <div>
            <div className="mb-2 flex items-center justify-between">
              <span className="text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                Active Weekdays
              </span>
              <div className="flex items-center gap-2">
                {WEEKDAY_PRESETS.map((p) => (
                  <button
                    key={p.label}
                    type="button"
                    onClick={() => setWeekdays(p.days)}
                    className="text-[11px] font-medium text-violet-600 hover:text-violet-700 dark:text-violet-300 dark:hover:text-violet-200"
                  >
                    {p.label}
                  </button>
                ))}
              </div>
            </div>
            <div className="grid grid-cols-7 gap-1.5">
              {SCHEDULE_WEEKDAYS.map((day) => {
                const active = weekdays.includes(day);
                return (
                  <button
                    key={day}
                    type="button"
                    aria-pressed={active}
                    onClick={() => toggleDay(day)}
                    className={`rounded-lg border py-2 font-mono text-xs font-semibold transition-colors ${
                      active
                        ? 'mint-gloss-btn border-transparent'
                        : 'border-violet-500/15 bg-slate-100/85 text-slate-600 hover:border-violet-500/40 hover:text-slate-900 dark:border-violet-300/15 dark:bg-[#100D1B]/75 dark:text-slate-400 dark:hover:border-violet-400/35 dark:hover:text-slate-200'
                    }`}
                  >
                    {day}
                  </button>
                );
              })}
            </div>
          </div>

          {/* Deploy Action */}
          <div>
            <div className="mb-2 text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
              Deployment Mode
            </div>
            <div className="grid grid-cols-2 gap-2 rounded-xl border border-violet-500/15 bg-slate-100/85 dark:border-violet-300/15 dark:bg-[#100D1B]/75 p-1 sm:grid-cols-4">
              {(
                [
                  { id: 'PAPER', label: 'PAPER', desc: 'Paper sandbox only' },
                  { id: 'LIVE_PAPER', label: 'LIVE + PAPER', desc: 'Live + mirrored Paper' },
                  { id: 'LIVE', label: 'LIVE', desc: 'Real broker orders' },
                  { id: 'LOGIN_ONLY', label: 'LOGIN ONLY', desc: 'Refresh broker session' },
                ] as const
              ).map((m) => (
                <button
                  key={m.id}
                  type="button"
                  onClick={() => setDeployMode(m.id)}
                  className={`rounded-lg px-2.5 py-2 text-left transition-colors ${
                    deployMode === m.id
                      ? 'mint-gloss-btn'
                      : 'text-slate-600 hover:bg-white/70 hover:text-slate-900 dark:text-slate-300 dark:hover:bg-white/[0.04] dark:hover:text-white'
                  }`}
                >
                  <div className="font-mono text-xs font-bold">{m.label}</div>
                  <div
                    className={`mt-0.5 text-[10px] ${
                      deployMode === m.id ? 'text-white/90' : 'text-slate-500 dark:text-slate-400'
                    }`}
                  >
                    {m.desc}
                  </div>
                </button>
              ))}
            </div>
          </div>

          {/* Broker Login + Auto Engine */}
          <div className="space-y-2.5 border-t border-violet-500/15 dark:border-violet-300/15 pt-4">
            <label className="flex cursor-pointer items-start gap-3">
              <input
                type="checkbox"
                checked={deployMode === 'LOGIN_ONLY' ? true : autoDailyLogin}
                disabled={deployMode === 'LOGIN_ONLY'}
                onChange={(e) => setAutoDailyLogin(e.target.checked)}
                className="mt-0.5 h-4 w-4 rounded border-slate-300 dark:border-violet-300/30 accent-violet-500 dark:accent-violet-400"
              />
              <div>
                <div className="text-xs font-semibold text-slate-900 dark:text-white">Require Today&apos;s 2-Step Broker Verification</div>
                <div className="text-[11px] text-slate-500 dark:text-slate-400">
                  Blocks strategy deployment until you manually complete today&apos;s daily 2-step broker verification on the Brokers page.
                </div>
              </div>
            </label>

            {deployMode !== 'LOGIN_ONLY' && (
              <label className="flex cursor-pointer items-start gap-3">
                <input
                  type="checkbox"
                  checked={enableAutoEngine}
                  onChange={(e) => setEnableAutoEngine(e.target.checked)}
                  className="mt-0.5 h-4 w-4 rounded border-slate-300 dark:border-violet-300/30 accent-violet-500 dark:accent-violet-400"
                />
                <div>
                  <div className="text-xs font-semibold text-slate-900 dark:text-white">Enable Server Auto-Engine</div>
                  <div className="text-[11px] text-slate-500 dark:text-slate-400">
                    Arms the background worker loop so deployed strategies execute automatically when signals form.
                  </div>
                </div>
              </label>
            )}
          </div>

          {/* Strategy Scope */}
          {deployMode !== 'LOGIN_ONLY' && (
            <div className="border-t border-violet-500/15 dark:border-violet-300/15 pt-4">
              <div className="mb-2.5 flex items-center justify-between">
                <span className="text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                  Strategy Scope
                </span>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => setAllStrategies(true)}
                    className={`rounded-md px-2.5 py-1 text-xs font-medium ${
                      allStrategies
                        ? 'border border-violet-500/45 bg-violet-500/15 text-violet-700 dark:border-violet-400/40 dark:bg-violet-400/15 dark:text-violet-200'
                        : 'text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white'
                    }`}
                  >
                    All Strategies ({strategies.length})
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setAllStrategies(false);
                      if (selectedSlugs.length === 0 && strategies.length > 0) {
                        setSelectedSlugs([strategies[0].slug]);
                      }
                    }}
                    className={`rounded-md px-2.5 py-1 text-xs font-medium ${
                      !allStrategies
                        ? 'border border-violet-500/45 bg-violet-500/15 text-violet-700 dark:border-violet-400/40 dark:bg-violet-400/15 dark:text-violet-200'
                        : 'text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white'
                    }`}
                  >
                    Pick Specific
                  </button>
                </div>
              </div>

              {!allStrategies && (
                <div className="grid max-h-44 grid-cols-1 gap-1.5 overflow-y-auto rounded-xl border border-violet-500/15 bg-slate-100/85 dark:border-violet-300/15 dark:bg-[#100D1B]/70 p-2.5 sm:grid-cols-2">
                  {strategies.map((st) => {
                    const checked = selectedSlugs.includes(st.slug);
                    return (
                      <label
                        key={st.slug}
                        className={`flex cursor-pointer items-center justify-between gap-2 rounded-lg border px-2.5 py-2 text-xs transition-colors ${
                          checked
                            ? 'border-violet-500/40 bg-violet-500/12 text-slate-900 dark:border-violet-400/35 dark:bg-violet-400/12 dark:text-white'
                            : 'border-transparent text-slate-700 hover:bg-white/75 dark:text-slate-300 dark:hover:bg-white/[0.04]'
                        }`}
                      >
                        <span className="flex items-center gap-2 truncate">
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => toggleStrategySlug(st.slug)}
                            className="h-3.5 w-3.5 accent-violet-500 dark:accent-violet-400"
                          />
                          <span className="truncate font-medium">{st.name}</span>
                        </span>
                        <span className="font-mono text-[10px] text-slate-500 dark:text-slate-400">{st.index_symbol}</span>
                      </label>
                    );
                  })}
                </div>
              )}
            </div>
          )}

          {/* Footer Actions */}
          <div className="flex items-center justify-between gap-3 border-t border-violet-500/15 dark:border-violet-300/15 pt-4">
            <label className="flex cursor-pointer items-center gap-2 text-xs text-slate-700 dark:text-slate-300">
              <input
                type="checkbox"
                checked={enabled}
                onChange={(e) => setEnabled(e.target.checked)}
                className="h-4 w-4 accent-violet-500 dark:accent-violet-400"
              />
              <span>Switch schedule ON immediately</span>
            </label>

            <div className="flex items-center gap-2.5">
              <button
                type="button"
                onClick={onClose}
                className="rounded-lg border border-slate-300 bg-white/85 px-4 py-2 text-xs font-medium text-slate-700 shadow-xs hover:border-violet-500/45 hover:text-slate-900 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-300 dark:shadow-none dark:hover:text-white"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={saving}
                className="mint-gloss-btn rounded-lg px-4 py-2 text-xs font-semibold disabled:opacity-50"
              >
                {saving ? 'Saving…' : editing ? 'Save Changes' : 'Create Schedule'}
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
};
