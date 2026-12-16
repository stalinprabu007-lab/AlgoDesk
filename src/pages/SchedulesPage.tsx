import React, { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle,
  CalendarClock,
  Cpu,
  Pencil,
  Play,
  Plus,
  ShieldCheck,
  Trash2,
} from 'lucide-react';
import { apiRequest } from '../api/client';
import {
  ScheduleRecord,
  SchedulesResponse,
  SchedulesSummary,
  SecurityStatus,
  StrategyRecord,
} from '../types/trading';
import { ScheduleFormPayload, ScheduleModal } from '../components/ScheduleModal';
import { SCHEDULE_WEEKDAYS, formatScheduleScope } from '../utils/scheduleHelpers';

interface SchedulesPageProps {
  strategies: StrategyRecord[];
  onNavigateStrategies: () => void;
  onNavigateBrokers: () => void;
  onRefreshParent: () => Promise<void>;
}

const EMPTY_SUMMARY: SchedulesSummary = {
  switched_on: 0,
  total: 0,
  ran_today: 0,
  refused_last_time: 0,
};

export const SchedulesPage: React.FC<SchedulesPageProps> = ({
  strategies,
  onNavigateStrategies,
  onNavigateBrokers,
  onRefreshParent,
}) => {
  const [schedules, setSchedules] = useState<ScheduleRecord[]>([]);
  const [summary, setSummary] = useState<SchedulesSummary>(EMPTY_SUMMARY);
  const [securityStatus, setSecurityStatus] = useState<SecurityStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<ScheduleRecord | null>(null);
  const [saving, setSaving] = useState(false);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ScheduleRecord | null>(null);
  const [banner, setBanner] = useState<{ tone: 'ok' | 'err'; text: string } | null>(null);

  const loadSchedules = useCallback(async () => {
    try {
      const res = await apiRequest<SchedulesResponse>('/api/schedules');
      setSchedules(res.schedules);
      setSummary(res.summary);
      setSecurityStatus(res.security_status ?? null);
    } catch (err) {
      setBanner({
        tone: 'err',
        text: err instanceof Error ? err.message : 'Unable to load schedules',
      });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadSchedules();
  }, [loadSchedules]);

  const handleSaveModal = async (payload: ScheduleFormPayload) => {
    setSaving(true);
    try {
      if (editing) {
        const res = await apiRequest<{
          schedule: ScheduleRecord;
          schedules: ScheduleRecord[];
          summary: SchedulesSummary;
        }>(`/api/schedules/${editing.id}`, {
          method: 'PATCH',
          body: JSON.stringify(payload),
        });
        setSchedules(res.schedules);
        setSummary(res.summary);
        setBanner({ tone: 'ok', text: `Updated schedule "${res.schedule.name}".` });
      } else {
        const res = await apiRequest<{
          schedule: ScheduleRecord;
          schedules: ScheduleRecord[];
          summary: SchedulesSummary;
        }>('/api/schedules', {
          method: 'POST',
          body: JSON.stringify(payload),
        });
        setSchedules(res.schedules);
        setSummary(res.summary);
        setBanner({ tone: 'ok', text: `Created schedule "${res.schedule.name}" for ${res.schedule.time_hhmm} IST.` });
      }
      setModalOpen(false);
      setEditing(null);
    } finally {
      setSaving(false);
    }
  };

  const handleQuickCreatePreset = async () => {
    setSaving(true);
    setBanner(null);
    try {
      const res = await apiRequest<{
        schedule: ScheduleRecord;
        schedules: ScheduleRecord[];
        summary: SchedulesSummary;
      }>('/api/schedules', {
        method: 'POST',
        body: JSON.stringify({
          name: 'Morning Paper Launch',
          time_hhmm: '09:10',
          weekdays: ['MON', 'TUE', 'WED', 'THU', 'FRI'],
          enabled: true,
          auto_daily_login: true,
          deploy_mode: 'PAPER',
          strategy_slugs: [],
          enable_auto_engine: true,
        }),
      });
      setSchedules(res.schedules);
      setSummary(res.summary);
      setBanner({
        tone: 'ok',
        text: `Created "${res.schedule.name}" for 09:10 IST (Mon–Fri).`,
      });
    } catch (err) {
      setBanner({
        tone: 'err',
        text: err instanceof Error ? err.message : 'Unable to create preset schedule',
      });
    } finally {
      setSaving(false);
    }
  };

  const handleToggleEnabled = async (schedule: ScheduleRecord) => {
    setBusyId(schedule.id);
    setBanner(null);
    try {
      const res = await apiRequest<{
        schedule: ScheduleRecord;
        schedules: ScheduleRecord[];
        summary: SchedulesSummary;
      }>(`/api/schedules/${schedule.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ enabled: !schedule.enabled }),
      });
      setSchedules(res.schedules);
      setSummary(res.summary);
    } catch (err) {
      setBanner({
        tone: 'err',
        text: err instanceof Error ? err.message : 'Unable to update schedule switch',
      });
    } finally {
      setBusyId(null);
    }
  };

  const handleRunNow = async (schedule: ScheduleRecord) => {
    setBusyId(schedule.id);
    setBanner(null);
    try {
      const res = await apiRequest<{
        schedule: ScheduleRecord;
        schedules: ScheduleRecord[];
        summary: SchedulesSummary;
        run_status: 'RAN' | 'REFUSED';
        run_reason: string;
      }>(`/api/schedules/${schedule.id}/run`, {
        method: 'POST',
        body: '{}',
      });
      setSchedules(res.schedules);
      setSummary(res.summary);
      setBanner({
        tone: res.run_status === 'RAN' ? 'ok' : 'err',
        text: `${schedule.name}: ${res.run_reason}`,
      });
      await onRefreshParent();
    } catch (err) {
      setBanner({
        tone: 'err',
        text: err instanceof Error ? err.message : 'Failed to execute schedule',
      });
    } finally {
      setBusyId(null);
    }
  };

  const confirmDelete = async () => {
    if (!deleteTarget) return;
    setBusyId(deleteTarget.id);
    setBanner(null);
    try {
      const res = await apiRequest<{
        schedules: ScheduleRecord[];
        summary: SchedulesSummary;
      }>(`/api/schedules/${deleteTarget.id}`, {
        method: 'DELETE',
      });
      setSchedules(res.schedules);
      setSummary(res.summary);
      setBanner({ tone: 'ok', text: `Deleted schedule "${deleteTarget.name}".` });
      setDeleteTarget(null);
    } catch (err) {
      setBanner({
        tone: 'err',
        text: err instanceof Error ? err.message : 'Unable to delete schedule',
      });
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="text-[11px] font-semibold uppercase tracking-[0.18em] text-violet-600 dark:text-violet-300/90">
            Run By Itself
          </div>
          <h1 className="mt-1 font-display text-2xl font-bold tracking-tight text-slate-900 dark:text-white">
            Schedules
          </h1>
          <p className="mt-1 max-w-2xl text-xs leading-relaxed text-slate-500 dark:text-slate-400">
            Deploys your chosen strategies automatically at the set IST time (once a day at most), strictly after today&apos;s manual 2-Step Broker Verification is complete.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <button
            type="button"
            onClick={onNavigateStrategies}
            className="flex items-center gap-2 rounded-lg border border-slate-300 bg-white/85 px-3.5 py-2 text-xs font-medium text-slate-700 shadow-xs hover:border-violet-500/45 hover:text-slate-900 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-200 dark:shadow-none dark:hover:border-violet-400/35 dark:hover:text-white whitespace-nowrap shrink-0"
          >
            <Cpu className="h-3.5 w-3.5 text-slate-500 dark:text-slate-300" />
            <span>Strategies</span>
          </button>

          <button
            type="button"
            onClick={() => {
              setEditing(null);
              setModalOpen(true);
            }}
            className="mint-gloss-btn flex items-center gap-2 rounded-lg px-4 py-2 text-xs font-semibold whitespace-nowrap shrink-0"
          >
            <Plus className="h-3.5 w-3.5" />
            <span>New schedule</span>
          </button>
        </div>
      </div>

      {securityStatus && (
        <div
          role="status"
          className={`flex flex-wrap items-center justify-between gap-3 rounded-xl border px-4 py-3 text-xs ${
            securityStatus.broker_2fa_verified
              ? 'border-emerald-500/35 bg-emerald-50/90 text-emerald-800 dark:border-emerald-400/30 dark:bg-emerald-400/10 dark:text-emerald-200'
              : 'border-amber-500/35 bg-amber-50/90 text-amber-800 dark:border-amber-400/30 dark:bg-amber-400/10 dark:text-amber-200'
          }`}
        >
          <div className="flex items-center gap-2.5">
            {securityStatus.broker_2fa_verified ? (
              <ShieldCheck className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-300" />
            ) : (
              <AlertTriangle className="h-4 w-4 shrink-0 text-amber-600 dark:text-amber-300" />
            )}
            <span>
              <span className="font-semibold">
                {securityStatus.broker_2fa_verified
                  ? `Daily 2-Step Gate Open (${securityStatus.verified_broker})`
                  : 'Daily 2-Step Broker Verification Gate Locked'}
              </span>{' '}
              {securityStatus.broker_2fa_verified
                ? '· Scheduled strategies will deploy automatically at their configured IST times.'
                : '· Schedules remain locked until you manually complete today’s 2-step broker verification.'}
            </span>
          </div>
          {!securityStatus.broker_2fa_verified && (
            <button
              type="button"
              onClick={onNavigateBrokers}
              className="rounded-lg bg-amber-600 px-3 py-1.5 text-[11px] font-semibold text-white hover:bg-amber-500 whitespace-nowrap shrink-0"
            >
              Complete 2-Step Verification →
            </button>
          )}
        </div>
      )}

      {/* Summary KPIs */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <div className="glass-panel rounded-xl p-4">
          <div className="flex items-center gap-2 text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
            <CalendarClock className="h-3.5 w-3.5 text-violet-600 dark:text-violet-300" />
            <span>Switched On</span>
          </div>
          <div className="mt-2 font-mono text-2xl font-bold text-slate-900 dark:text-white tabular-nums">
            {summary.switched_on} of {summary.total}
          </div>
          <div className="mt-1 text-[11px] text-slate-500 dark:text-slate-400">active daily schedules</div>
        </div>

        <div className="glass-panel rounded-xl p-4">
          <div className="flex items-center gap-2 text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
            <Play className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-300" />
            <span>Ran Today</span>
          </div>
          <div className="mt-2 font-mono text-2xl font-bold text-emerald-600 dark:text-emerald-300 tabular-nums">
            {summary.ran_today}
          </div>
          <div className="mt-1 text-[11px] text-slate-500 dark:text-slate-400">once a day at most</div>
        </div>

        <div className="glass-panel rounded-xl p-4">
          <div className="flex items-center gap-2 text-[11px] font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
            <AlertTriangle className="h-3.5 w-3.5 text-rose-600 dark:text-rose-400" />
            <span>Refused Last Time</span>
          </div>
          <div
            className={`mt-2 font-mono text-2xl font-bold tabular-nums ${
              summary.refused_last_time > 0 ? 'text-rose-600 dark:text-rose-400' : 'text-slate-900 dark:text-white'
            }`}
          >
            {summary.refused_last_time}
          </div>
          <div className="mt-1 text-[11px] text-slate-500 dark:text-slate-400">the reason is on its card</div>
        </div>
      </div>

      {banner && (
        <div
          className={`rounded-xl border px-4 py-2.5 text-xs ${
            banner.tone === 'ok'
              ? 'border-emerald-500/35 bg-emerald-50 text-emerald-700 dark:border-emerald-400/35 dark:bg-emerald-400/10 dark:text-emerald-200'
              : 'border-rose-500/35 bg-rose-50 text-rose-700 dark:border-rose-400/35 dark:bg-rose-500/10 dark:text-rose-300'
          }`}
        >
          {banner.text}
        </div>
      )}

      {/* Schedule List */}
      {loading ? (
        <div className="space-y-3">
          {[1, 2].map((i) => (
            <div key={i} className="glass-panel h-28 animate-pulse rounded-xl" />
          ))}
        </div>
      ) : schedules.length === 0 ? (
        <div className="glass-panel rounded-2xl px-6 py-12 text-center">
          <CalendarClock className="mx-auto h-9 w-9 text-violet-600 dark:text-violet-300/80" />
          <h2 className="mt-3 font-display text-base font-semibold text-slate-900 dark:text-white">
            No daily auto-launch schedules configured
          </h2>
          <p className="mx-auto mt-1.5 max-w-md text-xs leading-relaxed text-slate-500 dark:text-slate-400">
            Create a schedule to automatically deploy your PAPER or LIVE strategies as soon as your daily manual 2-Step Broker Verification is completed.
          </p>
          <div className="mt-5 flex flex-wrap items-center justify-center gap-3">
            <button
              type="button"
              disabled={saving}
              onClick={handleQuickCreatePreset}
              className="rounded-lg border border-violet-500/40 bg-violet-50 px-4 py-2 text-xs font-semibold text-violet-700 hover:bg-violet-100 dark:border-violet-400/35 dark:bg-violet-400/12 dark:text-violet-200 dark:hover:bg-violet-400/20 disabled:opacity-50 whitespace-nowrap shrink-0"
            >
              Quick Add: 09:10 IST Paper Launch
            </button>
            <button
              type="button"
              onClick={() => {
                setEditing(null);
                setModalOpen(true);
              }}
              className="mint-gloss-btn flex items-center gap-2 rounded-lg px-4 py-2 text-xs font-semibold whitespace-nowrap shrink-0"
            >
              <Plus className="h-3.5 w-3.5" />
              <span>Create custom schedule</span>
            </button>
          </div>
        </div>
      ) : (
        <div className="space-y-3">
          {schedules.map((sch) => {
            const isBusy = busyId === sch.id;
            const scopeText = formatScheduleScope(sch, strategies);
            const hasRefused = sch.last_status === 'REFUSED';
            const hasRan = sch.last_status === 'RAN';

            return (
              <div
                key={sch.id}
                className="glass-panel flex flex-col gap-4 rounded-xl p-4 sm:flex-row sm:items-center sm:justify-between"
              >
                <div className="flex min-w-0 flex-1 items-start gap-4">
                  {/* IST Time Column */}
                  <div className="flex h-16 w-20 shrink-0 flex-col items-center justify-center rounded-xl border border-violet-500/25 bg-violet-50/70 dark:border-violet-400/20 dark:bg-[#100D1B]/80 font-mono tabular-nums">
                    <span className="text-base font-bold text-slate-900 dark:text-white">{sch.time_hhmm}</span>
                    <span className="mt-0.5 text-[10px] font-semibold tracking-wider text-violet-600 dark:text-violet-300">
                      IST
                    </span>
                  </div>

                  {/* Schedule Metadata */}
                  <div className="min-w-0 flex-1 space-y-2">
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                      <h3 className="text-sm font-bold text-slate-900 dark:text-white">{sch.name}</h3>
                      <span className="text-xs text-slate-500 dark:text-slate-400">{scopeText}</span>
                    </div>

                    {/* Weekday Matrix (flat semantic indicators, no rounded pill capsules) */}
                    <div
                      aria-label={`Weekdays for ${sch.name}`}
                      className="flex flex-wrap items-center gap-1 font-mono text-[10.5px] font-semibold tabular-nums"
                    >
                      {SCHEDULE_WEEKDAYS.map((day) => {
                        const active = sch.weekdays.includes(day);
                        return (
                          <span
                            key={day}
                            className={`rounded px-2 py-0.5 border ${
                              active
                                ? 'border-violet-500/40 bg-violet-500/15 text-violet-700 dark:border-violet-400/40 dark:bg-violet-400/15 dark:text-violet-200'
                                : 'border-slate-300/70 bg-slate-100/80 text-slate-400 dark:border-violet-300/15 dark:bg-[#100D1B]/65 dark:text-slate-500'
                            }`}
                          >
                            {day}
                          </span>
                        );
                      })}
                    </div>

                    {/* Run Status & Reason */}
                    <div className="text-xs leading-relaxed">
                      {hasRefused ? (
                        <div className="space-y-0.5">
                          <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
                            <span className="font-bold text-rose-600 dark:text-rose-400">● REFUSED</span>
                            {sch.last_run_at && (
                              <span className="text-slate-500 dark:text-slate-400 tabular-nums">{sch.last_run_at}</span>
                            )}
                          </div>
                          {sch.last_reason && (
                            <p className="text-rose-700 dark:text-rose-200/90">{sch.last_reason}</p>
                          )}
                        </div>
                      ) : hasRan ? (
                        <div className="space-y-0.5">
                          <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
                            <span className="font-bold text-emerald-600 dark:text-emerald-300">
                              {sch.ran_today ? '● RAN TODAY' : '● LAST RAN'}
                            </span>
                            {sch.last_run_at && (
                              <span className="text-slate-500 dark:text-slate-400 tabular-nums">{sch.last_run_at}</span>
                            )}
                          </div>
                          {sch.last_reason && (
                            <p className="text-slate-600 dark:text-slate-300">{sch.last_reason}</p>
                          )}
                        </div>
                      ) : (
                        <span className="text-slate-500 dark:text-slate-400">Not run yet</span>
                      )}
                    </div>
                  </div>
                </div>

                {/* Action Controls */}
                <div className="flex flex-wrap items-center gap-2 border-t border-violet-500/15 dark:border-violet-300/15 pt-3 sm:border-t-0 sm:pt-0 shrink-0">
                  <button
                    type="button"
                    role="switch"
                    aria-checked={sch.enabled}
                    aria-label={`Toggle schedule '${sch.name}'`}
                    disabled={isBusy}
                    onClick={() => handleToggleEnabled(sch)}
                    className={`flex items-center gap-2 rounded-lg border px-2.5 py-1.5 font-mono text-xs font-semibold transition-colors disabled:opacity-50 whitespace-nowrap shrink-0 ${
                      sch.enabled
                        ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-700 dark:border-emerald-400/40 dark:bg-emerald-400/15 dark:text-emerald-200'
                        : 'border-slate-300 bg-slate-100/85 text-slate-500 hover:text-slate-800 dark:border-violet-300/20 dark:bg-[#100D1B]/80 dark:text-slate-400 dark:hover:text-slate-200'
                    }`}
                  >
                    <span
                      className={`inline-flex h-4 w-7 items-center rounded-full p-0.5 transition-colors ${
                        sch.enabled ? 'bg-emerald-500 dark:bg-emerald-400 justify-end' : 'bg-slate-300 dark:bg-slate-600 justify-start'
                      }`}
                    >
                      <span className="h-3 w-3 rounded-full bg-white dark:bg-[#09080E]" />
                    </span>
                    <span>{sch.enabled ? 'ON' : 'OFF'}</span>
                  </button>

                  <button
                    type="button"
                    aria-label={`Run schedule '${sch.name}' now`}
                    disabled={isBusy}
                    onClick={() => handleRunNow(sch)}
                    className="flex items-center gap-1.5 rounded-lg border border-violet-500/40 bg-violet-50 px-3 py-1.5 text-xs font-semibold text-violet-700 hover:bg-violet-100 dark:border-violet-400/35 dark:bg-violet-400/12 dark:text-violet-200 dark:hover:bg-violet-400/20 disabled:opacity-50 whitespace-nowrap shrink-0"
                  >
                    <Play className="h-3.5 w-3.5" />
                    <span>Run now</span>
                  </button>

                  <button
                    type="button"
                    aria-label={`Edit schedule '${sch.name}'`}
                    disabled={isBusy}
                    onClick={() => {
                      setEditing(sch);
                      setModalOpen(true);
                    }}
                    className="flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white/85 px-3 py-1.5 text-xs font-medium text-slate-700 shadow-xs hover:border-violet-500/45 hover:text-slate-900 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-200 dark:shadow-none dark:hover:border-violet-400/35 dark:hover:text-white disabled:opacity-50 whitespace-nowrap shrink-0"
                  >
                    <Pencil className="h-3.5 w-3.5" />
                    <span>Edit</span>
                  </button>

                  <button
                    type="button"
                    aria-label={`Delete schedule '${sch.name}'`}
                    disabled={isBusy}
                    onClick={() => setDeleteTarget(sch)}
                    className="flex items-center gap-1.5 rounded-lg border border-rose-500/35 bg-rose-50 px-3 py-1.5 text-xs font-medium text-rose-700 hover:border-rose-500/55 hover:bg-rose-100 dark:border-rose-400/25 dark:bg-rose-500/10 dark:text-rose-300 dark:hover:border-rose-400/45 dark:hover:bg-rose-500/20 disabled:opacity-50 whitespace-nowrap shrink-0"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                    <span>Delete</span>
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Create/Edit Modal */}
      <ScheduleModal
        open={modalOpen}
        editing={editing}
        strategies={strategies}
        saving={saving}
        onClose={() => {
          setModalOpen(false);
          setEditing(null);
        }}
        onSave={handleSaveModal}
      />

      {/* In-App Delete Confirmation Modal */}
      {deleteTarget && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/45 dark:bg-[#05040A]/80 p-4 backdrop-blur-sm">
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="delete-schedule-title"
            className="glass-panel w-full max-w-md rounded-xl border border-rose-500/35 dark:border-rose-400/35 p-6 text-[#18132B] dark:text-white"
          >
            <h2 id="delete-schedule-title" className="text-base font-bold text-rose-600 dark:text-rose-300">
              Delete schedule &ldquo;{deleteTarget.name}&rdquo;?
            </h2>
            <p className="mt-2 text-xs leading-relaxed text-slate-600 dark:text-slate-300">
              This removes the scheduled {deleteTarget.time_hhmm} IST automation. Running strategies will remain in their current state.
            </p>
            <div className="mt-5 flex justify-end gap-3">
              <button
                type="button"
                onClick={() => setDeleteTarget(null)}
                className="rounded-lg border border-slate-300 bg-white/85 px-4 py-2 text-xs font-medium text-slate-700 shadow-xs hover:border-violet-500/45 hover:text-slate-900 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-300 dark:shadow-none dark:hover:text-white"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={busyId === deleteTarget.id}
                onClick={confirmDelete}
                className="rounded-lg bg-rose-600 px-4 py-2 text-xs font-semibold text-white hover:bg-rose-500 disabled:opacity-50"
              >
                {busyId === deleteTarget.id ? 'Deleting…' : 'Delete Schedule'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
